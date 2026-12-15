"""
Sidecar logging. Messages carry a [tag] prefix: [run] [config] [engine] [fpp] [icy] [gate] [face] [stats]
[http]. uvicorn's own warnings and errors arrive under [http]; its access log is off.

  LOG_FORMAT=human (default)  "HH:MM:SS [tag] message", exactly as 0.1.0 printed it
  LOG_FORMAT=json             one JSON object per line on stderr:
                              {"ts": ISO 8601 local time, "level", "tag", "msg"}
                              [stats] lines add their numbers as fields (hit_pct, updates, write_ms_p95, ...)
                              ffmpeg's own stderr and uncaught tracebacks are wrapped too, so every
                              line parses.

tail keeps the last TAIL_LINES records for the web UI's log tail, with secrets (redact()) replaced
by ******** first. It sees every record that goes through log(), uvicorn's [http] records, and
ffmpeg's lines (spawn()).

Secrets registered with redact() are also masked in ffmpeg's own output, which prints the Icecast
URL with its source password when it cannot connect (human: the raw line, masked; json: wrapped).

log(msg) keeps the plain call style the modules use (engine, fpp and icy take any one-argument
callable, so tests can pass list.append). The level comes from the caller when given, otherwise
from LEVELS below, otherwise info.
"""
import collections
import datetime
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse

FORMATS = ("human", "json")

# (tag, phrase in the message) -> level, for messages from modules that only take log(msg)
LEVELS = (
    ("engine", "analyze error", "error"),
    ("engine", "unavailable", "warning"),
    ("engine", "behind by", "warning"),
    ("engine", "too slow", "warning"),
    ("fpp", "write ", "warning"),
    ("fpp", "FPP has", "warning"),
    ("icy", "upstream error", "warning"),
    ("icy", "on_title", "error"),
    ("icy", "pipe closed", "warning"),
)

_TAG = re.compile(r"^\[(\w+)\]\s?(.*)$", re.S)
_RESERVED = ("ts", "level", "tag", "msg")
_logger = logging.getLogger("carolsync")
_logger.propagate = False
_logger.setLevel(logging.INFO)
_handler = None
_format = "human"
TAIL_LINES = 500
MASK = "********"


def split_tag(m):
    """'[icy] connected' -> ('icy', 'connected'); untagged -> (None, m)."""
    t = _TAG.match(m)
    return (t.group(1), t.group(2)) if t else (None, m)


def level_of(m):
    tag, body = split_tag(m)
    for t, phrase, level in LEVELS:
        if t == tag and phrase in body:
            return level
    return "info"


class HumanFormatter(logging.Formatter):
    def format(self, record):
        return time.strftime("%H:%M:%S ", time.localtime(record.created)) + record.getMessage()


class JsonFormatter(logging.Formatter):
    def format(self, record):
        tag, body = split_tag(record.getMessage())
        out = {"ts": datetime.datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="milliseconds"),
               "level": record.levelname.lower(), "tag": getattr(record, "tag", None) or tag, "msg": body}
        for k, v in (getattr(record, "fields", None) or {}).items():
            if k not in _RESERVED:
                out[k] = v
        if record.exc_info:
            out["exc"] = "".join(traceback.format_exception(*record.exc_info)).rstrip()
        return json.dumps(out, ensure_ascii=False, default=str)


class Tail(logging.Handler):
    """the last `size` records as dicts {seq, ts, level, tag, msg[, exc]}, secrets masked. Thread safe."""

    def __init__(self, size=TAIL_LINES):
        super().__init__()
        self.lines = collections.deque(maxlen=size)
        self.seq = 0
        self.secrets = set()
        self._tail_lock = threading.Lock()

    def redact(self, *values):
        """mask these values (and their URL-encoded form) in lines from now on. Ignores short or empty ones."""
        with self._tail_lock:
            for v in values:
                v = "" if v is None else str(v)
                if len(v) >= 4:
                    self.secrets.add(v)
                    self.secrets.add(urllib.parse.quote(v, safe=""))

    def mask(self, s):
        with self._tail_lock:
            secrets = sorted(self.secrets, key=len, reverse=True)
        for v in secrets:
            s = s.replace(v, MASK)
        return s

    def emit(self, record):
        try:
            m = record.getMessage()
            hint = getattr(record, "tail_tag", None)
            if hint and not m.startswith(f"[{hint}] "):
                m = f"[{hint}] {m}"
            tag, body = split_tag(m)
            exc = "".join(traceback.format_exception(*record.exc_info)).rstrip() if record.exc_info else None
            body, exc = self.mask(body), self.mask(exc) if exc else None
            with self._tail_lock:
                self.seq += 1
                entry = {"seq": self.seq, "ts": round(record.created, 3), "level": record.levelname.lower(),
                         "tag": tag, "msg": body}
                if exc:
                    entry["exc"] = exc
                self.lines.append(entry)
        except Exception:                             # logging must never take the caller down
            self.handleError(record)

    def since(self, seq=0, limit=None):
        """lines with a sequence number above seq (the newest `limit` of them)."""
        with self._tail_lock:
            out = [e for e in self.lines if e["seq"] > seq]
        return out[-limit:] if limit else out


