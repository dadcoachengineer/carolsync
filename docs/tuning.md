# Tuning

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
| A held note's mouth stays on one vowel when it should change, or you want the old behaviour | `analysis.visemes.hold_vowel: false` (a note the vowel matcher can't place then shows `etc` instead of its last vowel) |
| Mouths flash closed (MBP) at the end of every phrase, or you want the old behaviour | `analysis.visemes.phrase_end_rest` (on by default: a phrase ends straight at rest; `false` brings the flash back) |
| Too few or too many closures between syllables | `director.articulation.close_ratio` up or down |
| Every prop sings every part | Each overlay's `voice:`: the split needs at least one `low` and one `high` (`check.py` warns when it is off) |
| Wrong props sing | `director.voices.male_max_hz` / `female_min_hz`, or `mode: all` |
| Accent submodel should light | `faces.colors.accents: {SubmodelName: [r, g, b]}` |

