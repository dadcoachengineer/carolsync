"""log tail: the in-memory buffer behind the web UI's Logs card, its masking, and its HTTP delivery."""
import io
import json
import logging
import os
import sys
import urllib.request

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
import logs                                               # noqa: E402
from logs import MASK, Tail                               # noqa: E402
from server import make_app                               # noqa: E402

FAKE_PW = "not-a-real-password-for-masking-tests"   # made up; what the tail must hide


def _detach_tails():
    for lg in (logs._logger, logging.getLogger("uvicorn")):
        for h in [h for h in lg.handlers if isinstance(h, Tail)]:
            lg.removeHandler(h)


@pytest.fixture
def fresh():
    """a new module tail for each test, and stderr captured in a buffer; the real tail is put back
    (and attached again) afterwards."""
    real = logs.tail
    _detach_tails()
    t = logs.tail = Tail(size=5)
    try:
        yield t, io.StringIO()
    finally:
        _detach_tails()
        logs.tail = real
        logs.setup(env={})


@pytest.mark.parametrize("fmt", ["human", "json"])
def test_records_reach_the_tail_in_both_formats(fresh, fmt):
    t, buf = fresh
    logs.setup(env={"LOG_FORMAT": fmt}, stream=buf)
    logs.log("[icy] connected")
    logs.log("[fpp] write failed: timeout", level="warning")
    lines = t.since(0)
    assert [(e["seq"], e["level"], e["tag"], e["msg"]) for e in lines] == [
        (1, "info", "icy", "connected"), (2, "warning", "fpp", "write failed: timeout")]
    assert all(isinstance(e["ts"], float) for e in lines)


def test_stderr_output_is_unchanged(fresh):
    t, buf = fresh
    logs.setup(env={"LOG_FORMAT": "human"}, stream=buf)
    logs.redact(FAKE_PW)
    logs.log(f"[run] streaming to icecast://source:{FAKE_PW}@127.0.0.1:8010/x.mp3")
    out = buf.getvalue()
    assert out.endswith(f"[run] streaming to icecast://source:{FAKE_PW}@127.0.0.1:8010/x.mp3\n")   # as before
    assert t.since(0)[0]["msg"] == f"streaming to icecast://source:{MASK}@127.0.0.1:8010/x.mp3"


def test_env_secrets_are_masked_from_setup(fresh):
    t, buf = fresh
    logs.setup(env={"ICECAST_SOURCE_PASSWORD": FAKE_PW, "CAROLSYNC_TOKEN": "tok-abcdefghijklmnop",
                    "ICECAST_ADMIN_PASSWORD": "admin-pw-xyz"}, stream=buf)
    logs.log(f"[x] {FAKE_PW} tok-abcdefghijklmnop admin-pw-xyz")
    assert t.since(0)[0]["msg"] == f"{MASK} {MASK} {MASK}"


def test_url_encoded_secret_is_masked_and_short_values_ignored():
    t = Tail()
    t.redact("p@ss/word:1", "", None, "abc")
    rec = logging.LogRecord("x", logging.INFO, __file__, 1, "[ffmpeg] icecast://source:p%40ss%2Fword%3A1@h/m", None,
                            None)
    t.emit(rec)
    rec2 = logging.LogRecord("x", logging.INFO, __file__, 1, "[run] abc stays", None, None)
    t.emit(rec2)
    assert [e["msg"] for e in t.since(0)] == [f"icecast://source:{MASK}@h/m", "abc stays"]


def test_tracebacks_are_kept_and_masked():
    t = Tail()
    t.redact(FAKE_PW)
    try:
        raise RuntimeError(f"bad {FAKE_PW}")
    except RuntimeError:
        rec = logging.LogRecord("x", logging.ERROR, __file__, 1, "[run] uncaught", None, sys.exc_info())
    t.emit(rec)
    e = t.since(0)[0]
    assert e["level"] == "error" and "RuntimeError: bad ********" in e["exc"] and FAKE_PW not in e["exc"]


