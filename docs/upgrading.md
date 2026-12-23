# Upgrading

Each section below lists the steps for one release. Two things apply to every upgrade:

- **Installed at a tag?** If you checked out a release tag (`git checkout v0.4.1`), `git pull` stops
  with "You are not currently on a branch". Use `git fetch --tags && git checkout v0.4.3` (the
  release you want) in place of `git pull`, then build and start as usual. Or
  `git checkout main` once, and `git pull` works from then on.
- **Upgrading keeps your connections.** The config folder carries the access code, the web password
  and the keys of connected apps, so the FPP plugin and Home Assistant keep working. Setting
  CarolSync up again (a fresh clone with a new config folder) starts with no keys: connect the FPP
  plugin again ([Connected apps](web-ui.md#connected-apps)).

## 0.4.2 to 0.4.3

No config changes are needed. Fixes and logging only: see the [changelog](../CHANGELOG.md).

```bash
git pull
docker compose build sidecar
docker compose up -d
```

The page's files now tell browsers to check for a newer copy, so this is the last upgrade where a
browser might need one hard refresh (Ctrl+Shift+R, or Cmd+Shift+R on a Mac) to pick up the new
page. The FPP plugin's 0.2.0 update (Plugin Manager) is independent: either version works with
CarolSync 0.4.2 or 0.4.3.

## 0.4.1 to 0.4.2

No config changes are needed. The Sync card's new **Save** writes `config.yaml`, so it needs the
config folder writable by the sidecar, the same as the config editor (install.sh arranges it). Without
that, the card says which line to set instead.

```bash
git pull
docker compose build sidecar
docker compose up -d
```

Update the FPP plugin too (FPP's Plugin Manager, or `git pull` in its folder) to get the same Save
in its Sync section. Each works with the other's older version: an older plugin just has no Save,
and the new plugin hides Save with CarolSync 0.4.1.

## 0.4.0 to 0.4.1

No config changes are needed. Two new mouth settings, `analysis.visemes.hold_vowel` and
`analysis.visemes.phrase_end_rest`, are on by default; set either to `false` for the 0.4.0
behaviour ([tuning.md](tuning.md)).

```bash
git pull
docker compose build sidecar
docker compose up -d
```

## 0.3.0 to 0.4.0

0.4.0 adds the setup wizard, connecting apps (the FPP plugin, Home Assistant) and the Connections
card. The audio pipeline and sync timing are unchanged, and a 0.3.0 `config.yaml` works as it is:
no keys were added or renamed.

### Steps

```bash
git pull
docker compose build sidecar
docker compose up -d
docker compose ps                                            # sidecar shows (healthy) within a minute
docker compose run --rm --no-deps sidecar python check.py    # new warnings, if any (see below)
```

On an ARM host (Raspberry Pi 5, Apple Silicon) the build now works, and takes longer: it compiles
one Demucs dependency ([cpu-only.md](cpu-only.md)).

### Behavior changes to check

| Change | Affects you if |
|---|---|
| `check.py` and startup warn about configs that run differently from what was probably meant: no `gate.playlists`, no `voice:` tags or tags on one side only, face map keys CarolSync doesn't use (#22). Warnings never stop a start. | Any of these shows up. Each says what runs instead and how to say it is intended. |
| `director.voices.male` / `female` (the legacy names for `low` / `high`) now apply when no overlay has a `voice:` tag. In 0.3.0 they were ignored and every prop sang every part (#22). | You set those names and no `voice:` tags: the low/high split now happens. |
| A reversed node range in a face map (`48-1`) now lights the same nodes as `1-48`. In 0.3.0 it lit nothing. | A face map has a reversed range: those parts now light. |
| `compose.yaml` mounts `./config` read-write, and its healthcheck runs `python healthcheck.py`. | You keep your own compose file: make the same two changes, or keep `:ro` and the old healthcheck (setup mode then shows unhealthy). |
| The status server reads its token from `config/token` when `CAROLSYNC_TOKEN` is not set. Only the setup wizard writes that file. | Never, on an install set up by hand. |
| Browsers sign in with a web password instead of the access code. The first browser to open the page after the upgrade chooses it (and is signed in); everyone signed in before is signed out once. The access code still works for scripts (`Authorization: Bearer`, or `POST /login {"token": ...}`) and is shown on the new Sign-in card. Setup mode no longer logs a setup code. | Always: open the page soon after upgrading, by its IP address or a local name (`.local`, `.lan`), and choose a password. A public host name, such as a reverse proxy's, can sign in afterwards but can't choose it. |
| The ports come from `.env`: `CAROLSYNC_PORT` (8020) and `CAROLSYNC_STREAM_PORT` (8010) set `compose.yaml`'s stream port and the defaults for `server.port` and `republish.icecast_port`. | Only if you edited the ports in `compose.yaml`: move them to `.env` instead (a `config.yaml` that sets `server.port` or `icecast_port` still wins). Nothing to do otherwise. |
| `/api/` writes need a Content-Type of exactly `application/json`, and request bodies are capped (413 past the cap) (#24). | A script of yours writes to `/api/sync` or `/api/config` with another type. |

### New, optional

- **Saving from the web UI.** The config editor, the Connections card and Connected apps save in
  the config folder only when uid 10001 may write it. A new install gets that from `install.sh`; an
  existing one stays check-only until you run `sudo chown -R 10001 config`
  ([web-ui.md](web-ui.md#saving)).
- **Connections card.** Change the radio station, FPP or Home Assistant with Test, Save and Restart now.
- **Home Assistant over MQTT.** With an MQTT broker, CarolSync appears in Home Assistant as a device
  ([home-assistant.md](home-assistant.md)). Rebuild the image (`docker compose up -d --build`): it
  adds `paho-mqtt`.
- **The FPP plugin and Home Assistant's REST sensor.** Both reach CarolSync over the network, so they need
  `server.host` on a LAN address (or `0.0.0.0`) and an access code (`CAROLSYNC_TOKEN`). Then see
  the [plugin](https://github.com/dadcoachengineer/fpp-plugin-carolsync) and
  [home-assistant.md](home-assistant.md).

### Rolling back

Check out `v0.3.0` and rebuild. The config needs no change. 0.3.0 ignores `config/token` and
`config/devices.json`: without `CAROLSYNC_TOKEN` in `.env` it then runs with no access code, so it
refuses a LAN `server.host` and serves only this machine. The two fixes above revert too.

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
