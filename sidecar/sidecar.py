#!/usr/bin/env python3
"""
CarolSync sidecar: live lip-sync for xLights singing faces, driven by an internet radio stream.

  upstream Icecast ─ffmpeg─► PCM frames ─┬─► Analyzer (separator + viseme classifier, worker thread)
                                         │        results[frame idx] = (shape, openness)
                                         └─► delay ring (delay_ms) ─ffmpeg─► local Icecast mount
                                                   │ frame idx j pushed at time T
                                                   └─► face worker fires at T + face_offset_ms:
                                                        looks up results[j], renders one FaceRig per prop, PUT /data

Sync contract
  face_offset_ms  downstream latency (Icecast + After Hours buffer + speaker). Calibrate per install (see docs/calibration.md).
                  Independent of delay_ms because each result stays paired with its own audio frame.
  delay_ms        extra hold on the republished audio. Analysis budget = delay_ms + face_offset_ms,
                  which must exceed separator latency + compute (demucs: ~2.0 s + compute).

History: the prototype paired the NEWEST frame's level with the OLDEST frame's audio. Harmless at
delay_ms 0 (the prototype setting), wrong at any other value. Fixed here.
"""
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import collections

import numpy as np

import config as cfgmod
import logs
from engine import Analyzer
from faces import FaceRig, load_maps
from fpp import FPPClient
from director import Director
from icy import IcyReader, set_title
from push import Push
from reload import ConfigWatcher, signature
from sync_control import SyncControl
from config_editor import ConfigEditor
from telemetry import Telemetry, stream_view
from version import __version__

RUN = True
RESTART = False                                       # set by the web UI's restart: start again after stopping


log = logs.log


def load_cfg():
    """validated config dict with every default filled in. Exits 2 on config errors, listing each
    one (python check.py gives the same report without starting the pipeline)."""
    path = cfgmod.config_path()
    try:
        loaded = cfgmod.load(path, env=os.environ)
    except cfgmod.ConfigError as e:
        for w in e.warnings:
            log(f"[config] warning: {w}", level="warning")
        for m in e.errors:
            log(f"[config] error: {m}", level="error")
        log(f"[config] {path}: {len(e.errors)} error(s); fix and restart", level="error")
        sys.exit(2)
    for w in loaded.warnings:
        log(f"[config] warning: {w}", level="warning")
    return loaded.cfg


def ffmpeg_pull(cfg):
    """decoder. With upstream.metadata (default) IcyReader owns the HTTP connection and feeds
    clean MP3 on stdin; otherwise ffmpeg pulls the URL itself (no titles).
    On a pipe ffmpeg has no Content-Type, and its default probe reads ~8 s of a 128 kbps stream
    before decoding anything (issue #81). 8 KB is enough to tell MP3, AAC and Ogg apart and read their
    parameters, even starting mid-frame as Icecast listeners do."""
    u = cfg["upstream"]
    if u.get("metadata", True):
        src = ["-formatprobesize", "8192", "-probesize", "8192", "-i", "pipe:0"]
    else:
        src = ["-reconnect", "1", "-reconnect_streamed", "1",
               "-reconnect_delay_max", str(u.get("reconnect_sec", 3)), "-i", u["url"]]
    return logs.spawn(
        ["ffmpeg", "-hide_banner", "-loglevel", "warning", *src,
         "-f", "s16le", "-acodec", "pcm_s16le", "-ar", str(u["sample_rate"]), "-ac", "2", "-"],
        stdin=subprocess.PIPE if u.get("metadata", True) else subprocess.DEVNULL,
        stdout=subprocess.PIPE, bufsize=0)


