"""status server: /healthz rules, /status, /metrics format, and the real uvicorn thread."""
import copy
import io
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.request

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
import logs                                               # noqa: E402
from server import Server, health, make_app, metrics      # noqa: E402

HEALTHY = {
    "version": "0.2.0", "uptime_s": 120.5, "mode": "demucs",
    "audio": {"frames_in": 6000, "frames_out": 5875, "last_in_age_s": 0.02, "last_out_age_s": 0.03,
              "push_respawns": 0},
    "analysis": {"alive": True, "backlog_s": 0.04, "compute_s": 0.21},
    "faces": {"hits": 5800, "misses": 20, "skipped": 49, "updates": 5820,
              "window": {"hit": 2875, "miss": 0, "skip": 49, "hit_pct": 100.0}},
    "fpp": {"host": "fpp.example", "errors": 0, "write_ms_p50": 5.0, "write_ms_p95": 7.0, "last_write_age_s": 0.02},
    "gate": {"open": True, "enabled": True, "playlists": ["CarolSync"]},
    "relocks": 1,
    "now_playing": {"title": "Manœuvre", "since": 1765000000.0, "changes": 4},
    "director": {"mode": "singing", "singers": "low"},
    "props": {"CS_Prop1": {"shape": "O", "openness": 0.8, "eyes_closed": False, "outline_k": 1.0, "lit": True}},
}


def snap(**changes):
    s = copy.deepcopy(HEALTHY)
    for path, v in changes.items():
        d = s
        *keys, last = path.split("__")
        for k in keys:
            d = d[k]
        d[last] = v
    return s


# ---- /healthz rules ----

def test_healthy():
    ok, checks = health(HEALTHY)
    assert ok and all(c["ok"] for c in checks.values())


@pytest.mark.parametrize("changes, failing", [
    ({"audio__last_in_age_s": 6.0}, "audio"),                       # upstream stalled
    ({"audio__last_out_age_s": None}, "audio"),                     # nothing pushed to Icecast yet
    ({"analysis__alive": False}, "analyzer"),
    ({"fpp__last_write_age_s": 9.0}, "fpp"),                        # gate open, writes stale
    ({"fpp__last_write_age_s": None}, "fpp"),
])
def test_unhealthy(changes, failing):
    ok, checks = health(snap(**changes))
    assert not ok and [k for k, c in checks.items() if not c["ok"]] == [failing]


def test_gate_closed_needs_no_fpp_writes():
    ok, _ = health(snap(gate__open=False, fpp__last_write_age_s=None))
    assert ok


def test_stale_threshold_is_configurable():
    assert not health(snap(fpp__last_write_age_s=3.0), stale_s=2.0)[0]
    assert health(snap(fpp__last_write_age_s=3.0), stale_s=5.0)[0]


def test_nothing_attached_is_unhealthy():
    from telemetry import Telemetry
    ok, checks = health(Telemetry().snapshot())
    assert not ok and not any(c["ok"] for c in checks.values())


# ---- endpoints ----

def client(s=HEALTHY):
    return TestClient(make_app(lambda: s), base_url="http://127.0.0.1:8020")     # no token: localhost only


def test_healthz_codes():
    r = client().get("/healthz")
    assert r.status_code == 200 and r.json()["ok"] is True
    r = client(snap(analysis__alive=False)).get("/healthz")
    assert r.status_code == 503 and r.json()["checks"]["analyzer"] == {"ok": False, "mode": "demucs"}


def test_status_is_the_snapshot_with_a_decoded_title():
    r = client().get("/status")
    assert r.status_code == 200 and r.json() == HEALTHY
    assert "Manœuvre" in r.content.decode("utf-8") or r.json()["now_playing"]["title"] == "Manœuvre"


def test_no_docs_or_unknown_routes():
    c = client()
    assert c.get("/docs").status_code == 404 and c.get("/openapi.json").status_code == 404
    assert c.post("/status").status_code == 405


# ---- /metrics ----

