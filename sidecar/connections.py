"""
The Connections card: the radio station and FPP, changed as settings instead of as YAML.

read() says what config.yaml holds for each, what the running sidecar uses, and whether a save is
waiting for a restart. test_stream and test_fpp are the setup wizard's own checks (probe_stream,
fpp_info); test_fpp also names the props and playlists this config uses that the FPP doesn't have.
save() changes that one value in config.yaml's text, so comments and layout stay, then saves through
the config editor: the same checks, conflict guard (base hash), backup and atomic write. Both
settings take effect at the next start; the page then offers the sidecar's own restart (sidecar.py).

The Sync card's Save uses the same one-value edit for sync.face_offset_ms (save_offset); that one
applies live, through the hot-reload watcher.

Home Assistant (MQTT) works the same way with three values: the broker's address (mqtt.host and
mqtt.port), its user name (mqtt.username), and a password kept out of config.yaml, in the
mqtt_password file next to it (MQTT_PASSWORD in .env wins). An empty address turns it off. A config
without an mqtt section gets one added at the end.
"""
import json
import os
import re
import time

import yaml

import auth
import ha_mqtt
import setup_wizard
from config_editor import EditorError, digest

FIELDS = {"stream": ("upstream", "url"), "fpp": ("fpp", "host")}
_TOP = re.compile(r"^(?P<key>[A-Za-z_][\w-]*)[ \t]*:(?P<rest>[^\n]*)$")
_VALUE = r'(?:"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\n]|\'\')*\'|[^#\s|>&*!\[{\'"][^#\n]*?)'      # no block, anchor, tag or flow value
HAND_EDIT = "Change it in the config editor instead."


class ConnectionsError(Exception):
    """a refusal to show the user; status is the HTTP code."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class MissingKey(ConnectionsError):
    """the section is there, as a block, but has no line for this key."""


def set_value(text, section, key, value):
    """text with section.key set to value (a YAML double-quoted string), everything else as it was.
    ConnectionsError when the key isn't written as a plain `key: value` line under a block section."""
    lines = text.splitlines(keepends=True)
    start = next((i for i, ln in enumerate(lines) if (m := _TOP.match(ln.rstrip("\r\n"))) and m.group("key") == section),
                 None)
    if start is None:
        raise ConnectionsError(f"config.yaml has no {section} section. {HAND_EDIT}", 409)
    if _TOP.match(lines[start].rstrip("\r\n")).group("rest").split("#", 1)[0].strip():
        raise ConnectionsError(f"config.yaml writes {section} on one line. {HAND_EDIT}", 409)
    line_re = re.compile(rf"^(?P<lead>[ \t]+{re.escape(key)}[ \t]*:[ \t]*){_VALUE}(?P<tail>[ \t]+#[^\n]*)?[ \t]*$")
    indent = None
    for j in range(start + 1, len(lines)):
        body = lines[j].rstrip("\r\n")
        if not body.strip() or body.lstrip().startswith("#"):
            continue
        if body[0] not in " \t":
            break                                      # the next top-level key: not found
        lead = len(body) - len(body.lstrip(" \t"))
        indent = lead if indent is None else indent
        if lead != indent:
            continue
        m = line_re.match(body)
        if m:
            lines[j] = m.group("lead") + json.dumps(value, ensure_ascii=False) + (m.group("tail") or "") + lines[j][len(body):]
            return "".join(lines)
    raise MissingKey(f"config.yaml has no {section}.{key} line this page can change. {HAND_EDIT}", 409)


def upsert(text, section, key, value):
    """set_value, adding the key under its section, or the section at the end, when it isn't there."""
    lines = text.splitlines(keepends=True)
    if not any((m := _TOP.match(ln.rstrip("\r\n"))) and m.group("key") == section for ln in lines):
        body = text if not text or text.endswith("\n") else text + "\n"
        return f"{body}\n{section}:\n  {key}: {json.dumps(value, ensure_ascii=False)}\n"
    try:
        return set_value(text, section, key, value)
    except MissingKey:
        pass
    start = next(i for i, ln in enumerate(lines) if (m := _TOP.match(ln.rstrip("\r\n"))) and m.group("key") == section)
    indent, end = None, start + 1                     # end: after the section's last indented line
    for j in range(start + 1, len(lines)):
        body = lines[j].rstrip("\r\n")
        if not body.strip():
            continue
        if body[0] not in " \t":
            break                                      # the next top-level key or comment
        if indent is None and not body.lstrip().startswith("#"):
            indent = body[:len(body) - len(body.lstrip(" \t"))]
        end = j + 1
    eol = "\r\n" if lines[start].endswith("\r\n") else "\n"
    lines = [ln if ln.endswith(("\n", "\r")) else ln + eol for ln in lines[:end]] + lines[end:]
    new = f"{indent or '  '}{key}: {json.dumps(value, ensure_ascii=False)}{eol}"
    return "".join(lines[:end]) + new + "".join(lines[end:])


