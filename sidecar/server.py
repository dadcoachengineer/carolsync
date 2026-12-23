"""
HTTP status server: FastAPI on uvicorn in a background thread (server.host:server.port, default
127.0.0.1:8020). Read-only; it never changes the pipeline. Access control: auth.py (CAROLSYNC_TOKEN).

  GET /healthz   200 when healthy, else 503. Body: {"ok", "checks": {name: {"ok", ...}}}
                 audio     a frame was read from upstream AND one pushed to Icecast within stale_s
                 analyzer  the analysis worker thread is alive
                 fpp       the gate is closed, or the last error-free FPP write was within stale_s
  GET /status    Telemetry.snapshot(): mode, counters, timings, gate, title, each prop's shape
  GET /metrics   Prometheus text format: the [stats] numbers as counters and gauges
  GET /          the web UI (ui/index.html; scripts and styles under /ui/)
  GET /events    Server-Sent Events: "status" once a second, {"status", "health", "auth"}; and, when a
                 faces callable is given, "faces" ten times a second, {"props", "director"}, for the
                 face preview, with px: each prop's RGB bytes, base64. At most MAX_STREAMS at once;
                 streams end when the server stops.
  GET /api/faces         the same faces payload once, for clients that poll (the FPP plugin)
  GET /api/faces/layout  each prop's node positions from its xLights model, to draw px on
  GET /api/sync  the running face_offset_ms and what config.yaml says (sync_control.py); when a
  PUT /api/sync  SyncControl is given. PUT {"face_offset_ms": n} applies n at once (0..10000).
                 Status events then carry "sync" too.
  POST /api/sync/save  write the running face_offset_ms into config.yaml (with Connections), so a
                 restart keeps it. The sync state's can_save says whether it can (a connected app's key
                 reaches it too, so the FPP plugin saves the same way as this page).
  GET  /api/config        config.yaml as text (password masked), its hash, whether saving is possible
  POST /api/config/check  {"text"}: check.py's checks plus which changes apply live / need a restart
  PUT  /api/config        {"text", "base"}: save (config_editor.py); 409 if the file changed since
                          read, 403 if read-only, 422 with the problems if it has errors
  GET  /api/connections          the radio station and FPP address: saved, running, waiting for a restart
  POST /api/connections/test     {"name": "stream"|"fpp", "value"}: the setup wizard's check of it
  POST /api/connections/fpp/find FPPs answering on this network
  PUT  /api/connections          {"name", "value", "base"}: change that one value (connections.py)
  POST /api/restart              restart the sidecar cleanly, to use settings that need it; 409 with the
                                 reason when config.yaml would not load
  GET  /api/logs?since=N  log lines after sequence number N (logs.Tail, secrets masked); with a tail,
                          /events also sends the last LOG_BACKLOG lines on connect and then "log"
                          events with new lines

A failure to bind (port in use) is logged and the pipeline keeps running: the lights matter more
than the status page, and a dead /healthz is itself the signal.
"""
import asyncio
import functools
import json
import math
import os
import socket
import threading
import time

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

import auth
import setup_wizard
from pairing import DEVICE_ROUTES, PairingError
from version import __version__
from config_editor import MAX_BYTES, EditorError
from connections import ConnectionsError

UI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")
MAX_STREAMS = 8
LOG_BACKLOG = 200
SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",         # not no-referrer: browsers then send Origin: null on form posts
    "X-Frame-Options": "DENY",
}

LOOPBACK = ("127.0.0.1", "localhost", "::1")
HOSTNAME = socket.gethostname()                   # names this CarolSync in the FPP plugin's list


def health(snap, stale_s=5.0):
    """(ok, checks) from a Telemetry snapshot."""
    def fresh(age):
        return age is not None and age <= stale_s

    audio = snap.get("audio") or {}
    a_in, a_out = audio.get("last_in_age_s"), audio.get("last_out_age_s")
    analysis = snap.get("analysis") or {}
    gate = snap.get("gate") or {}
    fpp = snap.get("fpp") or {}
    w = fpp.get("last_write_age_s")
    checks = {
        "audio": {"ok": fresh(a_in) and fresh(a_out), "last_in_age_s": a_in, "last_out_age_s": a_out},
        "analyzer": {"ok": bool(analysis.get("alive")), "mode": snap.get("mode")},
        "fpp": {"ok": bool(gate) and (not gate.get("open") or fresh(w)), "gate_open": gate.get("open"),
                "last_write_age_s": w},
    }
    return all(c["ok"] for c in checks.values()), checks


