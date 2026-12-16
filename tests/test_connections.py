"""Connections card: change one value in config.yaml's text, test with the wizard's checks, save
through the config editor, and the HTTP API (restart included)."""
import json
import os
import sys

import pytest
import yaml
from fastapi.testclient import TestClient

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "sidecar"))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
import config as cfgmod                                                              # noqa: E402
import setup_wizard                                                                  # noqa: E402
from config_editor import ConfigEditor, digest                                       # noqa: E402
from connections import Connections, ConnectionsError, set_value                     # noqa: E402
from server import make_app                                                          # noqa: E402

TEXT = """# synthetic test config
upstream:
  url: "https://radio.example.com/stream.mp3"   # the station
sync:
  face_offset_ms: 2000        # calibrated by eye
faces:
  maps: face_maps.json
server:
  host: 127.0.0.1
fpp:
  host: fpp.example           # the show controller
  overlays:
    - name: CS_Prop1
    - name: CS_Prop2
gate:
  playlists: [CarolSync, Interstitial]
"""

FPP_INFO = {"host": "192.0.2.41", "name": "fpp-test", "version": "9.0",
            "models": [{"name": "CS_Prop1", "start": 1, "count": 300}], "playlists": ["CarolSync"]}


def demo_face():
    from import_xlights import convert
    return convert(os.path.join(HERE, "fixtures", "demo_layout.xml"), {"Demo Ornament": "X"})["X"]


@pytest.fixture
def setup(tmp_path):
    face = demo_face()
    (tmp_path / "face_maps.json").write_text(json.dumps({"CS_Prop1": face, "CS_Prop2": face}))
    path = tmp_path / "config.yaml"
    path.write_text(TEXT)
    seen = []
    running = cfgmod.to_dict(cfgmod.validate(cfgmod.parse_yaml(TEXT, str(path)))[0])
    ed = ConfigEditor(str(path), running=lambda: running, env={"ICECAST_SOURCE_PASSWORD": "x"},
                      log=lambda m, **k: seen.append(m))
    probes = []

    def probe(url):
        probes.append(url)
        return {"ok": True, "name": "Test FM", "title": "A - B", "type": "audio/mpeg"}

    def info(host):
        if host == "down.example":
            raise setup_wizard.SetupError("FPP at down.example didn't answer.", status=502)
        return dict(FPP_INFO, host=host)

    conn = Connections(ed, find=lambda: {"found": [{"host": "192.0.2.41", "name": "fpp-test"}],
                                         "searched": "fpp.local, fpp and 192.0.2.0/24"}, info=info, probe=probe,
                       log=lambda m, **k: seen.append(m))
    return conn, path, seen, probes


# ---- set_value: one line changes, nothing else ----

def test_set_value_keeps_comments_and_layout():
    out = set_value(TEXT, "fpp", "host", "192.0.2.41")
    assert out == TEXT.replace("  host: fpp.example ", '  host: "192.0.2.41" ')
    assert "  host: 127.0.0.1" in out                         # server.host is not fpp.host


def test_set_value_quoted_values_and_hashes():
    text = "upstream:\n  url: 'https://r.example/#x'   # note\n  metadata: true\n"
    out = set_value(text, "upstream", "url", "https://new.example/a#b")
    assert out == 'upstream:\n  url: "https://new.example/a#b"   # note\n  metadata: true\n'
    assert yaml.safe_load(out)["upstream"]["url"] == "https://new.example/a#b"


def test_set_value_crlf_and_no_trailing_newline():
    text = "fpp:\r\n  host: a.example\r\n  overlays: [{name: P}]"
    assert set_value(text, "fpp", "host", "b.example") == 'fpp:\r\n  host: "b.example"\r\n  overlays: [{name: P}]'


def test_set_value_only_direct_children():
    text = "fpp:\n  overlays:\n    - name: P\n      host: nested.example\n"
    with pytest.raises(ConnectionsError, match="no fpp.host line"):
        set_value(text, "fpp", "host", "x.example")


@pytest.mark.parametrize("text", ["fpp: {host: a.example, overlays: [{name: P}]}\n",
                                  "upstream:\n  url: x\n", "fpp:\n  host: |\n    a.example\n"])
