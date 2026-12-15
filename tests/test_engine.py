import os, sys, time
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
from engine import Analyzer

SR, FMS = 44100, 20
FN = SR * FMS // 1000


class LagSep:
    """fake separator: returns its input delayed by exactly align_s (like DemucsSeparator)."""
    def __init__(self, align_s=1.0, sleep=0.0):
        self.align_s = self.latency_s = align_s
        self.buf = np.zeros(int(align_s * SR), np.float32)
        self.sleep = sleep

    def process(self, stereo):
        time.sleep(self.sleep)
        m = stereo.mean(1).astype(np.float32)
        self.buf = np.concatenate([self.buf, m])
        out, self.buf = self.buf[:len(m)], self.buf[len(m):]
        return out


def sung(n_frames, f0=220):
    t = np.arange(n_frames * FN) / SR
    x = sum(0.3 / k * np.sin(2 * np.pi * k * f0 * t) for k in range(1, 12))
    return np.stack([x, x], 1).astype(np.float32)


def run(an, stereo, n_frames):
    for i in range(n_frames):
        an.feed(i, stereo[i * FN:(i + 1) * FN])
    deadline = time.time() + 30
    while (an.q or an.result(n_frames - 1 - int(getattr(an.sep, "align_s", 0) * 1000 / FMS)) is None) and time.time() < deadline:
        time.sleep(0.05)


def burst_signal(total=250, on=(100, 160)):
    x = np.zeros((total * FN, 2), np.float32)
    x[on[0] * FN:on[1] * FN] = sung(on[1] - on[0])
    return x


def opened(an, lo, hi):
    return np.mean([an.result(i)[1] for i in range(lo, hi) if an.result(i)])


def test_alignment_with_lagged_separator():
    an = Analyzer(SR, FMS, {"mode": "midside", "block_s": 1.0, "fallback": {"max_backlog_s": 999}})
    an.sep = LagSep(1.0)
    x = burst_signal()
    run(an, x, 250)
    # the burst must land on its OWN frame indices (100..159), not 50 frames late
    inside, before, after = opened(an, 110, 155), opened(an, 60, 95), opened(an, 175, 195)
    assert inside > 0.3 and before < 0.05 and after < 0.1, (inside, before, after)
    assert an.result(130)[0] not in ("rest", "MBP")
    an.close()


def test_silence_is_rest():
    an = Analyzer(SR, FMS, {"mode": "midside", "fallback": {"max_backlog_s": 999}})
    run(an, np.zeros((150 * FN, 2), np.float32), 150)
    shapes = {an.result(i)[0] for i in range(60, 150)}
    assert shapes == {"rest"}, shapes
    an.close()


def test_transient_backlog_drops_stale_blocks_and_stays_on_demucs():
    msgs = []
    an = Analyzer(SR, FMS, {"mode": "midside", "block_s": 0.2, "fallback": {"max_backlog_s": 0.5}}, log=msgs.append)
    an.mode, an.sep = "demucs", LagSep(0.2, sleep=0.01)       # fast separator, one burst of input
    x = burst_signal(400, (0, 400))
    for i in range(400):
        an.feed(i, x[i * FN:(i + 1) * FN])
    t0 = time.time()
    while (an.q or not any("dropped" in m for m in msgs)) and time.time() - t0 < 10:
        time.sleep(0.05)
    assert any("dropped" in m for m in msgs) and an.mode == "demucs", msgs
    an.close()


def test_slow_demucs_falls_back_then_retries():
    msgs = []
    an = Analyzer(SR, FMS, {"mode": "midside", "block_s": 0.2,
                            "fallback": {"max_backlog_s": 0.3, "retry_s": 1.0}}, log=msgs.append)
    an.mode, an.sep = "demucs", LagSep(0.2, sleep=0.3)        # 0.3 s compute per 0.2 s block: too slow
    x = burst_signal(600, (0, 600))
    t0 = time.time()
    for i in range(600):                                       # real-time feed
        an.feed(i, x[i * FN:(i + 1) * FN])
        if i % 10 == 9:
            time.sleep(0.2)
        if an.mode == "midside" and any("too slow" in m for m in msgs):
            break
    assert any("too slow" in m for m in msgs) and an.mode == "midside", msgs
    an.sep.process = lambda st: st.mean(1)                      # keep the worker fed while we wait
    for i in range(600, 700):
        an.feed(i, x[(i - 600) * FN:(i - 599) * FN]); time.sleep(0.02)
    t0 = time.time()
    while an.mode != "demucs" and time.time() - t0 < 5:
        for i in range(700, 710): an.feed(i, x[:FN])
        time.sleep(0.1)
    assert an.mode == "demucs" and any("retrying demucs" in m for m in msgs), msgs
    an.close()


def test_demucs_import_failure_falls_back(monkeypatch=None):
    import visemes
    real = visemes.DemucsSeparator
    def boom(*a, **k):
        raise ImportError("no torch")
    visemes.DemucsSeparator = boom
    try:
        msgs = []
        an = Analyzer(SR, FMS, {"mode": "demucs"}, log=msgs.append)
        assert an.mode == "midside" and "falling back" in msgs[0]
        an.close()
    finally:
        visemes.DemucsSeparator = real


def test_energy_mode():
    an = Analyzer(SR, FMS, {"mode": "energy", "fallback": {"max_backlog_s": 999}})
    run(an, burst_signal(), 250)
    assert opened(an, 110, 155) > 0.3 and an.result(130)[0] == "AI"
    assert an.result(80)[0] == "rest"
    an.close()


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)


# ---- a phrase ends at rest (analysis.visemes.phrase_end_rest) ----
def phrase(gap_frames, total=300):
    """a sung note (frames 50..109), a gap, then a second note: a short gap is lips meeting between
    syllables, a long one ends the phrase."""
    x = np.zeros((total * FN, 2), np.float32)
    x[50 * FN:110 * FN] = sung(60)
    x[(110 + gap_frames) * FN:(170 + gap_frames) * FN] = sung(60)
    return x


def shapes_after_note(visemes, gap_frames, lo=108, hi=150):
    an = Analyzer(SR, FMS, {"mode": "midside", "block_s": 1.0, "fallback": {"max_backlog_s": 999},
                            "visemes": visemes})
    run(an, phrase(gap_frames), 300)
    out = [an.result(i)[0] for i in range(lo, hi)]
    an.close()
    return out


def test_a_phrase_end_goes_straight_to_rest():
    assert "MBP" in shapes_after_note({"phrase_end_rest": False}, 80)    # today's flash
    assert "MBP" not in shapes_after_note({}, 80)


def test_lips_still_meet_between_syllables():
    """a 160 ms dip: the lips close and the voice comes back, so the closure stays."""
    s = shapes_after_note({}, 8)
    assert "MBP" in s and "rest" not in s
    assert s == shapes_after_note({"phrase_end_rest": False}, 8)


def test_a_phrase_end_across_a_block_boundary():
    """the note ends at frame 98 and the analysis block at 100: the MBP run starts in one block and
    the rest that proves it a phrase end arrives in the next."""
    an = Analyzer(SR, FMS, {"mode": "midside", "block_s": 1.0, "fallback": {"max_backlog_s": 999}})
    x = np.zeros((250 * FN, 2), np.float32)
    x[40 * FN:98 * FN] = sung(58)
    run(an, x, 250)
    out = [an.result(i)[0] for i in range(95, 130)]
    an.close()
    assert "MBP" not in out and out[-1] == "rest"
