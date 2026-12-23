# Calibrating sync

`sync.face_offset_ms` is the time from CarolSync pushing a frame of audio to that audio
leaving your speakers. It is the only sync setting. It depends on your audio chain (Icecast,
the After Hours buffer, FPP's audio output, an FM transmitter, a radio in a car), so it has to
be measured once per install. Typical values run 1500 to 5000 ms.

Rule of thumb: **mouths early, raise it; mouths late, lower it.**

Measure where your audience is (the street, or a car tuned to your FM station), not next to FPP.

## Method A: by eye, 10 minutes

1. Play the interstitial with a song that has clear, hard consonants (p, b, m) and a solo lead.
2. Watch the mouths close on those consonants. Closures are the easiest thing to judge.
3. Change `face_offset_ms` by 200 ms. Either:
   - in the web UI's Sync card (the +100 and -100 buttons, or type a value): applies at once.
     From a phone at the audience position, open the page by the CarolSync host's LAN address and
     sign in with the web password. An install made with the setup wizard already listens on your
     LAN (see [Opening it](web-ui.md#opening-it)); or
   - in `config.yaml`: save, and the sidecar picks it up within about 2 s
     (`[config] applied live: sync.face_offset_ms ...` in the log). No restart either way.

   Watch again.
4. Once the direction is clear, close in with 100 ms then 50 ms steps (the +10 buttons go finer).
5. If you used the web UI, press **Save ... ms to config.yaml** on the Sync card. Until you do, a
   restart goes back to what the file says, and the card says "Not saved".

People tolerate mouths a little early better than late, so if you are between two values,
take the larger one.

## Method B: phone video, about 50 ms accurate

1. From the audience position, record 30 to 60 s of a vocal track with the props in frame.
2. In any editor with a waveform (iMovie, DaVinci Resolve, Audacity on the extracted audio),
   find a few sharp vocal onsets: the first syllable after a pause works well.
3. For each, step frame by frame to where the mouth opens. The difference between the sound
   onset and the visible opening is your error. Average three or four.
4. Mouth before sound: add the error to `face_offset_ms`. Mouth after sound: subtract it.

Phone video keeps audio and picture within about one frame, which is accurate enough.

## When to re-measure

The bundled Icecast image sets `burst-size 0`, so FPP joins the stream at the live edge and the
offset holds across reconnects and restarts. Re-measure if you change the audio chain (a new
FM transmitter, a different audio output on FPP) or the `delay_ms`/`frame_ms` settings.