def test_set_value_refuses_what_it_cannot_change_safely(text):
    with pytest.raises(ConnectionsError) as e:
        set_value(text, "fpp", "host", "x.example")
    assert e.value.status == 409 and "config editor" in str(e.value)


# ---- read and test ----

def test_read_says_what_is_saved_running_and_waiting(setup):
    conn, path, _, _ = setup
    r = conn.read()
    assert r["hash"] == digest(TEXT) and r["writable"] is True
    assert r["stream"] == {"value": "https://radio.example.com/stream.mp3",
                           "running": "https://radio.example.com/stream.mp3", "restart": False}
    assert r["fpp"]["value"] == "fpp.example" and r["fpp"]["props"] == ["CS_Prop1", "CS_Prop2"]
    path.write_text(TEXT.replace("fpp.example", "fpp2.example"))
    r = conn.read()
    assert r["fpp"]["value"] == "fpp2.example" and r["fpp"]["running"] == "fpp.example" and r["fpp"]["restart"]


def test_test_fpp_names_missing_props_and_playlists(setup):
    conn, *_ = setup
    r = conn.test_fpp("192.0.2.41")
    assert r["ok"] and r["name"] == "fpp-test" and r["models"] == 1
    assert r["missing_props"] == ["CS_Prop2"] and r["missing_playlists"] == ["Interstitial"]
    assert conn.test_fpp("down.example") == {"ok": False, "error": "FPP at down.example didn't answer."}


def test_test_fpp_skips_playlists_when_the_gate_is_off(setup):
    conn, path, _, _ = setup
    path.write_text(TEXT.replace("gate:\n", "gate:\n  enabled: false\n"))
    assert conn.test_fpp("192.0.2.41")["missing_playlists"] == []


def test_test_stream_uses_the_wizard_probe(setup):
    conn, _, _, probes = setup
    assert conn.test_stream("https://other.example/s.mp3")["name"] == "Test FM"
    assert probes == ["https://other.example/s.mp3"]


# ---- save ----

def test_save_changes_one_line_and_says_it_needs_a_restart(setup):
    conn, path, seen, _ = setup
    r = conn.save("fpp", " http://192.0.2.41/ ", digest(TEXT))
    assert r["saved"] and r["restart"] == ["fpp.host"]
    assert path.read_text() == TEXT.replace("  host: fpp.example ", '  host: "192.0.2.41" ')
    assert (path.parent / "config.yaml.bak").read_text() == TEXT
    assert any("FPP address changed on the Connections card" in m for m in seen)
    assert not any("192.0.2.41" in m for m in seen if "Connections" in m)


def test_save_stream(setup):
    conn, path, _, _ = setup
    r = conn.save("stream", "https://other.example/live.aac", digest(TEXT))
    assert r["saved"] and r["restart"] == ["upstream.url"]
    assert yaml.safe_load(path.read_text())["upstream"]["url"] == "https://other.example/live.aac"


def test_save_refuses_a_stale_hash(setup):
    conn, path, _, _ = setup
    with pytest.raises(ConnectionsError) as e:
        conn.save("fpp", "192.0.2.41", digest("something else"))
    assert e.value.status == 409 and path.read_text() == TEXT


def test_save_refuses_a_bad_value(setup):
    conn, path, _, _ = setup
    with pytest.raises(ConnectionsError, match="FPP's name or IP"):
        conn.save("fpp", "not a host!", digest(TEXT))
    r = conn.save("stream", "ftp://nope.example/s", digest(TEXT))      # the config check refuses it
    assert not r["ok"] and not r["saved"] and any("upstream.url" in e for e in r["errors"])
    assert path.read_text() == TEXT


# ---- HTTP ----

def client(conn, restart=None):
    return TestClient(make_app(lambda: {}, editor=conn.editor, connections=conn, restart=restart),
                      base_url="http://127.0.0.1:8020")


