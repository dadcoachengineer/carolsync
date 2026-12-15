"""log output: human format unchanged from 0.1.0, LOG_FORMAT=json one parseable object per line."""
import io
import json
import os
import re
import subprocess
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
import logs                                              # noqa: E402
from sidecar import stats_report                         # noqa: E402

CHILD = [sys.executable, "-c", "import sys; sys.stderr.write('boom\\n\\nbang\\n')"]


@pytest.fixture(autouse=True)
def human_after():
    yield
    logs.setup(env={})                                    # restore defaults (and the excepthooks)


def lines(buf):
    return [json.loads(l) for l in buf.getvalue().splitlines()]


def test_human_format_is_unchanged():
    buf = io.StringIO()
    assert logs.setup(env={}, stream=buf) == "human"
    logs.log("[icy] connected (metaint=16000)")
    logs.log("[engine] analyze error: ValueError: x")
    logs.log("100% untagged %s")                          # no %-formatting surprises
    out = buf.getvalue().splitlines()
    assert re.fullmatch(r"\d\d:\d\d:\d\d \[icy\] connected \(metaint=16000\)", out[0])
    assert out[1][9:] == "[engine] analyze error: ValueError: x"
    assert out[2][9:] == "100% untagged %s"


def test_default_writes_to_the_current_stderr(capsys):
    logs.setup(env={})
    logs.log("[run] streaming")
    assert capsys.readouterr().err.endswith(" [run] streaming\n")


def test_json_lines():
    buf = io.StringIO()
    assert logs.setup(env={"LOG_FORMAT": "JSON"}, stream=buf) == "json"
    logs.log("[icy] now playing: No\u00ebl")
    logs.log("untagged")
    a, b = lines(buf)
    assert set(a) == {"ts", "level", "tag", "msg"}
    assert (a["level"], a["tag"], a["msg"]) == ("info", "icy", "now playing: No\u00ebl")
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}[+-]\d\d:\d\d", a["ts"])
    assert b["tag"] is None and b["msg"] == "untagged"


def test_levels():
    assert logs.level_of("[engine] analyze error: boom") == "error"
    assert logs.level_of("[engine] demucs unavailable (ImportError: torch); falling back to midside") == "warning"
    assert logs.level_of("[engine] midside behind by 2.4s; dropped 1 stale block(s)") == "warning"
    assert logs.level_of("[fpp] write CS_Prop1 -> 0 (errors so far: 1)") == "warning"
    assert logs.level_of("[icy] upstream error: URLError: x; retry in 3s") == "warning"
    assert logs.level_of("[icy] connected (metaint=16000)") == "info"
    assert logs.level_of("[stats] mode=demucs fpp_errors=0") == "info"
    buf = io.StringIO()
    logs.setup(env={"LOG_FORMAT": "json"}, stream=buf)
    logs.log("[gate] connection refused", level="warning")
    logs.log("[fpp] write CS_Prop1 -> 500")
    assert [r["level"] for r in lines(buf)] == ["warning", "warning"]


def test_fields_are_added_but_never_replace_the_envelope():
    buf = io.StringIO()
    logs.setup(env={"LOG_FORMAT": "json"}, stream=buf)
    logs.log("[stats] x", fields={"hit_pct": 99.5, "msg": "nope", "level": "nope"})
    (r,) = lines(buf)
    assert r["hit_pct"] == 99.5 and r["msg"] == "x" and r["level"] == "info"


def test_bad_log_format_falls_back_to_human_with_a_warning():
    buf = io.StringIO()
    assert logs.setup(env={"LOG_FORMAT": "xml"}, stream=buf) == "human"
    assert "[run] LOG_FORMAT='xml' is not one of human, json; using human" in buf.getvalue()


def test_child_stderr_passes_through_in_human_mode(capfd):
    logs.setup(env={})
    logs.spawn(CHILD).wait()
    err, deadline = "", time.monotonic() + 3
    while not err.endswith("bang\n") and time.monotonic() < deadline:      # a reader thread writes it
        time.sleep(0.02)
        err += capfd.readouterr().err
    assert err == "boom\n\nbang\n"


def test_child_stderr_is_wrapped_in_json_mode():
    buf = io.StringIO()
    logs.setup(env={"LOG_FORMAT": "json"}, stream=buf)
    p = logs.spawn(CHILD, tag="ffmpeg", stdout=subprocess.DEVNULL)
    assert p.wait() == 0
    deadline = time.monotonic() + 3
    while len(buf.getvalue().splitlines()) < 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert [(r["tag"], r["level"], r["msg"]) for r in lines(buf)] == \
           [("ffmpeg", "warning", "boom"), ("ffmpeg", "warning", "bang")]


GUESS = [sys.executable, "-c",
         "import sys; sys.stderr.write('[aist#0:0/pcm_s16le] Guessed Channel Layout: stereo\\nreal trouble\\n')"]


def test_ffmpeg_guessed_layout_is_info_not_a_warning():
    buf = io.StringIO()
    logs.setup(env={"LOG_FORMAT": "json"}, stream=buf)
    assert logs.spawn(GUESS, tag="ffmpeg", stdout=subprocess.DEVNULL).wait() == 0
    deadline = time.monotonic() + 3
    while len(buf.getvalue().splitlines()) < 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert [r["level"] for r in lines(buf)] == ["info", "warning"]


