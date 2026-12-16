"""pairing: request, the matching code, allow or deny, the one-time token handover, device limits."""
import json
import os
import stat
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
import pairing as pm                                      # noqa: E402
from server import make_app                               # noqa: E402

TOKEN = "s3cret-token-for-tests-0123"
LAN = "http://192.0.2.5:8020"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(tmp_path, clock=None):
    return pm.Pairing(str(tmp_path / "config.yaml"), clock=clock or Clock(), wall=lambda: 1_700_000_000)


# ---- the Pairing object ----

def test_allow_hands_the_token_over_once(tmp_path):
    p = make(tmp_path)
    r = p.request("FPP fpp-demo", "192.0.2.40")
    assert len(r["code"]) == 4 and r["code"].isdigit() and r["expires_s"] == pm.REQUEST_TTL_S
    assert p.pending() == [{"id": r["id"], "name": "FPP fpp-demo", "from": "192.0.2.40",
                            "expires_s": pm.REQUEST_TTL_S}]                       # never the code
    assert p.poll(r["id"], r["poll"]) == {"status": "waiting", "code": r["code"]}
    assert p.decide(r["id"], True, r["code"])["device"]["name"] == "FPP fpp-demo"
    got = p.poll(r["id"], r["poll"])
    assert got["status"] == "allowed" and p.check(got["token"])
    assert p.poll(r["id"], r["poll"]) == {"status": "expired"}          # handed over once
    assert p.pending() == [] and [d["name"] for d in p.devices()] == ["FPP fpp-demo"]


def test_only_the_poll_secret_collects_the_token(tmp_path):
    p = make(tmp_path)
    r = p.request("app", "192.0.2.40")
    p.decide(r["id"], True, r["code"])
    assert p.poll(r["id"], "guess") == {"status": "expired"}
    assert p.poll(r["id"], None) == {"status": "expired"} and p.poll(None, r["poll"]) == {"status": "expired"}
    assert p.poll(r["id"], r["poll"])["status"] == "allowed"


def test_deny_and_expiry(tmp_path):
    clock = Clock()
    p = make(tmp_path, clock)
    a, b = p.request("a", "192.0.2.1"), p.request("b", "192.0.2.2")
    p.decide(a["id"], False)
    assert p.poll(a["id"], a["poll"]) == {"status": "denied"} and p.devices() == []
    clock.t += pm.REQUEST_TTL_S + 1
    assert p.pending() == [] and p.poll(b["id"], b["poll"]) == {"status": "expired"}
    with pytest.raises(pm.PairingError) as e:
        p.decide(b["id"], True, b["code"])
    assert e.value.status == 404


def test_requests_are_limited(tmp_path):
    clock = Clock()
    p = make(tmp_path, clock)
    for i in range(pm.MAX_PENDING):
        p.request(f"app{i}", f"192.0.2.{i}")
    with pytest.raises(pm.PairingError, match="already has connection requests"):
        p.request("one more", "192.0.2.99")
    clock.t += pm.REQUEST_TTL_S + 1
    for _ in range(pm.REQUESTS_PER_MIN - 1):
        p.decide(p.request("x", "192.0.2.7")["id"], False)
    p.decide(p.request("x", "192.0.2.7")["id"], False)
    with pytest.raises(pm.PairingError) as e:
        p.request("x", "192.0.2.7")
    assert e.value.status == 429
    clock.t += 61
    p.request("x", "192.0.2.7")


def test_allow_needs_the_code_the_app_shows(tmp_path):
    p = make(tmp_path)
    r = p.request("FPP", "192.0.2.40")
    wrong = "0000" if r["code"] != "0000" else "1111"
    for _ in range(pm.MAX_CODE_TRIES - 1):
        with pytest.raises(pm.PairingError, match="isn't the code"):
            p.decide(r["id"], True, wrong)
    with pytest.raises(pm.PairingError, match="too many times"):
        p.decide(r["id"], True, None)
    assert p.poll(r["id"], r["poll"]) == {"status": "denied"} and p.devices() == []


