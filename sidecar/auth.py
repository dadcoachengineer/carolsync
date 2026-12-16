"""
Access control for the status server and web UI.

CAROLSYNC_TOKEN (environment, 16 characters or more) turns authentication on; without it, the token
file the setup wizard writes next to config.yaml (load_token). Then every route except /healthz and
/login needs one of:

  Authorization: Bearer <token>    scripts, curl, Prometheus (the "access code" on the dashboard)
  the carolsync_session cookie     browsers; set by POST /login. It holds HMAC-SHA256 of the token and
                                   the web password's hash, not either one, and is HttpOnly and
                                   SameSite=Strict, so other sites cannot read it or send it. Changing
                                   the token or the password signs everyone out.

Browsers sign in with the web password (Passwords: an scrypt hash in web_password next to
config.yaml). Until one is set, /login asks whoever opens it first to choose one, with no code, the
way Sonarr and Radarr do; CarolSync logs the address it was set from. Deleting web_password makes the
next visit ask again. The token also still signs in (POST /login {"token": ...}).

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
import ipaddress
import hmac
import html
import json
import os
import secrets
import threading
import time
import urllib.parse

from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

MIN_TOKEN = 16
COOKIE = "carolsync_session"
COOKIE_MAX_AGE = 30 * 24 * 3600
LOOPBACK = ("127.0.0.1", "localhost", "::1")
OPEN = ("/healthz", "/login")
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
MAX_FAILURES, WINDOW_S = 5, 60.0
LOGIN_MAX_BYTES = 4096                              # a token or password is at most a few hundred bytes
PASSWORD_FILE = "web_password"
MIN_PASSWORD, MAX_PASSWORD = 8, 256
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1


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


def write_private(path, text):
    """write one line to path, readable by its owner only, in one step."""
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)                         # a leftover temp file keeps its old mode otherwise
        with os.fdopen(fd, "w") as fh:
            fh.write(text + "\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def save_token(config_path, token):
    """write the token file, readable by its owner only, in one step."""
    write_private(token_path(config_path), token)


SETUP_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"      # no 0/O, 1/I/L: easy to read off a screen


def new_setup_code():
    """a new access code, about 99 bits: XXXX-XXXX-XXXX-XXXX-XXXX. First-run setup makes one and saves
    it as the token, so the browser that set the password stays signed in after setup."""
    raw = "".join(secrets.choice(SETUP_ALPHABET) for _ in range(20))
    return "-".join(raw[i:i + 4] for i in range(0, 20, 4))


def password_error(pw):
    """why a new password won't do, or None."""
    if not isinstance(pw, str) or len(pw) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    if len(pw) > MAX_PASSWORD:
        return f"Use at most {MAX_PASSWORD} characters."
    try:
        pw.encode()
    except UnicodeEncodeError:
        return "That password has characters CarolSync can't store. Try another."
    return None


def same(a, b):
    """a == b for two strings, in constant time; False for anything that isn't a storable string."""
    try:
        return isinstance(a, str) and isinstance(b, str) and hmac.compare_digest(a.encode(), b.encode())
    except UnicodeEncodeError:
        return False


LOCAL_SUFFIXES = (".local", ".lan", ".home", ".internal", ".home.arpa", ".localdomain")


def local_host(host_header):
    """True when the page was opened by an IP address, localhost, a one-word name or a local-only
    domain. Choosing the first password needs one: a page on another site can point its own public name
    at this server (DNS rebinding) and reach it through your browser, but it can't use these."""
    h = host_name(host_header)
    if not h:
        return False
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        pass
    return "." not in h.rstrip(".") or h.rstrip(".").endswith(LOCAL_SUFFIXES)


def hash_password(pw, salt=None):
    salt = salt or secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${h.hex()}"


def verify_password(stored, pw):
    """True if pw matches stored (hash_password's format). A malformed stored value matches nothing."""
    try:
        kind, n, r, p, salt, want = stored.split("$")
        if kind != "scrypt":
            return False
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(bytes.fromhex(want)))
    except (ValueError, TypeError, AttributeError):
        return False
    return hmac.compare_digest(got.hex(), want)


