# Web UI

The sidecar serves a single page at `/` on the status server (`server.host:server.port`, default
`127.0.0.1:8020`). To use another port, set `CAROLSYNC_PORT` in `.env` (and `CAROLSYNC_STREAM_PORT`
for the stream's 8010), then `docker compose up -d`.

## First run: the setup wizard

With no `config.yaml`, the sidecar starts only the web page, as a setup wizard, and prints its
address in its log (`./install.sh` shows it; or `docker compose logs sidecar`):

```
[setup]   http://192.0.2.5:8020/
[setup] the first browser to open it chooses the web password
```

The first browser to open the page chooses the password for it, with no code to look up, the way
Sonarr and Radarr do. Until then anyone on your network who opens the page first could choose it, so
open it soon after installing; CarolSync logs `[auth] web password set from <address>` either way.
Open it by IP address (as `install.sh` shows it), `localhost`, or a local name such as
`carolsync.local`: a public host name can't choose the first password, so another website can't
reach the page through your browser (DNS rebinding) and choose it for you. Any name signs in after.
The wizard listens on every network address of the host (`CAROLSYNC_SETUP_HOST` and
`CAROLSYNC_SETUP_PORT` change that).

It asks for the radio stream, FPP, your xLights layout file (and, for each accent such as a bow or a
hat, whether it lights and in what color), voices and the playlist, checking each answer as you go:
it listens to the stream, reads FPP's overlay models and playlists (it never
changes FPP), and draws each prop from the face in your layout. **Save and start** runs the same
checks as `check.py`, then writes `config.yaml`, `face_maps.json` and `token` (the access code, for
scripts and tools) to the config folder and starts CarolSync; that browser stays signed in.
`CAROLSYNC_TOKEN` in `.env` takes precedence over `token`, and with it set the wizard keeps that. An
existing `face_maps.json` is kept as
`face_maps.json.bak`. Every other setting starts at its default; change them later in the config
editor. The last step also says what to do in FPP: point the After Hours plugin at
`http://<carolsync-host>:8010/carolsync.mp3`, have your playlist start it, then line the mouths up
on the Sync card ([calibration.md](calibration.md)).

The wizard needs the sidecar (uid 10001) to be able to write the config folder, which `install.sh`
arranges, and `ICECAST_SOURCE_PASSWORD` in `.env`. It says so if either is missing.

## Opening it

- **On the sidecar host:** `http://127.0.0.1:8020/`.
- **From your laptop, nothing exposed:** `ssh -L 8020:127.0.0.1:8020 you@sidecar-host`, then open
  `http://127.0.0.1:8020/` locally.