def test_uncaught_exceptions_are_json():
    buf = io.StringIO()
    logs.setup(env={"LOG_FORMAT": "json"}, stream=buf)

    def boom():
        raise RuntimeError("analyzer died")
    t = threading.Thread(target=boom, name="analyzer")
    t.start(); t.join()
    (r,) = lines(buf)
    assert r["level"] == "error" and r["tag"] == "run"
    assert r["msg"] == "uncaught RuntimeError in thread analyzer: analyzer died"
    assert "Traceback" in r["exc"] and "analyzer died" in r["exc"]


def legacy_stats(mode, stats, backlog, compute, errors, latency, gate_open, relocks):
    """0.1.0's inline [stats] f-string, kept here to prove the text did not change."""
    tot = max(1, stats["hit"] + stats["miss"])
    return (f"[stats] mode={mode} hit={100*stats['hit']/tot:.1f}% "
            f"updates={stats['hit'] + stats['miss']}/min skipped={stats.get('skip', 0)} "
            f"backlog={backlog:.1f}s compute={compute:.2f}s/block "
            f"fpp_errors={errors} write_ms p50/p95={'%.0f/%.0f' % latency} "
            f"gate={'open' if gate_open else 'closed'} relocks={relocks}")


@pytest.mark.parametrize("args", [
    ("demucs", {"hit": 2875, "miss": 0, "skip": 49}, 0.0, 0.21, 0, (5.2, 7.4), True, 0),
    ("midside", {"hit": 0, "miss": 0}, 2.456, 0, 12, (0.0, 0.0), False, 3),
    ("energy", {"hit": 1200, "miss": 37, "skip": 0}, 0.04, 1.234, 1, (14.6, 120.5), True, 1),
])
def test_stats_line_text_unchanged_and_fields_match(args):
    text, fields = stats_report(*args)
    assert text == legacy_stats(*args)
    mode, stats, backlog, compute, errors, latency, gate_open, relocks = args
    assert fields["updates"] == stats["hit"] + stats["miss"] and fields["skipped"] == stats.get("skip", 0)
    assert fields["write_ms_p95"] == round(latency[1], 1) and fields["gate"] == ("open" if gate_open else "closed")
    assert fields["mode"] == mode and fields["relocks"] == relocks and fields["fpp_errors"] == errors


def test_stats_golden():
    text, fields = stats_report("demucs", {"hit": 2875, "miss": 0, "skip": 49}, 0.0, 0.21, 0, (5, 7), True, 0)
    assert text == ("[stats] mode=demucs hit=100.0% updates=2875/min skipped=49 backlog=0.0s "
                    "compute=0.21s/block fpp_errors=0 write_ms p50/p95=5/7 gate=open relocks=0")
    assert fields == {"mode": "demucs", "hit_pct": 100.0, "updates": 2875, "skipped": 49, "backlog_s": 0.0,
                      "compute_s": 0.21, "fpp_errors": 0, "write_ms_p50": 5, "write_ms_p95": 7,
                      "gate": "open", "relocks": 0}


LEAKY = [sys.executable, "-c", "import sys; sys.stderr.write('Error opening output "
         "icecast://source:not-a-real-pw-for-tests@127.0.0.1:8010/x.mp3: Connection refused\\n')"]


@pytest.mark.parametrize("fmt", ["human", "json"])
def test_child_output_masks_registered_secrets(fmt, capfd):
    """ffmpeg prints the Icecast URL with the source password when it cannot connect (issue: masked)."""
    buf = io.StringIO()
    logs.setup(env={"LOG_FORMAT": fmt}, stream=buf)
    logs.redact("not-a-real-pw-for-tests")
    before = logs.tail.seq
    logs.spawn(LEAKY, stdout=subprocess.DEVNULL).wait()
    deadline = time.monotonic() + 3
    while logs.tail.seq == before and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.05)
    out = buf.getvalue() + capfd.readouterr().err
    assert "not-a-real-pw-for-tests" not in out
    assert "icecast://source:********@127.0.0.1:8010/x.mp3" in out
    e = logs.tail.since(before)[-1]
    assert e["tag"] == "ffmpeg" and e["level"] == "warning" and "********" in e["msg"]
    logs.setup(env={})


def test_spawn_on_line_can_hold_lines_back():
    """issue #79: the push reports Icecast's 403 itself, so ffmpeg's own lines for it aren't shown."""
    buf = io.StringIO()
    logs.setup(env={"LOG_FORMAT": "json"}, stream=buf)
    seen = []

    def on_line(line):
        seen.append(line)
        return line == "boom"
    assert logs.spawn(CHILD, tag="ffmpeg", on_line=on_line, stdout=subprocess.DEVNULL).wait() == 0
    deadline = time.monotonic() + 3
    while not buf.getvalue() and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.1)
    assert seen == ["boom", "bang"]
    assert [r["msg"] for r in lines(buf)] == ["bang"]


LOWSCORE = [sys.executable, "-c",
            "import sys; sys.stderr.write('[in#0 @ 0x1] Format mp3 detected only with low score of 25, "
            "misdetection possible!\\n')"]


def test_ffmpeg_short_probe_note_is_info():
    """issue #81: the decoder's 8 KB format probe says this on most starts; the format is still right."""
    buf = io.StringIO()
    logs.setup(env={"LOG_FORMAT": "json"}, stream=buf)
    assert logs.spawn(LOWSCORE, tag="ffmpeg", stdout=subprocess.DEVNULL).wait() == 0
    deadline = time.monotonic() + 3
    while not buf.getvalue() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert [r["level"] for r in lines(buf)] == ["info"]
