"""Telemetry: counters, marks, titles, per-prop plan and the /status snapshot."""
import collections
import json
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
from icy import decode_title                              # noqa: E402
from telemetry import Telemetry                           # noqa: E402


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
    json.dumps(snap)


class FakeAnalyzer:
    mode = "demucs"
    compute_s = collections.deque([0.2, 0.3, 0.25, 0.22])
    t = threading.current_thread()

    def backlog_s(self):
        return 0.04


class FakeFaces:
    names = ["CS_Prop1", "CS_Prop2"]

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


def test_faces_view_matches_the_snapshot():
    tel = Telemetry()
    assert tel.faces_view() == {"props": {}, "director": {}}
    tel.attach(analyzer=FakeAnalyzer(), faces=FakeFaces(), clock=FakeClockRelocks())
    tel.set_plan({"CS_Prop1": ("MBP", 0.1, True, 0.5)}, "duet", None)
    v = tel.faces_view()
    json.dumps(v)
    assert v == {"props": tel.snapshot()["props"], "director": {"mode": "duet", "singers": None}}
    assert v["props"]["CS_Prop1"] == {"shape": "MBP", "openness": 0.1, "eyes_closed": True, "outline_k": 0.5,
                                      "lit": True}
    FakeFaces.gate.open = False
    try:
        assert tel.faces_view()["props"]["CS_Prop1"]["lit"] is False
    finally:
        FakeFaces.gate.open = True
