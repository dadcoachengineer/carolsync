"""
Access control for the status server and web UI.

CAROLSYNC_TOKEN (environment, 16 characters or more) turns authentication on; without it, the token
file the setup wizard writes next to config.yaml (load_token). Then every route except /healthz and
/login needs one of:

  Authorization: Bearer <token>    scripts, curl, Prometheus
  the carolsync_session cookie     browsers; set by POST /login. It holds HMAC-SHA256(token), not
                                   the token, and is HttpOnly and SameSite=Strict, so other sites
                                   cannot read it or send it. Changing the token signs everyone out.

Failed logins: 5 per minute per client address, then 429 for the rest of that minute.

Without a token the server may only listen on localhost (bind_policy), and every request must carry
a localhost Host header. A web page open in your browser therefore cannot reach it, not even through
DNS rebinding.

The page's static files under /ui/ (the same code as this public repo) load without a token, so the
login page can use them; the localhost rule above still applies to them.

Always: a request that can change something (anything but GET, HEAD, OPTIONS) that carries an Origin
header must come from the same origin, and one to /api/ must be Content-Type: application/json, which
another site cannot send without a CORS preflight that this server never grants.

/healthz is always open: it says only healthy or not, and Docker's healthcheck calls it without
credentials.

Paired devices (pairing.py) send their own token as a Bearer token; it reaches only
pairing.DEVICE_ROUTES. /api/pair/request and /api/pair/poll are open: pairing.py limits them.
"""
import collections
import hashlib
import hmac
import html
import json
import os
import secrets
import threading
import time
import urllib.parse

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

MIN_TOKEN = 16
COOKIE = "carolsync_session"
COOKIE_MAX_AGE = 30 * 24 * 3600
LOOPBACK = ("127.0.0.1", "localhost", "::1")
OPEN = ("/healthz", "/login")
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
MAX_FAILURES, WINDOW_S = 5, 60.0
LOGIN_MAX_BYTES = 4096                              # a token is at most a few hundred bytes


class TooLarge(Exception):
    """a request body over its cap."""


async def read_capped(request, cap):
    """the request body, or TooLarge past cap bytes. Checks Content-Length first, then counts while
    reading, so a chunked body without a length cannot grow without bound either."""
    try:
        if int(request.headers.get("content-length") or 0) > cap:
            raise TooLarge()
    except ValueError:
        pass                                        # a bad header: the count below still applies
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > cap:
            raise TooLarge()
    return bytes(body)


def is_json(request):
    """True for Content-Type application/json, with or without parameters (charset=...)."""
    media = request.headers.get("content-type", "").split(";", 1)[0]
    return media.strip().lower() == "application/json"


def token_from_env(env):
    t = (env.get("CAROLSYNC_TOKEN") or "").strip()
    return t or None


def token_path(config_path):
    """the token file the setup wizard writes: "token" in the folder that holds config.yaml."""
    return os.path.join(os.path.dirname(os.path.abspath(config_path)), "token")


def load_token(env, config_path):
    """CAROLSYNC_TOKEN from the environment; else the token file next to config.yaml; else None."""
    t = token_from_env(env)
    if t:
        return t
    try:
        with open(token_path(config_path)) as fh:
            t = fh.read().strip()
    except OSError:
        return None
    return t or None


