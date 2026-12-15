"""
Sidecar logging. Messages carry a [tag] prefix: [run] [config] [engine] [fpp] [icy] [gate] [face] [stats]
[http]. uvicorn's own warnings and errors arrive under [http]; its access log is off.

  LOG_FORMAT=human (default)  "HH:MM:SS [tag] message", exactly as 0.1.0 printed it
  LOG_FORMAT=json             one JSON object per line on stderr:
                              {"ts": ISO 8601 local time, "level", "tag", "msg"}
                              [stats] lines add their numbers as fields (hit_pct, updates, write_ms_p95, ...)
                              ffmpeg's own stderr and uncaught tracebacks are wrapped too, so every
                              line parses.

log(msg) keeps the plain call style the modules use (engine, fpp and icy take any one-argument
callable, so tests can pass list.append). The level comes from the caller when given, otherwise
from LEVELS below, otherwise info.
"""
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


def spawn(args, tag="ffmpeg", **kw):
    """subprocess.Popen with the child's stderr on ours (human) or wrapped line by line as
    warnings under [tag] (json; ffmpeg runs at -loglevel warning, so every line is one)."""
    if _format != "json":
        return subprocess.Popen(args, stderr=sys.stderr, **kw)
    r, w = os.pipe()
    try:
        p = subprocess.Popen(args, stderr=w, **kw)
    except Exception:
        os.close(r)
        raise
    finally:
        os.close(w)                                    # the child holds its own copy
    threading.Thread(target=_pump, args=(r, tag), daemon=True).start()
    return p


def _pump(fd, tag):
    with os.fdopen(fd, "rb") as fh:
        for raw in fh:
            line = raw.decode(errors="replace").rstrip()
            if line:
                log(f"[{tag}] {line}", level="warning")
