"""Telemetry: counters, marks, titles, per-prop plan and the /status snapshot."""
import collections
import json
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
from icy import decode_title                              # noqa: E402
from director import Director                             # noqa: E402
from telemetry import Telemetry, stream_view              # noqa: E402


@pytest.mark.parametrize("raw, want", [
    ("Man&#339;uvre", "Manœuvre"),                    # what Icecast 2.4 status-json sends for oe
    ("Man&#x153;uvre", "Manœuvre"),
    ("No&#235;l", "Noël"),
    ("Rock &amp; Roll", "Rock & Roll"),
    ("&lt;3 &quot;live&quot; &apos;76&gt;", "<3 \"live\" '76>"),
    ("Simon & Garfunkel", "Simon & Garfunkel"),            # bare ampersand untouched
    ("Tom &notes", "Tom &notes"),                          # html.unescape would make this "Tom ¬otes"
    ("AT&T &copy 2026", "AT&T &copy 2026"),                # HTML-only names are not XML escapes
    ("bad &#1114112; &#xD800; &#0;", "bad &#1114112; &#xD800; &#0;"),
    ("&amp;#339;", "&#339;"),                              # one pass only
    ("", ""),
    (None, None),
])
def test_decode_title(raw, want):
    assert decode_title(raw) == want


class FakeClock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_totals_survive_the_window_reset():
    tel = Telemetry()
    for k in ("hit", "hit", "miss", "skip", "frames_in"):
        tel.count(k)
    assert tel.take_window() == {"hit": 2, "miss": 1, "skip": 1}
    assert tel.window() == {"hit": 0, "miss": 0, "skip": 0}
    tel.count("hit")
    assert tel.totals["hit"] == 3 and tel.totals["frames_in"] == 1 and tel.window()["hit"] == 1


def test_counting_is_thread_safe():
    tel = Telemetry()

    def work():
        for _ in range(20000):
            tel.count("hit")
    ts = [threading.Thread(target=work) for _ in range(4)]
    for t in ts:
        t.start()
    taken = 0
    for _ in range(50):                                   # the [stats] reset racing the face worker
        taken += tel.take_window()["hit"]
    for t in ts:
        t.join()
    taken += tel.take_window()["hit"]
    assert tel.totals["hit"] == 80000 and taken == 80000  # 0.1.0's dict reset could lose counts


def test_marks_and_ages():
    clk = FakeClock()
    tel = Telemetry(clock=clk)
    assert tel.age("fpp_write") is None
    tel.mark("fpp_write")
    clk.t += 2.5
    assert tel.age("fpp_write") == pytest.approx(2.5)


def test_title_is_decoded_and_counted():
    tel = Telemetry(wall=lambda: 1765000000.0)
    tel.set_title("Man&#339;uvre")
    snap = tel.snapshot()["now_playing"]
    assert snap == {"title": "Manœuvre", "since": 1765000000.0, "changes": 1}


def test_snapshot_without_a_pipeline():
    snap = Telemetry().snapshot()
    assert snap["mode"] is None and snap["analysis"] is None and snap["fpp"] is None and snap["props"] == {}
    assert snap["voices"] == {}
    json.dumps(snap)


def test_stream_address_for_fpp():
    tel = Telemetry()
    assert tel.snapshot()["stream"] is None
    tel.stream = stream_view({"icecast_host": "127.0.0.1", "icecast_port": 8010, "mount": "/carolsync.mp3"})
    assert tel.snapshot()["stream"] == {"host": None, "port": 8010, "mount": "/carolsync.mp3"}
    for local in ("localhost", "::1", "127.0.1.1"):
        assert stream_view({"icecast_host": local, "icecast_port": 9000, "mount": "/x.mp3"})["host"] is None
    assert stream_view({"icecast_host": "icecast.example", "icecast_port": 8000, "mount": "/x.mp3"}) == \
        {"host": "icecast.example", "port": 8000, "mount": "/x.mp3"}
    assert stream_view({"icecast_host": "192.0.2.5", "icecast_port": 8000, "mount": "/x.mp3"})["host"] == "192.0.2.5"


class FakeAnalyzer:
    mode = "demucs"
    compute_s = collections.deque([0.2, 0.3, 0.25, 0.22])
    t = threading.current_thread()

    def backlog_s(self):
        return 0.04


class FakeFaces:
    names = ["CS_Prop1", "CS_Prop2"]

    class director:
        @staticmethod
        def voice_of(name):
            return {"CS_Prop1": "low", "CS_Prop2": "high"}[name]

    class fpp:
        host, errors = "fpp.example", 3

        @staticmethod
        def latency():
            return 5.24, 7.96

    class gate:
        open, enabled, allow = True, True, {"CarolSync"}


class FakeClockRelocks:
    relocks = 2


def test_snapshot_with_a_pipeline():
    clk = FakeClock()
    tel = Telemetry(clock=clk)
    tel.attach(analyzer=FakeAnalyzer(), faces=FakeFaces(), clock=FakeClockRelocks())
    for k, n in (("hit", 97), ("miss", 3), ("skip", 5), ("frames_in", 600), ("frames_out", 475)):
        tel.count(k, n)
    tel.mark("audio_in"); tel.mark("fpp_write")
    tel.set_plan({"CS_Prop1": ("O", 0.81234, False, 1.0)}, "singing", "male")
    clk.t += 0.5
    s = tel.snapshot()
    json.dumps(s)
    assert s["mode"] == "demucs" and s["relocks"] == 2 and s["uptime_s"] == 0.5
    assert s["audio"] == {"frames_in": 600, "frames_out": 475, "last_in_age_s": 0.5, "last_out_age_s": None,
                          "push_respawns": 0}
    assert s["analysis"] == {"alive": True, "backlog_s": 0.04, "compute_s": 0.235}   # same median as [stats]
    assert s["faces"]["updates"] == 100 and s["faces"]["window"]["hit_pct"] == 97.0
    assert s["fpp"] == {"host": "fpp.example", "errors": 3, "write_ms_p50": 5.2, "write_ms_p95": 8.0,
                        "last_write_age_s": 0.5}
    assert s["gate"] == {"open": True, "enabled": True, "playlists": ["CarolSync"]}
    assert s["director"] == {"mode": "singing", "singers": "low"}       # config's voice names, not male
    assert s["props"] == {"CS_Prop1": {"shape": "O", "openness": 0.812, "eyes_closed": False, "outline_k": 1.0,
                                       "lit": True},
                          "CS_Prop2": None}
    assert s["voices"] == {"CS_Prop1": "low", "CS_Prop2": "high"}   # unplanned props have a voice too


