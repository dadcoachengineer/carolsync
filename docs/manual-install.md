# Install by hand

The same setup as `install.sh` and the setup wizard, without them: for a custom install, or to see
every setting. Most people should use the quick way in the [README](../README.md#set-it-up).

## 1. Get the code and secrets in place

```bash
git clone https://github.com/dadcoachengineer/carolsync && cd carolsync
cp .env.example .env            # set two long random passwords
cp config.example.yaml config/config.yaml
```

## 2. Import your faces from xLights

```bash
python tools/import_xlights.py /path/to/xlights_rgbeffects.xml --list
python tools/import_xlights.py /path/to/xlights_rgbeffects.xml \
    --map "Singing Tree 1=CS_Tree1" --map "Singing Tree 2=CS_Tree2" \
    -o config/face_maps.json
python tools/preview_faces.py config/face_maps.json preview.png   # every prop, every mouth
```

The name after `=` is the FPP pixel overlay model you will create in the next step. The importer
prints each prop's channel count. Try it first on the bundled `examples/demo_layout.xml`.

## 3. Set up FPP

Create one pixel overlay model per prop, point the After Hours plugin at
`http://<carolsync-host>:8010/carolsync.mp3`, and make a playlist named to match `gate.playlists`.
Step by step: [fpp-setup.md](fpp-setup.md).

## 4. Edit `config/config.yaml`

Fill in the four sections marked REQUIRED (`upstream.url`,
`faces.maps`, `fpp.host`, `fpp.overlays` with channels and `voice:`). Then check it:

```bash
pip install pyyaml pydantic                     # once, if you run the check outside Docker
python sidecar/check.py config/config.yaml      # or: docker compose run --rm --no-deps sidecar python check.py
```

It reports every problem with the key and the fix (a wrong `voice:`, an overlay with no face in
`face_maps.json`, a `channel_count` smaller than the face) and exits non-zero on errors. The
sidecar runs the same checks at startup and exits with code 2 if any fail.

## 5. Run

```bash
docker compose up -d --build     # first build ~5-8 GB: CUDA torch + baked Demucs weights
docker compose logs -f sidecar
```

Healthy startup:

```
[run] CarolSync 0.4.0
[engine] demucs on cuda, align 1.0s, latency 2.0s
[run] mode=demucs budget=4.5s separator latency=2.0s + compute
[run] streaming
[http] listening on http://127.0.0.1:8020 (web UI, /healthz /status /metrics)
[stats] mode=demucs hit=100.0% backlog=0.0s compute=0.21s/block updates=2875/min skipped=49 write_ms p50/p95=5/7 gate=open relocks=0
```

`docker compose ps` shows the sidecar as `(healthy)` within a minute; the healthcheck polls
`/healthz`.

## 6. Calibrate sync

Do this once, standing where your audience stands: [calibration.md](calibration.md).

No GPU: see [cpu-only.md](cpu-only.md) (remove the GPU reservation, build with CPU
PyTorch, `analysis.mode: midside`).