- **From any machine on your LAN, a phone at the audience position included:** open
  `http://<host's LAN address>:8020/` and sign in with the web password; the browser stays signed in
  for 30 days. The setup wizard sets this up (`server.host: 0.0.0.0` and an access code in
  `config/token`). A `config.yaml` written by hand needs `server.host` set to the host's LAN address
  or `0.0.0.0`, and an access code: CarolSync refuses to listen beyond localhost without one (see
  [Sign-in](#sign-in)). Plain HTTP is fine on your own LAN; put a TLS reverse proxy in front for
  anything wider.

Up to 8 browsers can have the page open at once.

## What it shows

| Card | Contents |
|---|---|
| Now playing | The decoded title, when it started, and the gate (open or closed, and which playlists open it) |
| Health | The three `/healthz` checks: audio in and out, analyzer, FPP writes |
| Sync | The running `face_offset_ms`, with a slider and nudge buttons (below) |
| How it's running | Voice finder (analysis mode), on time this minute (hit rate), face updates, skipped, waiting to analyse (backlog), work per second of audio (compute per block), FPP response (write p50 / p95) and errors, stream restarts (relocks), songs, running for. Each has a `?` that explains it |
| Props | Each prop as it looks in your show, and a table of its shape, openness, eyes and lit state |
| Logs | The last 500 log lines, live, with level, tag and text filters (below) |
| Config editor | `config.yaml` as text, with Check and Save (below) |

Status updates once a second; the face preview ten times a second. The preview draws each prop's
pixels where its nodes sit in your xLights model, in the exact colors CarolSync sends to FPP. While
the gate is closed FPP shows nothing, and the preview shows what the prop would show, dimmed and
marked "not live". It is for monitoring, not for judging sync: calibrate by eye at the display.

## Sync

The Sync card sets `sync.face_offset_ms` at once, between 0 and 10000 ms: the slider applies when
you release it, and -100, -10, +10, +100 or a typed value apply immediately. Mouths move before
the sound: add. After the sound: subtract. The walkthrough is [calibration.md](calibration.md).

A change here isn't saved by itself: a restart goes back to `config.yaml`. While the two differ, the
card says "Not saved" and offers **Save ... ms to config.yaml**, which writes just that value into the
file (comments kept, with the config editor's checks and backup), so a restart keeps it. Save needs
the config folder writable, like the config editor; without that, the card says which line to set
instead. The FPP plugin's Sync section works the same way. The last change wins: editing `face_offset_ms` in
`config.yaml` (by hand or in the editor below) replaces a value set with the slider.

## Logs

The Logs card shows the sidecar's recent log lines (the last 500, the newest 200 when the page
opens) as they happen. Filter by level, by tag (`[icy]`, `[fpp]`, `[config]`, ...) or by text; Pause
holds new lines back and counts them. Scrolled up, the view stays where you are; at the bottom, it
follows new lines.

Secrets are replaced by `********` before a line is kept for the page: `ICECAST_SOURCE_PASSWORD`,
`ICECAST_ADMIN_PASSWORD`, `republish.source_pass` and `CAROLSYNC_TOKEN`, also in URL-encoded form.
ffmpeg's own messages appear here too, and are masked the same way in `docker compose logs` (ffmpeg
prints the Icecast URL, password included, when it cannot connect).

## Config editor

Open the "Config editor" card to see `config.yaml` as text, comments and all.

- **Check** runs the same checks as `check.py`: errors with the key and the fix, unknown keys with
  a did-you-mean, the face maps. It also lists which changes apply live (sync offset, director,
  colors, viseme settings) and which need a restart. After a save that needs one, **Restart now**
  restarts the sidecar (see Connections).
- **Save** checks first and refuses a config with errors. It also refuses if `config.yaml` changed
  on disk since you opened it, so a hand edit is never overwritten. It replaces the file in one
  step (a crash cannot leave it half written) and keeps the previous version as
  `config.yaml.bak`. The sidecar applies the live keys within about 2 s, as for a hand edit.
- **The Icecast source password**, if `config.yaml` holds one, is shown as `"********"`. Keep the
  `********` and the real value is kept (the comment after it may change); type a new value to change
  it. Save refuses a `********` it has no password to put back for. The password never reaches the
  browser, and is removed from every message the editor returns. If `config.yaml` holds it in a form
  the editor cannot hide (a multi-line value, a YAML anchor, a commented-out `# source_pass:` line),
  the editor refuses to open: move it to `ICECAST_SOURCE_PASSWORD` in `.env`, which is where it
  belongs anyway.
- **Not supported:** YAML anchors and aliases (`&name`, `*name`). Write the values out in full.

### Saving

The editor saves only when the sidecar, which runs as uid 10001, may write the config folder and
`config.yaml`. The folder too, because the editor writes a temporary file and `config.yaml.bak` next
to `config.yaml`. Otherwise it checks but cannot save: it says so, and shows no Save button. To edit
then, copy the lines you changed into `config.yaml` by hand; not the whole text, whose password line
is only a placeholder.

`install.sh` gives uid 10001 the folder, so the setup wizard can save there; the editor can then
save too. To set it up yourself:

```bash
sudo chown -R 10001 config
```

You then edit those files with `sudo` (or through the web UI). If you would rather keep your own
user as owner, any setup that gives uid 10001 write access to the folder and `config.yaml` works.

Anyone who can sign in can change your config, so on a LAN use a password nobody else knows and keep
the access code private. To keep the editor check-only, mount the folder read-only: in `compose.yaml`, change
`./config:/config` to `./config:/config:ro`.

## Sign-in

Browsers sign in with the web password chosen on the first visit. The Sign-in card changes it, which
signs every other browser out. A forgotten password: delete `web_password` from the config folder
(`sudo rm config/web_password`), and the next visit asks for a new one, as on the first run. Open
the page right away: until a password is chosen, the first browser to open it chooses one.

Scripts and tools that can't type a password, such as curl or Prometheus, send the access code as
`Authorization: Bearer <code>`. The Sign-in card shows it (Show, Copy) and can replace it with a new
one (New code), after which the old one stops working. When the code is `CAROLSYNC_TOKEN` from `.env`,
change it there instead. Apps paired under Connected apps, such as the FPP plugin, have their own keys
and keep working either way. Without an access code at all, CarolSync answers only on localhost and
needs no password.

## Connections

The Connections card shows the radio station CarolSync listens to, the FPP it sends the faces to,
and Home Assistant, each with how it is doing right now. Choose one to change it, Radarr style:

- **Test** checks the new value without saving it. For the radio station it listens for a few
  seconds and shows the station's name and song. For FPP it reads FPP's name and version, and lists
  any of your props it has no overlay model for, and any playlist the faces wait for that it
  doesn't have. **Find FPP** looks for FPP on this network, as the setup wizard does. For Home
  Assistant it signs in to the MQTT broker with the user name and password
  ([home-assistant.md](home-assistant.md)).
- **Save** tests first. If the test fails or finds something missing, it says what and offers
  **Save anyway**, for an FPP that is off for now or props you are about to add.
- Saving changes that one line of `config.yaml` (comments and the rest of the file stay as they
  are), through the config editor: the same checks, the same `config.yaml.bak`, and the same refusal
  if the file changed since the page read it. It needs the same write access (see Saving above).
  A `config.yaml` that writes the value some other way (on one line with its section, as a
  multi-line value) is left alone: the page says to use the config editor.
- Home Assistant saves the broker's address and user name in `config.yaml` (adding an `mqtt`
  section if there is none) and the password in `mqtt_password` next to it, never in `config.yaml`.
  Leave the password empty to keep the saved one; leave the address empty to turn it off.