def test_faces_view_matches_the_snapshot():
    tel = Telemetry()
    assert tel.faces_view() == {"props": {}, "director": {}, "px": {}}
    tel.attach(analyzer=FakeAnalyzer(), faces=FakeFaces(), clock=FakeClockRelocks())
    tel.set_plan({"CS_Prop1": ("MBP", 0.1, True, 0.5)}, "duet", None)
    v = tel.faces_view()
    json.dumps(v)
    assert v == {"props": tel.snapshot()["props"], "director": {"mode": "duet", "singers": None}, "px": {}}
    assert v["props"]["CS_Prop1"] == {"shape": "MBP", "openness": 0.1, "eyes_closed": True, "outline_k": 0.5,
                                      "lit": True}
    FakeFaces.gate.open = False
    try:
        assert tel.faces_view()["props"]["CS_Prop1"]["lit"] is False
    finally:
        FakeFaces.gate.open = True


# ---- the pixel preview: exact rig output on each prop's real node layout ----

def _demo_map():
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
    from import_xlights import convert
    return convert(os.path.join(os.path.dirname(__file__), "fixtures", "demo_layout.xml"),
                   {"Demo Ornament": "CS_Demo1"})["CS_Demo1"]


class RigFaces(FakeFaces):
    """two props on the demo face; CS_Prop2's face map has no node layout"""

    def __init__(self, overlay_channels=None):
        from faces import FaceRig
        fmap = _demo_map()
        bare = {k: v for k, v in fmap.items() if k != "geom"}
        self.maps = {"CS_Prop1": fmap, "CS_Prop2": bare}
        self.rigs = {"CS_Prop1": FaceRig("CS_Prop1", fmap, channel_count=overlay_channels),
                     "CS_Prop2": FaceRig("CS_Prop2", bare)}


def test_preview_pixels_are_the_bytes_fpp_gets():
    import base64
    faces = RigFaces(overlay_channels=330)              # overlay larger than the face: tail not sent
    tel = Telemetry()
    tel.attach(analyzer=FakeAnalyzer(), faces=faces, clock=FakeClockRelocks())
    tel.set_plan({"CS_Prop1": ("O", 0.7, False, 0.8)}, "singing", "all")
    px = tel.faces_view()["px"]
    assert px["CS_Prop2"] is None                        # no plan yet for this prop
    got = base64.b64decode(px["CS_Prop1"])
    want = faces.rigs["CS_Prop1"].render("O", 0.7, eyes_closed=False, outline_k=0.8)
    assert got == want[:106 * 3] and len(got) == 106 * 3 and any(got)
    tel.set_plan({"CS_Prop1": ("O", 0.7, True, 0.8)}, "singing", "all")
    assert base64.b64decode(tel.faces_view()["px"]["CS_Prop1"]) != got     # eyes closed changes the pixels


def test_preview_pixels_follow_a_hot_reloaded_rig():
    import base64
    from faces import FaceRig
    faces = RigFaces()
    tel = Telemetry()
    tel.attach(analyzer=FakeAnalyzer(), faces=faces, clock=FakeClockRelocks())
    tel.set_plan({"CS_Prop1": ("rest", 0.0, False, 1.0)}, "singing", "all")
    before = base64.b64decode(tel.faces_view()["px"]["CS_Prop1"])
    faces.rigs = {"CS_Prop1": FaceRig("CS_Prop1", _demo_map(), colors={"outline_rgb": [200, 0, 0]})}
    after = base64.b64decode(tel.faces_view()["px"]["CS_Prop1"])
    assert before[0:3] == bytes((10, 90, 30)) and after[0:3] == bytes((200, 0, 0))   # node 1 is outline


def test_faces_layout_is_each_props_node_grid():
    tel = Telemetry()
    assert tel.faces_layout() == {}
    tel.attach(analyzer=FakeAnalyzer(), faces=RigFaces(), clock=FakeClockRelocks())
    lay = tel.faces_layout()
    json.dumps(lay)
    g = _demo_map()["geom"]
    assert lay == {"CS_Prop1": {"w": g["w"], "h": g["h"], "pts": g["pts"]}, "CS_Prop2": None}
def test_voices_follow_a_hot_reloaded_director():
    class Faces(FakeFaces):
        pass
    f = Faces()
    tel = Telemetry()
    tel.attach(faces=f)
    f.director = Director(f.names, {"voices": {"low": ["CS_Prop1"], "high": ["CS_Prop2"]}})
    assert tel.snapshot()["voices"] == {"CS_Prop1": "low", "CS_Prop2": "high"}
    f.director = Director(f.names, {"voices": {"mode": "all", "low": ["CS_Prop1"], "high": ["CS_Prop2"]}})
    assert tel.snapshot()["voices"] == {"CS_Prop1": "all", "CS_Prop2": "all"}
