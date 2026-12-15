"""director: voice assignment by pitch, instrumental idle pulses, eye behaviour."""
import os, sys

import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
from director import Director

F, M1, M2 = "Soprano", "Bass1", "Bass2"
NAMES = [F, M1, M2]
VOICES = {"low": [M1, M2], "high": [F]}
DT = 0.02


def run(d, t0, secs, f0=None, voicing=0.9, shape="AI", op=0.8, onset_every=None, mix=0.05):
    out, t = [], t0
    for i in range(int(secs / DT)):
        vocal = f0 is not None
        info = {"vocal": vocal, "f0": f0 or 0.0, "voicing": voicing if vocal else 0.0, "mix_rms": mix,
                "onset": bool(onset_every and i % int(onset_every / DT) == 0)}
        out.append((t, d.step(t, shape if vocal else "rest", op if vocal else 0.0, info)))
        t += DT
    return out, t


def singers(plan):
    return {n for n, (s, o, shut, k) in plan.items() if s != "rest"}


def test_male_female_and_ambiguous_sections():
    d = Director(NAMES, {"voices": VOICES}, seed=1)
    out, t = run(d, 0, 4, f0=170)                       # baritone
    assert singers(out[-1][1]) == {M1, M2}
    out, t = run(d, t, 4, f0=440)                       # soprano takes over after the hold
    assert singers(out[-1][1]) == {F}
    out, t = run(d, t, 4, f0=320)                       # ambiguous band -> everyone
    assert singers(out[-1][1]) == {F, M1, M2}
    out, t = run(d, t, 4, f0=200, voicing=0.3)          # mostly unvoiced (choir mush) -> everyone
    assert singers(out[-1][1]) == {F, M1, M2}


def test_no_flip_mid_phrase_or_in_gaps():
    d = Director(NAMES, {"voices": VOICES}, seed=2)
    _, t = run(d, 0, 4, f0=170)
    out, t = run(d, t, 0.6, f0=500)                     # a short high flourish: shorter than hold
    assert all(singers(p) == {M1, M2} for _, p in out)
    _, t = run(d, t, 1.0, f0=None)                      # breath gap: assignment kept
    out, t = run(d, t, 0.5, f0=170)
    assert singers(out[0][1]) == {M1, M2}


def test_pitch_mode_off_means_all_sing():
    d = Director(NAMES, {"voices": {"mode": "all"}}, seed=3)
    out, _ = run(d, 0, 3, f0=170)
    assert singers(out[-1][1]) == {F, M1, M2}


def test_instrumental_idle_pulses_on_beats_then_rest_in_silence():
    d = Director(NAMES, {"voices": VOICES}, seed=4)
    _, t = run(d, 0, 2, f0=170)
    out, t = run(d, t, 6, f0=None, onset_every=0.5)     # instrumental with a beat
    idle = [(tt, p) for tt, p in out if d.idle_after + 2.0 < tt]
    ks = [p[F][3] for _, p in idle]
    assert max(ks) == 1.0 and min(ks) == d.floor        # pulses up on beats, floor between
    assert all(s == "rest" for _, p in idle for s, *_ in p.values())
    out, t = run(d, t, 4, f0=None, mix=0.0)             # silence: no pulse, outline steady
    assert all(p[F][3] == 1.0 for tt, p in out[-50:])


def test_eyes_blink_at_phrase_ends_not_mid_phrase():
    d = Director(NAMES, {"voices": VOICES, "eyes": {"gap_blink_p": 1.0}}, seed=5)
    _, t = run(d, 0, 3, f0=170, op=0.5)                 # op below held_open: no "feeling"
    shut_mid = [p[M1][2] for _, p in run(d, t, 3, f0=170, op=0.5)[0][10:]]
    assert sum(shut_mid) == 0                           # 3 s phrase: no blink mid-phrase
    _, t = run(d, t + 3, 0, f0=None)
    out, t = run(d, t + 3, 0.4, f0=None)                # phrase ends -> singers blink
    assert any(p[M1][2] for _, p in out) and any(p[M2][2] for _, p in out)
    lens = [sum(1 for _, p in out if p[M1][2]) * DT]
    assert 0.1 <= lens[0] <= 0.2                        # a blink, not a nap