def parse(text):
    """{(name, labels): value} plus the TYPE of each family; checks every line is well formed."""
    samples, types = {}, {}
    for line in text.splitlines():
        if line.startswith("# TYPE "):
            _, _, name, kind = line.split(" ")
            types[name] = kind
            continue
        if line.startswith("# HELP "):
            continue
        m = re.fullmatch(r'([a-z_]+)(?:\{(.*)\})? (\S+)', line)
        assert m, line
        labels = tuple(re.findall(r'(\w+)="((?:[^"\\]|\\.)*)"', m.group(2) or ""))
        samples[(m.group(1), labels)] = float(m.group(3))
    return samples, types


def test_metrics_values_and_types():
    r = client().get("/metrics")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain; version=0.0.4")
    s, types = parse(r.text)
    assert s[("carolsync_face_updates_total", (("result", "hit"),))] == 5800
    assert s[("carolsync_face_updates_total", (("result", "miss"),))] == 20
    assert s[("carolsync_face_skipped_total", ())] == 49
    assert s[("carolsync_audio_frames_total", (("direction", "out"),))] == 5875
    assert s[("carolsync_analysis_mode", (("mode", "demucs"),))] == 1
    assert s[("carolsync_analysis_mode", (("mode", "midside"),))] == 0
    assert s[("carolsync_fpp_write_seconds", (("quantile", "0.95"),))] == pytest.approx(0.007)
    assert s[("carolsync_gate_open", ())] == 1 and s[("carolsync_clock_relocks_total", ())] == 1
    assert s[("carolsync_build_info", (("version", "0.2.0"),))] == 1
    assert s[("carolsync_title_changes_total", ())] == 4 and s[("carolsync_backlog_seconds", ())] == 0.04
    assert all(n.endswith("_total") for n, k in types.items() if k == "counter")
    assert all(not n.endswith("_total") for n, k in types.items() if k == "gauge")


def test_metrics_unknown_values_are_nan():
    from telemetry import Telemetry
    s, _ = parse(metrics(Telemetry().snapshot()))
    v = s[("carolsync_fpp_last_write_age_seconds", ())]
    assert v != v                                                     # NaN


def test_metrics_escapes_labels():
    from server import _esc
    assert _esc('a"b\\c\nd') == 'a\\"b\\\\c\\nd'


# ---- the real thread ----

def get(url):
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_real_server_thread_serves_and_stops():
    msgs = []
    srv = Server(make_app(lambda: HEALTHY), "127.0.0.1", 0, log=lambda m, **k: msgs.append(m))
    assert srv.start()
    try:
        code, body = get(f"http://127.0.0.1:{srv.port}/healthz")
        assert code == 200 and json.loads(body)["ok"] is True
        assert msgs == [f"[http] listening on http://127.0.0.1:{srv.port} (web UI, /healthz /status /metrics)"]
    finally:
        srv.stop()
    assert not srv._thread.is_alive()


def test_port_in_use_is_logged_not_fatal():
    buf = io.StringIO()
    logs.setup(env={"LOG_FORMAT": "json"}, stream=buf)
    held = socket.socket()
    held.bind(("127.0.0.1", 0)); held.listen()
    try:
        srv = Server(make_app(lambda: HEALTHY), "127.0.0.1", held.getsockname()[1], log=logs.log)
        assert srv.start() is False
    finally:
        held.close()
        logs.setup(env={})
    recs = [json.loads(l) for l in buf.getvalue().splitlines()]
    assert any(r["tag"] == "http" and r["level"] == "error" and "address" in r["msg"].lower() for r in recs)
    assert recs[-1]["msg"].startswith("could not start on 127.0.0.1:") and recs[-1]["level"] == "error"


# ---- web UI and /events ----

UI = TestClient(make_app(lambda: HEALTHY), base_url="http://127.0.0.1:8020")


