"""
Home Assistant over MQTT: CarolSync shows up as a "CarolSync" device by MQTT discovery, with no
integration to install. Set mqtt.host (the Connections card does it), and a password if the broker
needs one: MQTT_PASSWORD in .env, or the mqtt_password file next to config.yaml (the card writes it).

Topics, under mqtt.topic (default "carolsync"):
  <topic>/availability     online / offline, retained; offline is the broker's last will, so Home
                           Assistant sees CarolSync go away even when it dies without a word
  <topic>/state            JSON, retained, every few seconds: singing, now_playing, on_time,
                           offset_ms, stream_restarts, fpp_errors, version
  <topic>/offset/set       a number of milliseconds: the running face offset (as the Sync card sets it)
  <topic>/restart          RESTART: CarolSync's own clean restart (as the Restart now button)
Discovery configs go to <discovery_prefix>/<component>/<topic>/<entity>/config, retained, again
whenever Home Assistant announces itself on <discovery_prefix>/status.

Only those two command topics are read. Anyone who can publish to the broker can use them, as with
every MQTT device: keep the broker's user names to yourself.
"""
import json
import os
import re
import threading

from version import __version__

PASSWORD_FILE = "mqtt_password"
TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_STATE_TEXT = 255                                  # Home Assistant's limit for a sensor's state
REFUSED = {
    "Bad user name or password": "The broker refused the user name or password.",
    "Not authorized": "The broker refused the user name or password.",
    "Server unavailable": "The broker is up but not taking connections.",
}


def password_path(config_path):
    return os.path.join(os.path.dirname(os.path.abspath(config_path)), PASSWORD_FILE)


def load_password(env, config_path):
    """MQTT_PASSWORD from the environment; else the mqtt_password file; else None."""
    pw = (env.get("MQTT_PASSWORD") or "").strip()
    if pw:
        return pw
    try:
        with open(password_path(config_path)) as fh:
            return fh.read().rstrip("\n") or None
    except OSError:
        return None


def split_address(address, default_port=1883):
    """'broker.lan:1884' -> ('broker.lan', 1884); 'mqtt://192.0.2.5' -> ('192.0.2.5', 1883).
    ValueError, in words for the page, for anything else."""
    a = (address or "").strip()
    a = re.sub(r"^mqtts?://", "", a, flags=re.I).rstrip("/")
    host, port = a, default_port
    m = re.fullmatch(r"\[([0-9A-Fa-f:.]+)\](?::(\d+))?", a) or re.fullmatch(r"([^:\s/]+)(?::(\d+))?", a)
    if not m:
        raise ValueError("Type the broker's name or IP address, with :port if it isn't 1883.")
    host, port = m.group(1), int(m.group(2)) if m.group(2) else default_port
    if not 1 <= port <= 65535:
        raise ValueError("The port must be between 1 and 65535.")
    if not re.fullmatch(r"[A-Za-z0-9.:_-]{1,253}", host):
        raise ValueError("Type the broker's name or IP address, with :port if it isn't 1883.")
    return host, port


def join_address(host, port):
    if not host:
        return ""
    h = f"[{host}]" if ":" in host else host
    return h if port in (None, 1883) else f"{h}:{port}"


def _client(paho_client_id):
    import paho.mqtt.client as mqtt                   # imported here: only installs that use MQTT need it
    return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=paho_client_id)


def _reason(rc):
    text = str(rc)
    return REFUSED.get(text, f"The broker said: {text}.")


def test_connection(host, port, username, password, tls=False, timeout=5.0, make=_client):
    """{"ok": True} if the broker takes this user name and password, else {"ok": False, "error": ...}."""
    done, out = threading.Event(), {}
    c = make("carolsync-test")

    def on_connect(client, userdata, flags, rc, properties=None):
        out["rc"] = rc
        done.set()
    c.on_connect = on_connect
    if username:
        c.username_pw_set(username, password or None)
    try:
        if tls:
            c.tls_set()
        c.connect(host, port, keepalive=10)
    except (OSError, ValueError) as e:
        return {"ok": False, "error": f"Couldn't reach {join_address(host, port)} ({getattr(e, 'strerror', None) or e})."}
    c.loop_start()
    try:
        if not done.wait(timeout):
            return {"ok": False, "error": f"{join_address(host, port)} didn't answer as an MQTT broker."}
    finally:
        c.loop_stop()
        try:
            c.disconnect()
        except OSError:
            pass
    rc = out["rc"]
    if getattr(rc, "is_failure", False) or (isinstance(rc, int) and rc != 0):
        return {"ok": False, "error": _reason(rc)}
    return {"ok": True}


