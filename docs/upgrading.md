# Upgrading

## 0.1.0 to 0.2.0

0.2.0 is a hardening release: the pipeline, sync and face rendering are unchanged. Your
`config.yaml` from 0.1.0 keeps working unless the new validator finds a real problem in it, so
check it before you restart.

### Steps

```bash
git pull
docker compose build sidecar
docker compose run --rm --no-deps sidecar python check.py   # validates /config/config.yaml and the face maps
docker compose up -d
docker compose ps                                            # sidecar shows (healthy) within a minute
```

`check.py` prints every problem with the key and the fix, and exits non-zero on errors. Fix them
first: 0.2.0 refuses to start on a config with errors (exit code 2, each error in the log), where
0.1.0 would start and fail later or run wrong.

### Behavior changes to check

| Change | Affects you if |
|---|---|
| `channel_count` below the face's nodes x 3 is now an error. 0.1.0 silently left the extra nodes dark. | Any overlay's `channel_count` is smaller than the importer printed for it. |
| Unknown keys are warnings with a did-you-mean (`director.eyse: unknown key, ignored (did you mean 'eyes'?)`). | A key was misspelled. 0.1.0 ignored it silently, so the default was in effect; fixing the spelling changes behavior. |
| Values are type-checked: `analysis.mode` must be `demucs`, `midside` or `energy` (0.1.0 treated anything else as `energy`); numbers must be numbers; `gate.playlists` must be a list. | Any of these was off. |
| `gate.playlists` defaults to `["CarolSync"]` when the key is absent. | Your config has no `gate.playlists`. Set it to your playlist names. |
| No Icecast source password (neither `ICECAST_SOURCE_PASSWORD` nor `republish.source_pass`) stops startup. | Never, with the documented `.env`. |
| The sidecar listens on `127.0.0.1:8020` for `/healthz`, `/status` and `/metrics`. With `network_mode: host` that is the host's port 8020. | Something else on the host uses 8020. Set `server.port`, and change the port in the compose healthcheck to match. If the port is taken anyway, the sidecar logs an `[http]` error and keeps running. |
| `compose.yaml` adds a healthcheck on `/healthz`. | You run with `server.enabled: false`: remove the healthcheck too, or it will report unhealthy. |

### New, optional

- **Hot reload.** Edits to `sync.face_offset_ms`, `director.*`, `faces.colors` and
  `analysis.visemes` apply within about 2 s without a restart; other edits log "restart
  required". Calibration no longer needs a restart per step ([calibration.md](calibration.md)).
- **Structured logs.** `LOG_FORMAT=json` in `.env`, then `docker compose up -d`.
- **Monitoring.** Point Prometheus at `/metrics`. Scraping from another machine needs
  `server.host` on a LAN address and `CAROLSYNC_TOKEN` set (0.3.0 and later).

### Rolling back

Check out the 0.1.0 commit and rebuild. A 0.2.0 config works on 0.1.0 as long as it still has
every key 0.1.0 required (0.1.0 has no defaults for `upstream.sample_rate`, `sync.delay_ms`,
`sync.frame_ms` and the `republish` keys); the new `server:` section is ignored there.