def ffmpeg_push(cfg, on_line=None):
    u, r = cfg["upstream"], cfg["republish"]
    pw = os.environ.get("ICECAST_SOURCE_PASSWORD") or r["source_pass"]
    sink = f"icecast://{r['source_user']}:{pw}@{r['icecast_host']}:{r['icecast_port']}{r['mount']}"
    return logs.spawn(
        ["ffmpeg", "-hide_banner", "-loglevel", "warning",
         "-f", "s16le", "-ar", str(u["sample_rate"]), "-ac", "2", "-i", "-",
         "-acodec", "libmp3lame", "-b:a", f"{r['bitrate_kbps']}k",
         "-content_type", "audio/mpeg", "-f", "mp3", sink],
        on_line=on_line, stdin=subprocess.PIPE, bufsize=0)


class Gate:
    """drive the props ONLY while an allowed FPP playlist is playing (gate.playlists, default CarolSync).
    Anything else (a sequenced show, idle, FPP unreachable) -> overlays cleared and disabled, so
    the sequences own the props' channels. Fails closed. The audio stream keeps running either
    way, so After Hours stays connected and the face_offset calibration survives the shows."""

    def __init__(self, fpp, cfg):
        g = cfg.get("gate", {})
        self.fpp = fpp
        self.enabled = g.get("enabled", True)
        self.allow = set(g.get("playlists", ["CarolSync"]))
        self.poll = float(g.get("poll_s", 1.0))
        self.open = not self.enabled
        self.lock = threading.Lock()

    def check(self):
        playing, pl = self.fpp.status()
        want = bool(playing) and pl in self.allow
        if want != self.open:
            with self.lock:
                self.fpp.set_enabled(want)
                self.open = want
            log(f"[gate] {'OPEN' if want else 'CLOSED'} (playlist={pl or '-'}, playing={playing})")

    def run(self, stop):
        while self.enabled and not stop.is_set():
            try:
                self.check()
            except Exception as e:
                log(f"[gate] {e}", level="warning")
            stop.wait(self.poll)


class Faces:
    """the singing props: one FaceRig per FPP overlay, written through one FPPClient."""

    def __init__(self, cfg, telemetry=None):
        f = cfg["fpp"]
        self.tel = telemetry
        maps = load_maps(cfg["faces"]["maps"])
        self.names = [o["name"] for o in f["overlays"]]
        missing = [n for n in self.names if n not in maps]
        if missing:
            raise SystemExit(f"faces.maps has no face for overlay(s) {missing}; maps cover {sorted(maps)}. "
                             "Re-run tools/import_xlights.py with --map \"<xLights model>=<overlay>\".")
        self.fpp = FPPClient(f["host"], self.names, log=log)
        self.maps, self.overlays = maps, list(f["overlays"])
        self.rigs = self._rigs(cfg["faces"].get("colors", {}))
        self.fpp.ensure({n: r.n for n, r in self.rigs.items()})
        self.director = self._director(cfg.get("director"))
        self.gate = Gate(self.fpp, cfg)
        if self.gate.enabled:
            self.fpp.set_enabled(False)          # start closed; the gate opens on the interstitial
        self.t0 = time.monotonic()
        self.song_starts = collections.deque()     # frame idx where a new ICY title begins

    def _rigs(self, colors):
        return {o["name"]: FaceRig(o["name"], self.maps[o["name"]], colors, o.get("channel_count"))
                for o in self.overlays}

    def _director(self, director_cfg):
        dcfg = dict(director_cfg or {})
        voices = dict(dcfg.get("voices") or {})
        voices["low"], voices["high"] = cfgmod.voice_parts({"director": {"voices": voices},
                                                            "fpp": {"overlays": self.overlays}})
        dcfg["voices"] = voices
        return Director([o["name"] for o in self.overlays], dcfg)

    def reconfigure(self, director=None, colors=None):
        """hot reload. Each part is built in full, then swapped in with one assignment, so the face
        worker sees either the old object or the new one. A new Director starts fresh (who sings,
        blink timers); new rigs keep sizes, only colors and blink settings change."""
        if director is not None:
            self.director = self._director(director)
        if colors is not None:
            self.rigs = self._rigs(colors)

    def show(self, shape, openness, info=None):
        t = time.monotonic() - self.t0
        director, rigs = self.director, self.rigs
        plan = director.step(t, shape, openness, info)          # stateful: runs even while gated
        if self.tel:
            self.tel.set_plan(plan, director.mode, director.who)
        with self.gate.lock:
            if not self.gate.open:
                return
            errors = self.fpp.errors
            self.fpp.write_all({n: rig.render(plan[n][0], plan[n][1], eyes_closed=plan[n][2], outline_k=plan[n][3])
                                for n, rig in rigs.items()})
            if self.tel and self.fpp.errors == errors:
                self.tel.mark("fpp_write")             # only error-free rounds count as fresh for /healthz

    def teardown(self):
        self.fpp.teardown()


