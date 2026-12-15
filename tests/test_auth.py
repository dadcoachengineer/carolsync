"""access control: bind policy, localhost-only mode, token mode (bearer, cookie, login limits), origin checks."""
import os
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
import auth                                               # noqa: E402
from server import make_app                               # noqa: E402

TOKEN = "s3cret-token-for-tests-0123"
SNAP = {"version": "0.2.0", "mode": "midside"}
LOCAL = "http://127.0.0.1:8020"
LAN = "http://carolsync.lan:8020"


def app(token=None):
    return make_app(lambda: SNAP, token=token)


# ---- bind policy ----

@pytest.mark.parametrize("host, token, ok", [
    ("127.0.0.1", None, True), ("localhost", None, True), ("::1", None, True),
    ("0.0.0.0", None, False), ("192.0.2.10", None, False),
    ("0.0.0.0", TOKEN, True), ("127.0.0.1", "short", False), ("0.0.0.0", "short", False),
])
def test_bind_policy(host, token, ok):
    assert auth.bind_policy(host, token)[0] is ok


def test_token_from_env():
    assert auth.token_from_env({}) is None and auth.token_from_env({"CAROLSYNC_TOKEN": "  "}) is None
    assert auth.token_from_env({"CAROLSYNC_TOKEN": f" {TOKEN}\n"}) == TOKEN


@pytest.mark.parametrize("header, name", [
    ("127.0.0.1:8020", "127.0.0.1"), ("LocalHost:8020", "localhost"), ("[::1]:8020", "::1"), ("::1", "::1"),
    ("evil.example", "evil.example"), ("", ""),
])
def test_host_name(header, name):
    assert auth.host_name(header) == name


# ---- no token: localhost only ----

def test_no_token_answers_localhost_only():
    c = TestClient(app(), base_url=LOCAL)
    assert c.get("/status").json() == SNAP
    evil = TestClient(app(), base_url="http://rebind.evil.example:8020")      # DNS rebinding
    r = evil.get("/status")
    assert r.status_code == 403 and r.json() == {"error": "this server only answers to localhost"}
    assert evil.get("/metrics").status_code == 403
    assert evil.get("/healthz").status_code in (200, 503)                      # always open


def test_no_token_login_is_off():
    r = TestClient(app(), base_url=LOCAL).post("/login", json={"token": "x"})
    assert r.status_code == 400


# ---- token mode ----

def test_token_required_for_everything_but_healthz_and_login():
    c = TestClient(app(TOKEN), base_url=LAN)
    for path in ("/status", "/metrics", "/"):
        r = c.get(path, follow_redirects=False)
        assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Bearer"), path
    assert c.get("/healthz").status_code in (200, 503)
    assert c.get("/login").status_code == 200 and "Access token" in c.get("/login").text