def test_one_waiting_request_per_address(tmp_path):
    p = make(tmp_path)
    old = p.request("a", "192.0.2.40")
    new = p.request("b", "192.0.2.40")
    assert [q["id"] for q in p.pending()] == [new["id"]] and p.poll(old["id"], old["poll"])["status"] == "expired"


def test_allow_gives_the_app_time_to_collect(tmp_path):
    clock = Clock()
    p = make(tmp_path, clock)
    r = p.request("FPP", "192.0.2.40")
    clock.t += pm.REQUEST_TTL_S - 1
    p.decide(r["id"], True, r["code"])
    clock.t += pm.REQUEST_TTL_S - 1
    assert p.poll(r["id"], r["poll"])["status"] == "allowed"


def test_allow_respects_the_device_limit(tmp_path, monkeypatch):
    p = make(tmp_path)
    r = p.request("FPP", "192.0.2.40")
    monkeypatch.setattr(pm, "MAX_DEVICES", 0)
    with pytest.raises(pm.PairingError) as e:
        p.decide(r["id"], True, r["code"])
    assert e.value.status == 409


def test_pairing_is_logged_without_keys(tmp_path):
    seen = []
    p = pm.Pairing(str(tmp_path / "config.yaml"), clock=Clock(), log=lambda m, **k: seen.append(m))
    r = p.request("FPP", "192.0.2.40")
    p.decide(r["id"], True, r["code"])
    token = p.poll(r["id"], r["poll"])["token"]
    p.remove(p.devices()[0]["id"])
    assert len(seen) == 3 and all(token not in m and r["poll"] not in m and r["code"] not in m for m in seen)


def test_codes_are_unique_among_waiting_requests(tmp_path):
    p = make(tmp_path)
    codes = {p.request(f"a{i}", f"192.0.2.{i}")["code"] for i in range(pm.MAX_PENDING)}
    assert len(codes) == pm.MAX_PENDING


@pytest.mark.parametrize("given, shown", [
    ("FPP  fpp-demo\n", "FPP fpp-demo"), ("<b>x</b>\x00", "bx/b"), ("", "Unnamed app"),
    (42, "Unnamed app"), ("x" * 200, "x" * pm.NAME_MAX),
])
def test_names_are_cleaned(given, shown):
    assert pm.clean_name(given) == shown


def test_devices_persist_as_hashes_and_can_be_removed(tmp_path):
    p = make(tmp_path)
    r = p.request("FPP", "192.0.2.40")
    p.decide(r["id"], True, r["code"])
    token = p.poll(r["id"], r["poll"])["token"]
    path = tmp_path / "devices.json"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600 and token not in path.read_text()
    again = make(tmp_path)                                               # a restart
    assert again.check(token) and not again.check(token + "x") and not again.check("")
    again.remove(again.devices()[0]["id"])
    assert not again.check(token) and json.loads(path.read_text()) == []
    with pytest.raises(pm.PairingError):
        again.remove("nope")


def test_name_of_says_which_app_a_key_belongs_to(tmp_path):
    p = make(tmp_path)
    token = p.add("FPP fpp-demo")["token"]
    assert p.name_of(token) == "FPP fpp-demo"
    assert p.name_of(token + "x") is None and p.name_of("") is None and p.name_of(None) is None


def test_allow_explains_an_unwritable_folder(tmp_path):
    p = make(tmp_path / "missing")
    r = p.request("FPP", "192.0.2.40")
    with pytest.raises(pm.PairingError) as e:
        p.decide(r["id"], True, r["code"])
    assert e.value.status == 500 and "can't save connections" in str(e.value)
    assert p.pending()[0]["id"] == r["id"]                               # still waiting: nothing changed


def test_a_corrupt_device_file_is_ignored(tmp_path):
    (tmp_path / "devices.json").write_text('[{"id": 1}, "x", {"id": "a", "name": "n", "hash": "h"}]')
    assert [d["id"] for d in make(tmp_path).devices()] == ["a"]
    (tmp_path / "devices.json").write_text("not json")
    assert make(tmp_path).devices() == []


# ---- over HTTP ----

def app(tmp_path):
    p = make(tmp_path)
    return TestClient(make_app(lambda: {"version": "0.3.0"}, token=TOKEN, pairing=p, faces=lambda: {"props": {}},
                               layout=lambda: {}), base_url=LAN), p