def metrics(snap):
    """Prometheus text exposition (format 0.0.4) of a Telemetry snapshot."""
    out = []

    def metric(name, kind, help_, samples):
        out.append(f"# HELP {name} {help_}")
        out.append(f"# TYPE {name} {kind}")
        for labels, v in samples:
            lab = ",".join(f'{k}="{_esc(val)}"' for k, val in labels.items())
            out.append(f"{name}{{{lab}}} {_num(v)}" if lab else f"{name} {_num(v)}")

    audio, faces = snap.get("audio") or {}, snap.get("faces") or {}
    analysis, fpp, gate = snap.get("analysis") or {}, snap.get("fpp") or {}, snap.get("gate") or {}
    mode = snap.get("mode")
    metric("carolsync_build_info", "gauge", "Always 1; the version label is the running CarolSync version.",
           [({"version": snap.get("version")}, 1)])
    metric("carolsync_uptime_seconds", "gauge", "Seconds since the sidecar started.", [({}, snap.get("uptime_s"))])
    metric("carolsync_analysis_mode", "gauge", "1 for the analysis mode in use (demucs, midside or energy).",
           [({"mode": m}, 1 if m == mode else 0) for m in ("demucs", "midside", "energy")])
    metric("carolsync_analyzer_alive", "gauge", "1 while the analysis worker thread runs.",
           [({}, 1 if analysis.get("alive") else 0)])
    metric("carolsync_backlog_seconds", "gauge", "Audio queued for analysis and not yet analysed.",
           [({}, analysis.get("backlog_s"))])
    metric("carolsync_compute_seconds", "gauge", "Median analysis compute time per block (recent blocks).",
           [({}, analysis.get("compute_s"))])
    metric("carolsync_face_updates_total", "counter",
           "Face updates fired; result=hit had an analysis result, miss repeated the last shape.",
           [({"result": "hit"}, faces.get("hits")), ({"result": "miss"}, faces.get("misses"))])
    metric("carolsync_face_skipped_total", "counter", "Face updates skipped because the worker was behind.",
           [({}, faces.get("skipped"))])
    metric("carolsync_audio_frames_total", "counter", "Audio frames read from upstream (in) and pushed to Icecast (out).",
           [({"direction": "in"}, audio.get("frames_in")), ({"direction": "out"}, audio.get("frames_out"))])
    metric("carolsync_audio_last_frame_age_seconds", "gauge", "Seconds since the last audio frame, by direction.",
           [({"direction": "in"}, audio.get("last_in_age_s")), ({"direction": "out"}, audio.get("last_out_age_s"))])
    metric("carolsync_push_respawns_total", "counter", "Times the Icecast push ffmpeg was restarted.",
           [({}, audio.get("push_respawns"))])
    metric("carolsync_fpp_errors_total", "counter", "Failed FPP overlay writes.", [({}, fpp.get("errors"))])
    metric("carolsync_fpp_write_seconds", "gauge", "FPP write round time over recent rounds (all props, parallel).",
           [({"quantile": "0.5"}, _ms(fpp.get("write_ms_p50"))), ({"quantile": "0.95"}, _ms(fpp.get("write_ms_p95")))])
    metric("carolsync_fpp_last_write_age_seconds", "gauge", "Seconds since the last error-free FPP write round.",
           [({}, fpp.get("last_write_age_s"))])
    metric("carolsync_gate_open", "gauge", "1 while the playlist gate lets the faces drive the props.",
           [({}, 1 if gate.get("open") else 0)])
    metric("carolsync_clock_relocks_total", "counter", "Media clock relocks (upstream stalls or reconnects).",
           [({}, snap.get("relocks"))])
    metric("carolsync_title_changes_total", "counter", "Song title changes published.",
           [({}, (snap.get("now_playing") or {}).get("changes"))])
    return "\n".join(out) + "\n"


def _ms(v):
    return None if v is None else v / 1000.0


def _num(v):
    if v is None:
        return "NaN"
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, float) and math.isnan(v):
        return "NaN"
    return repr(v) if isinstance(v, float) else str(v)