def test_ui_page_and_assets():
    r = UI.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert '<script src="/ui/app.js" defer>' in r.text and "<script>" not in r.text
    js = UI.get("/ui/app.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    assert "innerHTML" not in js.text                                    # text only, never markup
    assert UI.get("/ui/app.css").headers["content-type"].startswith("text/css")
    assert UI.get("/ui/favicon.svg").headers["content-type"].startswith("image/svg+xml")
    assert UI.get("/ui/../server.py").status_code == 404
    assert UI.get("/ui/%2e%2e/server.py").status_code == 404


def test_image_ships_the_ui():
    with open(os.path.join(os.path.dirname(__file__), "..", "sidecar", "Dockerfile")) as fh:
        assert "COPY ui ./ui" in fh.read()


def test_security_headers_everywhere():
    for r in (UI.get("/"), UI.get("/status"), UI.get("/nope"),
              TestClient(make_app(lambda: HEALTHY), base_url="http://evil.example").get("/status")):
        csp = r.headers["content-security-policy"]
        assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp and "unsafe-inline" not in csp
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
        # no-referrer would make browsers send "Origin: null" on the login form, which the guard refuses
        assert r.headers["referrer-policy"] == "same-origin"


def test_ui_files_are_checked_for_a_newer_copy():
    # after an upgrade the browser must not run last version's script with this version's page (#100)
    for path in ("/ui/app.js", "/ui/app.css"):
        r = UI.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache" and r.headers["etag"]
        assert UI.get(path, headers={"If-None-Match": r.headers["etag"]}).status_code == 304
    assert UI.get("/").headers["cache-control"] == "no-cache"
    assert "cache-control" not in UI.get("/status").headers


def test_login_page_needs_no_inline_style():
    import auth
    assert "<style" not in auth.LOGIN_PAGE and 'href="/ui/app.css"' in auth.LOGIN_PAGE


def test_ui_behind_token():
    c = TestClient(make_app(lambda: HEALTHY, token="ui-test-token-0123456789"), base_url="http://cs.lan:8020")
    r = c.get("/", headers={"Accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert c.get("/events").status_code == 401
    assert c.get("/ui/app.css").status_code == 200                      # the login page needs it


def test_events_stream():
    calls = []
    app = None

    def snapshot():
        calls.append(1)
        if len(calls) >= 2:
            app.state.stopping.set()
        return HEALTHY if len(calls) == 1 else snap(analysis__alive=False)

    app = make_app(snapshot, interval_s=0.01)
    with TestClient(app, base_url="http://127.0.0.1:8020").stream("GET", "/events") as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        assert r.headers["cache-control"] == "no-cache"
        body = "".join(r.iter_text())
    assert body.startswith("retry: 3000\n\n")
    events = [json.loads(b.split("data: ", 1)[1]) for b in body.split("\n\n") if b.startswith("event: status")]
    assert len(events) == 2
    assert events[0]["status"]["now_playing"]["title"] == "Manœuvre" and events[0]["health"]["ok"] is True
    assert events[0]["auth"] is False
    assert events[1]["health"]["ok"] is False and events[1]["health"]["checks"]["analyzer"]["ok"] is False
    assert app.state.streams == 0                                        # released when the stream ends


def test_events_viewer_limit():
    import server
    app = make_app(lambda: HEALTHY)
    app.state.streams = server.MAX_STREAMS
    r = TestClient(app, base_url="http://127.0.0.1:8020").get("/events")
    assert r.status_code == 503 and "too many live views" in r.json()["error"]


def test_stop_ends_open_streams_promptly():
    import threading
    import time
    srv = Server(make_app(lambda: HEALTHY, interval_s=0.05), "127.0.0.1", 0)
    assert srv.start()
    got = []

    def watch():
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/events", timeout=10) as r:
            for line in r:
                got.append(line)

    t = threading.Thread(target=watch, daemon=True)
    t.start()
    deadline = time.monotonic() + 5
    while not any(l.startswith(b"event: status") for l in got) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert any(l.startswith(b"event: status") for l in got)
    t0 = time.monotonic()
    srv.stop()
    assert time.monotonic() - t0 < 1.5 and not srv._thread.is_alive()
    t.join(2)
    assert not t.is_alive()


def test_events_carry_faces_between_status_updates():
    app = None
    calls = {"status": 0, "faces": 0}
    face = {"props": {"CS_Prop1": {"shape": "O", "openness": 0.5, "eyes_closed": False, "outline_k": 1.0,
                                   "lit": True}}, "director": {"mode": "singing", "singers": "high"}}

    def status():
        calls["status"] += 1
        return HEALTHY

    def faces():
        calls["faces"] += 1
        if calls["faces"] >= 6:
            app.state.stopping.set()
        return face

    app = make_app(status, interval_s=60, faces=faces, faces_interval_s=0.01)
    with TestClient(app, base_url="http://127.0.0.1:8020").stream("GET", "/events") as r:
        body = "".join(r.iter_text())
    names = [b.split("\n", 1)[0] for b in body.split("\n\n") if b.startswith("event: ")]
    assert names == ["event: status"] + ["event: faces"] * 6                    # status once, faces each tick
    first_face = next(b for b in body.split("\n\n") if b.startswith("event: faces"))
    assert json.loads(first_face.split("data: ", 1)[1]) == face


def test_ui_draws_pixels_on_the_layout():
    """app.js reads the layout route the server serves and the px field telemetry sends."""
    with open(os.path.join(os.path.dirname(__file__), "..", "sidecar", "ui", "app.js")) as fh:
        js = fh.read()
    assert 'fetch("/api/faces/layout"' in js and "px: f.px" in js


def test_api_faces_and_layout():
    face = {"props": {"CS_Prop1": None}, "director": {}, "px": {"CS_Prop1": None}}
    lay = {"CS_Prop1": {"w": 2, "h": 1, "pts": [[1, 0, 0], [2, 0, 1]]}}
    c = TestClient(make_app(lambda: HEALTHY, faces=lambda: face, layout=lambda: lay),
                   base_url="http://127.0.0.1:8020")
    assert c.get("/api/faces").json() == face
    assert c.get("/api/faces/layout").json() == lay
    bare = TestClient(make_app(lambda: HEALTHY), base_url="http://127.0.0.1:8020")
    assert bare.get("/api/faces").status_code == 404 and bare.get("/api/faces/layout").status_code == 404


def test_api_faces_needs_the_token():
    app = make_app(lambda: HEALTHY, token="faces-test-token-0123456789", faces=lambda: {}, layout=lambda: {})
    c = TestClient(app, base_url="http://cs.lan:8020")
    assert c.get("/api/faces", headers={"Accept": "application/json"}).status_code == 401
    assert c.get("/api/faces/layout", headers={"Accept": "application/json"}).status_code == 401
    auth = {"Authorization": "Bearer faces-test-token-0123456789"}
    assert c.get("/api/faces/layout", headers=auth).status_code == 200


def test_sidecar_server_streams_faces(monkeypatch):
    import sidecar
    from telemetry import Telemetry
    monkeypatch.delenv("CAROLSYNC_TOKEN", raising=False)
    monkeypatch.setattr(sidecar, "log", lambda m, **k: None)
    srv = sidecar.start_server({"server": {"host": "127.0.0.1", "port": 0}}, Telemetry())
    assert srv is not None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/events", timeout=5) as r:
            for line in r:
                if line.startswith(b"event: faces"):
                    data = json.loads(next(r).decode().split("data: ", 1)[1])
                    assert data == {"props": {}, "director": {}, "px": {}}
                    break
    finally:
        srv.stop()


# ---- /api/sync ----

def sync_app(token=None):
    from sync_control import SyncControl
    sync = {"face_offset": 2.0, "delay_ms": 2500}
    ctl = SyncControl(sync, 2000, 2.0)
    return make_app(lambda: HEALTHY, token=token, sync=ctl, interval_s=0.01), sync


def test_api_sync_get_and_put():
    app, sync = sync_app()
    c = TestClient(app, base_url="http://127.0.0.1:8020")
    assert c.get("/api/sync").json()["face_offset_ms"] == 2000
    r = c.put("/api/sync", json={"face_offset_ms": 2150})
    assert r.status_code == 200 and r.json()["face_offset_ms"] == 2150 and r.json()["source"] == "web"
    assert sync["face_offset"] == 2.15


@pytest.mark.parametrize("kwargs, code", [
    ({"json": {"face_offset_ms": -5}}, 400),
    ({"json": {"face_offset_ms": "2000"}}, 400),
    ({"json": {"offset": 2000}}, 400),
    ({"json": [2000]}, 400),
    ({"content": b"{not json", "headers": {"Content-Type": "application/json"}}, 400),
    ({"content": b"face_offset_ms=2100", "headers": {"Content-Type": "application/x-www-form-urlencoded"}}, 415),
    ({"content": b'{"face_offset_ms": 2100}', "headers": {"Content-Type": "text/plain"}}, 415),
    ({"content": b'{"face_offset_ms": 2100}', "headers": {"Content-Type": "text/plain;x=application/json"}}, 415),
    ({"content": b'{"face_offset_ms": 1' + b"0" * 400 + b"}", "headers": {"Content-Type": "application/json"}}, 400),
    ({"content": b'{"face_offset_ms": 2100, "x": "' + b"y" * 5000 + b'"}',
      "headers": {"Content-Type": "application/json"}}, 413),
])
def test_api_sync_rejects(kwargs, code):
    app, sync = sync_app()
    r = TestClient(app, base_url="http://127.0.0.1:8020").put("/api/sync", **kwargs)
    assert r.status_code == code and "error" in r.json()
    assert sync["face_offset"] == 2.0


def test_api_json_type_may_carry_parameters():
    app, sync = sync_app()
    r = TestClient(app, base_url="http://127.0.0.1:8020").put(
        "/api/sync", content=b'{"face_offset_ms": 2100}', headers={"Content-Type": "Application/JSON; charset=utf-8"})
    assert r.status_code == 200 and sync["face_offset"] == 2.1


def test_api_sync_needs_the_token_and_same_origin():
    app, sync = sync_app(token="sync-test-token-0123456789")
    c = TestClient(app, base_url="http://cs.lan:8020")
    assert c.get("/api/sync").status_code == 401
    assert c.put("/api/sync", json={"face_offset_ms": 2100}).status_code == 401
    auth_h = {"Authorization": "Bearer sync-test-token-0123456789"}
    r = c.put("/api/sync", json={"face_offset_ms": 2100}, headers={**auth_h, "Origin": "https://evil.example"})
    assert r.status_code == 403 and sync["face_offset"] == 2.0
    assert c.put("/api/sync", json={"face_offset_ms": 2100}, headers=auth_h).status_code == 200
    assert sync["face_offset"] == 2.1


def test_api_sync_absent_without_a_control():
    c = TestClient(make_app(lambda: HEALTHY), base_url="http://127.0.0.1:8020")
    assert c.get("/api/sync").status_code == 404


def test_status_events_carry_sync():
    from sync_control import SyncControl
    holder = {}

    def snapshot():
        holder["app"].state.stopping.set()                    # one status event, then the stream ends
        return HEALTHY

    holder["app"] = make_app(snapshot, sync=SyncControl({"face_offset": 2.0, "delay_ms": 2500}, 2000, 2.0))
    with TestClient(holder["app"], base_url="http://127.0.0.1:8020").stream("GET", "/events") as r:
        body = "".join(r.iter_text())
    ev = json.loads(next(b for b in body.split("\n\n") if b.startswith("event: status")).split("data: ", 1)[1])
    assert ev["sync"]["face_offset_ms"] == 2000 and ev["sync"]["config_face_offset_ms"] == 2000