class MediaClock:
    """fire time for frame j from its media position, not from when it happened to be pushed.
    Upstream audio arrives in bursts (IcyReader reads ~1 s ICY blocks), so push times bunch up;
    scheduling on push time made the face worker fire once per burst (~3 updates/s live).
    anchor tracks the earliest arrival envelope (now - j*frame), with a slow leak so clock drift
    between upstream and this host cannot accumulate; a jump > relock_s (stall, reconnect) relocks,
    and says so in the log with the size of the jump."""

    def __init__(self, frame_s, leak_s_per_s=0.02, relock_s=1.5, log=None):
        self.f, self.leak, self.relock = frame_s, leak_s_per_s * frame_s, relock_s
        self.log = log or (lambda m, **_: None)
        self.anchor = None
        self.relocks = 0

    def at(self, j, now):
        a = now - j * self.f
        if self.anchor is None or abs(a - self.anchor) > self.relock:
            if self.anchor is not None:
                self.relocks += 1
                jump = a - self.anchor
                why = "the stream stalled" if jump > 0 else "the stream caught up"
                self.log(f"[clock] relock {self.relocks}: audio {abs(jump):.1f} s "
                         f"{'late' if jump > 0 else 'early'} ({why}); the faces follow the new timing")
            self.anchor = a
        else:
            self.anchor = min(self.anchor + self.leak, a)
        return self.anchor + j * self.f


def face_worker(faces, analyzer, q, stop, stats):
    """stats: a Telemetry (counts hit, miss, skip)."""
    """in-order scheduler: every (fire_at, idx) is shown at its own fire_at (50 Hz at frame_ms 20).
    An update is skipped only when the NEXT one is already due, i.e. we are behind.
    (v1/v3.0 drained the queue to its newest item after each sleep, so with an offset larger than
    one frame the faces updated once per sleep: ~2 Hz in the prototype.)"""
    pend = collections.deque()
    last = ("rest", 0.0, {})
    while not stop.is_set():
        if not pend:
            try:
                pend.append(q.get(timeout=0.2))
            except queue.Empty:
                continue
        while True:                                   # pull in everything queued so far, in order
            try:
                pend.append(q.get_nowait())
            except queue.Empty:
                break
        now = time.monotonic()
        while len(pend) > 1 and pend[1][0] <= now:    # behind: skip to the newest due update
            pend.popleft()
            stats.count("skip")
        fire_at, idx = pend[0]
        dt = fire_at - now
        if dt > 0:
            time.sleep(min(dt, 0.05))                 # short slices: new items and shutdown stay live
            continue
        pend.popleft()
        r = analyzer.result(idx)
        if r is None:
            stats.count("miss")
            r = (last[0], last[1], {**last[2], "onset": False}) if len(last) > 2 else last   # no repeat beat
        else:
            stats.count("hit")
        ss = getattr(faces, "song_starts", None)
        if ss and idx >= ss[0]:
            while ss and idx >= ss[0]:
                ss.popleft()
            r = (r[0], r[1], {**(r[2] if len(r) > 2 else {}), "song_start": True})
        last = (r[0], r[1], {**r[2], "song_start": False}) if len(r) > 2 else r
        try:
            faces.show(*r)
        except Exception as e:
            log(f"[face] {e}", level="error")


