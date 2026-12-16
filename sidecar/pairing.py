"""
Pairing: another app (the FPP plugin) asks to connect, you allow it in the CarolSync web UI, and it gets
its own device token.

  1. the app     POST /api/pair/request {"name"}         -> {"id", "poll", "code", "expires_s"}   (open)
  2. the app shows a 4-digit code; you type it into CarolSync's web page and click Allow (or Deny).
                 CarolSync never shows the code, so only the app on your screen can be allowed.
                 POST /api/pair/decide {"id", "allow", "code"}                                  (signed in)
  3. the app     POST /api/pair/poll {"id", "poll"}      -> {"status": "waiting" | "allowed" | "denied" |
                 "expired"}, plus "token" once, on the first poll after Allow                    (open)

Only the app that made the request holds its poll secret, so only it can collect the token, and only
after someone signed in to CarolSync allowed it with the code it showed. MAX_CODE_TRIES wrong codes
deny the request. Requests expire after REQUEST_TTL_S (Allow restarts that, so the app has time to
collect its key); at most MAX_PENDING wait at once, one per client address (a new request replaces
the old one), and one address may ask REQUESTS_PER_MIN times a minute.

Device tokens are kept as SHA-256 hashes in devices.json next to config.yaml (mode 0600). A device
token reaches only DEVICE_ROUTES (status, faces, sync, and saving the sync offset to config.yaml):
never the config editor, the log or pairing.
Remove a device in the web UI to revoke its token.
"""
import collections
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time

REQUEST_TTL_S = 300
MAX_PENDING = 3
REQUESTS_PER_MIN = 5
MAX_DEVICES = 20
MAX_CODE_TRIES = 3
NAME_MAX = 60
DEVICE_ROUTES = (("GET", "/status"), ("GET", "/metrics"), ("GET", "/api/faces"), ("GET", "/api/faces/layout"),
                 ("GET", "/api/sync"), ("PUT", "/api/sync"), ("POST", "/api/sync/save"))
_UNSAFE = re.compile(r"[^\w .,:()'@/+-]", re.UNICODE)


