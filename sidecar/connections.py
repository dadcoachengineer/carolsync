"""
The Connections card: the radio station and FPP, changed as settings instead of as YAML.

read() says what config.yaml holds for each, what the running sidecar uses, and whether a save is
waiting for a restart. test_stream and test_fpp are the setup wizard's own checks (probe_stream,
fpp_info); test_fpp also names the props and playlists this config uses that the FPP doesn't have.
save() changes that one value in config.yaml's text, so comments and layout stay, then saves through
the config editor: the same checks, conflict guard (base hash), backup and atomic write. Both
settings take effect at the next start; the page then offers the sidecar's own restart (sidecar.py).
"""
import json
import re

import yaml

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
    raise ConnectionsError(f"config.yaml has no {section}.{key} line this page can change. {HAND_EDIT}", 409)


def _get(d, section, key):
    v = (d or {}).get(section)
    return v.get(key) if isinstance(v, dict) else None


class Connections:
    def __init__(self, editor, find=setup_wizard.find_fpp, info=setup_wizard.fpp_info,
                 probe=setup_wizard.probe_stream, log=None):
        """editor: the ConfigEditor (its path, running config, writable check and save)."""
        self.editor, self.find_fpp, self.fpp_info, self.probe = editor, find, info, probe
        self.log = log or (lambda m, **k: None)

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
        return out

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
        return {"found": self.find_fpp()}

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
        try:
            result = self.editor.save(new, base)
        except EditorError as e:
            raise ConnectionsError(str(e), e.status) from None
        if result.get("saved"):
            label = "radio station" if name == "stream" else "FPP address"
            self.log(f"[config] {label} changed on the Connections card; it applies at the next restart")
        return result