def test_pairing_over_http(tmp_path):
    c, p = app(tmp_path)
    me = {"Authorization": f"Bearer {TOKEN}"}
    r = c.post("/api/pair/request", json={"name": "FPP fpp-demo"})
    assert r.status_code == 200
    req = r.json()
    assert c.post("/api/pair/poll", json={"id": req["id"], "poll": req["poll"]}).json()["status"] == "waiting"
    assert c.get("/api/pair").status_code == 401                                   # the list needs sign-in
    assert c.post("/api/pair/decide", json={"id": req["id"], "allow": True}).status_code == 401
    assert "code" not in c.get("/api/pair", headers=me).json()["pending"][0]
    assert c.post("/api/pair/decide", json={"id": req["id"], "allow": True, "code": "x"}, headers=me).status_code == 403
    assert c.post("/api/pair/decide", json={"id": req["id"], "allow": True, "code": req["code"]},
                  headers=me).json()["ok"] is True
    device = c.post("/api/pair/poll", json={"id": req["id"], "poll": req["poll"]}).json()["token"]
    dev = {"Authorization": f"Bearer {device}"}
    assert c.get("/status", headers=dev).status_code == 200
    assert c.get("/api/faces", headers=dev).status_code == 200
    assert c.get("/api/faces/layout", headers=dev).status_code == 200
    assert c.post("/api/sync/save", json={}, headers=dev).status_code == 404       # allowed through; no sync here
    for path in ("/api/pair", "/api/config", "/api/logs", "/events"):              # never beyond its routes
        assert c.get(path, headers=dev).status_code == 401, path
    assert c.post("/api/pair/decide", json={"id": "x", "allow": True}, headers=dev).status_code == 401
    dev_id = c.get("/api/pair", headers=me).json()["devices"][0]["id"]
    assert c.post("/api/pair/remove", json={"id": dev_id}, headers=me).json() == {"ok": True}
    assert c.get("/status", headers=dev).status_code == 401


def test_add_a_key_for_an_app_that_cannot_ask(tmp_path):
    c, p = app(tmp_path)
    me = {"Authorization": f"Bearer {TOKEN}"}
    assert c.post("/api/pair/add", json={"name": "Home Assistant"}).status_code == 401      # needs sign-in
    assert c.post("/api/pair/add", json={"name": " "}, headers=me).status_code == 400
    assert c.post("/api/pair/add", json={"name": 7}, headers=me).status_code == 400
    r = c.post("/api/pair/add", json={"name": "Home Assistant"}, headers=me).json()
    assert r["device"]["name"] == "Home Assistant" and [d["name"] for d in p.devices()] == ["Home Assistant"]
    ha = {"Authorization": f"Bearer {r['token']}"}
    assert c.get("/status", headers=ha).status_code == 200
    assert c.post("/api/pair/add", json={"name": "x"}, headers=ha).status_code == 401       # a key can't make keys
    assert c.get("/api/config", headers=ha).status_code == 401
    assert r["token"] not in (tmp_path / "devices.json").read_text()                      # only its hash is kept


def test_add_respects_the_device_limit(tmp_path, monkeypatch):
    p = make(tmp_path)
    monkeypatch.setattr(pm, "MAX_DEVICES", 1)
    p.add("Home Assistant")
    with pytest.raises(pm.PairingError) as e:
        p.add("Another")
    assert e.value.status == 409


def test_pairing_requests_are_refused_from_other_sites(tmp_path):
    c, _ = app(tmp_path)
    assert c.post("/api/pair/request", json={"name": "x"}, headers={"Origin": "http://evil.example"}).status_code == 403
    assert c.post("/api/pair/request", data={"name": "x"}).status_code == 415
    assert c.post("/api/pair/request", content="[1]", headers={"Content-Type": "application/json"}).status_code == 400


def test_healthz_names_the_app(tmp_path):
    c, _ = app(tmp_path)
    body = c.get("/healthz").json()
    assert body["app"] == "carolsync" and body["version"] == "0.3.0" and body["name"]
