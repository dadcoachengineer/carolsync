"""hot reload: what counts as live, the watcher's accept/reject/restart decisions, and each live apply."""
import json
import os
import sys
import time

import numpy as np
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import config as cfgmod                                   # noqa: E402
from reload import ConfigWatcher, changed_paths, is_live, merge_live, signature   # noqa: E402

ENV = {"ICECAST_SOURCE_PASSWORD": "x"}


def test_changed_paths_and_live():
    old = {"sync": {"face_offset_ms": 2000, "delay_ms": 2500}, "director": {"idle": {"after_s": 3}},
           "gate": {"playlists": ["A"]}}
    new = {"sync": {"face_offset_ms": 2100, "delay_ms": 2500}, "director": {"idle": {"after_s": 4}},
           "gate": {"playlists": ["A", "B"]}, "extra": 1}
    assert changed_paths(old, new) == ["director.idle.after_s", "extra", "gate.playlists", "sync.face_offset_ms"]
    assert [p for p in changed_paths(old, new) if is_live(p)] == ["director.idle.after_s", "sync.face_offset_ms"]
    assert not is_live("sync.delay_ms") and not is_live("directorx") and is_live("faces.colors.accents.Bow")
    assert not is_live("faces.maps") and is_live("analysis.visemes.gate_on") and not is_live("analysis.mode")


def test_merge_live_takes_only_live_paths():
    old = {"sync": {"face_offset_ms": 1, "delay_ms": 1}}
    new = {"sync": {"face_offset_ms": 2, "delay_ms": 2}}
    assert merge_live(old, new, ["sync.face_offset_ms"]) == {"sync": {"face_offset_ms": 2, "delay_ms": 1}}
    assert old == {"sync": {"face_offset_ms": 1, "delay_ms": 1}}                      # not mutated


# ---- the watcher against a real file ----

def demo_maps(tmp_path):
    from import_xlights import convert
    face = convert(os.path.join(os.path.dirname(__file__), "fixtures", "demo_layout.xml"), {"Demo Ornament": "X"})["X"]
    p = tmp_path / "face_maps.json"
    p.write_text(json.dumps({"CS_Prop1": face}))
    return str(p)


def base(tmp_path):
    return {"upstream": {"url": "https://radio.example.com/s.mp3"}, "sync": {"face_offset_ms": 2000},
            "faces": {"maps": demo_maps(tmp_path)}, "fpp": {"host": "fpp.example", "overlays": [{"name": "CS_Prop1"}]},
            "gate": {"playlists": ["CarolSync"]}}


