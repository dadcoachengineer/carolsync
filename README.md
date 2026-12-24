<div align="center">

# CarolSync

**Your singing props sing along to the radio.**

[![Release](https://img.shields.io/github/v/release/dadcoachengineer/carolsync?label=release)](https://github.com/dadcoachengineer/carolsync/releases/latest)
[![Tests](https://img.shields.io/github/actions/workflow/status/dadcoachengineer/carolsync/ci.yml?branch=main&label=tests)](https://github.com/dadcoachengineer/carolsync/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/github/license/dadcoachengineer/carolsync)](LICENSE)
[![FPP Plugin Manager: listed](https://img.shields.io/badge/FPP_Plugin_Manager-listed-1a7f37)](https://github.com/dadcoachengineer/fpp-plugin-carolsync#install)

Works with [FPP](https://github.com/FalconChristmas/fpp) and [xLights](https://xlights.org)

![Two singing trees: each green-outlined tree has blue pixel eyes and a white pixel mouth that changes shape with the song](docs/media/singing-trees.gif)

</div>

## What it does

In xLights you sequence your singing faces by hand, song by song. Between sequences, many shows
play an internet radio station, and the faces sit dark. CarolSync fixes that: it listens to the
radio station, finds the singing voice, and moves your props' mouths and eyes to it, live, for
every song the station plays.

- **Uses the props you already have.** It reads the singing faces from your xLights layout, so
  any prop with an xLights face definition can sing.
- **Knows who is singing.** Mark props as low or high voices: a man's voice moves the low props, a
  woman's voice or a choir moves the high ones, and duets move everyone.
- **Looks alive from the street.** Mouths close between words, eyes blink and close on long notes,
  and between verses the faces smile and pulse to the beat.
- **Stays out of your show.** The faces move only while your radio playlist plays in FPP. Your
  sequenced songs are never touched.
- **Shows the song title** on your FPP radio stream, in step with the music.

## Watch the setup

A fresh install in about two minutes: the setup wizard, the dashboard, the FPP plugin installed from
FPP's Plugin Manager and connected with a code, and Home Assistant over MQTT. It runs on one
computer with a test radio station, FPP 10.5 and made-up props.

https://github.com/user-attachments/assets/fead1fa2-8e5f-4787-8a38-cd91d405450e

## Is it for me?

You need:

- **A light show run by FPP**, with singing props set up in xLights.
- **A computer that stays on during the show**, on the same network as FPP, that can run Docker.
  A recent NVIDIA graphics card gives the best results; without one, CarolSync still works, with
  less accurate mouths.
- **An internet radio station** to play between sequences, and the right to play it.
- **FPP's After Hours Music plugin**, which plays CarolSync's stream on FPP's audio output. Install it
  from FPP's Plugin Manager.
- About half an hour for the first setup, most of it in xLights and FPP.

## How it works

![The internet radio station goes to CarolSync, which finds the singing voice, picks the mouth shapes and holds the music back about 2 seconds. CarolSync sends the music and the mouth and eye movements to FPP, which plays the music on your speakers or FM and lights your props.](docs/media/how-it-works.svg)

Because CarolSync holds the music back while it works, it knows each mouth shape before the
sound reaches your speakers, so the mouths land on the words. The technical design is in
[docs/architecture.md](docs/architecture.md).

## Set it up

> Status: 0.4.3. Runs nightly on one three-tree display. What changed: [changelog](CHANGELOG.md).
> Upgrading: [docs/upgrading.md](docs/upgrading.md).

### The quick way

On the Linux computer that will run CarolSync, with [Docker](https://docs.docker.com/engine/install/)
installed:

```bash
git clone https://github.com/dadcoachengineer/carolsync && cd carolsync
./install.sh
```

Before you start, in FPP, create one pixel overlay model per singing prop, install the After Hours
Music plugin, and make a playlist that starts it ([docs/fpp-setup.md](docs/fpp-setup.md)).

`install.sh` makes `.env` with random passwords, picks the GPU or CPU build, starts CarolSync and
prints a link. Open it in a browser and the setup wizard walks you through the rest:

1. **Radio station.** Paste your stream address; CarolSync listens and shows what is playing.
2. **FPP.** CarolSync looks for FPP on your network, or you type its address.
3. **Singing props.** Choose your xLights layout file. Each prop with a face shows up drawn from its
   own lights, matched to its FPP pixel overlay model.
4. **Voices**, **playlist**, then **Save and start.**

Then line up the mouths with your speakers, standing where your audience stands:
[docs/calibration.md](docs/calibration.md). Optionally, install the
[FPP plugin](https://github.com/dadcoachengineer/fpp-plugin-carolsync) to see and adjust CarolSync
from FPP.

### By hand

To install without the script and wizard, or to see every setting: [docs/manual-install.md](docs/manual-install.md).

## Day to day

- **Web UI:** live status, every prop as it looks in your show, a sync slider, the Connections card
  (radio station, FPP, Home Assistant) and a config editor.
  [docs/web-ui.md](docs/web-ui.md)
- **In FPP:** the [CarolSync FPP plugin](https://github.com/dadcoachengineer/fpp-plugin-carolsync)
  shows the same status, each prop and the sync control inside FPP. To connect it, press Connect in
  FPP's Content Setup > CarolSync, then type the code it shows into CarolSync's web UI and press Allow.
- **Home Assistant:** CarolSync appears as a device over MQTT (the song, whether the faces sing, how
  well they keep time, the face offset, a Restart button), set up on the Connections card.
  [docs/home-assistant.md](docs/home-assistant.md)
- **Monitoring:** the stats line, JSON logs, `/healthz`, `/status` and Prometheus `/metrics`.
  [docs/monitoring.md](docs/monitoring.md)
- **Tuning:** which setting fixes which symptom. [docs/tuning.md](docs/tuning.md)

## Requirements in detail

| | Recommended | Minimum |
|---|---|---|
| Host | Linux with Docker and the NVIDIA Container Toolkit | Any Docker host |
| GPU | NVIDIA, 4 GB+ VRAM (Demucs uses ~1.5 GB; compute ~0.2 s per 1 s block on an RTX 4080) | None: `analysis.mode: midside` (CPU, works best on center-panned vocals) |
| FPP | 8.x or later (tested on 10.5), with the After Hours plugin; the CarolSync plugin needs 9 or later | |
| Props | xLights Custom, Matrix or Tree models with RGB pixels and a Node Ranges or Single Nodes face (vendor props downloaded through xLights come this way) | |
| Network | Host and FPP on the same LAN | |

## Security

- The Icecast passwords live only in `.env`, which is git-ignored. Generate them; don't reuse.
- Icecast listens on port 8010 of the host (`CAROLSYNC_STREAM_PORT` in `.env`; the web page is 8020,
  `CAROLSYNC_PORT`). Keep it on your LAN (don't port-forward it).
- The sidecar talks to FPP's unauthenticated HTTP API, as every FPP integration does. It only
  enables, clears and writes the overlays named in your config; it never creates or resizes overlays.
- The status endpoints listen on localhost by default and then answer only requests addressed to
  localhost (so a web page in your browser cannot reach them by DNS rebinding). To bind
  `server.host` to a LAN address, CarolSync needs an access code: the one the setup wizard made
  (kept in `config/token`, shown on the dashboard's Sign-in card), or `CAROLSYNC_TOKEN` (16+
  characters) in `.env`. It refuses to listen beyond localhost without one. The code is never
  logged. Browsers sign in with a web password, chosen by the first browser to open the page.
- Apps such as the FPP plugin connect only after you type their code and press Allow in the web UI.
  Each gets its own key, which reaches status, the face preview and sync, not the config; remove it
  under Connected apps. Use plain HTTP only on your own LAN; put a TLS reverse proxy in front for
  anything wider.
- The web UI's config editor saves only if you make the config folder writable for the container
  ([docs/web-ui.md](docs/web-ui.md)); anyone who can open the page can then change the config. It
  never sends the Icecast password to the browser.
- Only re-stream audio you have the right to play. CarolSync re-streams locally to your own FPP.

## Limitations

- Mouth shapes come from acoustics, not lyrics. On holiday pop the classifier picks the right
  mouth group about half the time; the visible win comes from timing (opens, closures, holds).
  Lyric-aligned mouths were tried and parked: the gain didn't justify the cost
  ([design note](docs/lyrics-design.md)).
- Pitch-based voice split can't tell a tenor duet from a single tenor; everyone sings both.
- One stream, one host, up to a handful of props per instance (tested with three).

## Help

Questions, setups and ideas: [Discussions](https://github.com/dadcoachengineer/carolsync/discussions).
Something broken: [open an issue](https://github.com/dadcoachengineer/carolsync/issues).

## Development

```bash
pip install -r requirements-dev.txt
python -m pytest -q tests
```

The tests use synthetic audio, a mock FPP server and a fake MQTT client; the ICY tests also run
against a real Icecast when `icecast2` and `ffmpeg` are installed. Design notes:
[docs/architecture.md](docs/architecture.md).

## License

MIT. See [LICENSE](LICENSE). Demucs (MIT) by Meta; FPP and xLights are separate projects
not affiliated with CarolSync.
