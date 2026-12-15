"""
Live numbers for the [stats] line now, and for /status and /metrics (Phase B4).

Telemetry is written from three threads (main loop, face worker, title publisher) and read from
any, so every change goes through one lock. Counters come in two views:

  totals   cumulative since start, never reset (Prometheus counters)
  window   hit/miss/skip since the last [stats] line; take_window() returns and resets it

marks    monotonic time of the last audio frame read, audio frame pushed, FPP write
title    the now-playing title, decoded (icy.decode_title), set when its audio leaves the delay
         ring, so it matches what the yard hears
props    the director's latest plan per prop (shape, openness, eyes, outline), recorded even while
         the gate is closed; `lit` in the snapshot says whether FPP is showing it
voices   each prop's part from the running Director: low, high, any (untagged, sings only when all
         do) or all (no low/high split); with director.singers it tells who is singing right now
"""
import base64
import ipaddress
import statistics
import threading
import time

from icy import decode_title
from version import __version__

SINGERS = {"male": "low", "female": "high", "all": "all"}     # director internals -> config voice names
COUNTERS = ("hit", "miss", "skip", "frames_in", "frames_out", "push_respawns", "titles")
WINDOW = ("hit", "miss", "skip")


class Telemetry:
    def __init__(self, clock=time.monotonic, wall=time.time):
        self._clock, self._wall = clock, wall
        self._lock = threading.Lock()
        self.started = clock()
        self.totals = dict.fromkeys(COUNTERS, 0)
        self._window = dict.fromkeys(WINDOW, 0)
        self.marks = {}
        self.title, self.title_since = None, None
        self.plan, self.director = {}, {}
        self.analyzer = self.faces = self.clock = None
        self.mqtt = None                              # ha_mqtt.Bridge, when Home Assistant is set up
        self.stream = None                            # stream_view(republish): the address FPP plays

    # ---- writers ----
    def count(self, key, n=1):
        with self._lock:
            self.totals[key] += n
            if key in self._window:
                self._window[key] += n

    def mark(self, event):
        t = self._clock()
        with self._lock:
            self.marks[event] = t

    def set_title(self, raw):
        with self._lock:
            self.title, self.title_since = decode_title(raw), self._wall()
            self.totals["titles"] += 1

    def set_plan(self, plan, mode=None, who=None):
        """plan: {prop: (shape, openness, eyes_closed, outline_k)} from Director.step."""
        with self._lock:
            self.plan = plan
            self.director = {"mode": mode, "singers": SINGERS.get(who, who)}

    def attach(self, analyzer=None, faces=None, clock=None):
        """the pipeline objects whose own numbers snapshot() reads."""
        self.analyzer, self.faces, self.clock = analyzer, faces, clock

    # ---- readers ----
    def window(self):
        with self._lock:
            return dict(self._window)

    def take_window(self):
        with self._lock:
            w, self._window = self._window, dict.fromkeys(WINDOW, 0)
            return w

    def age(self, event):
        """seconds since the event, or None if it has not happened."""
        with self._lock:
            t = self.marks.get(event)
        return None if t is None else self._clock() - t

    def snapshot(self):
        """one consistent-enough JSON-ready view of the pipeline (served as /status in B4)."""
        with self._lock:
            totals, window = dict(self.totals), dict(self._window)
            title, since = self.title, self.title_since
            plan, director = dict(self.plan), dict(self.director)
        age = lambda e: _r(self.age(e), 3)
        a, f, c = self.analyzer, self.faces, self.clock
        tot = max(1, window["hit"] + window["miss"])
        snap = {
            "version": __version__,
            "uptime_s": _r(self._clock() - self.started, 1),
            "mode": getattr(a, "mode", None),
            "audio": {"frames_in": totals["frames_in"], "frames_out": totals["frames_out"],
                      "last_in_age_s": age("audio_in"), "last_out_age_s": age("audio_out"),
                      "push_respawns": totals["push_respawns"]},
            "analysis": None,
            "faces": {"hits": totals["hit"], "misses": totals["miss"], "skipped": totals["skip"],
                      "updates": totals["hit"] + totals["miss"],
                      "window": dict(window, hit_pct=_r(100 * window["hit"] / tot, 2))},
            "fpp": None,
            "gate": None,
            "relocks": getattr(c, "relocks", None),
            "now_playing": {"title": title, "since": since, "changes": totals["titles"]},
            "director": director,
            "props": {},
        }
        if a is not None:
            cs = list(a.compute_s)
            snap["analysis"] = {"alive": a.t.is_alive(), "backlog_s": _r(a.backlog_s(), 3),
                                "compute_s": _r(statistics.median(cs) if cs else 0.0, 3)}
        if f is not None:
            p50, p95 = f.fpp.latency()
            snap["fpp"] = {"host": f.fpp.host, "errors": f.fpp.errors, "write_ms_p50": _r(p50, 1),
                           "write_ms_p95": _r(p95, 1), "last_write_age_s": age("fpp_write")}
            snap["gate"] = {"open": f.gate.open, "enabled": f.gate.enabled, "playlists": sorted(f.gate.allow)}
        snap["props"] = self._props(plan)
        snap["voices"] = self._voices()
        snap["mqtt"] = self.mqtt.status() if self.mqtt is not None else None
        snap["stream"] = self.stream
        return snap

    def faces_view(self):
        """each prop's current plan and who sings, and px: {prop: base64 of the RGB bytes the rig renders
        for that plan, one triplet per node, or None before the first plan}. The bytes are what FPP gets
        while the gate is open (and would get while it is closed). Sent ten times a second."""
        with self._lock:
            plan, director = dict(self.plan), dict(self.director)
        return {"props": self._props(plan), "director": director, "px": self._pixels(plan)}

    def faces_layout(self):
        """{prop: {"w", "h", "pts": [[node, row, col], ...]} or None}: where each node sits in the
        xLights model (the face map's geom; node 1-based, row down). Fixed until a restart."""
        f = self.faces
        if f is None:
            return {}
        maps = getattr(f, "maps", None) or {}
        out = {}
        for name in f.names:
            g = (maps.get(name) or {}).get("geom")
            ok = isinstance(g, dict) and isinstance(g.get("pts"), list)
            out[name] = {"w": g["w"], "h": g["h"], "pts": g["pts"]} if ok else None
        return out

    def _pixels(self, plan):
        f = self.faces
        rigs = getattr(f, "rigs", None) if f is not None else None
        if not rigs:
            return {}
        out = {}
        for name in f.names:
            rig = rigs.get(name)
            if rig is None or name not in plan:
                out[name] = None
                continue
            shape, openness, eyes_closed, outline_k = plan[name]
            buf = rig.render(shape, openness, eyes_closed=bool(eyes_closed), outline_k=outline_k)
            out[name] = base64.b64encode(buf[:rig.nodes * 3]).decode("ascii")
        return out

    def _voices(self):
        """each prop's part from the running Director (see Director.voice_of); {} before the faces start."""
        f = self.faces
        d = getattr(f, "director", None)
        if f is None or d is None:
            return {}
        return {name: d.voice_of(name) for name in f.names}

    def _props(self, plan):
        f, props = self.faces, {}
        if f is None:
            return props
        lit = f.gate.open
        for name in f.names:
            if name in plan:
                shape, openness, eyes_closed, outline_k = plan[name]
                props[name] = {"shape": shape, "openness": _r(openness, 3), "eyes_closed": bool(eyes_closed),
                               "outline_k": _r(outline_k, 3), "lit": lit}
            else:
                props[name] = None
        return props


def stream_view(republish):
    """where FPP plays CarolSync's stream: {"host", "port", "mount"}. host is None when Icecast runs on
    this computer (the compose setup), so the address is this computer's own with that port and mount;
    otherwise it is the Icecast host the config names."""
    host = republish.get("icecast_host") or "127.0.0.1"
    try:
        local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = host.lower() == "localhost"
    return {"host": None if local else host, "port": republish["icecast_port"], "mount": republish["mount"]}


def _r(v, n):
    return None if v is None else round(float(v), n)