class Bridge:
    def __init__(self, cfg, password, snapshot, sync=None, restart=None, log=None, make=_client,
                 interval_s=5.0):
        """cfg: the validated mqtt section. snapshot: Telemetry.snapshot. sync: SyncControl, for the
        offset. restart: sidecar.py's request_restart (returns None, or why not)."""
        self.cfg, self.password = cfg, password
        self.snapshot, self.sync, self.restart = snapshot, sync, restart
        self.log = log or (lambda m, **k: None)
        self.make, self.interval_s = make, interval_s
        self.topic = cfg.get("topic") or "carolsync"
        self.prefix = cfg.get("discovery_prefix") or "homeassistant"
        self.base = self.topic
        self._lock = threading.Lock()
        self._connected, self._error = False, None
        self._stop = threading.Event()
        self.client = None

    # ---- what goes on the wire ----
    def topics(self):
        b = self.base
        return {"availability": f"{b}/availability", "state": f"{b}/state", "offset": f"{b}/offset/set",
                "restart": f"{b}/restart", "ha_status": f"{self.prefix}/status"}

    def device(self):
        return {"identifiers": [f"carolsync_{self.topic}"], "name": "CarolSync", "manufacturer": "CarolSync",
                "model": "CarolSync sidecar", "sw_version": __version__}

    def discovery(self):
        """[(topic, config dict)] for every entity."""
        t = self.topics()
        common = {"device": self.device(), "availability_topic": t["availability"]}

        def state(key, **kw):
            return dict(common, state_topic=t["state"], value_template=f"{{{{ value_json.{key} }}}}", **kw)

        entities = [
            ("binary_sensor", "running", {"device": self.device(), "name": "Running", "state_topic": t["availability"],
                                          "payload_on": "online", "payload_off": "offline",
                                          "device_class": "connectivity"}),
            ("binary_sensor", "singing", state("singing", name="Faces singing", payload_on="ON", payload_off="OFF",
                                               icon="mdi:account-music")),
            ("sensor", "now_playing", state("now_playing", name="Now playing", icon="mdi:radio")),
            ("sensor", "on_time", state("on_time", name="On time", unit_of_measurement="%",
                                        state_class="measurement", icon="mdi:timer-check-outline")),
            ("number", "face_offset", state("offset_ms", name="Face offset", command_topic=t["offset"],
                                            min=0, max=10000, step=10, mode="box", unit_of_measurement="ms",
                                            icon="mdi:tune-variant")),
            ("button", "restart", dict(common, name="Restart", command_topic=t["restart"], payload_press="RESTART",
                                       device_class="restart")),
            ("sensor", "stream_restarts", state("stream_restarts", name="Stream restarts", state_class="total_increasing",
                                                entity_category="diagnostic", icon="mdi:restart")),
            ("sensor", "fpp_errors", state("fpp_errors", name="FPP errors", state_class="total_increasing",
                                           entity_category="diagnostic", icon="mdi:alert-circle-outline")),
            ("sensor", "version", state("version", name="Version", entity_category="diagnostic", icon="mdi:tag")),
        ]
        out = []
        for component, key, conf in entities:
            conf = dict(conf, unique_id=f"carolsync_{self.topic}_{key}")
            out.append((f"{self.prefix}/{component}/{self.topic}/{key}/config", conf))
        return out

    def state(self):
        snap = self.snapshot()
        gate = snap.get("gate") or {}
        window = (snap.get("faces") or {}).get("window") or {}
        title = ((snap.get("now_playing") or {}).get("title") or "")[:MAX_STATE_TEXT]
        sync = self.sync.state() if self.sync is not None else {}
        return {"singing": "ON" if gate.get("open") else "OFF", "now_playing": title,
                "on_time": window.get("hit_pct"), "offset_ms": sync.get("face_offset_ms"),
                "stream_restarts": snap.get("relocks"), "fpp_errors": (snap.get("fpp") or {}).get("errors"),
                "version": snap.get("version")}

    def status(self):
        with self._lock:
            return {"connected": self._connected, "error": self._error,
                    "broker": join_address(self.cfg.get("host"), self.cfg.get("port"))}

    # ---- the connection ----
    def start(self):
        c = self.make(f"carolsync-{self.topic}")
        t = self.topics()
        if self.cfg.get("username"):
            c.username_pw_set(self.cfg["username"], self.password or None)
        if self.cfg.get("tls"):
            c.tls_set()
        c.will_set(t["availability"], "offline", qos=1, retain=True)
        c.reconnect_delay_set(1, 60)
        c.on_connect, c.on_disconnect, c.on_message = self._on_connect, self._on_disconnect, self._on_message
        c.on_connect_fail = self._on_connect_fail
        self.client = c
        try:
            c.connect_async(self.cfg["host"], self.cfg.get("port") or 1883, keepalive=30)
        except (OSError, ValueError) as e:
            self._set(False, f"Couldn't reach the broker ({getattr(e, 'strerror', None) or e}).")
        c.loop_start()
        threading.Thread(target=self._publisher, name="mqtt-state", daemon=True).start()
        self.log(f"[mqtt] connecting to {join_address(self.cfg['host'], self.cfg.get('port'))} for Home Assistant")

    def stop(self):
        self._stop.set()
        c = self.client
        if c is None:
            return
        try:
            if self.status()["connected"]:
                c.publish(self.topics()["availability"], "offline", qos=1, retain=True).wait_for_publish(2)
            c.disconnect()
        except (OSError, RuntimeError, ValueError):
            pass
        c.loop_stop()

    def _set(self, connected, error=None):
        with self._lock:
            self._connected, self._error = connected, error

    def _announce(self):
        c, t = self.client, self.topics()
        for topic, conf in self.discovery():
            c.publish(topic, json.dumps(conf, separators=(",", ":")), qos=1, retain=True)
        c.publish(t["availability"], "online", qos=1, retain=True)
        self._publish_state()

    def _publish_state(self):
        try:
            payload = json.dumps(self.state(), separators=(",", ":"), ensure_ascii=False)
        except Exception as e:                        # a snapshot problem must not stop the publisher
            self.log(f"[mqtt] couldn't build the state ({e})", level="warning")
            return
        try:
            self.client.publish(self.topics()["state"], payload, qos=0, retain=True)
        except (OSError, RuntimeError, ValueError) as e:
            self.log(f"[mqtt] couldn't publish the state ({e})", level="warning")

    def _publisher(self):
        while not self._stop.wait(self.interval_s):
            if self.status()["connected"]:
                self._publish_state()

    def _on_connect(self, client, userdata, flags, rc, properties=None):
        if getattr(rc, "is_failure", False) or (isinstance(rc, int) and rc != 0):
            self._set(False, _reason(rc))
            self.log(f"[mqtt] not connected: {_reason(rc)}", level="warning")
            return
        t = self.topics()
        for topic in (t["offset"], t["restart"], t["ha_status"]):
            client.subscribe(topic, qos=1)
        was = self.status()["error"]
        self._set(True)
        try:
            self._announce()
        except (OSError, RuntimeError, ValueError) as e:
            self.log(f"[mqtt] couldn't announce CarolSync to Home Assistant ({e})", level="warning")
        self.log("[mqtt] connected; CarolSync is in Home Assistant" + (" again" if was else ""))

    def _on_connect_fail(self, client, userdata):
        if self._stop.is_set():
            return
        first = self.status()["error"] is None
        self._set(False, f"Couldn't reach {join_address(self.cfg['host'], self.cfg.get('port'))}; trying again.")
        if first:
            self.log(f"[mqtt] couldn't reach {join_address(self.cfg['host'], self.cfg.get('port'))}; "
                     "trying again", level="warning")

    def _on_disconnect(self, client, userdata, flags, rc, properties=None):
        if self._stop.is_set():
            return
        self._set(False, "Lost the connection to the broker; trying again.")
        self.log("[mqtt] lost the connection to the broker; trying again", level="warning")

    def _on_message(self, client, userdata, msg):
        try:
            self._handle(msg)
        except Exception as e:                        # an exception here would end paho's network thread
            self.log(f"[mqtt] couldn't handle a message on {msg.topic} ({e!r})", level="error")

    def _handle(self, msg):
        t = self.topics()
        try:
            text = msg.payload.decode("utf-8", errors="replace").strip()
        except AttributeError:
            return
        if msg.topic in (t["offset"], t["restart"]) and getattr(msg, "retain", False):
            self.log(f"[mqtt] ignored a retained message on {msg.topic}: commands must not be retained",
                     level="warning")
            return
        if msg.topic == t["ha_status"]:
            if text == "online":                      # Home Assistant restarted: tell it again
                self._announce()
        elif msg.topic == t["offset"] and self.sync is not None:
            try:
                self.sync.from_web(float(text) if "." in text else int(text), source="Home Assistant")
            except (ValueError, OverflowError) as e:
                self.log(f"[mqtt] face offset from Home Assistant refused: {e}", level="warning")
                return
            self._publish_state()
        elif msg.topic == t["restart"] and self.restart is not None:
            if text != "RESTART":
                return
            why = self.restart()
            if why:
                self.log(f"[mqtt] restart from Home Assistant refused: {why}", level="warning")
