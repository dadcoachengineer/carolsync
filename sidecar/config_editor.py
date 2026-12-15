"""
config.yaml as text for the web UI's editor: read, check, save.

The editor works on the file's own text, so comments and layout survive. check() runs the same
checks as check.py (config.review) and says which changes apply live and which need a restart.
save() refuses a config with errors, refuses if the file changed on disk since it was read (the
caller sends back the hash it was given), writes atomically (temp file, fsync, rename) and keeps the
previous file as config.yaml.bak. The hot-reload watcher then applies it like any other edit.

Saving needs the config folder writable by the sidecar: the shipped compose.yaml mounts it read-only,
and then the editor only checks (writable() says why). The Icecast source password, if config.yaml
holds one, never reaches the browser: read() shows it as SECRET_MASK, save() puts the real value back
when that line comes back unchanged, and the real value is scrubbed from every message returned.
"""
import hashlib
import os
import re
import tempfile
import threading

import yaml

import config as cfgmod
from reload import changed_paths, is_live

MAX_BYTES = 256 * 1024
UNKNOWN = ": unknown key, ignored"                  # config._unknown_keys: ignored keys need no apply
SECRET_MASK = '"********"'
_SECRET_LINE = re.compile(r"^(?P<lead>[ \t]*source_pass[ \t]*:[ \t]*)(?P<value>[^#\s][^\n]*?)[ \t]*$", re.M)
MASK_NOTE = "  # hidden by the web UI; leave this line as is to keep the current value"


class EditorError(Exception):
    """a refusal to show the user; status is the HTTP code."""
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ConfigEditor:
    def __init__(self, path, running=None, env=os.environ, log=None):
        """running: callable returning the config dict the pipeline runs now (the watcher's), used to
        tell live from restart changes; None compares with the file on disk instead."""
        self.path = path
        self.running = running
        self.env = env
        self.log = log or (lambda m, **k: None)
        self._lock = threading.Lock()

    # ---- disk ----
    def _disk(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                return fh.read()
        except FileNotFoundError:
            return ""

    def writable(self):
        """(ok, reason). os.access sees both a read-only mount (EROFS) and file permissions."""
        folder = os.path.dirname(os.path.abspath(self.path))
        if not os.access(folder, os.W_OK):
            return False, ("the config folder is read-only for the sidecar (compose.yaml mounts it :ro, or its "
                           "owner is not the container user). See docs/web-ui.md to enable saving.")
        if os.path.exists(self.path) and not os.access(self.path, os.W_OK):
            return False, "config.yaml is not writable by the sidecar (file permissions). See docs/web-ui.md."
        return True, None

    # ---- the secret ----
    @staticmethod
    def _secrets(text):
        """the source password as YAML parses it, plus the raw text after `source_pass:`."""
        out = {m.group("value") for m in _SECRET_LINE.finditer(text)}
        value = _source_pass(text)
        if value:
            out.add(value)
        return out

    def _mask(self, text):
        return _SECRET_LINE.sub(lambda m: m.group("lead") + SECRET_MASK + MASK_NOTE, text)

    def _unmask(self, text, disk):
        """lines still holding the mask get the value from the file on disk back."""
        originals = [m.group("value") for m in _SECRET_LINE.finditer(disk)]
        if not originals:
            return text
        it = iter(originals)
        line = re.compile(r"^(?P<lead>[ \t]*source_pass[ \t]*:[ \t]*)" + re.escape(SECRET_MASK + MASK_NOTE) + r"$",
                          re.M)
        return line.sub(lambda m: m.group("lead") + next(it, originals[-1]), text)

    @staticmethod
    def _bare(secrets):
        return {b for b in (s.strip().strip("'\"") for s in secrets) if len(b) >= 3}

    def _scrub(self, messages, secrets):
        out = []
        for m in messages:
            for s in self._bare(secrets):
                m = m.replace(s, "********")
            out.append(m)
        return out

    # ---- api ----
    def read(self):
        text = self._disk()
        masked = self._mask(text)
        if _source_pass(text) not in (None, "") and _source_pass(masked) != SECRET_MASK.strip('"'):
            raise EditorError("config.yaml holds the Icecast source password in a form the editor cannot hide. "
                              "Move it to ICECAST_SOURCE_PASSWORD in .env (and delete republish.source_pass) to "
                              "use the editor.", 409)
        ok, why = self.writable()
        return {"path": self.path, "text": masked, "hash": digest(text), "writable": ok,
                "readonly_reason": why, "masked": masked != text, "max_bytes": MAX_BYTES}

    def check(self, text):
        _size_ok(text)
        disk = self._disk()
        return self._check(self._unmask(text, disk), disk)

    def _check(self, text, disk):
        secrets = self._secrets(text) | self._secrets(disk)
        model, errors, warnings, notes = None, [], [], []
        try:
            raw = cfgmod.parse_yaml(text, os.path.basename(self.path))
        except cfgmod.ConfigError as e:
            errors, warnings = e.errors, e.warnings
        else:
            model, errors, warnings, notes = cfgmod.review(raw, self.path, env=self.env)
        live, restart = [], []
        if model is not None and not errors:
            new = cfgmod.to_dict(model)
            base = self._base(disk)
            if base is not None:
                ignored = [w.split(UNKNOWN, 1)[0] for w in warnings if UNKNOWN in w]
                changed = [p for p in changed_paths(base, new)
                           if not any(p == u or p.startswith((u + ".", u + "[")) for u in ignored)]
                live = [p for p in changed if is_live(p)]
                restart = [p for p in changed if not is_live(p)]
        return {"ok": not errors, "errors": self._scrub(errors, secrets), "warnings": self._scrub(warnings, secrets),
                "notes": notes, "live": live, "restart": restart, "unchanged": text == disk}

    def _base(self, disk):
        if self.running is not None:
            return self.running()
        try:
            return cfgmod.to_dict(cfgmod.validate(cfgmod.parse_yaml(disk, self.path))[0])
        except cfgmod.ConfigError:
            return None

    def save(self, text, base_hash):
        _size_ok(text)
        with self._lock:
            disk = self._disk()
            if base_hash != digest(disk):
                raise EditorError("config.yaml changed on disk since you opened it. Reload it (copy your edits "
                                  "first), then save again.", 409)
            ok, why = self.writable()
            if not ok:
                raise EditorError(f"not saved: {why}", 403)
            text = self._unmask(text, disk)
            result = self._check(text, disk)
            if not result["ok"]:
                return dict(result, saved=False)
            if result["unchanged"]:
                return dict(result, saved=False, hash=digest(disk))
            self._write(text)
        self.log(f"[config] saved from the web UI: {os.path.basename(self.path)} ({len(text.encode())} bytes; "
                 f"previous kept as {os.path.basename(self.path)}.bak)")
        return dict(result, saved=True, hash=digest(text))

    def _write(self, text):
        folder = os.path.dirname(os.path.abspath(self.path))
        fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            if os.path.exists(self.path):
                os.chmod(tmp, os.stat(self.path).st_mode & 0o777)
                with open(self.path, "rb") as src, open(self.path + ".bak", "wb") as bak:
                    bak.write(src.read())
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise


def _source_pass(text):
    """republish.source_pass as YAML parses it (a string), or None."""
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    rep = raw.get("republish") if isinstance(raw, dict) else None
    value = rep.get("source_pass") if isinstance(rep, dict) else None
    return None if value is None or isinstance(value, (dict, list)) else str(value)


def _size_ok(text):
    if not isinstance(text, str):
        raise EditorError("text must be a string", 400)
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise EditorError(f"config.yaml text is larger than {MAX_BYTES // 1024} KiB", 413)
