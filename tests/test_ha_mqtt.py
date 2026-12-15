"""Home Assistant over MQTT: discovery, state, commands, the connection, and the Connections card's
MQTT tile. A fake MQTT client stands in for paho; no broker is needed."""
import json
import os
import stat
import sys

import pytest
from fastapi.testclient import TestClient

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "sidecar"))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
import config as cfgmod                                                              # noqa: E402
import ha_mqtt                                                                       # noqa: E402
from config_editor import ConfigEditor                                               # noqa: E402
from connections import Connections, ConnectionsError, upsert                        # noqa: E402
from server import make_app                                                          # noqa: E402
from sync_control import SyncControl                                                 # noqa: E402

CFG = {"host": "broker.example", "port": 1883, "username": "carolsync", "topic": "carolsync",
       "discovery_prefix": "homeassistant", "tls": False}
SNAP = {"version": "9.9.9", "gate": {"open": True}, "faces": {"window": {"hit_pct": 99.5}},
        "now_playing": {"title": "Demo Choir - Deck the Halls"}, "relocks": 2, "fpp": {"errors": 1}}


class Published:
    def wait_for_publish(self, timeout=None):
        return True


class FakeClient:
    def __init__(self, client_id=None):
        self.client_id, self.calls, self.published, self.subscribed = client_id, [], [], []
        self.on_connect = self.on_disconnect = self.on_message = None

    def __getattr__(self, name):                           # username_pw_set, will_set, connect_async, ...
        def record(*a, **k):
            self.calls.append((name, a, k))
        return record

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, retain))
        return Published()

    def subscribe(self, topic, qos=0):
        self.subscribed.append(topic)

    def last(self, topic):
        return next(p for t, p, _ in reversed(self.published) if t == topic)


class Msg:
    def __init__(self, topic, payload, retain=False):
        self.topic, self.payload, self.retain = topic, payload.encode(), retain


def bridge(**kw):
    made = {}

    def make(client_id):
        made["c"] = FakeClient(client_id)
        return made["c"]
    seen = []
    b = ha_mqtt.Bridge(dict(CFG, **kw.pop("cfg", {})), kw.pop("password", "pw-for-tests"),
                       kw.pop("snapshot", lambda: SNAP), log=lambda m, **k: seen.append(m), make=make,
                       interval_s=60, **kw)
    b.start()
    return b, made["c"], seen


# ---- addresses and the password ----

@pytest.mark.parametrize("text, want", [
    ("broker.lan", ("broker.lan", 1883)), ("192.0.2.9:1884", ("192.0.2.9", 1884)),
    ("mqtt://192.0.2.9", ("192.0.2.9", 1883)), ("[2001:db8::1]:1885", ("2001:db8::1", 1885)),
    (" homeassistant.local ", ("homeassistant.local", 1883)),
])
def test_split_address(text, want):
    assert ha_mqtt.split_address(text) == want


@pytest.mark.parametrize("text", ["", "a b", "host:0", "host:70000", "http://x/y", "x;rm"])
def test_split_address_refuses(text):
    with pytest.raises(ValueError):
        ha_mqtt.split_address(text)


def test_join_address():
    assert ha_mqtt.join_address("b.lan", 1883) == "b.lan" and ha_mqtt.join_address("b.lan", 1884) == "b.lan:1884"
    assert ha_mqtt.join_address("2001:db8::1", 1885) == "[2001:db8::1]:1885" and ha_mqtt.join_address("", 1) == ""


def test_password_from_env_or_file(tmp_path):
    path = str(tmp_path / "config.yaml")
    assert ha_mqtt.load_password({}, path) is None
    (tmp_path / "mqtt_password").write_text("from-file\n")
    assert ha_mqtt.load_password({}, path) == "from-file"
    assert ha_mqtt.load_password({"MQTT_PASSWORD": " from-env "}, path) == "from-env"


# ---- discovery and state ----

def test_discovery_makes_one_device_with_its_entities():
    b, _, _ = bridge()
    found = dict(b.discovery())
    keys = {t.split("/")[-2] for t in found}
    assert keys == {"running", "singing", "now_playing", "on_time", "face_offset", "restart", "stream_restarts",
                    "fpp_errors", "version"}
    assert all(t.startswith("homeassistant/") and t.endswith("/config") for t in found)
    confs = list(found.values())
    assert len({c["unique_id"] for c in confs}) == len(confs)
    assert all(c["device"]["identifiers"] == ["carolsync_carolsync"] for c in confs)
    running = found["homeassistant/binary_sensor/carolsync/running/config"]
    assert running["state_topic"] == "carolsync/availability" and "availability_topic" not in running
    offset = found["homeassistant/number/carolsync/face_offset/config"]
    assert offset["command_topic"] == "carolsync/offset/set" and (offset["min"], offset["max"]) == (0, 10000)
    assert found["homeassistant/button/carolsync/restart/config"]["payload_press"] == "RESTART"
    assert found["homeassistant/sensor/carolsync/version/config"]["entity_category"] == "diagnostic"