def _esc(v):
    return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _add_headers(request, resp):
    for k, v in SECURITY_HEADERS.items():
        resp.headers.setdefault(k, v)
    # The page's script and styles: a browser checks for a newer copy each time (a cheap 304), so after
    # an upgrade it never runs last version's app.js with this version's page (#100).
    if request.url.path.startswith("/ui/"):
        resp.headers.setdefault("Cache-Control", "no-cache")
    return resp


def make_app(snapshot, stale_s=5.0, token=None, interval_s=1.0, faces=None, faces_interval_s=0.1, sync=None,
             editor=None, tail=None, layout=None, pairing=None, connections=None, restart=None,
             passwords=None, token_from_env=False, log=None):
    """snapshot: callable returning a Telemetry snapshot dict. token: CAROLSYNC_TOKEN or None (see auth.py).
    faces: optional callable returning Telemetry.faces_view(), streamed for the face preview.
    sync: optional SyncControl, for the sync slider (/api/sync).
    editor: optional ConfigEditor, for the config editor (/api/config).
    tail: optional logs.Tail, for the log tail (/api/logs and "log" events).
    layout: optional callable returning Telemetry.faces_layout(), for /api/faces/layout.
    pairing: optional pairing.Pairing, for /api/pair/* (connecting the FPP plugin).
    connections: optional connections.Connections, for the Connections card (/api/connections).
    restart: optional callable that restarts the sidecar cleanly, for /api/restart. It returns None, or
    why it won't (shown to the user).
    passwords: optional auth.Passwords: browsers sign in with the web password, and /api/access shows the
    access code (token_from_env: it is CAROLSYNC_TOKEN, so it can't be replaced here). log: for [auth] lines."""
    app = FastAPI(title="CarolSync", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.stopping = threading.Event()
    app.state.streams = 0
    access = dict(passwords=passwords, token_from_env=token_from_env, log=log)
    if pairing is not None:
        auth.install(app, auth.Guard(token, device=pairing.name_of, device_routes=DEVICE_ROUTES,
                                     open_paths=("/api/pair/request", "/api/pair/poll"), **access))
    else:
        auth.install(app, auth.Guard(token, **access))

    @app.middleware("http")
    async def _headers(request, call_next):           # added last, so it wraps the guard's refusals too
        return _add_headers(request, await call_next(request))

    app.mount("/ui", StaticFiles(directory=UI_DIR), name="ui")

    @app.get("/")
    def root():
        return FileResponse(os.path.join(UI_DIR, "index.html"), headers={"Cache-Control": "no-cache"})

    def sse(name, payload):
        return f"event: {name}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"

    def source(request):
        """who made a change, for the log: a connected app by its name, else the web UI."""
        name = getattr(request.state, "device", None)
        return f"the connected app {name}" if name else "the web UI"

    def sync_view():
        """the sync state, plus can_save: whether POST /api/sync/save can write config.yaml."""
        return dict(sync.state(), can_save=connections is not None and connections.editor.writable()[0])

    def status_event():
        snap = snapshot()
        ok, checks = health(snap, stale_s)
        payload = {"status": snap, "health": {"ok": ok, "checks": checks}, "auth": token is not None}
        if sync is not None:
            payload["sync"] = sync_view()
        if pairing is not None:
            payload["pairing"] = {"pending": pairing.pending(), "devices": pairing.devices()}
        return sse("status", payload)

    if faces is not None:
        @app.get("/api/faces")
        def get_faces():
            return faces()

    if layout is not None:
        @app.get("/api/faces/layout")
        def get_layout():
            return layout()

    if sync is not None:
        @app.get("/api/sync")
        def get_sync():
            return sync_view()

        @app.put("/api/sync")
        async def put_sync(request: Request):
            try:
                body = json.loads(await auth.read_capped(request, 4096))
            except auth.TooLarge:
                return JSONResponse({"error": "request too large"}, status_code=413)
            except ValueError:
                return JSONResponse({"error": "body must be JSON"}, status_code=400)
            if not isinstance(body, dict) or "face_offset_ms" not in body:
                return JSONResponse({"error": 'expected {"face_offset_ms": <milliseconds>}'}, status_code=400)
            try:
                sync.from_web(body["face_offset_ms"], source=source(request))
                return sync_view()
            except ValueError as e:
                return JSONResponse({"error": str(e)}, status_code=400)

    if sync is not None and connections is not None:
        @app.post("/api/sync/save")
        async def save_sync(request: Request):
            write = functools.partial(connections.save_offset, source=source(request))
            try:
                await run_in_threadpool(sync.save, write)                              # file I/O and checks
            except ConnectionsError as e:
                return JSONResponse({"error": str(e)}, status_code=e.status)
            return sync_view()

    if tail is not None:
        @app.get("/api/logs")
        def get_logs(since: int = 0):
            lines = tail.since(since, limit=LOG_BACKLOG if since <= 0 else None)
            return {"lines": lines, "seq": lines[-1]["seq"] if lines else since}

    if editor is not None:
        def refused(e):
            return JSONResponse({"error": str(e)}, status_code=e.status)

        async def text_body(request, need_base=False):
            """(body, None) or (None, error response)."""
            try:
                body = json.loads(await auth.read_capped(request, 2 * MAX_BYTES))
            except auth.TooLarge:
                return None, JSONResponse({"error": "request too large"}, status_code=413)
            except ValueError:
                return None, JSONResponse({"error": "body must be JSON"}, status_code=400)
            if not isinstance(body, dict) or not isinstance(body.get("text"), str) or \
                    (need_base and not isinstance(body.get("base"), str)):
                want = '{"text": ..., "base": <hash from GET /api/config>}' if need_base else '{"text": ...}'
                return None, JSONResponse({"error": f"expected {want}"}, status_code=400)
            return body, None

        @app.get("/api/config")
        def get_config():
            try:
                return editor.read()
            except EditorError as e:
                return refused(e)

        @app.post("/api/config/check")
        async def check_config(request: Request):
            body, err = await text_body(request)
            if err:
                return err
            try:
                return await run_in_threadpool(editor.check, body["text"])       # parsing and checks block
            except EditorError as e:
                return refused(e)

        @app.put("/api/config")
        async def save_config(request: Request):
            body, err = await text_body(request, need_base=True)
            if err:
                return err
            try:
                result = await run_in_threadpool(editor.save, body["text"], body["base"])
            except EditorError as e:
                return refused(e)
            return JSONResponse(result, status_code=200 if result["ok"] else 422)

    if connections is not None:
        def conn_refused(e):
            return JSONResponse({"error": str(e)}, status_code=e.status)

        async def conn_body(request):
            try:
                body = json.loads(await auth.read_capped(request, 8192))
            except auth.TooLarge:
                raise ConnectionsError("request too large", 413)
            except ValueError:
                raise ConnectionsError("body must be JSON")
            if not isinstance(body, dict) or body.get("name") not in ("stream", "fpp", "mqtt") or \
                    not isinstance(body.get("value"), str):
                raise ConnectionsError('expected {"name": "stream", "fpp" or "mqtt", "value": ...}')
            if body["name"] == "mqtt":
                for k in ("username", "password"):
                    if not isinstance(body.setdefault(k, ""), str):
                        raise ConnectionsError(f"{k} must be text")
            return body

        @app.get("/api/connections")
        def get_connections():
            return connections.read()

        @app.post("/api/connections/test")
        async def test_connection(request: Request):
            try:
                body = await conn_body(request)
            except ConnectionsError as e:
                return conn_refused(e)
            if body["name"] == "mqtt":
                return await run_in_threadpool(connections.test_mqtt, body["value"], body["username"], body["password"])
            fn = connections.test_stream if body["name"] == "stream" else connections.test_fpp
            return await run_in_threadpool(fn, body["value"])         # network: up to a few seconds

        @app.post("/api/connections/fpp/find")
        async def find_fpp():
            return await run_in_threadpool(connections.find)

        @app.put("/api/connections")
        async def save_connection(request: Request):
            try:
                body = await conn_body(request)
                if body["name"] == "mqtt":
                    result = await run_in_threadpool(connections.save_mqtt, body["value"], body["username"],
                                                     body["password"], body.get("base"))
                else:
                    result = await run_in_threadpool(connections.save, body["name"], body["value"], body.get("base"))
            except ConnectionsError as e:
                return conn_refused(e)
            return JSONResponse(result, status_code=200 if result["ok"] else 422)

    if restart is not None:
        @app.post("/api/restart")
        def do_restart():
            why = restart()
            if why:
                return JSONResponse({"error": why}, status_code=409)
            return {"ok": True, "restarting": True}

    @app.get("/events")
    async def events(request: Request):
        if app.state.streams >= MAX_STREAMS:
            return JSONResponse({"error": f"too many live views (limit {MAX_STREAMS})"}, status_code=503)
        app.state.streams += 1

        async def stream():
            try:
                yield "retry: 3000\n\n"
                tick = faces_interval_s if faces is not None else interval_s
                next_status = 0.0
                log_seq = 0
                backlog = LOG_BACKLOG
                while not app.state.stopping.is_set() and not await request.is_disconnected():
                    now = time.monotonic()
                    if now >= next_status:
                        yield status_event()
                        next_status = now + interval_s
                    if faces is not None:
                        yield sse("faces", faces())
                    if tail is not None:
                        lines = tail.since(log_seq, limit=backlog)
                        backlog = None
                        if lines:
                            log_seq = lines[-1]["seq"]
                            yield sse("log", {"lines": lines})
                    await asyncio.sleep(tick)
            finally:
                app.state.streams -= 1

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/healthz")
    def healthz():
        snap = snapshot()
        ok, checks = health(snap, stale_s)
        return JSONResponse({"ok": ok, "checks": checks, "app": "carolsync", "version": snap.get("version"),
                             "name": HOSTNAME}, status_code=200 if ok else 503)

    if pairing is not None:
        async def pair_body(request):
            try:
                data = json.loads(await auth.read_capped(request, 2048))
            except (auth.TooLarge, ValueError):
                return None
            return data if isinstance(data, dict) else None

        def pair_error(e):
            return JSONResponse({"error": str(e)}, status_code=e.status)

        @app.post("/api/pair/request")
        async def pair_request(request: Request):
            data = await pair_body(request)
            if data is None:
                return JSONResponse({"error": "send a JSON object"}, status_code=400)
            try:
                return pairing.request(data.get("name"), request.client.host if request.client else "?")
            except PairingError as e:
                return pair_error(e)

        @app.post("/api/pair/poll")
        async def pair_poll(request: Request):
            data = await pair_body(request)
            if data is None:
                return JSONResponse({"error": "send a JSON object"}, status_code=400)
            return pairing.poll(data.get("id"), data.get("poll"))

        @app.get("/api/pair")
        def pair_state():
            return {"pending": pairing.pending(), "devices": pairing.devices()}

        @app.post("/api/pair/decide")
        async def pair_decide(request: Request):
            data = await pair_body(request)
            if data is None or not isinstance(data.get("id"), str) or not isinstance(data.get("allow"), bool):
                return JSONResponse({"error": "send {\"id\": ..., \"allow\": true or false, \"code\": ...}"},
                                    status_code=400)
            try:
                return await run_in_threadpool(pairing.decide, data["id"], data["allow"], data.get("code"))
            except PairingError as e:
                return pair_error(e)

        @app.post("/api/pair/add")
        async def pair_add(request: Request):
            data = await pair_body(request)
            if data is None or not isinstance(data.get("name"), str):
                return JSONResponse({"error": "send {\"name\": ...}"}, status_code=400)
            try:
                return await run_in_threadpool(pairing.add, data["name"])
            except PairingError as e:
                return pair_error(e)

        @app.post("/api/pair/remove")
        async def pair_remove(request: Request):
            data = await pair_body(request)
            if data is None or not isinstance(data.get("id"), str):
                return JSONResponse({"error": "send {\"id\": ...}"}, status_code=400)
            try:
                await run_in_threadpool(pairing.remove, data["id"])
            except PairingError as e:
                return pair_error(e)
            return {"ok": True}

    @app.get("/status")
    def status():
        return snapshot()

    @app.get("/metrics")
    def prom():
        return PlainTextResponse(metrics(snapshot()), media_type="text/plain; version=0.0.4; charset=utf-8")

    return app


def make_setup_app(wizard, code, passwords=None, log=None):
    """first-run setup (setup_wizard.py): the wizard page and its API, with the same guard and headers as
    the full app. code: the access token the wizard will save. With passwords, the first visitor chooses
    the web password and is signed in; without, the browser signs in with the code. Everything else
    answers 503: not set up yet."""
    app = FastAPI(title="CarolSync setup", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.stopping = threading.Event()
    guard = auth.Guard(code, passwords=passwords, log=log)
    auth.install(app, guard)

    @app.middleware("http")
    async def _headers(request, call_next):
        return _add_headers(request, await call_next(request))

    app.mount("/ui", StaticFiles(directory=UI_DIR), name="ui")

    @app.get("/")
    def root():
        return FileResponse(os.path.join(UI_DIR, "setup.html"), headers={"Cache-Control": "no-cache"})

    @app.get("/healthz")
    def healthz():
        return JSONResponse({"ok": False, "setup": True, "app": "carolsync", "version": __version__,
                             "name": HOSTNAME}, status_code=503)

    async def body(request, cap=8192):
        try:
            data = json.loads(await auth.read_capped(request, cap))
        except auth.TooLarge:
            raise setup_wizard.SetupError("That's too large.", status=413)
        except ValueError:
            raise setup_wizard.SetupError("The request wasn't valid JSON.")
        if not isinstance(data, dict):
            raise setup_wizard.SetupError("The request wasn't a JSON object.")
        return data

    def answer(fn, *args):
        async def run():
            try:
                return JSONResponse(await run_in_threadpool(fn, *args))
            except setup_wizard.SetupError as e:
                return JSONResponse({"error": str(e), "problems": e.problems}, status_code=e.status)
        return run()

    def failed(e):
        return JSONResponse({"error": str(e), "problems": e.problems}, status_code=e.status)

    @app.get("/api/setup")
    def state():
        return wizard.state()

    @app.post("/api/setup/stream")
    async def stream(request: Request):
        try:
            data = await body(request)
        except setup_wizard.SetupError as e:
            return failed(e)
        return await answer(wizard.stream, str(data.get("url") or ""))

    @app.post("/api/setup/fpp/find")
    async def find(request: Request):
        return await answer(wizard.find)

    @app.post("/api/setup/fpp")
    async def use_fpp(request: Request):
        try:
            data = await body(request)
        except setup_wizard.SetupError as e:
            return failed(e)
        return await answer(wizard.use_fpp, str(data.get("host") or ""))

    @app.post("/api/setup/layout")
    async def layout(request: Request):
        try:
            data = await body(request, setup_wizard.MAX_LAYOUT_BYTES * 2)
        except setup_wizard.SetupError as e:
            return failed(e)
        return await answer(wizard.layout, data.get("xml"))

    @app.post("/api/setup/finish")
    async def finish(request: Request):
        try:
            data = await body(request, 64 * 1024)
            result = await run_in_threadpool(wizard.finish, data)
        except setup_wizard.SetupError as e:
            return failed(e)
        return JSONResponse(result)                   # the token is the one this browser signed in with

    return app


class Server:
    """uvicorn in a daemon thread. start() returns once listening or failed."""

    def __init__(self, app, host="127.0.0.1", port=8020, log=None):
        import uvicorn
        self.host, self.port = host, port
        self.log = log or (lambda m, **_: None)
        self.app = app
        cfg = uvicorn.Config(app, host=host, port=port, log_config=None, access_log=False, lifespan="off",
                             timeout_graceful_shutdown=2)
        self._uv = uvicorn.Server(cfg)
        self._thread = threading.Thread(target=self._run, name="http", daemon=True)
        self.error = None

    def _run(self):
        try:
            self._uv.run()
        except BaseException as e:                    # uvicorn calls sys.exit(1) when it cannot bind
            self.error = e

    def start(self, timeout=5.0):
        self._thread.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not self._uv.started and self._thread.is_alive():
            time.sleep(0.02)
        if self._uv.started:
            self.port = self._uv.servers[0].sockets[0].getsockname()[1]
            self.log(f"[http] listening on http://{self._fmt_host()}:{self.port} (web UI, /healthz /status /metrics)")
            return True
        self.log(f"[http] could not start on {self.host}:{self.port}; the faces keep running without it",
                 level="error")
        return False

    def stop(self, timeout=3.0):
        stopping = getattr(getattr(self.app, "state", None), "stopping", None)
        if stopping is not None:
            stopping.set()                            # ends open /events streams
        self._uv.should_exit = True
        self._thread.join(timeout)

    def _fmt_host(self):
        return f"[{self.host}]" if ":" in self.host else self.host
