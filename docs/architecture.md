# Architecture

## Pipeline

| Stage | Module | Notes |
|---|---|---|
| Ingest | `icy.py` IcyReader | Reads the station with `Icy-MetaData: 1`, strips metadata blocks, hands clean MP3 to ffmpeg, tags each title change with the audio frame it arrived at |
| Decode | `sidecar.py` | ffmpeg to 44.1 kHz PCM, cut into 20 ms frames, each with a sequence number |
| Analysis | `engine.py` Analyzer | Worker thread. Demucs (htdemucs) separates the vocal in 1 s blocks with 1 s right context; the viseme classifier (`visemes.py`) maps each 20 ms of vocal to one of 10 Papagayo shapes plus openness, pitch, voicing and level; an onset detector runs on the full mix |
| Hold | delay ring | Audio leaves for the local Icecast `delay_ms` after it arrived; titles are published to the mount when their frame leaves |
| Direction | `director.py` | Who sings (pitch split), syllable closures, idle beat pulses, eye behaviour |
| Render | `faces.py` FaceRig | Shape + openness + eyes to an RGB buffer per prop, from the imported face map |
| Output | `fpp.py` FPPClient | One keep-alive HTTP connection per overlay, all overlays written in parallel with `PUT /api/overlays/model/<name>/data` |
| Safety | `sidecar.py` Gate | Polls FPP once a second; open only while an allowed playlist plays; fails closed |
| Status | `server.py` | FastAPI on uvicorn in a daemon thread: `/healthz`, `/status`, `/metrics`, read-only; a bind failure is logged, never fatal |
| Reload | `reload.py` ConfigWatcher | Polls config.yaml's mtime every 2 s; validates the whole file (schema and face maps); live keys (`sync.face_offset_ms`, `director`, `faces.colors`, `analysis.visemes`) are swapped in, anything else waits for a restart; a bad edit changes nothing |
| Telemetry | `telemetry.py` | Thread-safe counters (lifetime totals plus the per-minute `[stats]` window), last audio/FPP activity times, the decoded now-playing title and each prop's current plan; `snapshot()` is the status view |

## Decisions worth knowing

**Each result stays paired with its own audio frame.** The analyzer writes
`results[frame]`; the face worker looks up the frame it is firing for. Changing `delay_ms`
changes the analysis budget, never the sync.

**Faces follow a media clock, not arrival time.** Internet radio arrives in bursts (about one
second of audio at a time). Scheduling frames by when they were pushed fired one face update
per burst. `MediaClock` anchors frame *j* at `anchor + j x 20 ms`, lets the anchor leak slowly
toward the latest arrival so drift between the station's clock and ours can't build up, and
relocks on a jump of more than 1.5 s (a stall or reconnect). The stats line counts relocks.

**Icecast with burst-size 0.** Stock Icecast hands every new listener ~64 KB of backlog, about
4 s at 128 kbps. FPP therefore joined anywhere from 0 to 4 s behind live depending on when it
connected, and the calibrated offset drifted between sessions. The bundled image sets the
burst to 0 so the offset holds.

**Degrade instead of stopping.** If Demucs falls behind, stale blocks are dropped and it
catches up. Only if its median compute stays above 90% of real time does the analyzer switch
to the CPU mid/side separator, and it retries Demucs every 10 minutes. If the push to Icecast
dies, it respawns in place.

**Fail closed for the show.** The gate is the only thing that enables overlays. Unknown
playlist, FPP unreachable or an exception: overlays are cleared and disabled.

**Titles are decoded from XML entities.** Icecast 2.4's `status-json.xsl` returns characters
outside Latin-1 in song titles as XML entities (`&#339;`). Titles CarolSync shows are decoded; if
you read the title from Icecast yourself, decode it the same way (`decode_title` in
`sidecar/icy.py`: numeric entities and the five XML names only, not `html.unescape`, which also
rewrites text like `&notes`).

**Never change FPP configuration.** Creating or resizing overlays is a human decision; the
client reports a size mismatch and writes what fits.
