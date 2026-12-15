"""
HTTP status server: FastAPI on uvicorn in a background thread (server.host:server.port, default
127.0.0.1:8020). Read-only; it never changes the pipeline. Access control: auth.py (CAROLSYNC_TOKEN).

  GET /healthz   200 when healthy, else 503. Body: {"ok", "checks": {name: {"ok", ...}}}
                 audio     a frame was read from upstream AND one pushed to Icecast within stale_s
                 analyzer  the analysis worker thread is alive
                 fpp       the gate is closed, or the last error-free FPP write was within stale_s
  GET /status    Telemetry.snapshot(): mode, counters, timings, gate, title, each prop's shape
  GET /metrics   Prometheus text format: the [stats] numbers as counters and gauges

A failure to bind (port in use) is logged and the pipeline keeps running: the lights matter more
than the status page, and a dead /healthz is itself the signal.
"""
import math
import threading
import time

from fastapi import FastAPI
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse

import auth

LOOPBACK = ("127.0.0.1", "localhost", "::1")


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


def make_app(snapshot, stale_s=5.0, token=None):
    """snapshot: callable returning a Telemetry snapshot dict. token: CAROLSYNC_TOKEN or None (see auth.py)."""
    app = FastAPI(title="CarolSync", docs_url=None, redoc_url=None, openapi_url=None)
    auth.install(app, auth.Guard(token))

    @app.get("/")
    def root():
        return RedirectResponse("/status", status_code=303)

    @app.get("/healthz")
    def healthz():
        ok, checks = health(snapshot(), stale_s)
        return JSONResponse({"ok": ok, "checks": checks}, status_code=200 if ok else 503)

    @app.get("/status")
    def status():
        return snapshot()

    @app.get("/metrics")
    def prom():
        return PlainTextResponse(metrics(snapshot()), media_type="text/plain; version=0.0.4; charset=utf-8")

    return app


class Server:
    """uvicorn in a daemon thread. start() returns once listening or failed."""

    def __init__(self, app, host="127.0.0.1", port=8020, log=None):
        import uvicorn
        self.host, self.port = host, port
        self.log = log or (lambda m, **_: None)
        cfg = uvicorn.Config(app, host=host, port=port, log_config=None, access_log=False, lifespan="off")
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
            self.log(f"[http] listening on http://{self._fmt_host()}:{self.port} (/healthz /status /metrics)")
            return True
        self.log(f"[http] could not start on {self.host}:{self.port}; the faces keep running without it",
                 level="error")
        return False

    def stop(self, timeout=3.0):
        self._uv.should_exit = True
        self._thread.join(timeout)

    def _fmt_host(self):
        return f"[{self.host}]" if ":" in self.host else self.host
