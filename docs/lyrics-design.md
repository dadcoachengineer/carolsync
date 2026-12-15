# Lyric-aligned mouths: design note

Status: parked (2026-12-15). After an eye test on real singing-tree props, the gain didn't justify
the lookup, version matching and a 1.3 GB model in production. The spike's measurements led to a
simpler fix in the current engine instead: a sung note keeps its vowel (`analysis.visemes.hold_vowel`).
Kept here for if the idea comes back.

## Why

Today the mouth shape comes from the sound of the separated vocal (`sidecar/visemes.py`). Vowels come
through; consonants mostly don't. Lips closing on M, B and P are what make a face read as words from
the street, and the sound alone barely shows them. If CarolSync knew the words and when each is sung,
it could place those closures, and pick vowels from the word instead of guessing from formants.

## What the spike measured

Two sources: a list of 70 well-known holiday radio songs (lyrics lookup only), and 40 minutes of a
public holiday station with deep-cut soul (10 whole songs, run through the full pipeline). Lyrics
came from [LRCLIB](https://lrclib.net), a free database of line-timed lyrics. Word timing came from
torchaudio's MMS forced aligner run on the Demucs vocal stem.

| Question | Result |
|---|---|
| Do synced lyrics exist? | 68 of 70 well-known songs (97%); the other 2 are instrumentals, marked as such. On the deep-cut station, 3 of 10 had the right version, 2 only a different recording, 5 nothing. |
| Is a title enough to find them? | Not always. A loose search returned another song by the same choir, so a result must match the title. One title often has several recordings of different lengths. |
| Do line times match the radio? | When the version matches, yes: the median line is 0.16 s off its timestamp after one offset for the song (p90 0.55 to 1.45 s). |
| Can the offset be found live? | Yes: matching vocal loudness against "a line is being sung" over the song agreed with the full alignment within 1.1 s on every song. |
| Word-level timing on singing | Weak confidence: median word score 0.14 to 0.47 on singing, 0.99 on clean speech. Line timing is solid; word timing is unproven. |
| What lyrics would add | At aligned M, B and P, the current engine shows closed lips 62% of the time, but it also shows them at 41% of vowels. Its closures barely follow the real ones. |
| Cost | Aligner: 315 M parameters (1.2 GB download, about 1.3 GB in memory). A 5 s window takes 31 ms on an Apple GPU and 149 ms on its CPU. |

## Proposed design

- **Fetch at the title change.** Look up the ICY title on LRCLIB, keep only results whose title
  matches, and cache them under `config/lyrics/`. Lyrics never go in the repo, the logs or the web UI.
  Only artist and title leave the computer.
- **Pick the version and the offset in the first 20 s.** The song's length isn't known live, so each
  candidate is scored against the vocal loudness as the song starts. The best one sets the offset; if
  none fits, the song plays on the current engine.
- **Follow line by line.** Each second, align the next one or two expected lines against the newest
  vocal blocks (Demucs already makes them), with a wildcard token for ad-libs. A line that doesn't
  align ends lyric mode for that song.
- **Words to shapes.** Words to phonemes (a pronouncing dictionary, with a fallback for unknown
  words), then phonemes to the Papagayo shapes `face_maps.json` uses. Lyrics set the shape where the
  word scored well; loudness still sets how open the mouth is. Below the score threshold, the current
  engine decides.
- **Where it runs.** A `LyricTrack` next to `Analyzer`, merged when the face worker looks up a frame.
  It needs about 1 s of audio after a word, which the 2 s delay already holds.
- **Settings.** `lyrics.enabled` (off at first), `demucs` mode only, and a way to turn off the
  network lookup.

## Risks and open questions

- **Word accuracy on singing is the real unknown.** The scores are low, and there is no ground truth.
  The next step should test it by eye, not by score.
- **Coverage on the stations people actually play.** Well-known songs are covered; deep cuts often
  aren't, and radio edits can differ from every recording in the database.
- **Memory on a 4 GB GPU** with Demucs beside it, and speed on an x86 CPU-only host.
- **Other aligners** trained on singing could do better than a speech model; worth trying if word
  timing is the weak point.
- **Lyrics licensing.** Lyrics are fetched for local timing only and never shown or shared.

## Next steps

1. **See it.** Render two songs both ways (current engine and lyric shapes) as side-by-side face
   videos, to judge by eye whether the mouths read better.
2. **Coverage on a real show station.** Run the lookup against a few hours of a station's titles.
3. If both hold up, build it behind `lyrics.enabled`, with tests on synthetic audio and made-up
   lyrics.
