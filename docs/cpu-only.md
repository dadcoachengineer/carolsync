# Running without a GPU

CarolSync's best mouth shapes come from Demucs, which separates the vocal on an NVIDIA GPU. On a
CPU, Demucs takes about 3.4 s per 1 s block (2 threads), so it cannot keep up. Use
`analysis.mode: midside` instead: a numpy estimate of the center-panned vocal that runs in real
time on any CPU.

## What changes

| | `demucs` (GPU) | `midside` (CPU) |
|---|---|---|
| Vocal source | Separated vocal stem | The mid (L+R) spectrum minus `alpha` x the side (L-R) spectrum, kept to 180 Hz to 5 kHz |
| Works best on | Any mix | Lead vocals panned center, which most pop and holiday recordings do |
| Weak on | | Center-panned instruments in the vocal range (snare, lead guitar, sax), which open the mouths too |
| Separator latency | about 2 s | none |
| Compute per 1 s block | about 0.2 s on an RTX 4080 | about 0.05 s on a laptop CPU |

Timing, the director (who sings, closures, blinks, idle pulses), the gate, titles and the status
endpoints work the same in both modes. `energy` mode (whole-mix loudness, mouth shape fixed) is
the last resort if `midside` reads too much of the band.

## Setup

1. In `compose.yaml`, delete the sidecar's `deploy:` block (the GPU reservation).
2. Build the CPU image. It uses PyTorch's CPU wheels, so it is much smaller than the CUDA build:

   ```bash
   TORCH_INDEX=https://download.pytorch.org/whl/cpu docker compose build
   ```

   Or put `TORCH_INDEX=https://download.pytorch.org/whl/cpu` in `.env` so later builds use it.
3. In `config/config.yaml`:

   ```yaml
   analysis:
     mode: midside
   ```

   Set it explicitly. Left at `demucs`, the sidecar would run Demucs on the CPU, fall behind,
   drop blocks, switch to `midside`, and retry Demucs every `fallback.retry_s` (10 minutes),
   falling behind again each time.
4. `python sidecar/check.py config/config.yaml`, then `docker compose up -d`.

A healthy start logs `[run] mode=midside ...`, and `curl -s localhost:8020/status | jq .mode`
returns `"midside"`. `install.sh` does all of this for you when it finds no NVIDIA GPU.

## ARM computers

CarolSync also builds on 64-bit ARM (a Raspberry Pi 5, an ARM server, Docker Desktop on an Apple
Silicon Mac), in `midside` mode. The first build takes a few minutes longer there: one dependency
has no ready-made ARM package, so the build compiles it.

## Tuning for midside

The center estimate is noisier than a separated stem, so the mouth gate usually wants to be a
little stricter. Changes to `analysis.visemes` apply live (no restart):

| Symptom | Try |
|---|---|
| Mouths move on instruments | `analysis.visemes.gate_on` up (0.14 to 0.2), `abs_floor` up (live) |
| Instruments still leak | `analysis.midside.alpha` up (1.2 to 1.5): subtract more of the sides (restart) |
| Quiet vocals vanish | `analysis.midside.alpha` down (restart) |
| Mouths jittery | `analysis.visemes.min_hold_ms` up (live) |

Watch `hit` in the `[stats]` line or `/status`; it should stay above 98% just as with Demucs.

## Status

The CPU image is built in CI on every change. Day-to-day use so far is on a GPU host, so reports
from CPU-only installs are welcome.
