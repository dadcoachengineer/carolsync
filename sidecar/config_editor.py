"""
config.yaml as text for the web UI's editor: read, check, save.

The editor works on the file's own text, so comments and layout survive. check() runs the same
checks as check.py (config.review) and says which changes apply live and which need a restart.
save() refuses a config with errors, refuses if the file changed on disk since it was read (the
caller sends back the hash it was given), writes atomically (temp file, fsync, rename) and keeps the
previous file as config.yaml.bak. The hot-reload watcher then applies it like any other edit.

Saving needs the config folder writable by the sidecar (uid 10001 in the image; install.sh arranges it);
otherwise the editor only checks (writable() says why). The Icecast source password, if config.yaml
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
from reload import changed_paths, is_live, known_changes

MAX_BYTES = 256 * 1024
SECRET_MASK = '"********"'
_SECRET_LINE = re.compile(r"^(?P<lead>[ \t]*source_pass[ \t]*:[ \t]*)(?P<value>[^#\s][^\n]*?)[ \t]*$", re.M)
MASK_NOTE = "  # hidden by the web UI; leave this line as is to keep the current value"
# a source_pass line still holding the mask, whatever happened to the hint comment after it
_MASKED_LINE = re.compile(r"^(?P<lead>[ \t]*source_pass[ \t]*:[ \t]*)(?:\"\*{8}\"|'\*{8}'|\*{8})(?:[ \t]+#[^\n]*)?[ \t]*$",
                          re.M)
_COMMENTED_SECRET = re.compile(r"^[ \t]*#[ \t]*source_pass[ \t]*:[ \t]*\S", re.M)
STILL_MASKED = ("republish.source_pass: still the editor's mask ******** and there is no password in config.yaml "
                "to put back. Type the password, or delete the line to use ICECAST_SOURCE_PASSWORD from .env")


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
            return False, ("CarolSync can't write its config folder (it is mounted :ro, or not owned by the "
                           "container user, uid 10001). See docs/web-ui.md to enable saving.")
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
        """lines still holding the mask get the value from the file on disk back. Only the mask has to
        stay: the hint comment after it may be edited or deleted."""
        originals = [m.group("value") for m in _SECRET_LINE.finditer(disk)]
        if not originals:
            return text
        it = iter(originals)
        return _MASKED_LINE.sub(lambda m: m.group("lead") + next(it, originals[-1]), text)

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
        hidden = _source_pass(text) in (None, "") or (
            _source_pass(masked) == SECRET_MASK.strip('"')
            and not any(s in masked for s in self._bare(self._secrets(text))))      # e.g. via a YAML anchor
        if not hidden:
            raise EditorError("config.yaml holds the Icecast source password in a form the editor cannot hide. "
                              "Move it to ICECAST_SOURCE_PASSWORD in .env (and delete republish.source_pass) to "
                              "use the editor.", 409)
        if _COMMENTED_SECRET.search(text):
            raise EditorError("config.yaml has a commented-out source_pass line, which may hold an old password "
                              "the editor cannot hide. Delete that line to use the editor.", 409)
        ok, why = self.writable()
        return {"path": self.path, "text": masked, "hash": digest(text), "writable": ok,
                "readonly_reason": why, "masked": masked != text, "max_bytes": MAX_BYTES}

    def check(self, text):
        _size_ok(text)
        _no_aliases(text)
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
        if model is not None and not (self.env.get("ICECAST_SOURCE_PASSWORD") or model.republish.source_pass):
            # the sidecar refuses to load this (config.load), so the editor must not save it
            warnings = [w for w in warnings if not w.startswith("republish.source_pass:")]
            errors = errors + ["republish.source_pass: no Icecast source password. "
                               "Fix: set ICECAST_SOURCE_PASSWORD in .env, or keep source_pass here"]
        if _source_pass(text) == SECRET_MASK.strip('"'):
            errors = errors + [STILL_MASKED]
        live, restart = [], []
        if model is not None and not errors:
            new = cfgmod.to_dict(model)
            base = self._base(disk)
            if base is not None:
                changed = known_changes(changed_paths(base, new), warnings)
                live = [p for p in changed if is_live(p)]
                restart = [p for p in changed if not is_live(p)]
        return {"ok": not errors, "errors": self._scrub(errors, secrets), "warnings": self._scrub(warnings, secrets),
                "notes": self._scrub(notes, secrets), "live": live, "restart": restart, "unchanged": text == disk}

    def _base(self, disk):
        if self.running is not None:
            return self.running()
        try:
            return cfgmod.to_dict(cfgmod.validate(cfgmod.parse_yaml(disk, self.path))[0])
        except cfgmod.ConfigError:
            return None

    def save(self, text, base_hash, source="the web UI"):
        """source: who asked, for the log line."""
        _size_ok(text)
        _no_aliases(text)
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
        self.log(f"[config] saved from {source}: {os.path.basename(self.path)} ({len(text.encode())} bytes; "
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
                mode = os.stat(self.path).st_mode & 0o777
                os.chmod(tmp, mode)
                bak = self.path + ".bak"                     # holds the password too: same permissions
                with open(self.path, "rb") as src, \
                        os.fdopen(os.open(bak, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "wb") as out:
                    out.write(src.read())
                os.chmod(bak, mode)                          # an existing .bak keeps its old mode otherwise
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


def _no_aliases(text):
    """YAML aliases expand on load, exponentially when nested (a few hundred bytes can take minutes), so
    the editor refuses them. Reading the event stream does not expand anything."""
    try:
        aliased = any(isinstance(e, (yaml.AliasEvent,)) or getattr(e, "anchor", None)
                      for e in yaml.parse(text))
    except yaml.YAMLError:
        return                                       # the normal parse reports it, with its line
    if aliased:
        raise EditorError("YAML anchors and aliases (&name, *name) are not supported in the web editor. "
                          "Write the values out in full.", 422)


def _size_ok(text):
    if not isinstance(text, str):
        raise EditorError("text must be a string", 400)
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise EditorError(f"config.yaml text is larger than {MAX_BYTES // 1024} KiB", 413)