class PairingError(Exception):
    """a problem to show, in plain words, with its HTTP status."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def clean_name(name):
    """a short, printable label for the request: what the app calls itself."""
    if not isinstance(name, str):
        return "Unnamed app"
    name = _UNSAFE.sub("", " ".join(name.split()))[:NAME_MAX].strip()
    return name or "Unnamed app"


class Pairing:
    def __init__(self, config_path, clock=time.monotonic, wall=time.time, log=None):
        self.path = os.path.join(os.path.dirname(os.path.abspath(config_path)), "devices.json")
        self.clock, self.wall = clock, wall
        self.log = log or (lambda m, **_: None)
        self._lock = threading.Lock()
        self._pending = {}                              # id -> request
        self._asks = collections.defaultdict(collections.deque)
        self._devices = self._load()

    # ---- the device list ----
    def _load(self):
        try:
            with open(self.path) as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return []
        out = []
        for d in data if isinstance(data, list) else []:
            if isinstance(d, dict) and all(isinstance(d.get(k), str) for k in ("id", "name", "hash")):
                out.append({"id": d["id"], "name": d["name"], "hash": d["hash"],
                            "created": d.get("created") if isinstance(d.get("created"), (int, float)) else None})
        return out

    def _save(self, devices):
        tmp = f"{self.path}.{os.getpid()}.tmp"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w") as fh:
                json.dump(devices, fh, indent=1)
            os.replace(tmp, self.path)
        except OSError as e:
            raise PairingError(f"CarolSync can't save connections in its config folder ({e.strerror or e}). "
                               "See docs/web-ui.md on letting it save, or use the access code in the app "
                               "instead.", status=500)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def devices(self):
        with self._lock:
            return [{"id": d["id"], "name": d["name"], "created": d["created"]} for d in self._devices]

    def remove(self, device_id):
        with self._lock:
            keep = [d for d in self._devices if d["id"] != device_id]
            if len(keep) == len(self._devices):
                raise PairingError("No such connection.", status=404)
            self._save(keep)
            gone = [d["name"] for d in self._devices if d["id"] == device_id]
            self._devices = keep
            self.log(f"[pair] removed {gone[0]!r}")

    def check(self, token):
        """True when token belongs to a paired device."""
        return self.name_of(token) is not None

    def name_of(self, token):
        """the paired device's name for token, or None, so the log can say which app made a change."""
        if not isinstance(token, str) or not token:
            return None
        h = _digest(token)
        with self._lock:
            devices = [(d["hash"], d["name"]) for d in self._devices]
        found = None
        for x, name in devices:                         # no early exit: same time for any token
            if hmac.compare_digest(h, x):
                found = name
        return found

    # ---- requests ----
    def _expire(self):
        now = self.clock()
        for rid in [r for r, q in self._pending.items() if now - q["at"] > REQUEST_TTL_S]:
            del self._pending[rid]

    def request(self, name, client):
        with self._lock:
            self._expire()
            now = self.clock()
            for c in list(self._asks):                    # forget old asks, and clients with none left
                q = self._asks[c]
                while q and now - q[0] > 60:
                    q.popleft()
                if not q:
                    del self._asks[c]
            asks = self._asks[client]
            if len(asks) >= REQUESTS_PER_MIN:
                raise PairingError("Too many connection requests; wait a minute.", status=429)
            for rid in [r for r, q in self._pending.items() if q["from"] == client and q["status"] == "waiting"]:
                del self._pending[rid]                    # one waiting request per address: the newest
            if sum(q["status"] == "waiting" for q in self._pending.values()) >= MAX_PENDING:
                raise PairingError("CarolSync already has connection requests waiting. Allow or deny them "
                                   "in its web page, or wait a few minutes.", status=429)
            if len(self._devices) >= MAX_DEVICES:
                raise PairingError("CarolSync has too many connections; remove one in its web page.", status=409)
            asks.append(now)
            used = {q["code"] for q in self._pending.values()}
            code = next(c for c in iter(lambda: f"{secrets.randbelow(10000):04d}", None) if c not in used)
            rid, poll = secrets.token_hex(8), secrets.token_urlsafe(24)
            self._pending[rid] = {"id": rid, "poll": poll, "code": code, "name": clean_name(name), "from": client,
                                  "at": now, "status": "waiting", "token": None, "tries": 0}
            self.log(f"[pair] {clean_name(name)!r} from {client} asks to connect")
            return {"id": rid, "poll": poll, "code": code, "expires_s": REQUEST_TTL_S}

    def pending(self):
        """the requests waiting for a decision, for the web UI (never the code or the poll secret)."""
        with self._lock:
            self._expire()
            now = self.clock()
            return [{"id": q["id"], "name": q["name"], "from": q["from"],
                     "expires_s": max(0, int(REQUEST_TTL_S - (now - q["at"])))}
                    for q in self._pending.values() if q["status"] == "waiting"]

    def decide(self, rid, allow, code=None):
        with self._lock:
            self._expire()
            q = self._pending.get(rid)
            if q is None or q["status"] != "waiting":
                raise PairingError("That request has expired or was already answered.", status=404)
            if not allow:
                q["status"] = "denied"
                self.log(f"[pair] denied {q['name']!r} from {q['from']}")
                return {"ok": True}
            if not isinstance(code, str) or not hmac.compare_digest(code.strip().encode(), q["code"].encode()):
                q["tries"] += 1
                if q["tries"] >= MAX_CODE_TRIES:
                    q["status"] = "denied"
                    self.log(f"[pair] denied {q['name']!r} from {q['from']}: wrong code {MAX_CODE_TRIES} times",
                             level="warning")
                    raise PairingError("Wrong code too many times; the request is denied. Press Connect in the "
                                       "app again.", status=403)
                raise PairingError("That isn't the code the app shows. Check it and try again.", status=403)
            if len(self._devices) >= MAX_DEVICES:
                raise PairingError("CarolSync has too many connections; remove one first.", status=409)
            token, device = self._new_device(q["name"])
            q["status"], q["token"], q["at"] = "allowed", token, self.clock()   # time to collect it
            self.log(f"[pair] allowed {q['name']!r} from {q['from']}")
            return {"ok": True, "device": {"id": device["id"], "name": device["name"]}}

    def add(self, name):
        """a key made by someone signed in, for an app that can't ask (Home Assistant): shown once."""
        if not isinstance(name, str) or not _UNSAFE.sub("", name).strip():
            raise PairingError("Give the app a name, like Home Assistant.", status=400)
        name = clean_name(name)
        with self._lock:
            if len(self._devices) >= MAX_DEVICES:
                raise PairingError("CarolSync has too many connections; remove one first.", status=409)
            token, device = self._new_device(name)
            self.log(f"[pair] added a key for {name!r}")
            return {"ok": True, "device": {"id": device["id"], "name": name}, "token": token}

    def _new_device(self, name):
        """(token, device), saved. Call with the lock held."""
        token = secrets.token_urlsafe(32)
        device = {"id": secrets.token_hex(6), "name": name, "hash": _digest(token), "created": int(self.wall())}
        self._save(self._devices + [device])
        self._devices = self._devices + [device]
        return token, device

    def poll(self, rid, secret):
        with self._lock:
            self._expire()
            q = self._pending.get(rid) if isinstance(rid, str) else None
            if q is None or not isinstance(secret, str) or not hmac.compare_digest(secret.encode(), q["poll"].encode()):
                return {"status": "expired"}
            if q["status"] == "allowed":
                del self._pending[rid]                    # the token is handed over once
                return {"status": "allowed", "token": q["token"]}
            if q["status"] == "denied":
                del self._pending[rid]
                return {"status": "denied"}
            return {"status": "waiting", "code": q["code"]}
