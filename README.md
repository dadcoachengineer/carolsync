# CarolSync

Live lip-sync for xLights singing faces, driven by an internet radio stream.

Sequenced shows get hand-tuned singing faces in xLights. Radio interstitials, the music
between your sequences, usually get nothing. CarolSync listens to the stream your show plays,
separates the vocal in real time on a GPU, and drives your singing props through FPP pixel
overlays at 50 updates per second, a couple of seconds ahead of your speakers so the mouths
land on the words.

- **Any xLights singing face.** Import faces from your own `xlights_rgbeffects.xml`; the 10
  Papagayo mouth shapes, eyes, outline and any submodel accents (a bow, a hat) come across as-is.
- **Who sings what.** Tag props `voice: low` or `voice: high`; a male lead moves the low props,
  a soprano or choir the high ones, duets and mixed choirs move everyone.
- **Reads from the street.** Mouths close between syllables, eyes blink in breath gaps and close
  on held notes, and during instrumentals the faces smile and pulse their outlines on the beat.
- **Show-safe.** Faces run only while a named FPP playlist plays. Anything else (your sequenced
  show, FPP down, a config mistake) leaves the overlays off.
- **Song titles.** The upstream stream's now-playing title is republished on the local mount, in
  step with the delayed audio.

> Status: 0.2.0. The core pipeline runs nightly on one three-tree display. 0.2.0 adds config
> validation, health and metrics endpoints, structured logs and hot reload
> ([changelog](CHANGELOG.md)). A web UI is the next milestone ([roadmap](#roadmap)).

## How it works

```
 radio stream ──► CarolSync host (Docker) ──────────────────────────────────────────────────┐
   (ICY/MP3)      IcyReader ─► ffmpeg decode ─► 20 ms frames ─┬─► Demucs vocal stem ─► viseme│
                                                              │    classifier + director     │
                                                              │      results[frame]          │
                                                              └─► delay ring ─► local Icecast│──► FPP After Hours ─► speakers
                                                                                              │
                  face worker: at media_time(frame) + face_offset_ms ─► FaceRig ─► PUT overlay│──► FPP pixel overlays ─► props
                                                                                              │
                  gate: polls FPP; faces only while your interstitial playlist plays          │
 ─────────────────────────────────────────────────────────────────────────────────────────────┘
```

The audio FPP plays is CarolSync's own re-stream, held back by `delay_ms`. That hold is the
analysis budget: the vocal separator needs about 2 s of lookahead, so each face frame is
computed before its audio leaves the box. `face_offset_ms` then covers the rest of the path to
your speakers (Icecast, FPP's player buffer, your FM or speaker chain). See
[docs/architecture.md](docs/architecture.md) for the design and the reasons behind it.

## Requirements

| | Recommended | Minimum |
|---|---|---|
| Host | Linux with Docker and the NVIDIA Container Toolkit | Any Docker host |
| GPU | NVIDIA, 4 GB+ VRAM (Demucs uses ~1.5 GB; compute ~0.2 s per 1 s block on an RTX 4080) | None: `analysis.mode: midside` (CPU, works best on center-panned vocals) |
| FPP | 8.x or later (tested on 10.5), with the After Hours plugin | |
| Props | xLights Custom models with a Face definition of type Node Ranges | |
| Network | Host and FPP on the same LAN | |

## Quick start

**1. Get the code and secrets in place**

```bash
git clone https://github.com/dadcoachengineer/carolsync && cd carolsync
cp .env.example .env            # set two long random passwords
cp config.example.yaml config/config.yaml
```

**2. Import your faces from xLights**

```bash
python tools/import_xlights.py /path/to/xlights_rgbeffects.xml --list
python tools/import_xlights.py /path/to/xlights_rgbeffects.xml \
    --map "Singing Tree 1=CS_Tree1" --map "Singing Tree 2=CS_Tree2" \
    -o config/face_maps.json
python tools/preview_faces.py config/face_maps.json preview.png   # every prop, every mouth
```

The name after `=` is the FPP pixel overlay model you will create in the next step. The importer
prints each prop's channel count. Try it first on the bundled `examples/demo_layout.xml`.

**3. Set up FPP:** one pixel overlay model per prop, the After Hours plugin pointed at
`http://<carolsync-host>:8010/carolsync.mp3`, and a playlist named to match `gate.playlists`.
Step by step: [docs/fpp-setup.md](docs/fpp-setup.md).

**4. Edit `config/config.yaml`:** the four sections marked REQUIRED (`upstream.url`,
`faces.maps`, `fpp.host`, `fpp.overlays` with channels and `voice:`). Then check it:

```bash
pip install pyyaml pydantic                     # once, if you run the check outside Docker
python sidecar/check.py config/config.yaml      # or: docker compose run --rm --no-deps sidecar python check.py
```

It reports every problem with the key and the fix (a wrong `voice:`, an overlay with no face in
`face_maps.json`, a `channel_count` smaller than the face) and exits non-zero on errors. The
sidecar runs the same checks at startup and exits with code 2 if any fail.

**5. Run**

```bash
docker compose up -d --build     # first build ~5-8 GB: CUDA torch + baked Demucs weights
docker compose logs -f sidecar
```

Healthy startup:

```
[run] CarolSync 0.2.0
[engine] demucs on cuda, align 1.0s, latency 2.0s
[run] mode=demucs budget=4.5s separator latency=2.0s + compute
[run] streaming
[http] listening on http://127.0.0.1:8020 (web UI, /healthz /status /metrics)
[stats] mode=demucs hit=100.0% backlog=0.0s compute=0.21s/block updates=2875/min skipped=49 write_ms p50/p95=5/7 gate=open relocks=0
```

`docker compose ps` shows the sidecar as `(healthy)` within a minute; the healthcheck polls
`/healthz`.

**6. Calibrate sync** once, standing where your audience stands: [docs/calibration.md](docs/calibration.md).

No GPU: see [docs/cpu-only.md](docs/cpu-only.md) (remove the GPU reservation, build with CPU
PyTorch, `analysis.mode: midside`).

Upgrading from 0.1.0: [docs/upgrading.md](docs/upgrading.md).

## Reading the stats line

Every 60 s the sidecar logs one `[stats]` line:

| Field | Healthy | If not |
|---|---|---|
| `mode` | `demucs` | `midside`: Demucs was too slow (GPU contention, or CUDA not visible in the container); it retries every `fallback.retry_s` |
| `hit` | above 98% | raise `sync.delay_ms` |
| `updates` | ~3000/min while the gate is open | a low count with `skipped` high means the face worker is falling behind: check `write_ms` |
| `write_ms p50/p95` | under ~15 ms | FPP or network is slow; overlays are written in parallel over keep-alive connections |
| `gate` | `open` during your interstitial | `closed` the rest of the time, by design |
| `relocks` | 0 to a few per hour | each is a stall or reconnect upstream; frequent relocks point at the stream or your uplink |

### Structured logs

Set `LOG_FORMAT=json` in `.env` to get one JSON object per line instead, for Loki, Elasticsearch
or `jq`:

```json
{"ts": "2026-12-14T18:30:00.123-06:00", "level": "info", "tag": "stats", "msg": "mode=demucs hit=100.0% ...", "mode": "demucs", "hit_pct": 100.0, "updates": 2875, "skipped": 49, "backlog_s": 0.0, "compute_s": 0.21, "fpp_errors": 0, "write_ms_p50": 5, "write_ms_p95": 7, "gate": "open", "relocks": 0}
```

`tag` is the bracketed prefix from the human format (`run`, `config`, `engine`, `fpp`, `icy`,
`gate`, `face`, `stats`, `ffmpeg`), and `level` is `info`, `warning` or `error`. ffmpeg's own
messages and crash tracebacks (in `exc`) are wrapped too, so every line parses.

### Web UI

Open `http://127.0.0.1:8020/` on the sidecar host (or an SSH tunnel to it) for a live status page:
health, the now-playing title, gate and pipeline numbers, updated every second, and a face preview:
a neutral drawing of each prop with the mouth shape, eyes and outline it is showing, ten times a
second. The real prop changes mouth brightness with openness, not size, and the preview does the
same. It is for monitoring; calibrate sync by eye at the display ([docs/calibration.md](docs/calibration.md)).

The Sync card changes `sync.face_offset_ms` at once (0 to 10000 ms), for calibration without
editing files. It does not write `config.yaml`: a restart goes back to the file's value, and the
card shows both values and the line to copy in until they match. Editing `face_offset_ms` in
`config.yaml` replaces a value set in the web UI. API: `GET`/`PUT /api/sync`
(`{"face_offset_ms": 2150}`, `Content-Type: application/json`). On another machine, set `server.host` and `CAROLSYNC_TOKEN` (see
[Security notes](#security-notes)); the page then asks for the token once and keeps you signed in for 30 days
on that browser. Up to 8 browsers can watch at once.

### Status endpoints

The sidecar serves three read-only endpoints on `127.0.0.1:8020` (set `server.host` and
`server.port`; `server.enabled: false` turns them off). Without `CAROLSYNC_TOKEN` they answer
only to localhost. With it, every endpoint except `/healthz` needs
`Authorization: Bearer $CAROLSYNC_TOKEN`; for Prometheus, set `authorization: {credentials: ...}`
in the scrape config.

| Endpoint | What it returns |
|---|---|
| `/healthz` | 200 when audio is flowing in and out, the analyzer is alive, and FPP was written in the last `server.stale_s` seconds (or the gate is closed); otherwise 503. The body names the failing check. |
| `/status` | JSON: mode, counters, backlog, FPP write times, gate, relocks, the now-playing title, and each prop's current mouth shape. |
| `/metrics` | Prometheus text format: the `[stats]` numbers as counters and gauges (`carolsync_face_updates_total`, `carolsync_fpp_write_seconds`, `carolsync_gate_open`, ...). Hit rate is `rate(carolsync_face_updates_total{result="hit"}[5m]) / rate(carolsync_face_updates_total[5m])`. |

```bash
curl -s localhost:8020/status | jq '.now_playing, .props'
```

If the port is taken, the sidecar logs an `[http]` error and keeps driving the faces.

## Tuning

All knobs live in `config/config.yaml`. The sidecar checks the file every 2 s and validates any
edit before using it:

- `sync.face_offset_ms`, `director.*`, `faces.colors` and `analysis.visemes` apply live
  (`[config] applied live: ...`). A new director starts fresh (who sings, blink timers); new viseme
  settings take effect from the next analysis block.
- Anything else logs `[config] restart required to apply: ...` and keeps the old values until
  `docker compose restart sidecar`. So does a new `face_maps.json`.
- An edit with errors logs each one (`[config] reload rejected: ...`) and changes nothing.

| Symptom | Knob |
|---|---|
| Mouths early or late against the speakers | `sync.face_offset_ms` (the only sync knob) |
| Mouths jittery | `analysis.visemes.min_hold_ms` up (110 to 160) |
| Mouths sluggish | `min_hold_ms` down, `release_ms` down |
| Mouths open on backing vocals or noise | `analysis.visemes.gate_on` up (0.14 to 0.2) |
| Quiet singers never open | `gate_on` down, `abs_floor` down |
| Too few or too many closures between syllables | `director.articulation.close_ratio` up or down |
| Wrong props sing | `director.voices.male_max_hz` / `female_min_hz`, or `mode: all` |
| Accent submodel should light | `faces.colors.accents: {SubmodelName: [r, g, b]}` |

## Security notes

- The Icecast passwords live only in `.env`, which is git-ignored. Generate them; don't reuse.
- Icecast listens on port 8010 of the host. Keep it on your LAN (don't port-forward it).
- The sidecar talks to FPP's unauthenticated HTTP API, as every FPP integration does. It only
  enables, clears and writes the overlays named in your config; it never creates or resizes overlays.
- The status endpoints listen on localhost by default and then answer only requests addressed to
  localhost (so a web page in your browser cannot reach them by DNS rebinding). To bind
  `server.host` to a LAN address, set `CAROLSYNC_TOKEN` (16+ characters) in `.env`; the sidecar
  refuses to listen beyond localhost without it. The token is never logged. Use plain HTTP only
  on your own LAN; put a TLS reverse proxy in front for anything wider.
- Only re-stream audio you have the right to play. CarolSync re-streams locally to your own FPP.

## Limitations

- Mouth shapes come from acoustics, not lyrics. On holiday pop the classifier picks the right
  mouth group about half the time; the visible win comes from timing (opens, closures, holds).
  Lyric-aligned mouths are on the roadmap.
- Pitch-based voice split can't tell a tenor duet from a single tenor; everyone sings both.
- One stream, one host, up to a handful of props per instance (tested with three).
- Icecast 2.4's `status-json.xsl` returns characters outside Latin-1 in song titles as XML
  entities (`&#339;`). Titles CarolSync shows are decoded; if you read the title from Icecast
  yourself, decode it the same way (`decode_title` in `sidecar/icy.py`: numeric entities and the
  five XML names only, not `html.unescape`, which also rewrites text like `&notes`).

## Roadmap

- **0.3 web UI:** live status, face preview, config editor, a sync slider for calibration, logs.
- **Later:** an FPP plugin page; lyric-aligned mouths from synced lyrics where available.

## Development

```bash
pip install -r requirements-dev.txt
python -m pytest -q tests
```

Tests cover the viseme classifier on synthetic sung vowels, frame alignment with a lagged
separator, fallback and catch-up, media-clock scheduling under bursty arrival, the director,
the FPP client against a mock of the FPP 10.5 overlay API, the playlist gate, ICY title
handling (against a real Icecast when `icecast2` and `ffmpeg` are installed), the importer,
the config schema (including that its defaults match the code's), logging, telemetry, the
status endpoints, hot reload, and clean shutdown of the real sidecar process.

## License

MIT. See [LICENSE](LICENSE). Demucs (MIT) by Meta; FPP and xLights are separate projects
not affiliated with CarolSync.
