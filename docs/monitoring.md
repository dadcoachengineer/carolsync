# Monitoring

## The stats line

Every 60 s the sidecar logs one `[stats]` line:

| Field | Healthy | If not |
|---|---|---|
| `mode` | `demucs` | `midside`: Demucs was too slow (GPU contention, or CUDA not visible in the container); it retries every `fallback.retry_s` |
| `hit` | above 98% | raise `sync.delay_ms` |
| `updates` | ~3000/min while the gate is open | a low count with `skipped` high means the face worker is falling behind: check `write_ms` |
| `write_ms p50/p95` | under ~15 ms | FPP or network is slow; overlays are written in parallel over keep-alive connections |
| `gate` | `open` during your interstitial | `closed` the rest of the time, by design |
| `relocks` | 0 to a few per hour | each is a stall or reconnect upstream, logged as `[clock] relock N: audio 2.3 s late (the stream stalled)`; an `[icy]` line just before it means a reconnect. Frequent relocks point at the stream or your uplink |

## Structured logs

Set `LOG_FORMAT=json` in `.env` to get one JSON object per line instead, for Loki, Elasticsearch
or `jq`:

```json
{"ts": "2026-12-14T18:30:00.123-06:00", "level": "info", "tag": "stats", "msg": "mode=demucs hit=100.0% ...", "mode": "demucs", "hit_pct": 100.0, "updates": 2875, "skipped": 49, "backlog_s": 0.0, "compute_s": 0.21, "fpp_errors": 0, "write_ms_p50": 5, "write_ms_p95": 7, "gate": "open", "relocks": 0}
```

`tag` is the bracketed prefix from the human format (`run`, `config`, `engine`, `fpp`, `icy`,
`gate`, `face`, `stats`, `ffmpeg`), and `level` is `info`, `warning` or `error`. ffmpeg's own
messages and crash tracebacks (in `exc`) are wrapped too, so every line parses.

## Status endpoints

The sidecar serves three read-only endpoints on `127.0.0.1:8020` (set `server.host` and
`server.port`; `server.enabled: false` turns them off). Without `CAROLSYNC_TOKEN` they answer
only to localhost. With it, every endpoint except `/healthz` needs
`Authorization: Bearer $CAROLSYNC_TOKEN`; for Prometheus, set `authorization: {credentials: ...}`
in the scrape config.

| Endpoint | What it returns |
|---|---|
| `/healthz` | 200 when audio is flowing in and out, the analyzer is alive, and FPP was written in the last `server.stale_s` seconds (or the gate is closed); otherwise 503. The body names the failing check, and says `"app": "carolsync"` with the version and host name, which the FPP plugin uses to find CarolSync on your network (in setup mode: `"setup": true`; Docker's healthcheck, `healthcheck.py`, counts that as healthy). |
| `/status` | JSON: mode, counters, backlog, FPP write times, gate, relocks, the now-playing title, each prop's current mouth shape, and each prop's voice (`voices`: `low`, `high`, `any` for an untagged prop that sings only when everyone does, or `all` when there is no low/high split), `mqtt` (`null` when Home Assistant is off, else `connected`, `error` and `broker`), and `stream`: the `port` and `mount` FPP's After Hours plugin plays (`host` is `null` when Icecast runs on this computer, else the Icecast host). |
| `/metrics` | Prometheus text format: the `[stats]` numbers as counters and gauges (`carolsync_face_updates_total`, `carolsync_fpp_write_seconds`, `carolsync_gate_open`, ...). Hit rate is `rate(carolsync_face_updates_total{result="hit"}[5m]) / rate(carolsync_face_updates_total[5m])`. |

```bash
curl -s localhost:8020/status | jq '.now_playing, .props'
```

If the port is taken, the sidecar logs an `[http]` error and keeps driving the faces.