class Passwords:
    """the web password: hash_password's line in web_password, next to config.yaml, mode 0600. Read on
    each use (cached by mtime), so deleting the file takes effect without a restart."""

    def __init__(self, config_path):
        self.config_path = config_path
        self.path = os.path.join(os.path.dirname(os.path.abspath(config_path)), PASSWORD_FILE)
        self._lock = threading.Lock()
        self._cache = (None, None)

    def stored(self):
        """the stored hash, or None when no password is set. An unreadable file counts as set (it then
        matches nothing) rather than reopening the create-password page."""
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return None
        except OSError:
            return "unreadable"
        key = (st.st_ino, st.st_mtime_ns, st.st_size)
        if self._cache[0] != key:
            try:
                with open(self.path) as fh:
                    self._cache = (key, fh.read().strip() or "unreadable")
            except OSError:
                return "unreadable"
        return self._cache[1]

    def is_set(self):
        return self.stored() is not None

    def check(self, pw):
        stored = self.stored()
        return bool(stored) and isinstance(pw, str) and verify_password(stored, pw)

    def _write_tmp(self, pw):
        tmp = f"{self.path}.{os.getpid()}.{threading.get_ident()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(hash_password(pw) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return tmp

    def create(self, pw):
        """set the first password, whole or not at all. False if one is already set (someone else got
        there first). OSError if it can't be written."""
        with self._lock:
            tmp = self._write_tmp(pw)
            try:
                os.link(tmp, self.path)                 # fails if the file exists: never two first passwords
                return True
            except FileExistsError:
                return False
            finally:
                os.unlink(tmp)

    def change(self, pw):
        """replace the password, in one step. OSError if it can't be written."""
        with self._lock:
            tmp = self._write_tmp(pw)
            try:
                os.replace(tmp, self.path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)


def bind_policy(host, token):
    """(ok, reason). Refuses a short token, and any non-localhost bind without a token."""
    if token is not None and len(token) < MIN_TOKEN:
        return False, (f"CAROLSYNC_TOKEN is shorter than {MIN_TOKEN} characters; "
                       "generate one with `openssl rand -hex 24`")
    if host not in LOOPBACK and not token:
        return False, (f"refusing to listen on {host} without CAROLSYNC_TOKEN; set it in .env, or set "
                       "server.host to 127.0.0.1")
    return True, None


def session_value(token, password_hash=None):
    """the session cookie for this token and web password hash (None: no password in use)."""
    return hmac.new(token.encode(), b"carolsync-session-v2|" + (password_hash or "").encode(),
                    hashlib.sha256).hexdigest()


def host_name(host_header):
    """'127.0.0.1:8020' -> '127.0.0.1', '[::1]:8020' -> '::1', 'Example.com' -> 'example.com'."""
    h = (host_header or "").strip().lower()
    if h.startswith("["):
        return h[1:h.find("]")] if "]" in h else h
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


class Guard:
    def __init__(self, token=None, clock=time.monotonic, device=None, device_routes=(), open_paths=(),
                 passwords=None, token_from_env=False, log=None):
        """device: optional callable(token) -> the paired device's name (or True) for its token, which then
        reaches only device_routes ((method, path) pairs); request.state.device holds the name.
        open_paths: more paths that need no credentials.
        passwords: optional Passwords; browsers then sign in with the web password (see the top).
        token_from_env: the token is CAROLSYNC_TOKEN, so the dashboard can't replace it."""
        self.token = token
        self.passwords = passwords if token else None
        self.token_from_env = token_from_env
        self.log = log or (lambda m, **_: None)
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
        if bearer and self.device is not None and (request.method, request.url.path) in self.device_routes:
            who = self.device(bearer)
            if who:
                request.state.device = who if isinstance(who, str) else "a connected app"
                return True
        cookie = request.cookies.get(COOKIE, "")
        return bool(cookie) and hmac.compare_digest(cookie.encode(), self.session.encode())

    @property
    def session(self):
        if not self.token:
            return None
        return session_value(self.token, self.passwords.stored() if self.passwords else None)

    def needs_password(self):
        """True until the first web password is set."""
        return self.passwords is not None and not self.passwords.is_set()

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

    def refund(self, client):
        """take back the attempt just counted (a request that wasn't a guess), leaving earlier ones."""
        with self._lock:
            q = self._failures.get(client)
            if q:
                q.pop()

    def succeeded(self, client):
        with self._lock:
            self._failures.pop(client, None)

    def prune(self):
        """drop clients with no failure left in the window, so the table cannot only grow."""
        with self._lock:
            for client in [c for c in self._failures if not self._recent(c)]:
                del self._failures[client]