class _TailTag(logging.Filter):
    """marks uvicorn records for the tail without touching the record the stream handler formats."""

    def filter(self, record):
        record.tail_tag = "http"
        return True


tail = Tail()


def redact(*values):
    tail.redact(*values)


class _TagRecords(logging.Filter):
    """prefix records from other libraries (uvicorn) with our [tag]."""

    def __init__(self, tag):
        super().__init__()
        self.tag = tag

    def filter(self, record):
        record.msg, record.args = f"[{self.tag}] {record.getMessage()}", None
        return True


class _Stderr:
    """whatever sys.stderr is at write time, as 0.1.0's sys.stderr.write did (pytest swaps it)."""

    def write(self, s):
        sys.stderr.write(s)

    def flush(self):
        sys.stderr.flush()


def setup(env=None, stream=None):
    """configure from LOG_FORMAT (env defaults to os.environ). Returns the format in use."""
    global _handler, _format
    env = os.environ if env is None else env
    want = (env.get("LOG_FORMAT") or "human").strip().lower()
    bad = want not in FORMATS
    _format = "human" if bad else want
    if _handler is not None:
        _logger.removeHandler(_handler)
    if tail not in _logger.handlers:
        _logger.addHandler(tail)
    redact(env.get("ICECAST_SOURCE_PASSWORD"), env.get("ICECAST_ADMIN_PASSWORD"), env.get("CAROLSYNC_TOKEN"))
    fmt = JsonFormatter() if _format == "json" else HumanFormatter()
    _handler = logging.StreamHandler(stream or _Stderr())
    _handler.setFormatter(fmt)
    _logger.addHandler(_handler)
    uv = logging.getLogger("uvicorn")                 # the status server: warnings and errors only
    for h in [h for h in uv.handlers if getattr(h, "carolsync", False)]:
        uv.removeHandler(h)
    uh = logging.StreamHandler(stream or _Stderr())
    uh.setFormatter(fmt)
    uh.addFilter(_TagRecords("http"))
    uh.carolsync = True
    uv.addHandler(uh)
    if not any(isinstance(h, Tail) for h in uv.handlers):
        uv.addFilter(_TailTag())
        uv.addHandler(tail)
    uv.propagate = False
    uv.setLevel(logging.WARNING)
    if _format == "json":
        sys.excepthook = _excepthook
        threading.excepthook = lambda a: _excepthook(a.exc_type, a.exc_value, a.exc_traceback,
                                                     getattr(a.thread, "name", None))
    else:
        sys.excepthook, threading.excepthook = sys.__excepthook__, threading.__excepthook__
    if bad:
        log(f"[run] LOG_FORMAT={want!r} is not one of {', '.join(FORMATS)}; using human", level="warning")
    return _format


def log(m, level=None, fields=None):
    if _handler is None:
        setup()
    _logger.log(getattr(logging, (level or level_of(m)).upper()), m, extra={"fields": fields})


def _excepthook(exc_type, exc, tb, thread=None):
    where = f" in thread {thread}" if thread else ""
    _logger.error(f"[run] uncaught {exc_type.__name__}{where}: {exc}", exc_info=(exc_type, exc, tb),
                  extra={"fields": None})


def spawn(args, tag="ffmpeg", on_line=None, **kw):
    """subprocess.Popen with the child's stderr read line by line: written to ours as printed, secrets
    masked (human), or wrapped as warnings under [tag] (json; ffmpeg runs at -loglevel warning, so
    nearly every line is one; _FFMPEG_INFO lists the ones that are only info). Either way each line also reaches the web UI's tail.
    on_line(line) sees each line first; when it returns True the line is the caller's to report, and
    is not written."""
    r, w = os.pipe()
    try:
        p = subprocess.Popen(args, stderr=w, **kw)
    except Exception:
        os.close(r)
        raise
    finally:
        os.close(w)                                    # the child holds its own copy
    threading.Thread(target=_pump, args=(r, tag, on_line), daemon=True).start()
    return p


# ffmpeg lines that say what it assumed, not that anything is wrong: info, not warning (issue #59).
# "detected only with low score": the decoder's short format probe (issue #81) on a stream joined
# mid-frame; the format is still right.
_FFMPEG_INFO = ("Guessed Channel Layout", "detected only with low score")


def _pump(fd, tag, on_line=None):
    json_mode = _format == "json"
    with os.fdopen(fd, "rb") as fh:
        for raw in fh:
            text = raw.decode(errors="replace")
            line = text.rstrip()
            if on_line and line and on_line(line):
                continue
            info = any(m in line for m in _FFMPEG_INFO)
            if json_mode:
                if line:
                    log(f"[{tag}] {tail.mask(line)}", level="info" if info else "warning")
                continue
            sys.stderr.write(tail.mask(text))
            sys.stderr.flush()
            if line:
                tail.handle(logging.LogRecord("ffmpeg", logging.INFO if info else logging.WARNING, __file__, 0,
                                              f"[{tag}] {line}", None, None))