def test_state_from_the_snapshot():
    sync = SyncControl({"face_offset": 2.0, "delay_ms": 6000}, 2000, 0.5)
    snap = dict(SNAP, now_playing={"title": "x" * 300})
    b, _, _ = bridge(snapshot=lambda: snap, sync=sync)
    s = b.state()
    assert s == {"singing": "ON", "now_playing": "x" * 255, "on_time": 99.5, "offset_ms": 2000,
                 "stream_restarts": 2, "fpp_errors": 1, "version": "9.9.9"}
    b2, _, _ = bridge(snapshot=lambda: {"gate": None})
    assert b2.state()["singing"] == "OFF" and b2.state()["now_playing"] == ""


# ---- the connection ----

def test_start_sets_the_last_will_and_credentials():
    b, c, seen = bridge()
    names = {n: (a, k) for n, a, k in c.calls}
    assert names["will_set"] == (("carolsync/availability", "offline"), {"qos": 1, "retain": True})
    assert names["username_pw_set"][0] == ("carolsync", "pw-for-tests")
    assert names["connect_async"][0] == ("broker.example", 1883) and "loop_start" in names
    assert b.status() == {"connected": False, "error": None, "broker": "broker.example"}
    assert all("pw-for-tests" not in m for m in seen)


def test_connected_announces_itself():
    b, c, seen = bridge()
    b._on_connect(c, None, None, 0)
    assert set(c.subscribed) == {"carolsync/offset/set", "carolsync/restart", "homeassistant/status"}
    retained = {t for t, _, r in c.published if r}
    assert "carolsync/availability" in retained and "carolsync/state" in retained
    assert sum(t.endswith("/config") for t in retained) == 9
    assert c.last("carolsync/availability") == "online"
    assert json.loads(c.last("carolsync/state"))["singing"] == "ON"
    assert b.status()["connected"] and any("in Home Assistant" in m for m in seen)


def test_home_assistant_coming_back_gets_the_discovery_again():
    b, c, _ = bridge()
    b._on_connect(c, None, None, 0)
    n = len(c.published)
    b._on_message(c, None, Msg("homeassistant/status", "online"))
    assert sum(t.endswith("/config") for t, _, _ in c.published[n:]) == 9


class Refused:
    is_failure = True

    def __str__(self):
        return "Bad user name or password"


def test_a_refused_login_says_so():
    b, c, seen = bridge()
    b._on_connect(c, None, None, Refused())
    assert b.status() == {"connected": False, "error": "The broker refused the user name or password.",
                          "broker": "broker.example"}
    assert c.subscribed == [] and any("refused" in m for m in seen)


def test_losing_the_broker_and_stopping():
    b, c, _ = bridge()
    b._on_connect(c, None, None, 0)
    b._on_disconnect(c, None, None, 7)
    assert b.status()["connected"] is False and "trying again" in b.status()["error"]
    b._on_connect(c, None, None, 0)
    b.stop()
    assert c.last("carolsync/availability") == "offline" and any(n == "disconnect" for n, _, _ in c.calls)


# ---- commands ----

def test_offset_from_home_assistant():
    seen = []
    sync = SyncControl({"face_offset": 2.0, "delay_ms": 6000}, 2000, 0.5, log=lambda m, **k: seen.append(m))
    b, c, logged = bridge(sync=sync)
    b._on_connect(c, None, None, 0)
    b._on_message(c, None, Msg("carolsync/offset/set", "2500"))
    assert sync.state()["face_offset_ms"] == 2500 and json.loads(c.last("carolsync/state"))["offset_ms"] == 2500
    assert any("from Home Assistant" in m for m in seen)
    b._on_message(c, None, Msg("carolsync/offset/set", "2510.4"))
    assert sync.state()["face_offset_ms"] == 2510
    for bad in ("nope", "99999", "-5", "1e400"):
        b._on_message(c, None, Msg("carolsync/offset/set", bad))
    assert sync.state()["face_offset_ms"] == 2510 and sum("refused" in m for m in logged) == 4