def test_browser_is_sent_to_login():
    c = TestClient(app(TOKEN), base_url=LAN)
    r = c.get("/status", headers={"Accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_bearer():
    c = TestClient(app(TOKEN), base_url=LAN)
    assert c.get("/status", headers={"Authorization": f"Bearer {TOKEN}"}).json() == SNAP
    assert c.get("/metrics", headers={"Authorization": f"bearer {TOKEN}"}).status_code == 200
    assert c.get("/status", headers={"Authorization": f"Bearer {TOKEN}x"}).status_code == 401
    assert c.get("/status", headers={"Authorization": TOKEN}).status_code == 401


def test_login_cookie_flow():
    c = TestClient(app(TOKEN), base_url=LAN)
    r = c.post("/login", json={"token": TOKEN})
    assert r.status_code == 204
    sc = r.headers["set-cookie"]
    assert sc.startswith(f"{auth.COOKIE}=") and TOKEN not in sc                # derived value, not the token
    assert "HttpOnly" in sc and "SameSite=strict" in sc.replace("Strict", "strict") and "Path=/" in sc
    assert c.get("/status").json() == SNAP                                      # cookie now sent
    assert c.post("/logout", json={}).status_code == 204
    assert c.get("/status").status_code == 401


def test_form_login_redirects():
    c = TestClient(app(TOKEN), base_url=LAN)
    r = c.post("/login", data={"token": "nope"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login?error=")
    assert "Wrong token" in c.get(r.headers["location"]).text
    r = c.post("/login", data={"token": TOKEN}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"


def test_login_page_escapes_the_error():
    c = TestClient(app(TOKEN), base_url=LAN)
    assert "<script>" not in c.get("/login", params={"error": "<script>alert(1)</script>"}).text


def test_changing_the_token_signs_everyone_out():
    old = TestClient(app(TOKEN), base_url=LAN)
    old.post("/login", json={"token": TOKEN})
    cookie = old.cookies.get(auth.COOKIE)
    new = TestClient(app(TOKEN + "-rotated"), base_url=LAN, cookies={auth.COOKIE: cookie})
    assert new.get("/status").status_code == 401


def test_failed_logins_are_rate_limited_per_client():
    clock = [1000.0]
    g = auth.Guard(TOKEN, clock=lambda: clock[0])
    for _ in range(auth.MAX_FAILURES):
        assert not g.limited("client-a")[0]
        g.failed("client-a")
    limited, retry = g.limited("client-a")
    assert limited and 0 < retry <= auth.WINDOW_S
    assert not g.limited("client-b")[0]                                         # per client
    clock[0] += auth.WINDOW_S + 1
    assert not g.limited("client-a")[0]                                         # window passes
    g.failed("client-a"); g.succeeded("client-a")
    assert not g._failures.get("client-a")


def test_login_returns_429_after_five_failures():
    c = TestClient(app(TOKEN), base_url=LAN)
    for _ in range(auth.MAX_FAILURES):
        assert c.post("/login", json={"token": "wrong"}).status_code == 401
    r = c.post("/login", json={"token": TOKEN})                                  # even the right one, for now
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1


# ---- origin checks on writes ----

def test_cross_origin_writes_are_refused():
    c = TestClient(app(TOKEN), base_url=LAN)
    r = c.post("/login", json={"token": TOKEN}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json() == {"error": "cross-origin request refused"}
    assert c.post("/login", json={"token": TOKEN}, headers={"Origin": LAN}).status_code == 204
    assert c.post("/logout", json={}, headers={"Origin": "null"}).status_code == 403
    local = TestClient(app(), base_url=LOCAL)
    assert local.post("/logout", json={}, headers={"Origin": "http://evil.example"}).status_code == 403


# ---- the sidecar's server start ----

def test_start_server_refuses_unsafe_binds(monkeypatch):
    import sidecar
    from telemetry import Telemetry
    seen = []
    monkeypatch.setattr(sidecar, "log", lambda m, level=None, **k: seen.append((level, m)))
    monkeypatch.delenv("CAROLSYNC_TOKEN", raising=False)
    assert sidecar.start_server({"server": {"host": "0.0.0.0", "port": 0}}, Telemetry()) is None
    assert seen[-1][0] == "error" and "refusing to listen on 0.0.0.0 without CAROLSYNC_TOKEN" in seen[-1][1]
    monkeypatch.setenv("CAROLSYNC_TOKEN", "short")
    assert sidecar.start_server({"server": {"host": "127.0.0.1", "port": 0}}, Telemetry()) is None
    assert "shorter than 16 characters" in seen[-1][1]
    monkeypatch.setenv("CAROLSYNC_TOKEN", TOKEN)
    srv = sidecar.start_server({"server": {"host": "127.0.0.1", "port": 0}}, Telemetry())
    try:
        assert srv is not None and seen[-1] == (None, "[http] access: token required (CAROLSYNC_TOKEN)")
        assert all(TOKEN not in m for _, m in seen)                             # never logged
    finally:
        srv.stop()