def save_token(config_path, token):
    """write the token file, readable by its owner only, in one step."""
    path = token_path(config_path)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)                         # a leftover temp file keeps its old mode otherwise
        with os.fdopen(fd, "w") as fh:
            fh.write(token + "\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


SETUP_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"      # no 0/O, 1/I/L: easy to read off a screen


def new_setup_code():
    """a one-time code for first-run setup, about 99 bits: XXXX-XXXX-XXXX-XXXX-XXXX. The wizard keeps it
    as the access token, so the browser stays signed in after setup."""
    raw = "".join(secrets.choice(SETUP_ALPHABET) for _ in range(20))
    return "-".join(raw[i:i + 4] for i in range(0, 20, 4))


def bind_policy(host, token):
    """(ok, reason). Refuses a short token, and any non-localhost bind without a token."""
    if token is not None and len(token) < MIN_TOKEN:
        return False, (f"CAROLSYNC_TOKEN is shorter than {MIN_TOKEN} characters; "
                       "generate one with `openssl rand -hex 24`")
    if host not in LOOPBACK and not token:
        return False, (f"refusing to listen on {host} without CAROLSYNC_TOKEN; set it in .env, or set "
                       "server.host to 127.0.0.1")
    return True, None


def session_value(token):
    return hmac.new(token.encode(), b"carolsync-session-v1", hashlib.sha256).hexdigest()


def host_name(host_header):
    """'127.0.0.1:8020' -> '127.0.0.1', '[::1]:8020' -> '::1', 'Example.com' -> 'example.com'."""
    h = (host_header or "").strip().lower()
    if h.startswith("["):
        return h[1:h.find("]")] if "]" in h else h
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


class Guard:
    def __init__(self, token=None, clock=time.monotonic, device=None, device_routes=(), open_paths=()):
        """device: optional callable(token) -> True for a paired device's token, which then reaches only
        device_routes ((method, path) pairs). open_paths: more paths that need no credentials."""
        self.token = token
        self.session = session_value(token) if token else None
        self.clock = clock
        self.device, self.device_routes = device, tuple(device_routes)
        self.open_paths = OPEN + tuple(open_paths)
        self._failures = collections.defaultdict(collections.deque)
        self._lock = threading.Lock()

    # ---- request checks ----
    def authenticated(self, request):
        if not self.token:
            return True
        auth = request.headers.get("authorization", "")
        bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else None
        if bearer is not None and hmac.compare_digest(bearer.encode(), self.token.encode()):
            return True
        if bearer and self.device is not None and (request.method, request.url.path) in self.device_routes \
                and self.device(bearer):
            return True
        cookie = request.cookies.get(COOKIE, "")
        return bool(cookie) and hmac.compare_digest(cookie.encode(), self.session.encode())

    def reject(self, request):
        """a Response refusing the request, or None to let it through."""
        path = request.url.path
        if path == "/healthz":
            return None
        if not self.token and host_name(request.headers.get("host")) not in LOOPBACK:
            return JSONResponse({"error": "this server only answers to localhost"}, status_code=403)
        if request.method not in SAFE_METHODS:
            origin = request.headers.get("origin")
            if origin is not None and urllib.parse.urlsplit(origin).netloc.lower() != \
                    (request.headers.get("host") or "").lower():
                return JSONResponse({"error": "cross-origin request refused"}, status_code=403)
            if path.startswith("/api/") and not is_json(request):
                return JSONResponse({"error": "send Content-Type: application/json"}, status_code=415)
        if path in self.open_paths or path.startswith("/ui/") or self.authenticated(request):
            return None
        if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
            return RedirectResponse("/login", status_code=303)
        return JSONResponse({"error": "authentication required"}, status_code=401,
                            headers={"WWW-Authenticate": 'Bearer realm="carolsync"'})

    # ---- login rate limit ----
    def _recent(self, client):
        q, now = self._failures[client], self.clock()
        while q and now - q[0] > WINDOW_S:
            q.popleft()
        return q

    def limited(self, client):
        with self._lock:
            q = self._recent(client)
            return len(q) >= MAX_FAILURES, (WINDOW_S - (self.clock() - q[0])) if q else 0.0

    def failed(self, client):
        with self._lock:
            self._recent(client).append(self.clock())

    def attempt(self, client):
        """(limited, retry_s). Not limited: the attempt is counted as a failure now, in the same lock as
        the check, so concurrent logins cannot all pass the check before any is counted. A success
        then clears the count (succeeded)."""
        with self._lock:
            q = self._recent(client)
            if len(q) >= MAX_FAILURES:
                return True, WINDOW_S - (self.clock() - q[0])
            q.append(self.clock())
            return False, 0.0

    def succeeded(self, client):
        with self._lock:
            self._failures.pop(client, None)

    def prune(self):
        """drop clients with no failure left in the window, so the table cannot only grow."""
        with self._lock:
            for client in [c for c in self._failures if not self._recent(c)]:
                del self._failures[client]


async def submitted_token(request):
    """the token from a JSON body {"token": ...} or a form post token=... TooLarge past LOGIN_MAX_BYTES."""
    body = await read_capped(request, LOGIN_MAX_BYTES)
    if is_json(request):
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            return None
        t = data.get("token") if isinstance(data, dict) else None
        return t if isinstance(t, str) else None
    vals = urllib.parse.parse_qs(body.decode(errors="replace")).get("token")
    return vals[0] if vals else None


def install(app, guard):
    """the guard middleware plus /login and /logout."""

    @app.middleware("http")
    async def _guard(request, call_next):
        refused = guard.reject(request)
        return refused if refused is not None else await call_next(request)

    @app.get("/login", response_class=HTMLResponse)
    def login_page(error: str = ""):
        label = getattr(guard, "label", None) or LOGIN_LABEL
        return HTMLResponse(LOGIN_PAGE.replace("{label}", html.escape(label))
                            .replace("{error}", html.escape(error[:100])))

    @app.post("/login")
    async def login(request: Request):
        form = not is_json(request)
        if not guard.token:
            return JSONResponse({"error": "authentication is off (no CAROLSYNC_TOKEN)"}, status_code=400)
        client = request.client.host if request.client else "?"
        guard.prune()
        limited, retry = guard.attempt(client)            # counted before the body is read (an await)
        if limited:
            return JSONResponse({"error": "too many failed logins; wait a minute"}, status_code=429,
                                headers={"Retry-After": str(max(1, int(retry) + 1))})
        try:
            token = await submitted_token(request)
        except TooLarge:
            return JSONResponse({"error": "request too large"}, status_code=413)
        if not token or not hmac.compare_digest(token.encode(), guard.token.encode()):
            if form:
                return RedirectResponse("/login?error=That+code+is+not+right", status_code=303)
            return JSONResponse({"error": "wrong token"}, status_code=401)
        guard.succeeded(client)
        resp = RedirectResponse("/", status_code=303) if form else Response(status_code=204)
        resp.set_cookie(COOKIE, guard.session, max_age=COOKIE_MAX_AGE, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https", path="/")
        return resp

    @app.post("/logout")
    def logout(request: Request):
        form = not is_json(request)
        resp = RedirectResponse("/login", status_code=303) if form else Response(status_code=204)
        resp.delete_cookie(COOKIE, path="/")
        return resp


LOGIN_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>CarolSync: sign in</title>
<link rel="icon" href="/ui/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="/ui/app.css"></head>
<body class="login"><form method="post" action="/login">
 <h1>CarolSync</h1>
 <p class="err">{error}</p>
 <label for="token">{label}</label>
 <input id="token" name="token" type="password" autocomplete="current-password" autofocus required>
 <button type="submit">Sign in</button>
</form><script src="/ui/login.js"></script></body></html>
"""
LOGIN_LABEL = "Access code (CAROLSYNC_TOKEN in .env, or config/token)"
SETUP_LABEL = "Setup code (CarolSync prints it in its log)"