def stats_report(mode, stats, backlog_s, compute_s, fpp_errors, latency, gate_open, relocks):
    """the once-a-minute [stats] line, and the same numbers as fields for LOG_FORMAT=json."""
    hit, miss, skip = stats["hit"], stats["miss"], stats.get("skip", 0)
    tot = max(1, hit + miss)
    text = (f"[stats] mode={mode} hit={100*hit/tot:.1f}% "
            f"updates={hit + miss}/min skipped={skip} "
            f"backlog={backlog_s:.1f}s compute={compute_s:.2f}s/block "
            f"fpp_errors={fpp_errors} write_ms p50/p95={'%.0f/%.0f' % latency} "
            f"gate={'open' if gate_open else 'closed'} relocks={relocks}")
    fields = {"mode": mode, "hit_pct": round(100 * hit / tot, 2), "updates": hit + miss, "skipped": skip,
              "backlog_s": round(backlog_s, 3), "compute_s": round(compute_s, 3), "fpp_errors": fpp_errors,
              "write_ms_p50": round(latency[0], 1), "write_ms_p95": round(latency[1], 1),
              "gate": "open" if gate_open else "closed", "relocks": relocks}
    return text, fields


def apply_live(new, paths, faces, analyzer, sync, separator_latency):
    """hot-apply the live keys (reload.LIVE) of a validated config. sync: the main loop's mutable
    {"face_offset": seconds, "delay_ms": ms}. New face_offset applies to frames queued from now on."""
    def touched(prefix):
        return any(p == prefix or p.startswith(prefix + ".") for p in paths)
    if touched("analysis.visemes"):
        analyzer.set_visemes(new["analysis"]["visemes"])
    if touched("director") or touched("faces.colors"):
        faces.reconfigure(director=new["director"] if touched("director") else None,
                          colors=new["faces"]["colors"] if touched("faces.colors") else None)
    if touched("sync.face_offset_ms"):
        sync["face_offset"] = new["sync"]["face_offset_ms"] / 1000.0
        if (sync["delay_ms"] + new["sync"]["face_offset_ms"]) / 1000.0 <= separator_latency:
            log("[run] WARNING: delay_ms + face_offset_ms is below separator latency; faces will lag. "
                "Raise delay_ms.", level="warning")


def apply_config(new, paths, faces, analyzer, sync, separator_latency, control):
    """the hot-reload apply: apply_live, then tell the sync control what config.yaml now says. The
    reload caused by the Sync card's Save keeps the running offset (SyncControl.own_save). Returns the
    paths applied, for the [config] log line."""
    live = [p for p in paths if p != "sync.face_offset_ms"] if control.own_save(new, paths) else paths
    apply_live(new, live, faces, analyzer, sync, separator_latency)
    control.note_config(new, paths)
    return live


def start_server(cfg, tel, sync=None, editor=None, restart=None):
    """the status server (server.py), or None when disabled or it could not bind. sync: SyncControl,
    editor: ConfigEditor (the Connections card saves through it too), restart: callable for /api/restart."""
    s = cfg.get("server") or {}
    if not s.get("enabled", True):
        return None
    try:
        import auth
        from server import Server, make_app
    except ImportError as e:                          # fastapi/uvicorn missing from a custom image
        log(f"[http] status server unavailable ({e}); the faces keep running without it", level="error")
        return None
    host, token = s.get("host", "127.0.0.1"), auth.load_token(os.environ, cfgmod.config_path())
    passwords = auth.Passwords(cfgmod.config_path()) if token else None
    ok, reason = auth.bind_policy(host, token)
    if not ok:
        log(f"[http] {reason}. The faces keep running without the status server.", level="error")
        return None
    from connections import Connections
    from pairing import Pairing
    srv = Server(make_app(tel.snapshot, s.get("stale_s", 5.0), token, faces=tel.faces_view, sync=sync,
                          editor=editor, tail=logs.tail, layout=tel.faces_layout,
                          pairing=Pairing(cfgmod.config_path(), log=log),
                          connections=Connections(editor, log=log) if editor else None, restart=restart,
                          passwords=passwords, token_from_env=bool(auth.token_from_env(os.environ)), log=log),
                 host, s.get("port", 8020), log=log)
    if srv.start():
        if not token:
            log("[http] access: localhost only, no password")
        elif passwords.is_set():
            log("[http] access: web password; scripts and apps use the access code (CAROLSYNC_TOKEN or config/token)")
        else:
            log("[http] access: no web password yet: the first browser to open the page chooses it", level="warning")
        return srv
    return None