def test_api_read_test_find_save(setup):
    conn, path, _, _ = setup
    c = client(conn)
    r = c.get("/api/connections").json()
    assert r["fpp"]["value"] == "fpp.example"
    assert c.post("/api/connections/test", json={"name": "stream", "value": "https://a.example/s"}).json()["ok"]
    assert c.post("/api/connections/test", json={"name": "fpp", "value": "192.0.2.41"}).json()["missing_props"] == \
        ["CS_Prop2"]
    assert c.post("/api/connections/fpp/find", json={}).json() == {"found": [{"host": "192.0.2.41", "name": "fpp-test"}],
                                                                   "searched": "fpp.local, fpp and 192.0.2.0/24"}
    s = c.put("/api/connections", json={"name": "fpp", "value": "192.0.2.41", "base": r["hash"]})
    assert s.status_code == 200 and s.json()["restart"] == ["fpp.host"]
    stale = c.put("/api/connections", json={"name": "fpp", "value": "192.0.2.42", "base": r["hash"]})
    assert stale.status_code == 409 and "changed on disk" in stale.json()["error"]


@pytest.mark.parametrize("body", [{"name": "radio", "value": "x"}, {"name": "fpp"}, {"name": "fpp", "value": 3}, []])
def test_api_rejects_malformed_bodies(setup, body):
    conn, *_ = setup
    assert client(conn).post("/api/connections/test", json=body).status_code == 400


def test_api_save_with_errors_is_422(setup):
    conn, *_ = setup
    r = client(conn).put("/api/connections", json={"name": "stream", "value": "ftp://x.example/s", "base": digest(TEXT)})
    assert r.status_code == 422 and not r.json()["saved"]


def test_restart_route(setup):
    conn, *_ = setup
    calls = []
    c = client(conn, restart=lambda: calls.append(1))
    assert c.post("/api/restart", json={}).json() == {"ok": True, "restarting": True} and calls == [1]
    assert client(conn).post("/api/restart", json={}).status_code == 404           # no restart callable, no route


def test_signed_in_only(setup):
    conn, *_ = setup
    app = make_app(lambda: {}, token="conn-test-token-0123456789", editor=conn.editor, connections=conn,
                   restart=lambda: None)
    c = TestClient(app, base_url="http://cs.lan:8020")
    assert c.get("/api/connections").status_code == 401
    assert c.post("/api/restart", json={}).status_code == 401
    h = {"Authorization": "Bearer conn-test-token-0123456789"}
    assert c.get("/api/connections", headers=h).status_code == 200
    assert c.post("/api/restart", json={}, headers={**h, "Origin": "https://evil.example"}).status_code == 403


def test_restart_route_refusal_is_409(setup):
    conn, *_ = setup
    c = client(conn, restart=lambda: "config.yaml has 1 error(s), so CarolSync wouldn't start again.")
    r = c.post("/api/restart", json={})
    assert r.status_code == 409 and "wouldn't start again" in r.json()["error"]


def test_set_value_keeps_characters_beyond_ascii():
    out = set_value(TEXT, "upstream", "url", "https://radio.example.com/🎄/Noël.mp3")
    assert yaml.safe_load(out)["upstream"]["url"] == "https://radio.example.com/🎄/Noël.mp3"


# ---- the Sync card's Save: sync.face_offset_ms ----

def sync_client(conn, offset_ms=2000, **kw):
    from sync_control import SyncControl
    sync = {"face_offset": offset_ms / 1000.0, "delay_ms": 2500}
    ctl = SyncControl(sync, 2000, 2.0)
    app = make_app(lambda: {}, sync=ctl, editor=conn.editor, connections=conn, **kw)
    return TestClient(app, base_url="http://127.0.0.1:8020"), ctl


def test_save_offset_changes_one_line_and_keeps_comments(setup):
    conn, path, seen, _ = setup
    conn.save_offset(2090)
    assert path.read_text() == TEXT.replace("face_offset_ms: 2000        #", "face_offset_ms: 2090        #")
    assert any(m.startswith("[config] saved from the web UI") for m in seen)


@pytest.mark.parametrize("text", [TEXT.replace("sync:\n  face_offset_ms: 2000        # calibrated by eye\n",
                                               "sync: {face_offset_ms: 2000}\n"),
                                  TEXT.replace("face_offset_ms: 2000", "face_offset_ms: &o 2000")])
def test_save_offset_refuses_what_it_cannot_change_safely(setup, text):
    conn, path, _, _ = setup
    path.write_text(text)
    with pytest.raises(ConnectionsError) as e:
        conn.save_offset(2090)
    assert e.value.status == 409 and path.read_text() == text


