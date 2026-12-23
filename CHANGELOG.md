# Changelog

## 0.4.3 (2026-12-23): every tap counts

### Fixed

- After an upgrade, a browser could keep last version's `app.js` or `app.css` with the new page
  until a hard refresh. The page's files now tell the browser to check for a newer copy each time
  (a quick "not changed" answer when nothing has), on the running page and the setup page (#100).

### Changed

- Sync card: every tap on the nudge buttons counts. Taps made before CarolSync answered the one
  before used to be lost; now they add up, and Save pressed meanwhile saves the final value (#98).
  The nudge row fits a 320 px phone, a slider dragged back to where it started no longer freezes
  the value shown, and a typed value over the limit shows as the limit. The FPP plugin's Sync
  section does the same.
- The log names the connected app that changed or saved the sync offset, such as
  `from the connected app FPP fpp-demo`, instead of "the web UI" (#94).
- Save no longer logs a second `[config] applied live: sync.face_offset_ms ...` line when CarolSync
  reloads the file it just wrote: that reload changes nothing that runs (#94).
- Each relock is logged, with how far the stream's timing jumped: `[clock] relock 1: audio 2.3 s late
  (the stream stalled)`. Before, only the counter went up (#96).
- Docs: upgrading an install checked out at a tag, what upgrading keeps, opening the page right away
  to choose the first password, and where a stopped CarolSync shows in Home Assistant (#92).
- Docs: a phone at the audience position signs in with the web password; it no longer needs
  `CAROLSYNC_TOKEN` (#101).

## 0.4.2 (2026-12-15): the Sync card saves

### Added

- The Sync card can save. A value set with the slider or the nudge buttons used to be lost at the
  next restart unless you copied it into `config.yaml` by hand, and the card only said so in small
  print. Now the card says "Not saved" while the two differ, and **Save ... ms to config.yaml**
  writes just that value into the file (comments kept, same checks and backup as the config editor),
  so a restart keeps it (#88). A connected app's key can save the offset too, so the FPP plugin's
  Sync section can offer the same Save; the sync state's new `can_save` says whether saving is
  possible (the config folder must be writable). Nothing else in `config.yaml` is open to app keys.

## 0.4.1 (2026-12-15): better mouths, faster restarts

### Fixed

- After a restart, Icecast can still hold the mount for a few seconds and refuse the new stream
  (403). That used to print four raw ffmpeg errors and stall the main loop for a second on each
  retry. Now it logs one line (`Icecast still holds /carolsync.mp3 from the last run; retrying`),
  retries without blocking, and logs `streaming to ...` once connected. A 403 that lasts past 15 s
  logs one error naming the likely causes (another source on the mount, or Icecast's source limit)
  and retries every 10 s
  ([#79](https://github.com/dadcoachengineer/carolsync/issues/79)).
- The decoder took about 8 s after every start or restart to produce audio, then delivered it in
  one burst, so the analyzer logged `midside behind by 5-7s; dropped ... stale block(s)`. It probed
  the piped stream's format for that long. It now decides from the first 8 KB and decodes after
  about a second. MP3, AAC and Ogg streams are still detected, also when joined mid-frame. ffmpeg's
  "detected only with low score" note about the short probe is logged as info
  ([#81](https://github.com/dadcoachengineer/carolsync/issues/81)).

### Changed

- A phrase ends at rest. When the singer stops, the mouth used to show the closed-lips shape (MBP)
  for about 125 ms before resting, about 20 times a minute on radio songs; on props where MBP is
  drawn wider than rest, each phrase ended with a flash. Now, if the lips close and the voice
  doesn't come back, those frames show rest. Closures between syllables, where the voice returns,
  are unchanged. On by default; `analysis.visemes.phrase_end_rest: false` restores the old
  behaviour, live.
- A sung note keeps its vowel. When the vowel matcher can't place a frame in the middle of a note,
  the mouth holds the note's last vowel instead of dropping to `etc`; a dip or an unvoiced sound ends
  the note. On ten radio songs, `etc` fell from about a third of all singing to about a fifth, with
  slightly less flicker. On by default; `analysis.visemes.hold_vowel: false` restores the old
  behaviour, live.

## 0.4.0 (2026-12-15): setup wizard and connected apps

The audio pipeline and sync timing are unchanged from 0.3.0. Faces differ only where a 0.3.0
config hit one of the fixes below (a reversed node range; `male`/`female` voice names with no
`voice:` tags). Upgrading from 0.3.0: [docs/upgrading.md](docs/upgrading.md).

### Added

- `check.py` (and startup, hot reload and the config editor) warns about configs that pass but run
  differently from what was probably meant (#22):
  - `gate.playlists` not set: the faces run only while a playlist named `CarolSync` plays.
  - No `voice:` tags, or tags on one side only: the low/high split is off and every prop sings
    every part. Tagging every prop `voice: any` says that is intended.
  - Face map keys CarolSync does not use (for example a `"bow"` range outside `"accents"`).
  - An unknown `faces.colors.*_rgb` key now points to `faces.colors.accents`.
- `GET /api/faces` (the preview data once, for clients that poll) and `GET /api/faces/layout`
  (each prop's node grid). The `faces` event carries `px`: each prop's RGB bytes, base64.
- Importer: faces from any vendor's singing prop. It now reads Single Nodes faces (by node name,
  including the model's own node names), faces on Matrix and Tree models (node positions laid out
  as xLights does, with start corner, zigzag and alternate nodes), 3D Custom models (front view),
  and the newer CustomWidth/CustomHeight fields. `--list` says why a prop can't be used.
- `/status` has `voices`: each prop's part from the running director (`low`, `high`, `any` for an
  untagged prop that sings only when everyone does, `all` when there is no low/high split). With
  `director.singers` it tells who is singing right now. For the FPP plugin's status page.
- Setup wizard. With no `config.yaml`, the sidecar serves a setup wizard instead of exiting and
  logs its address. It listens to the radio stream, finds FPP on the network and reads its overlay
  models and playlists (read-only), reads every singing prop from the xLights layout (drawn from its
  own lights and matched to FPP by name), asks for voices and the playlist, and writes
  `config.yaml`, `face_maps.json` and `token` (the access code; `CAROLSYNC_TOKEN` wins) after the
  same checks as `check.py`. Then it starts CarolSync, with the browser still signed in.
- Web password. The first browser to open the page chooses a password, with no code to look up
  (CarolSync logs the address it was set from); browsers then sign in with it. The Sign-in card
  changes it (other browsers are signed out) and shows, copies or replaces the access code that
  scripts and tools send as a Bearer token. Deleting `config/web_password` asks for a new password.
  Sign-in cookies from before are no longer valid.
- Connect apps by approval: an app (the FPP plugin) asks to connect and shows a 4-digit code; you
  type that code in the web UI and press Allow.
- Home Assistant over MQTT: set the broker on the Connections card and CarolSync appears as a
  device by MQTT discovery, with nothing to install in Home Assistant: Running (the broker's last
  will turns it off), Faces singing, Now playing, On time, Face offset (settable), a Restart button,
  and diagnostics. The password stays out of `config.yaml` (`config/mqtt_password`, or
  `MQTT_PASSWORD` in `.env`). New `mqtt` config section; new dependency `paho-mqtt`.
- **Add key** under Connected apps makes a key for an app that can't ask, such as Home Assistant's
  RESTful integration (`docs/home-assistant.md`). The app gets its own key, limited to status, face
  previews and sync, listed under Connected apps with Remove. Keys are stored hashed in
  `config/devices.json`. `/healthz` names the app, version and host, for finding CarolSync on the network.
- Connections card in the web UI: the radio station, FPP and Home Assistant, each with Test, Save
  and, since each needs one, **Restart now**. Test uses the setup wizard's checks and names props and playlists the
  FPP doesn't have; Save changes only that line of `config.yaml`, through the config editor's checks
  and backup. `POST /api/restart` stops cleanly (overlays cleared) and starts again in the same
  process; the config editor offers it after a save that needs a restart.
- `install.sh`: creates `.env` with random passwords, picks the GPU or CPU build
  (`compose.override.yaml` on a host with no NVIDIA GPU), lets the sidecar write `./config`, starts
  CarolSync and prints the wizard link.
- `/status` has `stream`: the `port` and `mount` FPP's After Hours plugin plays (`host` only when
  Icecast runs on another computer). The FPP plugin uses it to check that After Hours plays
  CarolSync's stream (#74).

### Changed

- The web pages' icon is a singing tree, drawn node for node from a real prop, singing.
- Web UI wording: plain names with a `?` tooltip on every number ("On time" for hit rate,
  "Stream restarts" for relocks, "Faces on: <playlist> is playing" for the gate), and tooltips on
  the Sync and Props cards. Tooltips stay on screen and open on keyboard focus too.
- `compose.yaml` mounts `./config` read-write. Saving still needs uid 10001 to own the folder, which
  `install.sh` arranges, so an existing install stays check-only until you change its owner. Mount
  it `:ro` to keep the editor check-only for good.
- The status server takes its token from `config/token` when `CAROLSYNC_TOKEN` is not set.
- The importer's code moved to `sidecar/xlights.py`, shared with the wizard; `tools/import_xlights.py`
  works as before.
- Web UI: the face preview draws each prop's real pixels where its nodes sit in your xLights
  model, in the exact colors sent to FPP, instead of a generic face. Dimmed while the gate is
  closed.
- The ports are set in `.env`: `CAROLSYNC_PORT` (the web page, 8020) and `CAROLSYNC_STREAM_PORT`
  (the stream FPP plays, 8010). `compose.yaml`, setup mode, the healthcheck, the wizard's last step
  and `install.sh` all follow them, and they are the defaults for `server.port` and
  `republish.icecast_port`, so a `config.yaml` that sets those still wins. The wizard no longer
  writes `server.port`. `install.sh` stops before starting when another program has a port (#48).
- Find FPP asks this computer's real network (up to a /22) instead of always a /24, and when it
  finds nothing it says where it looked and to type the address of an FPP on another network (#56).
- The README and the setup wizard's last step name FPP's After Hours Music plugin as a requirement, and
  `docs/fpp-setup.md` names its playlist command as FPP shows it, "FPP After Hours Plugin - Start" (#72).
- The step-by-step install moved from the README to `docs/manual-install.md` (#71). `docs/web-ui.md`
  says that setting CarolSync up again means each connected app connects again (#67).

### Fixed

- FPP overlay models with a space in their name (`Caroler Left`) never got a face: the name went
  into FPP's API paths as-is, and every write, enable and clear for that model failed. Names are
  now percent-encoded (#69).
- Sign-in card: after **New code**, the code stays hidden; Show or Copy gets it (#64).
- A restart from Home Assistant is logged as from Home Assistant, not the web UI (#65).
- Setup wizard: the line above the props counts the ticked props as you tick them (#66).
- Restart now paused 5 s between stopping and starting again: the stream's ffmpeg ignores SIGTERM
  while it waits on its input, so the restart waited out its timeout every time. Its input is now
  closed first, and it stops at once (#61).
- `check.py` and startup no longer warn that `server.host: 0.0.0.0` needs a token when
  `CAROLSYNC_TOKEN` or the wizard's `config/token` is there (#58).
- ffmpeg's "Guessed Channel Layout" line is logged as info, not a warning on every start (#59).
- The FPP health line and Connections tile name the playlist the faces wait for, as the header
  does, instead of "your CarolSync playlist" (#60).
- The Icecast container failed on every start after its first: a host reboot, a Docker restart or
  `docker compose stop` then `start` left no listener stream until the container was recreated. Its
  entrypoint rewrote its config in `/tmp`, which the kernel's `fs.protected_regular` (on by default
  in Ubuntu) refuses to root for a file another user owns. The config now lives in `/etc/icecast2`,
  readable by Icecast only (#44).
- Setup wizard (#46): accents such as a bow or a hat stayed dark, because the wizard never asked
  for their color; the props step now has a color for each, saved to `faces.colors.accents`. After
  saving, it says which stream address FPP's After Hours plugin should play and that the chosen
  playlist has to start it. When no prop's name matches an FPP overlay model, it says to tick each
  prop and pick its model.
- Importer and setup wizard: a submodel made only of face parts (vendor models often name `Eyes
  Open` or `Mouth Open` as submodels) is no longer an accent, so it can't paint over the eyes and
  mouth. Each accent in the wizard has a Lit switch; Off leaves it dark. FPP models another prop
  already uses are marked in the wizard's pickers (#49).
- `install.sh` checks that Docker works before anything else, and says how to fix it (the docker
  group, or starting Docker). Before, a user who couldn't reach Docker got the CPU-only build
  written quietly. It also says when an NVIDIA GPU is there but Docker can't use it yet, and a rerun
  that finds a usable GPU removes the CPU-only settings an earlier run wrote (#51).
- The sidecar image builds on 64-bit ARM hosts (Raspberry Pi 5, Apple Silicon): Demucs's `sphn`
  dependency has no Linux ARM wheels, so those builds now install a compiler and the Opus headers
  for it, and remove them again. x86-64 images are unchanged (#37).
- `docker compose ps` no longer shows the sidecar `unhealthy` while it waits for the setup wizard;
  the healthcheck (`healthcheck.py`) counts setup mode as healthy. `/healthz` itself still answers
  503 then (#38).
- The setup wizard answers a malformed save request with its plain "Some answers need another look"
  instead of a 500 (#39).
- Config editor (#23):
  - Saving after editing or deleting the comment on the masked `source_pass` line wrote the
    literal `********` as the Icecast password. The masked value is now restored however the comment
    changed, and a `********` with no password to restore is refused.
  - A commented-out `# source_pass:` line or a password set through a YAML anchor reached the
    browser; the editor now refuses to open such a file.
  - `config.yaml.bak` is created with the config file's permissions (it holds the password too).
  - Save refuses a config with no Icecast password anywhere, as the sidecar would refuse to load it.
  - YAML anchors and aliases are refused, and checks run off the server's event loop, so a small
    nested-alias text can no longer stall the status server.
- Status server (#24):
  - The login limit (5 failures per minute per client) could be outrun by many logins sent at
    once; each attempt is now counted before its body is read.
  - Request bodies are capped (4 KiB for `/login` and `/api/sync`, 512 KiB for the config API),
    chunked bodies included, with 413 past the cap.
  - `/api/` writes need a Content-Type of exactly `application/json` (parameters such as
    `charset` allowed); a type that only contained that text was accepted.
  - `PUT /api/sync` with a huge integer answered 500; it now gets the 400 range error.
- `director.voices.male` / `female` (the legacy names for `low` / `high`) were ignored when no
  overlay had a `voice:` tag, so every prop sang every part (#22).
- Importer: a dense Custom model, which xLights saves as the full grid (`CustomModel`) instead of
  `CustomModelCompressed`, failed with "no CustomModelCompressed node data".
- A reversed node range in a face map (`48-1`, which xLights accepts) lit nothing; it now lights
  the same nodes as `1-48`.
- Importer: props with RGBW or single-color pixels are refused with the reason instead of
  producing a face map that lights the wrong channels.

## 0.3.0 (2026-12-14): web UI

Pipeline, sync and face rendering are unchanged. Upgrading from 0.2.0: [docs/upgrading.md](docs/upgrading.md).

### Added

- Access control for the status server (`sidecar/auth.py`). `CAROLSYNC_TOKEN` (16+ characters)
  turns on token auth: every route except `/healthz` needs `Authorization: Bearer <token>` or a
  session cookie from `POST /login` (HttpOnly, SameSite=Strict, derived from the token, so
  changing the token signs everyone out). Failed logins are limited to 5 per minute per client.
  Writes from another origin are refused.
- Web UI at `/`: health, now playing, gate, pipeline numbers and each prop's shape, live over
  Server-Sent Events (`/events`, one update per second, at most 8 viewers). A login page when
  `CAROLSYNC_TOKEN` is set. Strict Content-Security-Policy (no inline script), and all page text
  is set as text, so a song title cannot inject markup.
- Face preview in the web UI: each prop drawn with its current mouth shape (all ten Papagayo
  shapes), openness as brightness, eyes and outline dimming, ten times a second over a light
  `faces` event (`Telemetry.faces_view()`).
- Sync slider in the web UI and `GET`/`PUT /api/sync`: sets the running `sync.face_offset_ms`
  at once (0 to 10000 ms), logged as `[sync]`, with the low-budget warning. It is not written to
  config.yaml; the page shows the file's value and the line to copy. The last change wins: editing
  `face_offset_ms` in config.yaml replaces a web value. Writes to `/api/` must be JSON.
- Config editor in the web UI and `/api/config`: config.yaml as text (comments kept), checked with
  check.py's checks plus which changes apply live or need a restart. Save refuses errors and
  edits that raced a change on disk, writes atomically and keeps `config.yaml.bak`; hot reload
  then applies it. Off unless the config folder is writable (compose mounts it read-only). The
  Icecast password is masked and never leaves the server.
- Log tail in the web UI and `GET /api/logs`: the last 500 log lines, live over `/events`, with
  level, tag and text filters and pause. Icecast passwords and the token are masked (also
  URL-encoded) before a line is kept.
- [docs/web-ui.md](docs/web-ui.md): opening the UI, each card, the sync slider, the editor and how
  to let it save, and the API.

### Changed

- Without `CAROLSYNC_TOKEN`, the status server answers only requests addressed to localhost, and
  refuses to start on a non-localhost `server.host` (an `[http]` error; the faces keep running).
  A token shorter than 16 characters is refused the same way.
- `check.py`'s checks moved to `config.review()` so the editor runs the same ones; its output is
  unchanged.

### Fixed

- ffmpeg's error lines no longer put the Icecast source password in the container log: when the
  push cannot connect, ffmpeg prints its output URL with the password. ffmpeg's stderr now passes
  through the sidecar, which masks registered secrets (human format: the raw line otherwise
  unchanged). Its lines also reach the web UI's log tail in both formats (#16).
- Hot reload no longer reports a change to an unknown (misspelled) key as "restart required"; it
  is only warned about, with the did-you-mean, as the config editor already did (#17).

## 0.2.0 (2026-12-14): hardening

Pipeline, sync and face rendering are unchanged. Upgrading from 0.1.0: [docs/upgrading.md](docs/upgrading.md).

### Added

- Config schema (pydantic v2) for all of config.yaml. Errors name the key and the fix instead of a
  KeyError traceback; unknown keys are warnings with a did-you-mean. Defaults are unchanged.
- Overlays are checked against the face maps: every overlay needs a face, and duplicate overlay
  names are errors; overlapping channel ranges and accent colors with no matching submodel are
  warnings.
- `python sidecar/check.py config.yaml` validates a config without starting the pipeline.
- Status server (FastAPI + uvicorn, background thread, `server:` config, default 127.0.0.1:8020):
  `/healthz` (200 only while audio flows, the analyzer runs and FPP writes are fresh or the gate
  is closed), `/status` (JSON: counters, timings, gate, the now-playing title, each prop's shape,
  the singing part as `low`/`high`/`all`) and `/metrics` (Prometheus). The config check warns on
  a non-localhost bind. A bind failure is logged under `[http]` and is not fatal.
- Compose healthcheck on `/healthz`.
- Hot reload: config.yaml is checked every 2 s and validated before use. `sync.face_offset_ms`,
  `director.*`, `faces.colors` and `analysis.visemes` apply live; other changes log "restart
  required"; an edit with errors is rejected and the running config stays. Calibration no
  longer needs a restart per step.
- `LOG_FORMAT=json` writes one JSON object per line (`ts`, `level`, `tag`, `msg`); `[stats]`
  lines carry their numbers as fields, and ffmpeg output, uvicorn errors and crash tracebacks are
  wrapped too. The default human format is unchanged.
- `icy.decode_title()` decodes XML character escapes in song titles (`&#339;` from Icecast 2.4's
  status-json); titles CarolSync exposes are decoded.
- Docs: running without a GPU ([docs/cpu-only.md](docs/cpu-only.md)) and upgrade notes.

### Changed

- `channel_count` below a face's nodes x 3 is an error (0.1.0 silently left the extra nodes dark).
- Config values are type-checked; an unknown `analysis.mode` is an error (0.1.0 ran `energy`).
- The sidecar exits with code 2 on config errors, and refuses to start without an Icecast source
  password.
- The default for `gate.playlists` is now `["CarolSync"]`, matching config.example.yaml.
- The `[stats]` counters live in a thread-safe telemetry object with lifetime totals, so counts
  are no longer lost when the per-minute reset races the face worker.
- The ICY user agent reports the version (`CarolSync/0.2.0`).
- CI uses `actions/checkout@v5`.

### Fixed

- SIGTERM/SIGINT now stop the sidecar, with overlay teardown, while the upstream is down. It
  previously stayed blocked reading the decoder until Docker's stop timeout killed it (#6).

## 0.1.0 (2026-12-14): first public release

Extracted from a working home installation (three singing trees, holiday radio interstitial,
one season of live use), generalized for any xLights face model.

- Live pipeline: ICY stream -> Demucs vocal stem (GPU) -> 10-shape viseme classifier -> FPP pixel overlays at 50 fps.
- Media-clock face scheduling: faces follow each frame's position in the audio, not network arrival bursts.
- Director: low/high voice split by vocal pitch, syllable closures, instrumental idle pulses on beats, blinks.
- Playlist gate: faces only while a named FPP playlist plays; fails closed.
- Song titles: upstream ICY StreamTitle republished frame-aligned on the local mount.
- Resilience: Demucs backlog catch-up, midside fallback with retry, push respawn, keep-alive parallel FPP writes.
- tools/import_xlights.py: face maps from any xLights Custom model with a NodeRange face; submodels become accents.
- tools/preview_faces.py: contact sheet of every mouth shape per prop.