def test_restart_from_home_assistant():
    asked, answer = [], [None]
    b, c, seen = bridge(restart=lambda: asked.append(1) or answer[0])
    b._on_message(c, None, Msg("carolsync/restart", "something else"))
    assert asked == []
    b._on_message(c, None, Msg("carolsync/restart", "RESTART"))
    assert asked == [1]
    answer[0] = "config.yaml has 1 error(s)"
    b._on_message(c, None, Msg("carolsync/restart", "RESTART"))
    assert any("restart from Home Assistant refused: config.yaml" in m for m in seen)


def test_retained_commands_are_ignored():
    sync = SyncControl({"face_offset": 2.0, "delay_ms": 6000}, 2000, 0.5)
    asked = []
    b, c, seen = bridge(sync=sync, restart=lambda: asked.append(1))
    b._on_message(c, None, Msg("carolsync/restart", "RESTART", retain=True))
    b._on_message(c, None, Msg("carolsync/offset/set", "3000", retain=True))
    assert asked == [] and sync.state()["face_offset_ms"] == 2000
    assert sum("retained" in m for m in seen) == 2
    b._on_connect(c, None, None, 0)
    n = len(c.published)
    b._on_message(c, None, Msg("homeassistant/status", "online", retain=True))   # HA retains this one
    assert sum(t.endswith("/config") for t, _, _ in c.published[n:]) == 9


def test_a_failing_command_does_not_end_the_network_thread():
    def boom():
        raise OSError(5, "Input/output error")
    b, c, seen = bridge(restart=boom)
    b._on_message(c, None, Msg("carolsync/restart", "RESTART"))              # must not raise
    assert any("couldn't handle a message" in m for m in seen)


def test_a_broker_that_never_answers_says_why():
    b, c, seen = bridge()
    b._on_connect_fail(c, None)
    b._on_connect_fail(c, None)
    assert b.status()["error"] == "Couldn't reach broker.example; trying again."
    assert sum("couldn't reach" in m for m in seen) == 1


def test_a_publish_error_does_not_stop_the_publisher():
    b, c, seen = bridge()

    def fail(*a, **k):
        raise RuntimeError("closed")
    c.publish = fail
    b._publish_state()
    assert any("couldn't publish the state" in m for m in seen)


def test_other_topics_are_ignored():
    sync = SyncControl({"face_offset": 2.0, "delay_ms": 6000}, 2000, 0.5)
    b, c, _ = bridge(sync=sync)
    b._on_message(c, None, Msg("carolsync/state", "1234"))
    assert sync.state()["face_offset_ms"] == 2000


# ---- the Connections card's Test ----

class Make:
    def __init__(self, rc=0, raises=None, answers=True):
        self.rc, self.raises, self.answers, self.client = rc, raises, answers, None

    def __call__(self, client_id):
        outer = self

        class C(FakeClient):
            def connect(self, host, port, keepalive=60):
                self.calls.append(("connect", (host, port), {}))
                if outer.raises:
                    raise outer.raises

            def loop_start(self):
                if outer.answers:
                    self.on_connect(self, None, None, outer.rc)
        self.client = C(client_id)
        return self.client


def test_test_connection():
    assert ha_mqtt.test_connection("b.example", 1883, "u", "p", make=Make()) == {"ok": True}
    r = ha_mqtt.test_connection("b.example", 1883, "u", "p", make=Make(rc=Refused()))
    assert r == {"ok": False, "error": "The broker refused the user name or password."}
    r = ha_mqtt.test_connection("b.example", 1884, "", "", make=Make(raises=ConnectionRefusedError(61, "Connection refused")))
    assert r["ok"] is False and "Couldn't reach b.example:1884 (Connection refused)" in r["error"]
    r = ha_mqtt.test_connection("b.example", 1883, "", "", timeout=0.05, make=Make(answers=False))
    assert r == {"ok": False, "error": "b.example didn't answer as an MQTT broker."}


# ---- the Connections card's MQTT tile ----

TEXT = """# synthetic test config
upstream:
  url: "https://radio.example.com/stream.mp3"
sync:
  face_offset_ms: 2000
faces:
  maps: face_maps.json
fpp:
  host: fpp.example
  overlays:
    - name: CS_Prop1
"""


