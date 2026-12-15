"""Synthetic sung vowels with published formant values (deliberately not the template values)
at four pitches. Guards the vowel classifier against regressions."""
import os, sys
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
from visemes import harmonic_envelope, vowel_by_template, pitch, ANA_SR

TESTS = {"AI": [(730, 1090, 2440), (850, 1220, 2810)],
         "E": [(270, 2290, 3010), (310, 2790, 3310), (390, 1990, 2550)],
         "O": [(570, 840, 2410), (590, 920, 2710)],
         "U": [(300, 870, 2240), (370, 950, 2670)],
         "etc": [(530, 1840, 2480), (610, 1700, 2550)]}


def synth(f0, fm, dur=0.04):
    t = np.arange(int(ANA_SR * dur)) / ANA_SR
    x = np.zeros_like(t); k = 1
    while k * f0 < 5000:
        f = k * f0
        db = -6 * np.log2(max(f, 100) / 100)
        for F, A, W in zip(fm, (20, 15, 9), (90, 120, 160)):
            db += A * np.exp(-0.5 * ((f - F) / W) ** 2)
        x += 10 ** (db / 20) * np.sin(2 * np.pi * f * t + k); k += 1
    return x.astype(np.float32)


def score(f0s=(110, 220, 330, 440)):
    ok = tot = 0; miss = []
    for f0 in f0s:
        for want, lst in TESTS.items():
            for fm in lst:
                x = synth(f0, fm); _, est = pitch(x)
                env = harmonic_envelope(x, est)
                got = vowel_by_template(env)[0] if env is not None else "none"
                tot += 1; ok += got == want
                if got != want:
                    miss.append((f0, want, fm, got))
    return ok, tot, miss


def test_low_and_mid_voices():
    ok, tot, miss = score((110, 220))
    assert ok / tot >= 0.75, miss


if __name__ == "__main__":
    for f0s in ((110,), (220,), (330,), (440,)):
        ok, tot, miss = score(f0s)
        print(f"f0 {f0s[0]:>3} Hz: {ok}/{tot}  misses: {[(m[1], m[3]) for m in miss]}")


# ---- a sung note keeps its vowel (analysis.visemes.hold_vowel) ----
import visemes                                                     # noqa: E402
from visemes import VisemeClassifier                               # noqa: E402

FRAME = int(ANA_SR * 0.02)


def note(dur):
    x = synth(220, TESTS["AI"][0], dur)
    return x / np.abs(x).max() * 0.5


def scripted(monkeypatch, confident_calls):
    """the template scorer says AI with confidence for the first calls, then can't place the vowel."""
    calls = {"n": 0}

    def fake(env):
        calls["n"] += 1
        return ("AI", 0.8) if calls["n"] <= confident_calls else ("E", 0.1)
    monkeypatch.setattr(visemes, "vowel_by_template", fake)


def shapes(clf, x):
    return [clf.push(x[i:i + FRAME], ANA_SR)[0] for i in range(0, len(x) - FRAME + 1, FRAME)]


def test_a_sung_note_keeps_its_vowel(monkeypatch):
    scripted(monkeypatch, confident_calls=15)
    out = shapes(VisemeClassifier({}, 20), note(1.0))
    assert out[-20:] == ["AI"] * 20                                   # no drop to etc mid-note


def test_hold_vowel_off_falls_to_etc(monkeypatch):
    scripted(monkeypatch, confident_calls=15)
    out = shapes(VisemeClassifier({"hold_vowel": False}, 20), note(1.0))
    assert out[-1] == "etc"


def test_a_dip_ends_the_held_vowel(monkeypatch):
    scripted(monkeypatch, confident_calls=15)
    x = np.concatenate([note(0.5), np.zeros(int(ANA_SR * 0.3), np.float32), note(0.5)])
    out = shapes(VisemeClassifier({}, 20), x)
    assert "AI" in out[:25] and out[-1] == "etc"                      # the next note starts unplaced


def test_an_unvoiced_sound_ends_the_held_vowel(monkeypatch):
    scripted(monkeypatch, confident_calls=15)
    noise = (np.random.default_rng(1).standard_normal(int(ANA_SR * 0.2)) * 0.2).astype(np.float32)
    clf = VisemeClassifier({}, 20)
    shapes(clf, note(0.5))
    assert clf.run_vowel == "AI"
    shapes(clf, noise)
    assert clf.run_vowel is None
