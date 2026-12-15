# FPP setup

CarolSync needs three things on your FPP player. None of it touches your sequences.

## 1. One pixel overlay model per singing prop

FPP UI > **Input/Output Setup > Pixel Overlay Models > Add**.

| Field | Value |
|---|---|
| Name | the overlay name you used in the importer's `--map "...=NAME"` (e.g. `CS_Tree1`) |
| Type | Channel |
| Start Channel | the prop's first channel, exactly as in your xLights/FPP output setup |
| Channel Count | nodes x 3; `import_xlights.py` prints it |

Save, then restart FPPD. Copy the start channel and channel count into `fpp.overlays` in
`config.yaml`. If the overlay is larger than the face, the extra channels stay dark; if it is
smaller, the end of the face is cut off, so match them.

CarolSync never creates or resizes overlays. It enables them, writes them and clears them,
and only the ones named in your config.

## 2. The After Hours plugin on CarolSync's mount

Install **After Hours Music** from FPP's Plugin Manager and add a stream:

```
http://<carolsync-host>:8010/carolsync.mp3
```

(`republish.mount` sets the path; `CAROLSYNC_STREAM_PORT` in `.env` sets the port.)

Already have an After Hours stream, from an earlier setup, that plays another path (say
`/interstitial.mp3`)? Either change it to CarolSync's address above, or keep it and set
`republish.mount` in `config.yaml` to that path (the web page's config editor; it needs a restart).
Until one of the two matches, FPP plays nothing during the interstitial.

This is the audio your audience hears during the interstitial. It must be CarolSync's
re-stream, not the original station URL: the faces are scheduled against CarolSync's delayed
copy, so playing the original directly puts the mouths several seconds late.

## 3. A playlist the gate can see

The gate polls `/api/fppd/status` once a second and drives the faces only while the current
playlist name is in `gate.playlists` (default `["CarolSync"]`). Create a playlist with that
name that starts the After Hours stream (add a Command entry: "FPP After Hours Plugin - Start"),
or put your existing interstitial playlist's name in the config.

Outside that playlist the overlays are cleared and disabled, so your sequenced show owns the
props as usual. If FPP stops answering, the gate closes and the faces go dark.

## Checks

- `curl http://<fpp>/api/overlays/models` lists your overlays with the right sizes.
- `curl http://<carolsync-host>:8010/status-json.xsl` shows the mount and the current title.
- In `docker compose logs sidecar`, `gate=open` appears while your playlist plays.

## FPP on another network

Find FPP, in the setup wizard and on the Connections card, asks `fpp.local`, `fpp` and this
computer's own network (as wide as a /22), and says which. It can't find an FPP on a separate
lighting network, or one renamed so it doesn't answer to `fpp.local`. Type FPP's address instead.

CarolSync then needs a route to that network: if this computer can't open
`http://<fpp-address>/` in a browser, neither can CarolSync. Your router, or a second network
port on this computer, has to connect the two. FPP's After Hours plugin needs the reverse: a route
from FPP back to this computer's stream port (8010 unless `CAROLSYNC_STREAM_PORT` says otherwise).