def change_only(text, data, section, key, value):
    """set_value, then proof that the YAML now differs from data (text parsed) in section.key alone."""
    new = set_value(text, section, key, value)
    try:
        check = yaml.safe_load(new)
    except yaml.YAMLError:
        check = None
    if not isinstance(check, dict) or not isinstance(data.get(section), dict) or \
            _get(check, section, key) != value or \
            {k: v for k, v in check.items() if k != section} != {k: v for k, v in data.items() if k != section} or \
            {k: v for k, v in check[section].items() if k != key} != \
            {k: v for k, v in data[section].items() if k != key}:
        raise ConnectionsError(f"This page couldn't change only {section}.{key}. {HAND_EDIT}", 409)
    return new


def _mqtt_address(d):
    m = (d or {}).get("mqtt")
    m = m if isinstance(m, dict) else {}
    return ha_mqtt.join_address(m.get("host") or "", m.get("port"))


def _get(d, section, key):
    v = (d or {}).get(section)
    return v.get(key) if isinstance(v, dict) else None


class Connections:
    def __init__(self, editor, find=None, info=setup_wizard.fpp_info,
                 probe=setup_wizard.probe_stream, log=None, env=os.environ, mqtt_test=ha_mqtt.test_connection):
        """editor: the ConfigEditor (its path, running config, writable check and save)."""
        self.editor, self.find_fpp, self.fpp_info, self.probe = editor, find or self._find, info, probe
        self.log = log or (lambda m, **k: None)
        self.env, self.mqtt_test = env, mqtt_test
        self.started = time.time()                    # a password saved after this isn't in use yet

    def _disk(self):
        try:
            with open(self.editor.path, encoding="utf-8") as fh:
                text = fh.read()
        except FileNotFoundError:
            text = ""
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            data = None
        return text, data if isinstance(data, dict) else {}

    def read(self):
        text, data = self._disk()
        running = self.editor.running() if self.editor.running else data
        ok, why = self.editor.writable()
        out = {"hash": digest(text), "writable": ok, "readonly_reason": why}
        for name, (section, key) in FIELDS.items():
            saved, used = _get(data, section, key), _get(running, section, key)
            out[name] = {"value": saved, "running": used, "restart": saved is not None and saved != used}
        out["fpp"]["props"] = [o.get("name") for o in (_get(data, "fpp", "overlays") or []) if isinstance(o, dict)]
        saved = _mqtt_address(data) if isinstance(data.get("mqtt"), dict) else None
        used = _mqtt_address(running)
        user = _get(data, "mqtt", "username") or ""
        pw_file = ha_mqtt.password_path(self.editor.path)
        try:
            pw_new = os.stat(pw_file).st_mtime > self.started and not (self.env.get("MQTT_PASSWORD") or "").strip()
        except OSError:
            pw_new = False
        out["mqtt"] = {"value": saved, "running": used, "username": user,
                       "restart": saved is not None and (saved != used or pw_new
                                                         or user != (_get(running, "mqtt", "username") or "")),
                       "password_saved": os.path.exists(ha_mqtt.password_path(self.editor.path)),
                       "password_from_env": bool((self.env.get("MQTT_PASSWORD") or "").strip())}
        return out

    def _mqtt_password(self, typed, host, port, data):
        """the password to use: the one typed, else MQTT_PASSWORD or the saved one, but those only for
        the broker they belong to, never sent to some other address."""
        if typed:
            return typed
        saved = data.get("mqtt") if isinstance(data.get("mqtt"), dict) else {}
        if (saved.get("host") or "") != host or (saved.get("port") or 1883) != port:
            return None
        return ha_mqtt.load_password(self.env, self.editor.path)

    def test_mqtt(self, address, username="", password=""):
        if not (address or "").strip():
            return {"ok": False, "error": "Type the broker's address to test it."}
        try:
            host, port = ha_mqtt.split_address(address)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        _, data = self._disk()
        tls = bool(_get(data, "mqtt", "tls"))
        try:
            r = self.mqtt_test(host, port, (username or "").strip(), self._mqtt_password(password, host, port, data),
                               tls=tls)
        except ImportError:
            return {"ok": False, "error": "This CarolSync image has no MQTT support (paho-mqtt). Rebuild it: "
                                          "docker compose up -d --build."}
        return dict(r, broker=ha_mqtt.join_address(host, port))

    def save_mqtt(self, address, username, password, base):
        """mqtt.host, mqtt.port and mqtt.username in config.yaml; a typed password in mqtt_password."""
        if not all(isinstance(v, str) for v in (address, username, password, base)):
            raise ConnectionsError('expected {"value": ..., "username": ..., "password": ..., "base": ...}')
        address, username = address.strip(), username.strip()
        if address:
            try:
                host, port = ha_mqtt.split_address(address)
            except ValueError as e:
                raise ConnectionsError(str(e)) from None
        else:
            host, port = "", 1883
        if password and (self.env.get("MQTT_PASSWORD") or "").strip():
            raise ConnectionsError("The password is MQTT_PASSWORD in .env: change it there, then restart CarolSync.", 409)
        if len(username) > 200 or len(password) > 500:
            raise ConnectionsError("That user name or password is too long.")
        text, data = self._disk()
        want = {"host": host, "port": port, "username": username}
        new = text
        for key, value in want.items():
            new = upsert(new, "mqtt", key, value)
        try:
            check = yaml.safe_load(new)
        except yaml.YAMLError:
            check = None
        before = data.get("mqtt") if isinstance(data.get("mqtt"), dict) else {}
        if not isinstance(check, dict) or not isinstance(check.get("mqtt"), dict) or \
                {k: check["mqtt"].get(k) for k in want} != want or \
                {k: v for k, v in check.items() if k != "mqtt"} != {k: v for k, v in data.items() if k != "mqtt"} or \
                {k: v for k, v in check["mqtt"].items() if k not in want} != \
                {k: v for k, v in before.items() if k not in want}:
            raise ConnectionsError(f"This page couldn't change only the mqtt settings. {HAND_EDIT}", 409)
        try:
            result = self.editor.save(new, base)      # unchanged text too: it still checks base and access
        except EditorError as e:
            raise ConnectionsError(str(e), e.status) from None
        if password and result.get("ok"):
            try:
                auth.write_private(ha_mqtt.password_path(self.editor.path), password)
            except OSError as e:
                raise ConnectionsError(f"CarolSync couldn't save the password ({e.strerror or e})"
                                       + ("; the address and user name were saved." if result.get("saved") else "."),
                                       500) from None
            result = dict(result, saved=True)         # a new password is a change to apply too
        if result.get("saved"):
            self.log("[config] Home Assistant (MQTT) " + ("changed" if host else "turned off")
                     + " on the Connections card; it applies at the next restart")
        return result

    def test_stream(self, url):
        return self.probe(url)

    def test_fpp(self, host):
        try:
            info = self.fpp_info(host)
        except setup_wizard.SetupError as e:
            return {"ok": False, "error": str(e)}
        _, data = self._disk()
        have = {m["name"] for m in info["models"]}
        props = [o.get("name") for o in (_get(data, "fpp", "overlays") or []) if isinstance(o, dict)]
        gate = data.get("gate") if isinstance(data.get("gate"), dict) else {}
        playlists = (gate.get("playlists") or ["CarolSync"]) if gate.get("enabled", True) else []
        return {"ok": True, "host": info["host"], "name": info["name"], "version": info["version"],
                "models": len(info["models"]),
                "missing_props": [p for p in props if p not in have],
                "missing_playlists": [p for p in playlists if p not in info["playlists"]]}

    def find(self):
        return self.find_fpp()

    @staticmethod
    def _find():
        subnets = setup_wizard.local_subnets()
        return {"found": setup_wizard.find_fpp(subnets=subnets), "searched": setup_wizard.searched(subnets)}

    def save(self, name, value, base):
        if name not in FIELDS:
            raise ConnectionsError("Choose radio station or FPP.", 404)
        if not isinstance(value, str) or not isinstance(base, str):
            raise ConnectionsError('expected {"value": ..., "base": <hash from GET /api/connections>}')
        value = value.strip()
        if name == "fpp":
            try:
                value = setup_wizard.check_host(value)
            except setup_wizard.SetupError as e:
                raise ConnectionsError(str(e)) from None
        elif not value:
            raise ConnectionsError("Type the stream's address.")
        section, key = FIELDS[name]
        text, data = self._disk()
        new = change_only(text, data, section, key, value)
        try:
            result = self.editor.save(new, base)
        except EditorError as e:
            raise ConnectionsError(str(e), e.status) from None
        if result.get("saved"):
            label = "radio station" if name == "stream" else "FPP address"
            self.log(f"[config] {label} changed on the Connections card; it applies at the next restart")
        return result

    def save_offset(self, ms, source="the web UI"):
        """sync.face_offset_ms in config.yaml set to ms, for the Sync card's Save (SyncControl.save).
        The same edit, checks and write as save(); ConnectionsError, with a message for the user, if not saved.
        source: who asked, for the log."""
        text, data = self._disk()
        new = change_only(text, data, "sync", "face_offset_ms", ms)
        try:
            result = self.editor.save(new, digest(text), source=source)
        except EditorError as e:
            raise ConnectionsError(str(e), e.status) from None
        if not result["ok"]:
            raise ConnectionsError("Not saved: config.yaml has other errors. Fix them in the config editor "
                                   f"(Check lists them): {'; '.join(result['errors'][:2])}", 422)