def test_size_limit_and_since(fresh):
    t, buf = fresh
    logs.setup(env={}, stream=buf)
    for i in range(8):
        logs.log(f"[run] line {i}")
    assert [e["seq"] for e in t.since(0)] == [4, 5, 6, 7, 8]                # the newest 5 kept
    assert [e["msg"] for e in t.since(6)] == ["line 6", "line 7"]
    assert [e["seq"] for e in t.since(0, limit=2)] == [7, 8]


def test_setup_twice_does_not_duplicate(fresh):
    t, buf = fresh
    logs.setup(env={}, stream=buf)
    logs.setup(env={"LOG_FORMAT": "json"}, stream=buf)
    logs.log("[run] once")
    assert len(t.since(0)) == 1


def test_uvicorn_records_are_tagged_http_once(fresh):
    t, buf = fresh
    logs.setup(env={}, stream=buf)
    logging.getLogger("uvicorn.error").error("bind failed")
    assert [(e["tag"], e["msg"], e["level"]) for e in t.since(0)] == [("http", "bind failed", "error")]
    assert buf.getvalue().endswith("[http] bind failed\n")                  # stderr: one prefix, as before


# ---- HTTP ----

def app_with(t, **kw):
    return make_app(lambda: {}, tail=t, **kw)


def test_api_logs(fresh):
    t, buf = fresh
    logs.setup(env={}, stream=buf)
    for i in range(3):
        logs.log(f"[run] l{i}")
    c = TestClient(app_with(t), base_url="http://127.0.0.1:8020")
    r = c.get("/api/logs").json()
    assert [e["msg"] for e in r["lines"]] == ["l0", "l1", "l2"] and r["seq"] == 3
    assert c.get("/api/logs", params={"since": 2}).json()["lines"][0]["msg"] == "l2"
    assert c.get("/api/logs", params={"since": 3}).json() == {"lines": [], "seq": 3}


def test_api_logs_needs_the_token(fresh):
    t, _ = fresh
    c = TestClient(app_with(t, token="log-test-token-0123456789"), base_url="http://cs.lan:8020")
    assert c.get("/api/logs").status_code == 401


def test_api_logs_absent_without_a_tail():
    assert TestClient(make_app(lambda: {}), base_url="http://127.0.0.1:8020").get("/api/logs").status_code == 404


def test_events_send_the_backlog_then_new_lines(fresh):
    t, buf = fresh
    logs.setup(env={}, stream=buf)
    logs.log("[run] before connect")
    holder, ticks = {}, []

    def faces():
        ticks.append(1)
        if len(ticks) == 2:
            logs.log("[icy] new title")
        if len(ticks) >= 4:
            holder["app"].state.stopping.set()
        return {"props": {}, "director": {}}

    holder["app"] = app_with(t, faces=faces, faces_interval_s=0.01, interval_s=60)
    with TestClient(holder["app"], base_url="http://127.0.0.1:8020").stream("GET", "/events") as r:
        body = "".join(r.iter_text())
    batches = [json.loads(b.split("data: ", 1)[1])["lines"] for b in body.split("\n\n") if b.startswith("event: log")]
    assert [[e["msg"] for e in b] for b in batches] == [["before connect"], ["new title"]]


def test_the_sidecar_server_streams_its_log(monkeypatch):
    import sidecar
    from telemetry import Telemetry
    monkeypatch.delenv("CAROLSYNC_TOKEN", raising=False)
    import time
    logs.setup(env={})
    srv = sidecar.start_server({"server": {"host": "127.0.0.1", "port": 0}}, Telemetry())
    assert srv is not None
    found, deadline = False, time.monotonic() + 5
    try:
        logs.log("[run] hello from the test")
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/events", timeout=5) as r:
            for line in r:
                if line.startswith(b"event: log"):
                    lines = json.loads(next(r).decode().split("data: ", 1)[1])["lines"]
                    found = any(e["msg"] == "hello from the test" for e in lines)
                if found or time.monotonic() > deadline:
                    break
    finally:
        srv.stop()
    assert found, "no log event carried the line"
