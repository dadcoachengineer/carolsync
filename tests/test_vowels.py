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