def stop_ffmpeg(pull, push):
    """stop both ffmpeg processes. push's stdin is closed first: ffmpeg waiting on a pipe doesn't act
    on SIGTERM, so a restart would otherwise wait out its 5 s timeout (issue #61). pull's stdin belongs
    to the ICY reader thread, and shutdown() has already killed pull."""
    try:
        push.stdin.close()
    except (AttributeError, OSError, ValueError):
        pass
    for p in (pull, push):
        if p is None:                                 # the push was down at shutdown
            continue
        try:
            p.terminate()
        except OSError:
            pass


def start_mqtt(cfg, tel, sync=None, restart=None):
    """the Home Assistant bridge (ha_mqtt.py), or None when mqtt.host is empty or paho-mqtt is missing."""
    m = cfg.get("mqtt") or {}
    if not m.get("host"):
        return None
    try:
        import ha_mqtt
    except ImportError as e:
        log(f"[mqtt] Home Assistant unavailable ({e}); the faces keep running without it", level="error")
        return None
    password = ha_mqtt.load_password(os.environ, cfgmod.config_path())
    logs.redact(password)
    try:
        bridge = ha_mqtt.Bridge(m, password, tel.snapshot, sync=sync, restart=restart, log=log)
        bridge.start()
    except ImportError as e:                          # paho-mqtt missing from a custom image
        log(f"[mqtt] Home Assistant unavailable ({e}); the faces keep running without it", level="error")
        return None
    tel.mqtt = bridge
    return bridge


def run_setup(path):
    """first run, no config.yaml: serve the setup wizard (setup_wizard.py) until it saves one, then
    start again as a normal run. Returns only if the wizard could not be served."""
    import auth
    import setup_wizard
    from server import Server, make_setup_app
    code = auth.token_from_env(os.environ) or auth.load_token({}, path) or auth.new_setup_code()
    host = os.environ.get("CAROLSYNC_SETUP_HOST", "0.0.0.0")
    ok, reason = auth.bind_policy(host, code)
    if not ok:
        log(f"[setup] {reason}; can't start the setup wizard", level="error")
        return
    port = int(os.environ.get("CAROLSYNC_SETUP_PORT") or cfgmod.env_port("CAROLSYNC_PORT"))
    wizard = setup_wizard.Wizard(path, code)
    passwords = auth.Passwords(path)
    srv = Server(make_setup_app(wizard, code, passwords=passwords, log=log), host, port, log=log)
    if not srv.start():
        return
    log(f"[setup] no {path} yet: open the setup wizard in a browser on this network", level="warning")
    for ip in (setup_wizard.local_ips() if host in ("0.0.0.0", "::") else [host]):
        log(f"[setup]   http://{ip}:{srv.port}/")
    if passwords.is_set():
        log("[setup] sign in with the web password you chose")
    else:
        log("[setup] the first browser to open it chooses the web password")
    wizard.done.wait()
    log("[setup] saved; starting CarolSync with the new config")
    time.sleep(1.0)                                   # the browser gets its answer first
    srv.stop()
    os.execv(sys.executable, [sys.executable, *sys.argv])