@pytest.fixture
def card(tmp_path):
    face_maps = os.path.join(HERE, "fixtures")
    from import_xlights import convert
    face = convert(os.path.join(face_maps, "demo_layout.xml"), {"Demo Ornament": "X"})["X"]
    (tmp_path / "face_maps.json").write_text(json.dumps({"CS_Prop1": face}))
    path = tmp_path / "config.yaml"
    path.write_text(TEXT)
    running = cfgmod.to_dict(cfgmod.validate(cfgmod.parse_yaml(TEXT, str(path)))[0])
    ed = ConfigEditor(str(path), running=lambda: running, env={"ICECAST_SOURCE_PASSWORD": "x"})
    tests, env = [], {}

    def mqtt_test(host, port, user, pw, tls=False):
        tests.append((host, port, user, pw))
        return {"ok": True}
    conn = Connections(ed, env=env, mqtt_test=mqtt_test)
    return conn, path, tests, env




def test_upsert_adds_a_section_or_a_key_and_keeps_the_rest():
    assert upsert("a: 1\n", "mqtt", "host", "b") == 'a: 1\n\nmqtt:\n  host: "b"\n'
    assert upsert("a: 1", "mqtt", "host", "b") == 'a: 1\n\nmqtt:\n  host: "b"\n'
    assert upsert("mqtt:\n    port: 1883  # mine\n\nb: 2\n", "mqtt", "host", "x") == \
        'mqtt:\n    port: 1883  # mine\n    host: "x"\n\nb: 2\n'
    assert upsert("mqtt:\n  host: old\n", "mqtt", "host", "new") == 'mqtt:\n  host: "new"\n'
    assert upsert("mqtt:\r\n  port: 1\r\n", "mqtt", "host", "x") == 'mqtt:\r\n  port: 1\r\n  host: "x"\r\n'
    assert upsert("mqtt:\n  port: 1", "mqtt", "host", "x") == 'mqtt:\n  port: 1\n  host: "x"\n'
    assert upsert("mqtt:\n# a note\nb: 2\n", "mqtt", "host", "x") == 'mqtt:\n  host: "x"\n# a note\nb: 2\n'
    text = upsert(upsert(upsert("a: 1\n", "mqtt", "host", "h"), "mqtt", "port", 1), "mqtt", "username", "u")
    assert text == 'a: 1\n\nmqtt:\n  host: "h"\n  port: 1\n  username: "u"\n'
    with pytest.raises(ConnectionsError):
        upsert("mqtt: {host: x}\n", "mqtt", "port", 1)


def test_read_before_mqtt_is_set_up(card):
    conn, _, _, _ = card
    m = conn.read()["mqtt"]
    assert m == {"value": None, "running": "", "username": "", "restart": False, "password_saved": False,
                 "password_from_env": False}


def test_save_adds_the_section_and_keeps_the_password_out_of_config(card):
    conn, path, _, _ = card
    base = conn.read()["hash"]
    r = conn.save_mqtt("homeassistant.local:1884", "carolsync", "s3cret-pw", base)
    assert r["saved"] is True
    text = path.read_text()
    assert text.startswith(TEXT) and "s3cret-pw" not in text
    loaded = cfgmod.validate(cfgmod.parse_yaml(text, str(path)))[0]
    assert (loaded.mqtt.host, loaded.mqtt.port, loaded.mqtt.username) == ("homeassistant.local", 1884, "carolsync")
    pw = path.parent / "mqtt_password"
    assert pw.read_text() == "s3cret-pw\n" and stat.S_IMODE(os.stat(pw).st_mode) == 0o600
    m = conn.read()["mqtt"]
    assert m["value"] == "homeassistant.local:1884" and m["restart"] is True and m["password_saved"] is True


def test_save_keeps_the_password_when_none_is_typed_and_can_turn_it_off(card):
    conn, path, tests, _ = card
    conn.save_mqtt("broker.example", "u", "first-pw", conn.read()["hash"])
    assert conn.test_mqtt("broker.example", "u", "")["ok"] and tests[-1] == ("broker.example", 1883, "u", "first-pw")
    conn.save_mqtt("", "u", "", conn.read()["hash"])
    assert cfgmod.validate(cfgmod.parse_yaml(path.read_text(), str(path)))[0].mqtt.host == ""
    assert (path.parent / "mqtt_password").read_text() == "first-pw\n"
    assert conn.read()["mqtt"]["value"] == ""


def test_a_refused_save_keeps_the_old_password(card):
    conn, path, _, _ = card
    conn.save_mqtt("broker.example", "u", "old-password", conn.read()["hash"])
    with pytest.raises(ConnectionsError):
        conn.save_mqtt("broker.example", "u", "new-password", "stale-hash")
    assert (path.parent / "mqtt_password").read_text() == "old-password\n"