async def submitted(request):
    """the string fields of a JSON object body or a form post. TooLarge past LOGIN_MAX_BYTES."""
    body = await read_capped(request, LOGIN_MAX_BYTES)
    if is_json(request):
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            return {}
        return {k: v for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}
    return {k: v[0] for k, v in urllib.parse.parse_qs(body.decode(errors="replace")).items()}


def _set_session(resp, request, guard):
    resp.set_cookie(COOKIE, guard.session, max_age=COOKIE_MAX_AGE, httponly=True, samesite="strict",
                    secure=request.url.scheme == "https", path="/")
    return resp


def install(app, guard):
    """the guard middleware plus /login and /logout."""

    @app.middleware("http")
    async def _guard(request, call_next):
        refused = guard.reject(request)
        return refused if refused is not None else await call_next(request)

    @app.get("/login", response_class=HTMLResponse)
    def login_page(error: str = ""):
        if guard.needs_password():
            page = CREATE_PAGE
        elif guard.passwords is not None:
            page = PASSWORD_PAGE
        else:
            page = LOGIN_PAGE.replace("{label}", html.escape(getattr(guard, "label", None) or LOGIN_LABEL))
        return HTMLResponse(page.replace("{error}", html.escape(error[:100])), headers={"Cache-Control": "no-store"})

    def refuse(form, message, status):
        if form:
            return RedirectResponse("/login?error=" + urllib.parse.quote_plus(message), status_code=303)
        return JSONResponse({"error": message}, status_code=status)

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
            data = await submitted(request)
        except TooLarge:
            return JSONResponse({"error": "request too large"}, status_code=413)
        token, password = data.get("token"), data.get("password")
        if token is not None:
            ok = same(token, guard.token)
        elif guard.needs_password():
            if not local_host(request.headers.get("host")):
                guard.refund(client)
                return refuse(form, "Open CarolSync by its IP address (as install.sh shows it) to choose the "
                              "password.", 403)
            problem = password_error(password)
            if problem is None and form and data.get("confirm") != password:
                problem = "The two passwords don't match."
            if problem:
                guard.refund(client)                      # not a guess: don't count it against them
                return refuse(form, problem, 400)
            try:
                made = await run_in_threadpool(guard.passwords.create, password)
            except OSError as e:
                guard.refund(client)
                return refuse(form, f"CarolSync couldn't save the password ({e.strerror or e}).", 500)
            if not made:
                return refuse(form, "A password was just set. Sign in with it.", 409)
            guard.log(f"[auth] web password set from {client}", level="warning")
            ok = True
        elif guard.passwords is not None:
            ok = await run_in_threadpool(guard.passwords.check, password)
        else:
            ok = False
        if not ok:
            return refuse(form, "That password is not right" if guard.passwords is not None and token is None
                          else "That code is not right", 401)
        guard.succeeded(client)
        return _set_session(RedirectResponse("/", status_code=303) if form else Response(status_code=204),
                            request, guard)

    if guard.passwords is not None:
        no_store = {"Cache-Control": "no-store"}

        @app.get("/api/access")
        def access():
            """the access code for scripts and apps, and whether it can be replaced here."""
            return JSONResponse({"token": guard.token, "from_env": guard.token_from_env}, headers=no_store)

        @app.post("/api/access/password")
        async def change_password(request: Request):
            client = request.client.host if request.client else "?"
            guard.prune()
            limited, retry = guard.attempt(client)        # guesses at the current password count as logins
            if limited:
                return JSONResponse({"error": "Too many wrong passwords; wait a minute."}, status_code=429,
                                    headers={"Retry-After": str(max(1, int(retry) + 1))})
            try:
                data = await submitted(request)
            except TooLarge:
                return JSONResponse({"error": "request too large"}, status_code=413)
            if not await run_in_threadpool(guard.passwords.check, data.get("current")):
                return JSONResponse({"error": "Your current password is not right."}, status_code=403)
            guard.succeeded(client)
            problem = password_error(data.get("new"))
            if problem:
                return JSONResponse({"error": problem}, status_code=400)
            try:
                await run_in_threadpool(guard.passwords.change, data["new"])
            except OSError as e:
                return JSONResponse({"error": f"CarolSync couldn't save the password ({e.strerror or e})."},
                                    status_code=500)
            guard.log(f"[auth] web password changed from {client}", level="warning")
            return _set_session(JSONResponse({"ok": True}), request, guard)   # other browsers are signed out

        @app.post("/api/access/token")
        def new_token(request: Request):
            if guard.token_from_env:
                return JSONResponse({"error": "The access code is CAROLSYNC_TOKEN in .env: change it there, then "
                                     "restart CarolSync."}, status_code=409)
            token = new_setup_code()
            try:
                save_token(guard.passwords.config_path, token)
            except OSError as e:
                return JSONResponse({"error": f"CarolSync couldn't save the new code ({e.strerror or e})."},
                                    status_code=500)
            guard.token = token
            guard.log("[auth] access code replaced from the dashboard", level="warning")
            return _set_session(JSONResponse({"token": token}, headers=no_store), request, guard)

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
</form></body></html>
"""
LOGIN_LABEL = "Access code (CAROLSYNC_TOKEN in .env, or config/token)"
PASSWORD_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>CarolSync: sign in</title>
<link rel="icon" href="/ui/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="/ui/app.css"></head>
<body class="login"><form method="post" action="/login">
 <header class="brand"><img src="/ui/favicon.svg" alt="" width="72" height="72"><h1>CarolSync</h1></header>
 <p class="err">{error}</p>
 <input name="username" value="carolsync" autocomplete="username" hidden>
 <label for="password">Password</label>
 <input id="password" name="password" type="password" autocomplete="current-password" autofocus required>
 <button type="submit">Sign in</button>
 <p class="muted small">Forgot it? Delete the file web_password in CarolSync's config folder, then open this page again.</p>
</form></body></html>
"""
CREATE_PAGE = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Welcome to CarolSync</title>
<link rel="icon" href="/ui/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="/ui/app.css"></head>
<body class="login"><form method="post" action="/login">
 <header class="brand welcome"><img src="/ui/favicon.svg" alt="" width="112" height="112">
  <h1>Welcome to CarolSync</h1>
  <p class="tagline">Your singing props, lip-synced to live radio.</p></header>
 <p>First, choose a password for this page. You'll use it to sign in from any browser or phone on your
  network.</p>
 <p class="err">{{error}}</p>
 <input name="username" value="carolsync" autocomplete="username" hidden>
 <label for="password">New password (at least {MIN_PASSWORD} characters)</label>
 <input id="password" name="password" type="password" autocomplete="new-password" minlength="{MIN_PASSWORD}"
  maxlength="{MAX_PASSWORD}" autofocus required>
 <label for="confirm">The same password again</label>
 <input id="confirm" name="confirm" type="password" autocomplete="new-password" minlength="{MIN_PASSWORD}"
  maxlength="{MAX_PASSWORD}" required>
 <button type="submit">Save and get started</button>
</form></body></html>
"""