def main():
    logs.setup()
    log(f"[run] CarolSync {__version__}")
    if not os.path.exists(cfgmod.config_path()):
        run_setup(cfgmod.config_path())
        sys.exit(2)
    cfg_sig = signature(cfgmod.config_path())
    cfg = load_cfg()
    logs.redact(cfg["republish"].get("source_pass"))       # the web UI's log tail masks it
    sr = cfg["upstream"]["sample_rate"]
    s = cfg["sync"]
    frame_ms = s["frame_ms"]
    fn = int(sr * frame_ms / 1000)
    frame_bytes = fn * 2 * 2
    delay_frames = int(s["delay_ms"] / frame_ms)
    sync = {"face_offset": s["face_offset_ms"] / 1000.0, "delay_ms": s["delay_ms"]}    # face_offset: hot-reloadable

    tel = Telemetry()
    tel.stream = stream_view(cfg["republish"])
    faces = Faces(cfg, tel)
    analyzer = Analyzer(sr, frame_ms, cfg["analysis"], log=log)
    budget = (s["delay_ms"] + s["face_offset_ms"]) / 1000.0
    need = getattr(analyzer.sep, "latency_s", 0.0)
    log(f"[run] mode={analyzer.mode} budget={budget:.1f}s separator latency={need:.1f}s + compute")
    if budget <= need:
        log("[run] WARNING: delay_ms + face_offset_ms is below separator latency; faces will lag. Raise delay_ms.",
            level="warning")

    ring = collections.deque()
    faceq = queue.Queue()
    stop = threading.Event()
    threading.Thread(target=face_worker, args=(faces, analyzer, faceq, stop, tel), daemon=True).start()
    threading.Thread(target=faces.gate.run, args=(stop,), daemon=True).start()

    pull = ffmpeg_pull(cfg)
    push = Push(lambda on_line: ffmpeg_push(cfg, on_line), cfg["republish"]["mount"], log,
                count=lambda: tel.count("push_respawns"))
    # titles: (frame idx being read when the title arrived, title). Published when that frame
    # leaves the delay ring, so our mount's title changes with our audio, not ahead of it.
    titles = collections.deque()
    cur = {"idx": 0}
    reader = None
    if cfg["upstream"].get("metadata", True):
        def on_title(t):
            titles.append((cur["idx"], t))
            log(f"[icy] upstream title @frame {cur['idx']}: {t}")
        reader = IcyReader(cfg["upstream"]["url"], pull.stdin, on_title,
                           reconnect_s=cfg["upstream"].get("reconnect_sec", 3), log=log)
        reader.start()
    r = cfg["republish"]
    ice_pw = os.environ.get("ICECAST_SOURCE_PASSWORD") or r["source_pass"]

    latest = {"t": None}

    def publish_title(t, tries=12):
        """retry with backoff (2,4,...,10 s, ~90 s total): at startup the mount does not exist until
        the push connects. Gives up early if a newer title has superseded this one."""
        latest["t"] = t
        for k in range(tries):
            if latest["t"] != t:
                return
            if set_title(r["icecast_host"], r["icecast_port"], r["mount"], r["source_user"], ice_pw, t):
                log(f"[icy] now playing: {t}" + (f" (after {k} retries)" if k else ""))
                return
            time.sleep(min(2 * (k + 1), 10))
        log(f"[icy] metadata update FAILED after {tries} tries: {t}", level="warning")
    log("[run] streaming")

    def shutdown(sig=None, _frame=None):
        """the main thread may be blocked reading the decoder: with the upstream down, IcyReader keeps
        ffmpeg's stdin open while it retries, and Python resumes the read after this handler returns.
        Killing the decoder makes that read return EOF, so the loop sees RUN and exits through
        `finally`, overlay teardown included (issue #6). kill, not terminate: ffmpeg still waiting for
        its first input bytes does not act on SIGTERM, and its output is discarded at shutdown anyway."""
        global RUN, RESTART
        RUN = False
        if sig is not None:
            RESTART = False                           # a real SIGTERM/SIGINT stops, even mid-restart
        if reader:
            reader.stop.set()
        try:
            pull.kill()
        except OSError:
            pass
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    def request_restart(source="the web UI"):
        """/api/restart: stop as SIGTERM does (overlays cleared), then start again in this process.
        Returns why not, or None: a config.yaml that would not load is refused here, while the
        faces still run, instead of failing at the next start."""
        global RESTART
        if RESTART:
            return None
        try:
            cfgmod.load(cfgmod.config_path(), env=os.environ)
        except cfgmod.ConfigError as e:
            return (f"config.yaml has {len(e.errors)} error(s), so CarolSync wouldn't start again. Fix them "
                    "in the config editor (Check lists them), then restart.")
        RESTART = True
        log(f"[run] restart asked for in {source}" if source == "the web UI" else f"[run] restart asked for from {source}")
        threading.Timer(1.0, shutdown).start()        # the browser gets its answer first
        return None

    idx, next_report, next_push_check = 0, time.monotonic() + 60, 0.0
    clock = MediaClock(frame_ms / 1000.0, log=log)
    tel.attach(analyzer=analyzer, faces=faces, clock=clock)
    control = SyncControl(sync, s["face_offset_ms"], need, log=log)
    watcher = ConfigWatcher(cfgmod.config_path(), cfg, log=log,
                            apply=lambda new, paths: apply_config(new, paths, faces, analyzer, sync, need, control),
                            sig=cfg_sig)
    editor = ConfigEditor(cfgmod.config_path(), running=lambda: watcher.running, log=log)
    http = start_server(cfg, tel, control, editor, restart=request_restart)
    bridge = start_mqtt(cfg, tel, control, restart=lambda: request_restart(source="Home Assistant"))
    threading.Thread(target=watcher.run, args=(stop,), name="config-watch", daemon=True).start()
    try:
        while RUN:
            buf = pull.stdout.read(frame_bytes)
            if not buf:
                time.sleep(0.2)
                continue
            if len(buf) < frame_bytes:
                buf += pull.stdout.read(frame_bytes - len(buf)) or b""
                if len(buf) < frame_bytes:
                    continue
            tel.count("frames_in")
            tel.mark("audio_in")
            stereo = np.frombuffer(buf, "<i2").reshape(-1, 2).astype(np.float32) / 32768.0
            analyzer.feed(idx, stereo)
            ring.append((idx, buf))
            idx += 1
            cur["idx"] = idx
            if len(ring) > delay_frames:
                j, out = ring.popleft()
                # a dead push is respawned by check() below, without stalling this loop (issue #79)
                if push.write(out):
                    tel.count("frames_out")
                    tel.mark("audio_out")
                faceq.put((clock.at(j, time.monotonic()) + sync["face_offset"], j))
                while titles and titles[0][0] <= j:
                    _, t = titles.popleft()
                    faces.song_starts.append(j)
                    tel.set_title(t)
                    threading.Thread(target=publish_title, args=(t,), daemon=True).start()
            if time.monotonic() >= next_push_check:
                push.check()
                next_push_check = time.monotonic() + 0.5
            if time.monotonic() > next_report:
                cs = list(analyzer.compute_s)
                text, fields = stats_report(analyzer.mode, tel.take_window(), analyzer.backlog_s(),
                                            float(np.median(cs)) if cs else 0, faces.fpp.errors,
                                            faces.fpp.latency(), faces.gate.open, clock.relocks)
                log(text, fields=fields)
                next_report = time.monotonic() + 60
    finally:
        stop.set()
        if bridge:
            bridge.stop()                             # Home Assistant shows it offline at once
        if http:
            http.stop()
        if reader:
            reader.stop.set()
        analyzer.close()
        stop_ffmpeg(pull, push.proc)
        try:
            faces.teardown()
        except Exception:
            pass
        log("[run] stopped")
    if RESTART:
        for p in (pull, push.proc):                   # reaped: the next start is this same process
            if p is None:
                continue
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        log("[run] restarting with the saved config")
        os.execv(sys.executable, sys.orig_argv)       # orig_argv keeps the image's python -u


if __name__ == "__main__":
    main()
