"""
Pairing: another app (the FPP plugin) asks to connect, you allow it in the CarolSync web UI, and it gets
its own device token.

  1. the app     POST /api/pair/request {"name"}         -> {"id", "poll", "code", "expires_s"}   (open)
  2. both screens show the same 4-digit code; you check it and click Allow (or Deny) in CarolSync
                 POST /api/pair/decide {"id", "allow"}                                          (signed in)
  3. the app     POST /api/pair/poll {"id", "poll"}      -> {"status": "waiting" | "allowed" | "denied" |
                 "expired"}, plus "token" once, on the first poll after Allow                    (open)

Only the app that made the request holds its poll secret, so only it can collect the token, and only
after someone signed in to CarolSync allowed it. Requests expire after REQUEST_TTL_S; at most
MAX_PENDING wait at once, and one client address may ask REQUESTS_PER_MIN times a minute.

Device tokens are kept as SHA-256 hashes in devices.json next to config.yaml (mode 0600). A device
token reaches only DEVICE_ROUTES (status, faces, sync): never the config editor, the log or pairing.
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
NAME_MAX = 60
DEVICE_ROUTES = (("GET", "/status"), ("GET", "/metrics"), ("GET", "/api/faces"), ("GET", "/api/faces/layout"),
                 ("GET", "/api/sync"), ("PUT", "/api/sync"))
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
    def __init__(self, config_path, clock=time.monotonic, wall=time.time):
        self.path = os.path.join(os.path.dirname(os.path.abspath(config_path)), "devices.json")
        self.clock, self.wall = clock, wall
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
            self._devices = keep

    def check(self, token):
        """True when token belongs to a paired device."""
        if not isinstance(token, str) or not token:
            return False
        h = _digest(token)
        with self._lock:
            hashes = [d["hash"] for d in self._devices]
        found = False
        for x in hashes:                                # no early exit: same time for any token
            found |= hmac.compare_digest(h, x)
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
                                  "at": now, "status": "waiting", "token": None}
            return {"id": rid, "poll": poll, "code": code, "expires_s": REQUEST_TTL_S}

    def pending(self):
        """the requests waiting for a decision, for the web UI (never the poll secret)."""
        with self._lock:
            self._expire()
            now = self.clock()
            return [{"id": q["id"], "name": q["name"], "code": q["code"], "from": q["from"],
                     "expires_s": max(0, int(REQUEST_TTL_S - (now - q["at"])))}
                    for q in self._pending.values() if q["status"] == "waiting"]

    def decide(self, rid, allow):
        with self._lock:
            self._expire()
            q = self._pending.get(rid)
            if q is None or q["status"] != "waiting":
                raise PairingError("That request has expired or was already answered.", status=404)
            if not allow:
                q["status"] = "denied"
                return {"ok": True}
            token = secrets.token_urlsafe(32)
            device = {"id": secrets.token_hex(6), "name": q["name"], "hash": _digest(token),
                      "created": int(self.wall())}
            self._save(self._devices + [device])
            self._devices = self._devices + [device]
            q["status"], q["token"] = "allowed", token
            return {"ok": True, "device": {"id": device["id"], "name": device["name"]}}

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