def test_held_loud_note_closes_eyes_until_it_ends():
    d = Director(NAMES, {"voices": VOICES}, seed=6)
    _, t = run(d, 0, 2.5, f0=170, shape="O", op=0.5)
    out, t = run(d, t, 2.0, f0=170, shape="O", op=0.9)  # held wide "O"
    assert out[-1][1][M1][2] and not out[5][1][M1][2]   # closes after held_note_s, not at once
    out, t = run(d, t, 0.3, f0=170, shape="E", op=0.5)
    assert not out[-1][1][M1][2]


def test_listeners_and_idle_never_stare():
    d = Director(NAMES, {"voices": VOICES}, seed=7)
    out, t = run(d, 0, 30, f0=170)                      # Female listens for 30 s
    blinks = sum(1 for i in range(1, len(out)) if out[i][1][F][2] and not out[i - 1][1][F][2])
    assert 5 <= blinks <= 12
    gaps, last = [], None
    for tt, p in out:
        if p[F][2]:
            if last is not None and tt - last > 0.5: gaps.append(tt - last)
            last = tt
    assert max(gaps) <= d.eyes[F].max_gap + 0.1


def test_trees_blink_independently():
    d = Director(NAMES, {"voices": VOICES}, seed=8)
    out, _ = run(d, 0, 30, f0=None, onset_every=0.5)
    a = [p[M1][2] for _, p in out]; b = [p[M2][2] for _, p in out]
    assert a != b


def test_song_change_resets_the_lead():
    d = Director(NAMES, {"voices": VOICES}, seed=9)
    _, t = run(d, 0, 5, f0=170)
    d.step(t, "AI", 0.8, {"vocal": True, "f0": 440, "voicing": 0.9, "song_start": True}); t += DT
    out, t = run(d, t, 0.4, f0=440)
    assert singers(out[-1][1]) == {F, M1, M2}            # everyone opens the new song
    out, t = run(d, t, 3.0, f0=440)
    assert singers(out[-1][1]) == {F}                    # then the soprano lead takes it


def test_articulator_closes_between_syllables_and_reopens():
    from director import Articulator
    a = Articulator({})
    out = []
    # three syllables: level 0.9 for 200 ms, dip to 0.3 for 100 ms, repeat
    for syl in range(3):
        for _ in range(10): out.append(a.step("AI", 0.8, 0.9, True)[0])
        for _ in range(5): out.append(a.step("AI", 0.5, 0.3, True)[0])
    assert a.n_closures >= 2
    runs = [s for i, s in enumerate(out) if i == 0 or s != out[i - 1]]
    assert runs[:4] == ["AI", "MBP", "AI", "MBP"]           # open, close, open, close
    assert min(len(list(g)) for k, g in __import__("itertools").groupby(out) if k == "MBP") >= 3   # >= 60 ms


def test_articulator_leaves_sustained_notes_and_gaps_alone():
    from director import Articulator
    a = Articulator({})
    held = [a.step("O", 0.9, 0.85 + 0.03 * ((i % 4) - 1.5), True)[0] for i in range(100)]   # vibrato
    assert set(held) == {"O"}
    assert a.step("rest", 0.0, 0.0, False)[0] == "rest"
    off = Articulator({"enabled": False})
    assert all(off.step("AI", 0.8, lv, True)[0] == "AI" for lv in (0.9, 0.2, 0.9))


@pytest.mark.parametrize("voices, want", [
    ({"low": ["A"], "high": ["B"]}, {"A": "low", "B": "high", "C": "any"}),      # C untagged: sings with all
    ({"male": ["A"], "female": ["B"]}, {"A": "low", "B": "high", "C": "any"}),   # legacy names
    ({"low": ["A", "C"]}, {"A": "all", "B": "all", "C": "all"}),                 # no high prop: no split
    ({}, {"A": "all", "B": "all", "C": "all"}),
    ({"mode": "all", "low": ["A"], "high": ["B"]}, {"A": "all", "B": "all", "C": "all"}),
    ({"low": ["A", "Gone"], "high": ["B"]}, {"A": "low", "B": "high", "C": "any"}),  # unknown names ignored
])
def test_voice_of_reports_the_part_each_prop_sings(voices, want):
    d = Director(["A", "B", "C"], {"voices": voices})
    assert {n: d.voice_of(n) for n in "ABC"} == want
