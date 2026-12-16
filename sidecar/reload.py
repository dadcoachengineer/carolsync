"""
Hot reload of config.yaml.

ConfigWatcher polls the file's modification time (no extra dependency, and it works through Docker
bind mounts). On a change it validates the whole file with the B1 schema and face map checks:

  invalid       every error is logged and the running config stays as it was
  valid         changed keys are split by LIVE:
                  live keys     handed to apply(new_cfg, paths); the pipeline switches over
                  other keys    logged as "restart required"; the pipeline keeps the old values

The watcher's idea of the running config only takes the live changes, so a pending restart-only
change is reported again with the next edit until the sidecar restarts.
"""
import os
import time

import config as cfgmod

LIVE = ("sync.face_offset_ms", "director", "faces.colors", "analysis.visemes")
UNKNOWN = ": unknown key, ignored"                  # config._unknown_keys; ignored keys need no apply


def known_changes(paths, warnings):
    """paths minus the unknown keys named in the config warnings: those are ignored, so a change to
    one needs neither a live apply nor a restart."""
    ignored = [w.split(UNKNOWN, 1)[0] for w in warnings if UNKNOWN in w]
    return [p for p in paths if not any(p == u or p.startswith((u + ".", u + "[")) for u in ignored)]


def changed_paths(old, new, prefix=""):
    """dotted paths whose values differ. Mappings are walked; anything else (lists included) is a leaf."""
    out = []
    for k in sorted(set(old) | set(new), key=str):
        p = f"{prefix}.{k}" if prefix else str(k)
        a, b = old.get(k), new.get(k)
        if isinstance(a, dict) and isinstance(b, dict):
            out += changed_paths(a, b, p)
        elif a != b:
            out.append(p)
    return out


def is_live(path):
    return any(path == p or path.startswith(p + ".") for p in LIVE)


def merge_live(old, new, paths):
    """old with only the given live paths taken from new."""
    out = _copy(old)
    for p in paths:
        keys = p.split(".")
        src, dst = new, out
        for k in keys[:-1]:
            src = src[k]
            dst = dst.setdefault(k, {})
        if keys[-1] in src:
            dst[keys[-1]] = _copy(src[keys[-1]])
        else:
            dst.pop(keys[-1], None)
    return out


def _copy(v):
    if isinstance(v, dict):
        return {k: _copy(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_copy(x) for x in v]
    return v


def _get(d, path):
    for k in path.split("."):
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def signature(path):
    """(mtime_ns, size, inode), or None if the file is briefly missing (an editor's rename on save)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size, st.st_ino


class ConfigWatcher:
    def __init__(self, path, running, apply, log, poll_s=2.0, settle_s=0.25, env=None, sig=None):
        """running: the config dict the pipeline started with. apply(new_cfg, live_paths) -> the paths
        it changed, for the log, or None for all of them.
        sig: signature(path) taken when `running` was loaded, so an edit made while the pipeline was
        starting up is still noticed."""
        self.path, self.running, self.apply, self.log = path, running, apply, log
        self.poll_s, self.settle_s = poll_s, settle_s
        self.env = os.environ if env is None else env
        self.sig = sig if sig is not None else signature(path)
        self.reloads = self.rejected = 0

    def _stat(self):
        return signature(self.path)

    def run(self, stop):
        while not stop.wait(self.poll_s):
            self.poll(stop)

    def poll(self, stop=None):
        sig = self._stat()
        if sig is None or sig == self.sig:
            return False
        while True:                                 # let an editor finish writing
            time.sleep(self.settle_s)
            again = self._stat()
            if again == sig or (stop is not None and stop.is_set()):
                break
            sig = again
        self.sig = sig
        self.reload()
        return True

    def reload(self):
        try:
            loaded = cfgmod.load(self.path, env=self.env)
        except cfgmod.ConfigError as e:
            self.rejected += 1
            for w in e.warnings:
                self.log(f"[config] warning: {w}", level="warning")
            for m in e.errors:
                self.log(f"[config] reload rejected: {m}", level="error")
            self.log(f"[config] {self.path}: edit not applied ({len(e.errors)} error(s)); still running the "
                     "previous config", level="error")
            return
        for w in loaded.warnings:
            self.log(f"[config] warning: {w}", level="warning")
        new = loaded.cfg
        changed = known_changes(changed_paths(self.running, new), loaded.warnings)
        live = [p for p in changed if is_live(p)]
        restart = [p for p in changed if not is_live(p)]
        if restart:
            self.log(f"[config] restart required to apply: {', '.join(restart)} (running on the old values)",
                     level="warning")
        if not live:
            if not changed:
                self.log("[config] reloaded: no changes")
            return
        try:
            applied = self.apply(new, live)
        except Exception as e:                      # a failed apply must not take the pipeline down
            self.log(f"[config] live apply failed ({type(e).__name__}: {e}); still running the previous "
                     "config", level="error")
            return
        self.reloads += 1
        logged = live if applied is None else [p for p in live if p in applied]
        shown = [f"{p} {_get(self.running, p)!r} -> {_get(new, p)!r}" for p in logged[:6]]
        more = f" and {len(logged) - 6} more" if len(logged) > 6 else ""
        if logged:                                  # Save's own reload changes nothing that runs
            self.log(f"[config] applied live: {'; '.join(shown)}{more}")
        self.running = merge_live(self.running, new, live)
