"""
The running face_offset_ms, shared by hot reload (config.yaml) and the web UI's sync slider.

The last change wins. A change from the web UI applies at once and holds until config.yaml's
face_offset_ms is edited or the sidecar restarts. save() writes the running value into config.yaml (the
Sync card's Save), so a restart keeps it; state() reports both values so the page can show they differ.
The reload that save() itself causes leaves the running offset alone (own_save), so a nudge made in
the moment before the watcher notices the file is not undone.

Wraps the main loop's sync dict ({"face_offset": seconds, "delay_ms": ms}), which the loop reads for
every frame it queues, so a change applies to frames queued from then on.
"""
import math
import threading

MAX_OFFSET_MS = 10000
FIELD = "sync.face_offset_ms"


def _touched(paths, key=FIELD):
    return any(p == key or key.startswith(p + ".") for p in paths)


class SyncControl:
    def __init__(self, sync, config_ms, separator_latency_s=0.0, log=None):
        self.sync = sync
        self.config_ms = int(round(config_ms))
        self.need_s = separator_latency_s
        self.source = "config"
        self.log = log or (lambda m, **k: None)
        self._lock = threading.Lock()
        self._saved = None                            # the value save() wrote, until the reload it causes

    def running_ms(self):
        return int(round(self.sync["face_offset"] * 1000))

    def budget_ok(self, ms):
        return (self.sync["delay_ms"] + ms) / 1000.0 > self.need_s

    def state(self):
        with self._lock:
            ms = self.running_ms()
            return {"face_offset_ms": ms, "config_face_offset_ms": self.config_ms, "source": self.source,
                    "delay_ms": self.sync["delay_ms"], "separator_latency_ms": int(round(self.need_s * 1000)),
                    "budget_ok": self.budget_ok(ms), "min_ms": 0, "max_ms": MAX_OFFSET_MS}

    def note_config(self, new, paths):
        """after hot reload applied a validated config.yaml (apply_live already set the dict, unless
        own_save said to leave it)."""
        with self._lock:
            self._saved = None
            if _touched(paths):
                self.config_ms = int(round(new["sync"]["face_offset_ms"]))
                self.source = "config" if self.running_ms() == self.config_ms else "web"

    def own_save(self, new, paths):
        """True when this reload is the one save() caused: config.yaml's offset is the value it wrote.
        The caller then leaves the running offset as it is."""
        with self._lock:
            return self._saved is not None and _touched(paths) and \
                int(round(new["sync"]["face_offset_ms"])) == self._saved

    def save(self, write):
        """write the running offset into config.yaml with write(ms), which raises (with a message for
        the user) if it can't. Returns the new state."""
        ms = self.running_ms()
        write(ms)
        with self._lock:
            self.config_ms = self._saved = ms
            self.source = "config" if self.running_ms() == ms else "web"
        self.log(f"[sync] face_offset_ms {ms} saved to config.yaml; a restart keeps it")
        return self.state()

    def from_web(self, value, source="the web UI"):
        """set the running offset from the web UI. ValueError (shown to the user) if out of range."""
        if isinstance(value, bool) or not isinstance(value, (int, float)) or \
                (isinstance(value, float) and not math.isfinite(value)):
            raise ValueError("face_offset_ms must be a number of milliseconds")
        ms = value if isinstance(value, int) else int(round(value))      # ints of any size: no float overflow
        if not 0 <= ms <= MAX_OFFSET_MS:
            raise ValueError(f"face_offset_ms must be between 0 and {MAX_OFFSET_MS}")
        with self._lock:
            old = self.running_ms()
            self.sync["face_offset"] = ms / 1000.0
            config_ms = self.config_ms
            self.source = "config" if ms == config_ms else "web"      # set back to the file's value
        self.log(f"[sync] face_offset_ms {old} -> {ms} from {source} (config.yaml says {config_ms}; "
                 "a restart goes back to it)")
        if not self.budget_ok(ms):
            self.log("[sync] WARNING: delay_ms + face_offset_ms is below separator latency; faces will lag. "
                     "Raise delay_ms.", level="warning")
        return self.state()