- Every setting here takes effect at the next start. **Restart now** stops CarolSync the way `docker
  compose stop` does (the overlays are cleared), then starts it again in the same container. The
  faces pause for a few seconds and the page reconnects by itself. Until then the tile shows the
  value in use and the saved one. If `config.yaml` has errors (a hand edit, say), it refuses and
  CarolSync keeps running: fix them in the config editor first.

## Connected apps

Other apps, such as the [FPP plugin](https://github.com/dadcoachengineer/fpp-plugin-carolsync), connect
by asking, and you allow them here:

1. In the app, press Connect. It shows a 4-digit code.
2. A request shows at the top of this page with the app's name and the address it asked from. Type
   the code the app shows and press Allow (or Deny). This page never shows the code, so only the app
   in front of you can be allowed; three wrong codes deny the request.
3. The app gets its own key and appears under Connected apps. Remove takes the key away; your access
   code doesn't change.

A connected app's key reaches only the status, the face preview data and the sync offset (setting it,
and saving it to `config.yaml`): never the config editor, the log or connections. Keys are kept as hashes in `devices.json` next to
`config.yaml`, so allowing an app needs the same write access as saving from the editor. Requests
expire after 5 minutes; at most 3 wait at once, one per address. Requests, answers and removals are
logged (`[pair]`), without keys.

Keys live in `config/devices.json`. Setting CarolSync up again (a fresh install, or a new config
folder) starts with none, so an app connected before shows "Token rejected" until it connects
again: in the FPP plugin, **Connect to CarolSync** on its setup page, then Allow here.

An app that can't ask, such as Home Assistant's REST sensor, gets a key from **Add key** at the
bottom of the card: type its name, and the key is shown once. It is the same kind of key as an
allowed app's. For Home Assistant, MQTT on the Connections card is simpler
([home-assistant.md](home-assistant.md)).

## API

The page uses these endpoints; scripts can too (with `Authorization: Bearer $CAROLSYNC_TOKEN` when
a token is set). Writes must be `Content-Type: application/json`.

| Endpoint | Does |
|---|---|
| `GET /events` | Server-Sent Events: `status` once a second, `faces` ten times a second, `log` with new log lines |
| `GET /api/faces` | The `faces` event once: each prop's plan, who sings, and `px`, its RGB bytes (base64, 3 per node) |
| `GET /api/faces/layout` | Each prop's node grid from its xLights model: `{"w", "h", "pts": [[node, row, col], ...]}` |
| `GET /api/logs?since=N` | Log lines after sequence number `N` (the newest 200 without `since`), secrets masked |
| `GET /api/sync`, `PUT /api/sync` | Read or set the running offset: `{"face_offset_ms": 2150}` |
| `POST /api/sync/save` | `{}`: write the running offset into `config.yaml`. 409 if it isn't on a line the page can change, 403 if read-only, 422 if the file has other errors. `can_save` in the sync state says whether it can |
| `GET /api/config` | `config.yaml` as text (password masked), its `hash`, and whether saving is possible |
| `POST /api/config/check` | `{"text": ...}`: the check result, with `live` and `restart` lists |
| `PUT /api/config` | `{"text": ..., "base": <hash>}`: save. 409 if the file changed, 403 if read-only, 422 with the problems if it has errors |
| `GET /api/connections` | The radio station, FPP and MQTT broker addresses: saved `value`, the `running` one, and `restart` when they differ (mqtt also: `username`, `password_saved`, `password_from_env`); the `hash` to save with |
| `POST /api/connections/test` | `{"name": "stream", "fpp" or "mqtt", "value"}` (mqtt also takes `username`, `password`): test it without saving |
| `POST /api/connections/fpp/find` | FPP systems answering on this network: `{"found": [{"host", "name", "version"}]}` |
| `PUT /api/connections` | `{"name", "value", "base": <hash>}`: change that one value. 409 if the file changed or the value isn't on a line the page can change, 422 with the problems if the result has errors |
| `POST /api/restart` | Restart the sidecar cleanly, to use settings that need it. 409 with the reason if `config.yaml` would not load |
| `GET /api/pair` | Connection requests waiting for an answer, and the connected apps |
| `POST /api/pair/decide`, `POST /api/pair/remove` | `{"id", "allow": true, "code"}` answers a request (`"allow": false` needs no code); `{"id"}` removes a connected app |
| `POST /api/pair/add` | `{"name"}` makes a key for an app that can't ask; the answer holds it, once, as `token` |
| `POST /api/pair/request`, `POST /api/pair/poll` | For the app asking to connect; no sign-in. See Connected apps |