class Rig:
    """a config file plus a watcher whose apply and log calls are recorded."""

    def __init__(self, tmp_path):
        self.path = tmp_path / "config.yaml"
        self.raw = base(tmp_path)
        self.write()
        self.applied, self.logs = [], []
        self.w = ConfigWatcher(str(self.path), cfgmod.load(str(self.path), env=ENV).cfg,
                               apply=lambda new, paths: self.applied.append((new, paths)),
                               log=lambda m, level=None: self.logs.append((level or "info", m)),
                               poll_s=0.01, settle_s=0.01, env=ENV)

    def write(self, text=None):
        self.path.write_text(text if text is not None else yaml.safe_dump(self.raw))
        st = os.stat(self.path)                              # make the change visible even within one mtime tick
        os.utime(self.path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

    def edit(self, **sections):
        for k, v in sections.items():
            self.raw.setdefault(k, {}).update(v)
        self.write()
        return self.w.poll()


def test_no_change_no_work(tmp_path):
    r = Rig(tmp_path)
    assert r.w.poll() is False and r.applied == [] and r.logs == []


def test_live_edit_is_applied(tmp_path):
    r = Rig(tmp_path)
    assert r.edit(sync={"face_offset_ms": 2150}, director={"idle": {"after_s": 4.0}})
    (new, paths), = r.applied
    assert paths == ["director.idle.after_s", "sync.face_offset_ms"] and new["sync"]["face_offset_ms"] == 2150
    assert r.logs[-1] == ("info", "[config] applied live: director.idle.after_s 3.0 -> 4.0; "
                                  "sync.face_offset_ms 2000 -> 2150")
    assert r.w.running["sync"]["face_offset_ms"] == 2150


def test_the_log_names_only_what_apply_changed(tmp_path):
    """Save's own reload doesn't apply the offset again (#89), so it isn't logged as a change (#94)."""
    r = Rig(tmp_path)
    r.w.apply = lambda new, paths: [p for p in paths if p != "sync.face_offset_ms"]
    assert r.edit(sync={"face_offset_ms": 2150})
    assert not any("applied live" in m for _, m in r.logs)
    assert r.w.running["sync"]["face_offset_ms"] == 2150                 # still what the file says
    assert r.edit(sync={"face_offset_ms": 2160}, director={"idle": {"after_s": 4.0}})
    assert r.logs[-1] == ("info", "[config] applied live: director.idle.after_s 3.0 -> 4.0")


def test_invalid_edit_keeps_the_old_config(tmp_path):
    r = Rig(tmp_path)
    r.edit(sync={"face_offset_ms": "soon"})
    assert r.applied == [] and r.w.rejected == 1 and r.w.running["sync"]["face_offset_ms"] == 2000
    assert ("error", "[config] reload rejected: sync.face_offset_ms: must be a number, got 'soon'. "
                     "Fix: start at 2000 and calibrate it (docs/calibration.md)") in r.logs
    assert r.logs[-1][1].endswith("edit not applied (1 error(s)); still running the previous config")
    r.write("upstream: [broken\n")                           # YAML syntax error
    r.w.poll()
    assert r.applied == [] and "YAML syntax error" in r.logs[-2][1]
    r.edit(sync={"face_offset_ms": 1900})                     # fixed: applied
    assert r.applied[-1][1] == ["sync.face_offset_ms"]


def test_face_map_checks_run_on_reload(tmp_path):
    r = Rig(tmp_path)
    r.raw["fpp"]["overlays"][0]["channel_count"] = 30
    r.write(); r.w.poll()
    assert r.applied == [] and any("channel_count: 30 is less than the face needs" in m for _, m in r.logs)


def test_restart_only_edit_is_reported_and_not_applied(tmp_path):
    r = Rig(tmp_path)
    r.edit(fpp={"host": "fpp2.example"}, sync={"delay_ms": 3000})
    assert r.applied == []
    assert r.logs == [("warning", "[config] restart required to apply: fpp.host, sync.delay_ms "
                                  "(running on the old values)")]
    r.edit(sync={"face_offset_ms": 2100})                     # still pending, reported again
    assert r.applied[-1][1] == ["sync.face_offset_ms"]
    assert any(m.startswith("[config] restart required to apply: fpp.host, sync.delay_ms") for _, m in r.logs[1:])
    assert r.w.running["fpp"]["host"] == "fpp.example"


def test_failed_apply_is_logged_and_not_recorded(tmp_path):
    r = Rig(tmp_path)

    def boom(new, paths):
        raise RuntimeError("nope")
    r.w.apply = boom
    r.edit(sync={"face_offset_ms": 2100})
    assert r.logs[-1] == ("error", "[config] live apply failed (RuntimeError: nope); still running the previous config")
    assert r.w.running["sync"]["face_offset_ms"] == 2000


def test_missing_file_mid_save_is_ignored(tmp_path):
    r = Rig(tmp_path)
    os.remove(r.path)
    assert r.w.poll() is False and r.logs == []
    r.write()
    r.w.poll()
    assert r.applied == [] and r.logs == [("info", "[config] reloaded: no changes")]


def test_startup_signature_catches_an_edit_made_during_startup(tmp_path):
    r = Rig(tmp_path)
    sig = signature(str(r.path))
    running = cfgmod.load(str(r.path), env=ENV).cfg
    r.raw["sync"]["face_offset_ms"] = 2222; r.write()         # edited while the pipeline was starting
    w = ConfigWatcher(str(r.path), running, apply=lambda n, p: r.applied.append(p), log=lambda m, level=None: None,
                      poll_s=0.01, settle_s=0.01, env=ENV, sig=sig)
    assert w.poll() and r.applied == [["sync.face_offset_ms"]]


# ---- the live appliers ----

def test_analyzer_swaps_the_viseme_classifier_between_blocks():
    from engine import Analyzer
    an = Analyzer(44100, 20, {"mode": "midside", "block_s": 0.2})
    try:
        old = an.clf
        an.set_visemes({"gate_on": 0.3, "min_hold_ms": 200})
        assert an.clf is old                                       # nothing until the next block
        frame = np.zeros((882, 2), np.float32)
        for i in range(10):
            an.feed(i, frame)
        deadline = time.monotonic() + 3
        while an.clf is old and time.monotonic() < deadline:
            time.sleep(0.01)
        assert an.clf is not old and an.clf.on_th == 0.3 and an.clf.hold == 10
        assert an.cfg["visemes"] == {"gate_on": 0.3, "min_hold_ms": 200}
    finally:
        an.close()


def test_apply_live_sets_offset_and_reconfigures(monkeypatch):
    import sidecar
    calls = {}

    class F:
        def reconfigure(self, director=None, colors=None):
            calls["faces"] = (director, colors)

    class A:
        def set_visemes(self, v):
            calls["visemes"] = v
    new = {"sync": {"face_offset_ms": 2500}, "director": {"idle": {}}, "faces": {"colors": {"eyes_rgb": (1, 2, 3)}},
           "analysis": {"visemes": {"gate_on": 0.2}}}
    sync = {"face_offset": 2.0, "delay_ms": 2500}
    sidecar.apply_live(new, ["sync.face_offset_ms", "faces.colors.eyes_rgb"], F(), A(), sync, 2.0)
    assert sync["face_offset"] == 2.5 and calls == {"faces": (None, {"eyes_rgb": (1, 2, 3)})}
    sidecar.apply_live(new, ["analysis.visemes.gate_on", "director.idle.after_s"], F(), A(), sync, 2.0)
    assert calls["visemes"] == {"gate_on": 0.2} and calls["faces"] == ({"idle": {}}, None)


def test_offset_below_separator_latency_warns(monkeypatch):
    import sidecar
    seen = []
    monkeypatch.setattr(sidecar, "log", lambda m, level=None, **k: seen.append((level, m)))
    sync = {"face_offset": 2.0, "delay_ms": 500}
    sidecar.apply_live({"sync": {"face_offset_ms": 1000}}, ["sync.face_offset_ms"], None, None, sync, 2.0)
    assert sync["face_offset"] == 1.0 and seen and seen[0][0] == "warning" and "below separator latency" in seen[0][1]


def test_apply_config_applies_and_tells_the_sync_control():
    import sidecar
    from sync_control import SyncControl
    sync = {"face_offset": 2.0, "delay_ms": 2500}
    control = SyncControl(sync, 2000, 2.0)
    control.from_web(2400)
    sidecar.apply_config({"sync": {"face_offset_ms": 2100}}, ["sync.face_offset_ms"], None, None, sync, 2.0, control)
    assert sync["face_offset"] == 2.1 and control.state()["config_face_offset_ms"] == 2100
    assert control.state()["source"] == "config"


def test_unknown_key_is_warned_not_reported_as_restart_required(tmp_path):
    r = Rig(tmp_path)
    r.edit(fpp={"hots": "fpp2.example"})                      # typo for host
    assert r.applied == []
    assert [l for l, _ in r.logs] == ["warning", "info"]
    assert "fpp.hots: unknown key, ignored" in r.logs[0][1] and "did you mean 'host'" in r.logs[0][1]
    assert r.logs[1] == ("info", "[config] reloaded: no changes")
    r.edit(sync={"face_offset_ms": 2100})                     # a later live edit is not held up by it
    assert r.applied[-1][1] == ["sync.face_offset_ms"]
    assert not any("restart required" in m for _, m in r.logs)


def test_restart_stops_the_push_at_once():
    """issue #61: a child that ignores SIGTERM while it waits on stdin, as ffmpeg does, stops as soon
    as its stdin closes, so Restart now doesn't wait out the 5 s timeout."""
    import signal
    import subprocess
    import sidecar
    child = [sys.executable, "-c", "import signal, sys; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
             "sys.stdout.write('ready\\n'); sys.stdout.flush(); sys.stdin.buffer.read()"]
    push = subprocess.Popen(child, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    pull = subprocess.Popen(child, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert push.stdout.readline() == b"ready\n" and pull.stdout.readline() == b"ready\n"
        pull.kill()                                       # shutdown() kills pull before this runs
        t = time.monotonic()
        sidecar.stop_ffmpeg(pull, push)
        assert push.wait(timeout=2) == 0 and time.monotonic() - t < 1.5
        assert pull.wait(timeout=2) == -signal.SIGKILL
    finally:
        for p in (push, pull):
            if p.poll() is None:
                p.kill()
