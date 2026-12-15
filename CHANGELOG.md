# Changelog

## Unreleased

- Config schema (pydantic v2) for all of config.yaml. Errors name the key and the fix instead of a
  KeyError traceback; unknown keys are warnings with a did-you-mean. Defaults are unchanged.
- Overlays are checked against the face maps at startup: every overlay needs a face, and
  `channel_count` must be at least nodes x 3 (previously the extra nodes were silently dropped).
  Duplicate overlay names are an error; overlapping channel ranges and accent colors with no
  matching submodel are warnings.
- `python sidecar/check.py config.yaml` validates a config without starting the pipeline.
- The sidecar exits with code 2 on config errors.
- The default for `gate.playlists` is now `["CarolSync"]`, matching config.example.yaml.
- `LOG_FORMAT=json` writes one JSON object per line (`ts`, `level`, `tag`, `msg`); `[stats]`
  lines carry their numbers as fields, and ffmpeg output and crash tracebacks are wrapped too.
  The default human format is unchanged.
- Telemetry object behind the `[stats]` line: lifetime counters alongside the per-minute window
  (fixes counts lost when the window reset raced the face worker), last audio and FPP write
  times, the now-playing title, and each prop's current plan. Groundwork for /status and /metrics.
- Status server (FastAPI + uvicorn, background thread, `server:` config, default 127.0.0.1:8020):
  `/healthz` (200 only while audio flows, the analyzer runs and FPP writes are fresh or the gate
  is closed), `/status` (JSON snapshot including each prop's shape and the decoded title) and
  `/metrics` (Prometheus). The config check warns on a non-localhost bind.
- `/status` names the singing voice part `low`/`high`/`all`, as in the config.
- uvicorn's warnings and errors appear under `[http]`.
- Hot reload: config.yaml is checked every 2 s and validated before use. `sync.face_offset_ms`,
  `director.*`, `faces.colors` and `analysis.visemes` apply live; other changes log "restart
  required"; an edit with errors is rejected and the running config stays. Calibration no
  longer needs a restart per step.
- `icy.decode_title()` decodes XML character escapes in song titles (`&#339;` from Icecast 2.4's
  status-json); titles CarolSync exposes are decoded.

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