def test_save_offset_refuses_a_config_with_other_errors(setup):
    conn, path, _, _ = setup
    bad = TEXT.replace("https://radio.example.com/stream.mp3", "ftp://radio.example.com/stream.mp3")
    path.write_text(bad)
    with pytest.raises(ConnectionsError) as e:
        conn.save_offset(2090)
    assert e.value.status == 422 and "other errors" in str(e.value) and path.read_text() == bad


def test_api_sync_save(setup):
    conn, path, _, _ = setup
    c, ctl = sync_client(conn)
    c.put("/api/sync", json={"face_offset_ms": 2090})
    r = c.post("/api/sync/save", json={})
    assert r.status_code == 200
    assert r.json()["config_face_offset_ms"] == 2090 and r.json()["source"] == "config"
    assert yaml.safe_load(path.read_text())["sync"]["face_offset_ms"] == 2090


def test_api_sync_save_refusal_is_shown(setup):
    conn, path, _, _ = setup
    path.write_text(TEXT.replace("sync:\n  face_offset_ms: 2000        # calibrated by eye\n",
                                 "sync: {face_offset_ms: 2000}\n"))
    c, ctl = sync_client(conn, offset_ms=2090)
    r = c.post("/api/sync/save", json={})
    assert r.status_code == 409 and "config editor" in r.json()["error"]
    assert ctl.state()["config_face_offset_ms"] == 2000


def test_api_sync_save_needs_sign_in_or_an_app_key_and_same_origin(setup):
    from pairing import DEVICE_ROUTES
    conn, *_ = setup
    assert ("POST", "/api/sync/save") in DEVICE_ROUTES                   # the FPP plugin saves the same way
    c, _ = sync_client(conn, token="sync-save-token-0123456789")
    c.base_url = "http://cs.lan:8020"
    assert c.post("/api/sync/save", json={}).status_code == 401
    h = {"Authorization": "Bearer sync-save-token-0123456789", "Origin": "https://evil.example"}
    assert c.post("/api/sync/save", json={}, headers=h).status_code == 403
    no_editor = TestClient(make_app(lambda: {}, sync=sync_client(conn)[1]), base_url="http://127.0.0.1:8020")
    assert no_editor.post("/api/sync/save", json={}).status_code == 404


def test_sync_state_says_whether_it_can_save(setup, monkeypatch):
    conn, *_ = setup
    c, _ = sync_client(conn)
    assert c.get("/api/sync").json()["can_save"] is True
    assert c.put("/api/sync", json={"face_offset_ms": 2100}).json()["can_save"] is True
    monkeypatch.setattr(conn.editor, "writable", lambda: (False, "read-only"))
    assert c.get("/api/sync").json()["can_save"] is False
    no_editor = TestClient(make_app(lambda: {}, sync=sync_client(conn)[1]), base_url="http://127.0.0.1:8020")
    assert no_editor.get("/api/sync").json()["can_save"] is False


def test_a_connected_app_is_named_in_the_log(setup, tmp_path):
    """the FPP plugin's nudge and Save name it, not the web UI (#94)."""
    import pairing as pm
    from sync_control import SyncControl
    conn, path, seen, _ = setup
    p = pm.Pairing(str(tmp_path / "config.yaml"))
    key = p.add("FPP fpp-demo")["token"]
    ctl = SyncControl({"face_offset": 2.0, "delay_ms": 2500}, 2000, 2.0, log=lambda m, **k: seen.append(m))
    token = "named-app-token-0123456789"
    c = TestClient(make_app(lambda: {}, sync=ctl, editor=conn.editor, connections=conn, pairing=p, token=token),
                   base_url="http://127.0.0.1:8020")
    app = {"Authorization": f"Bearer {key}"}
    assert c.put("/api/sync", json={"face_offset_ms": 2090}, headers=app).status_code == 200
    assert c.post("/api/sync/save", json={}, headers=app).status_code == 200
    assert any(m.startswith("[sync] face_offset_ms 2000 -> 2090 from the connected app FPP fpp-demo") for m in seen)
    assert any(m.startswith("[config] saved from the connected app FPP fpp-demo: config.yaml") for m in seen)
    me = {"Authorization": f"Bearer {token}"}
    assert c.put("/api/sync", json={"face_offset_ms": 2100}, headers=me).status_code == 200
    assert seen[-1].startswith("[sync] face_offset_ms 2090 -> 2100 from the web UI")