def test_a_password_only_change_waits_for_a_restart(card):
    conn, path, _, _ = card
    conn.save_mqtt("broker.example", "u", "", conn.read()["hash"])
    text = path.read_text()
    running = cfgmod.to_dict(cfgmod.validate(cfgmod.parse_yaml(text, str(path)))[0])
    conn.editor.running = lambda: running          # CarolSync restarted with this broker and user name
    assert conn.read()["mqtt"]["restart"] is False
    r = conn.save_mqtt("broker.example", "u", "a-new-password", conn.read()["hash"])
    assert r["saved"] is True and path.read_text() == text and conn.read()["mqtt"]["restart"] is True
    conn.started = 2e9                              # as if CarolSync had restarted after the save
    assert conn.read()["mqtt"]["restart"] is False


def test_the_saved_password_only_goes_to_its_own_broker(card):
    conn, _, tests, _ = card
    conn.save_mqtt("broker.example:1884", "u", "keep-it-here", conn.read()["hash"])
    conn.test_mqtt("broker.example:1884", "u", "")
    assert tests[-1][3] == "keep-it-here"
    for other in ("elsewhere.example:1884", "broker.example"):
        conn.test_mqtt(other, "u", "")
        assert tests[-1][3] is None
    conn.test_mqtt("elsewhere.example", "u", "typed")
    assert tests[-1][3] == "typed"


def test_test_without_paho_says_so(card):
    conn, _, _, _ = card

    def missing(*a, **k):
        raise ImportError("No module named 'paho'")
    conn.mqtt_test = missing
    r = conn.test_mqtt("broker.example", "", "")
    assert r["ok"] is False and "paho-mqtt" in r["error"]


def test_save_refuses_what_it_should(card):
    conn, path, _, env = card
    base = conn.read()["hash"]
    with pytest.raises(ConnectionsError, match="broker's name"):
        conn.save_mqtt("a b", "", "", base)
    with pytest.raises(ConnectionsError) as e:
        conn.save_mqtt("broker.example", "", "", "stale-hash")
    assert e.value.status == 409
    env["MQTT_PASSWORD"] = "from-env"
    with pytest.raises(ConnectionsError, match="MQTT_PASSWORD"):
        conn.save_mqtt("broker.example", "", "typed", base)
    assert conn.read()["mqtt"]["password_from_env"] is True
    assert conn.test_mqtt("", "", "")["ok"] is False


def test_api_test_and_save_mqtt(card):
    conn, path, tests, _ = card
    c = TestClient(make_app(lambda: {}, connections=conn), base_url="http://127.0.0.1:8020")
    r = c.post("/api/connections/test", json={"name": "mqtt", "value": "broker.example", "username": "u", "password": "p"})
    assert r.json() == {"ok": True, "broker": "broker.example"} and tests[-1] == ("broker.example", 1883, "u", "p")
    base = c.get("/api/connections").json()["hash"]
    r = c.put("/api/connections", json={"name": "mqtt", "value": "broker.example", "username": "u", "password": "p",
                                        "base": base})
    assert r.status_code == 200 and r.json()["saved"] is True
    assert c.post("/api/connections/test", json={"name": "mqtt", "value": "x", "username": 5}).status_code == 400


# ---- config and startup ----

def test_config_defaults_and_topic_check():
    cfg = cfgmod.validate(cfgmod.parse_yaml(TEXT, "c.yaml"))[0]
    assert (cfg.mqtt.host, cfg.mqtt.port, cfg.mqtt.topic) == ("", 1883, "carolsync")
    with pytest.raises(cfgmod.ConfigError):
        cfgmod.validate(cfgmod.parse_yaml(TEXT + "mqtt:\n  topic: car/sync\n", "c.yaml"))


def test_start_mqtt_only_with_a_host(monkeypatch, tmp_path):
    import sidecar
    from telemetry import Telemetry
    seen, started = [], []
    monkeypatch.setattr(sidecar, "log", lambda m, level=None, **k: seen.append(m))
    monkeypatch.setenv("CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("MQTT_PASSWORD", "env-pw-1234")
    monkeypatch.setattr(ha_mqtt.Bridge, "start", lambda self: started.append(self))
    tel = Telemetry()
    assert sidecar.start_mqtt({"mqtt": {"host": ""}}, tel) is None and tel.mqtt is None
    b = sidecar.start_mqtt({"mqtt": dict(CFG)}, tel)
    assert started == [b] and tel.mqtt is b and b.password == "env-pw-1234"
    assert tel.snapshot()["mqtt"] == {"connected": False, "error": None, "broker": "broker.example"}
