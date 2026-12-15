# Upgrading

## 0.2.0 to 0.3.0

0.3.0 adds the web UI ([web-ui.md](web-ui.md)). The pipeline, sync and face rendering are
unchanged, and a 0.2.0 `config.yaml` works as it is: no keys were added or renamed.

### Steps

```bash
git pull
docker compose build sidecar
docker compose up -d
docker compose ps                                            # sidecar shows (healthy) within a minute
```

Then open `http://127.0.0.1:8020/` on the sidecar host, or through an SSH tunnel.

### Behavior changes to check

| Change | Affects you if |
|---|---|
| Without `CAROLSYNC_TOKEN`, a `server.host` other than localhost is refused: the sidecar logs an `[http]` error and runs without the status server (the faces keep running). 0.2.0 only warned. The same goes for a token shorter than 16 characters. | You bound `server.host` to a LAN address, for example to scrape `/metrics` from another machine. Set `CAROLSYNC_TOKEN` in `.env` (`openssl rand -hex 24`), then `docker compose up -d`. |
| With a token set, every route except `/healthz` needs it. | You scrape `/metrics`: add `authorization: {credentials: <token>}` to the scrape config. The compose healthcheck uses `/healthz` and needs no change. |
| Without a token, the server answers only requests addressed to localhost (`127.0.0.1`, `localhost`, `::1` in the Host header). | You reach it through a host name or another address without a token, for example a reverse proxy. Set a token. |
| ffmpeg's messages now pass through the sidecar, which replaces the Icecast password with `********` (#16). Otherwise each line is as before. | Never, unless something parses ffmpeg's lines for the URL. |

If you keep your own compose file: add `CAROLSYNC_TOKEN: ${CAROLSYNC_TOKEN:-}` to the sidecar's
`environment`. The image now also copies `sidecar/ui/`, which `docker compose build` picks up.

### New, optional

- **Web UI.** Status, a face preview of every prop, a sync slider that sets `face_offset_ms` live
  (not saved to `config.yaml`), a config editor and a log tail.
- **Saving from the config editor.** Off by default: compose mounts `./config` read-only, so the
  editor only checks. [web-ui.md](web-ui.md) says how to let it save.

### Rolling back

Check out `v0.2.0` and rebuild. The config needs no change. If you set `CAROLSYNC_TOKEN` and bind
`server.host` to a LAN address, 0.2.0 ignores the token and serves `/status` and `/metrics` to
anyone who can reach the port.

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
