"""
Analysis engine: stereo PCM frames in, (shape, openness) per frame index out.

  feed(idx, frame) ──► block buffer (block_s) ──► worker thread
                                                   separator.process(block) -> vocal (lagged align_s)
                                                   classifier.push(20 ms) per frame
                                                   results[idx - align_frames + i] = (shape, open)
  result(idx) ◄── face worker looks up at FIRE time, so the budget is delay_ms + face_offset_ms

Modes
  demucs  htdemucs vocal stem (CUDA). Best shapes; needs the GPU to keep up.
  midside numpy centre-channel estimate. No latency, weaker on dense mixes.
  energy  whole-mix loudness only, mouth shape fixed at AI (prototype behaviour).

Fallback (v3.4): a backlog over fallback.max_backlog_s drops stale blocks and catches up (results for
dropped frames are simply missing; the face worker holds the last shape). Only if demucs is genuinely
too slow (median compute > slow_ratio x block for the recent blocks) does the engine switch to midside,
and it retries demucs every fallback.retry_s. v3.3 switched permanently on the first backlog.
"""
import collections
import math
import sys
import threading
import time

import numpy as np

from visemes import VisemeClassifier, MidSideSeparator, PhraseEnds


class EnergyClassifier:
    """prototype behaviour on the full mix: openness from loudness, shape AI when open."""

    def __init__(self, cfg, frame_ms):
        c = cfg or {}
        self.floor, self.gain, self.gamma = c.get("floor", 0.06), c.get("gain", 1.0), c.get("gamma", 1.3)
        self.peak = 1e-4
        self.decay = 0.5 ** (frame_ms / 1000.0 / c.get("agc_halflife_sec", 8))
        self.a = 1 - math.exp(-frame_ms / max(1, c.get("attack_ms", 40)))
        self.r = 1 - math.exp(-frame_ms / max(1, c.get("release_ms", 90)))
        self.level = 0.0
        self.last = {}

    def push(self, mono, sr):
        rms = float(np.sqrt(np.mean(mono * mono))) if len(mono) else 0.0
        self.peak = max(rms, self.peak * self.decay, 1e-4)
        norm = min(1.0, rms / self.peak * self.gain)
        shaped = 0.0 if norm < self.floor else ((norm - self.floor) / (1 - self.floor)) ** self.gamma
        self.level += (shaped - self.level) * (self.a if shaped > self.level else self.r)
        self.last = {"active": self.level > 0.15, "f0": 0.0, "voicing": 0.0}
        return ("AI" if self.level > 0.15 else "rest"), self.level


class OnsetDetector:
    """beats/onsets on the FULL MIX (drums live there, not in the vocal stem): half-wave rectified
    log-spectral flux against an adaptive threshold, with a refractory period."""

    def __init__(self, sr, frame_ms, cfg=None):
        c = cfg or {}
        self.sr, self.n = sr, 1024
        self.win = np.hanning(self.n).astype(np.float32)
        self.prev = None
        self.hist = collections.deque(maxlen=max(5, int(c.get("window_ms", 600) / frame_ms)))
        self.k = c.get("sensitivity", 1.6)          # threshold = mean + k * std of recent flux
        self.refr = max(1, int(c.get("min_gap_ms", 220) / frame_ms))
        self.since = 99

    def push(self, mono):
        x = np.zeros(self.n, np.float32); m = mono[-self.n:]; x[:len(m)] = m
        mag = np.log1p(100 * np.abs(np.fft.rfft(x * self.win)))
        flux = 0.0 if self.prev is None else float(np.maximum(mag - self.prev, 0).sum())
        self.prev = mag
        h = np.array(self.hist) if self.hist else np.array([flux])
        thr = h.mean() + self.k * h.std()
        self.hist.append(flux)
        self.since += 1
        rms = float(np.sqrt(np.mean(mono * mono))) if len(mono) else 0.0
        hit = len(self.hist) >= 5 and flux > thr and self.since >= self.refr and rms > 0.003
        if hit:
            self.since = 0
        return hit, rms


def make_separator(mode, sr, cfg, log):
    if mode == "demucs":
        try:
            from visemes import DemucsSeparator
            d = cfg.get("demucs", {})
            sep = DemucsSeparator(sr, chunk_s=cfg.get("block_s", 1.0), left_s=d.get("left_s", 3.0),
                                  right_s=d.get("right_s", 1.0), device=d.get("device"),
                                  model=d.get("model", "htdemucs"))
            log(f"[engine] demucs on {sep.device}, align {sep.align_s:.1f}s, latency {sep.latency_s:.1f}s")
            return "demucs", sep
        except Exception as e:  # torch/demucs missing, no weights, CUDA error
            log(f"[engine] demucs unavailable ({type(e).__name__}: {e}); falling back to midside")
            mode = "midside"
    if mode == "midside":
        return "midside", MidSideSeparator(sr, alpha=cfg.get("midside", {}).get("alpha", 1.2))
    return "energy", None


class Analyzer:
    def __init__(self, sr, frame_ms, cfg, log=None):
        self.log = log or (lambda m: sys.stderr.write(m + "\n"))
        self.sr, self.frame_ms, self.cfg = sr, frame_ms, cfg
        self.fn = int(sr * frame_ms / 1000)                       # samples per frame (per channel)
        self.block_frames = max(1, int(round(cfg.get("block_s", 1.0) * 1000 / frame_ms)))
        fb = cfg.get("fallback", {})
        self.max_backlog = fb.get("max_backlog_s", 2.0)
        self.slow_ratio = fb.get("slow_ratio", 0.9)
        self.retry_s = fb.get("retry_s", 600)
        self.demucs = None            # kept while on midside, for the retry
        self.retry_at = None
        self.keep = int(cfg.get("keep_s", 30) * 1000 / frame_ms)  # results retained
        self.mode, self.sep = make_separator(cfg.get("mode", "demucs"), sr, cfg, self.log)
        self._new_classifier()
        self.results = {}
        self.onsets = OnsetDetector(sr, frame_ms, cfg.get("onsets"))
        self.mix = {}               # frame idx -> (onset, mix rms), joined to the lagged vocal result
        self.lock = threading.Lock()
        self.q = collections.deque()
        self.cv = threading.Condition()
        self.pending = []           # (idx, stereo frame) not yet blocked
        self.stop = threading.Event()
        self.compute_s = collections.deque(maxlen=20)
        self._reconf = collections.deque(maxlen=1)     # hot reload: newest analysis.visemes wins
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _new_classifier(self):
        if self.mode == "energy":
            self.clf = EnergyClassifier(self.cfg.get("energy"), self.frame_ms)
        else:
            self.clf = VisemeClassifier(self.cfg.get("visemes"), self.frame_ms)
        v = self.cfg.get("visemes") or {}
        self.ends = PhraseEnds() if self.mode != "energy" and v.get("phrase_end_rest", True) else None

    # ---- producer side (main loop) ----
    def feed(self, idx, stereo):
        """stereo: float32 (n, 2) in -1..1 for frame idx."""
        self.pending.append((idx, stereo))
        if len(self.pending) >= self.block_frames:
            blk, self.pending = self.pending, []
            with self.cv:
                self.q.append(blk)
                self.cv.notify()

    def set_visemes(self, visemes):
        """hot reload of analysis.visemes. Applied by the worker before its next block, so a block is
        never classified half with old settings. The new classifier starts with fresh level tracking."""
        self._reconf.append(dict(visemes or {}))

    def backlog_s(self):
        return len(self.q) * self.block_frames * self.frame_ms / 1000.0

    def result(self, idx):
        with self.lock:
            return self.results.get(idx)

    # ---- worker ----
    def _run(self):
        while not self.stop.is_set():
            with self.cv:
                while not self.q and not self.stop.is_set():
                    self.cv.wait(0.2)
                if self.stop.is_set():
                    return
                blk = self.q.popleft()
            if self.backlog_s() > self.max_backlog:
                cs = list(self.compute_s)[-10:]
                slow = len(cs) >= 5 and float(np.median(cs)) > self.slow_ratio * self.block_frames * self.frame_ms / 1000
                with self.cv:
                    dropped = len(self.q)
                    self.q.clear()                     # catch up: newest block only
                self.log(f"[engine] {self.mode} behind by {(dropped + 1) * self.block_frames * self.frame_ms / 1000:.1f}s; "
                         f"dropped {dropped} stale block(s)")
                if self.mode == "demucs" and slow:
                    self.log(f"[engine] demucs median compute {np.median(cs):.2f}s/block is too slow; "
                             f"midside for {self.retry_s:.0f}s, then retrying demucs")
                    self.demucs, self.retry_at = self.sep, time.monotonic() + self.retry_s
                    self.mode, self.sep = make_separator("midside", self.sr, self.cfg, self.log)
                    self._new_classifier()
                    self.compute_s.clear()
            if self.retry_at and time.monotonic() >= self.retry_at:
                self.log("[engine] retrying demucs")
                self.mode, self.sep, self.retry_at = "demucs", self.demucs, None
                self._new_classifier()
                self.compute_s.clear()
            while self._reconf:
                self.cfg = {**self.cfg, "visemes": self._reconf.popleft()}
                if self.mode != "energy":                # energy mode has no viseme classifier
                    self._new_classifier()
            t0 = time.monotonic()
            try:
                self._analyze(blk)
            except Exception as e:
                self.log(f"[engine] analyze error: {type(e).__name__}: {e}")
            self.compute_s.append(time.monotonic() - t0)

    def _analyze(self, blk):
        idx0 = blk[0][0]
        for i, (_, f) in enumerate(blk):
            self.mix[idx0 + i] = self.onsets.push(f.mean(1))
        stereo = np.concatenate([f for _, f in blk])
        if self.sep is None:
            vocal, align = stereo.mean(1), 0
        else:
            vocal = self.sep.process(stereo)
            align = int(round(self.sep.align_s * 1000 / self.frame_ms))
        out = {}
        for i in range(len(blk)):
            j = idx0 - align + i
            seg = vocal[i * self.fn:(i + 1) * self.fn]
            shape, op = self.clf.push(seg, self.sr)
            last = self.clf.last
            onset, mrms = self.mix.get(j, (False, 0.0))
            out[j] = (shape, op, {"f0": last.get("f0", 0.0), "voicing": last.get("voicing", 0.0),
                                  "level": float(last.get("rel", op)),
                                  "vocal": bool(last.get("active", op > 0.15)),
                                  "onset": onset, "mix_rms": mrms})
        rest = []
        if self.ends:
            for j in sorted(out):
                rest += self.ends.push(j, out[j][0])
        with self.lock:
            self.results.update(out)
            for k in rest:                              # may reach back into the previous block
                if k in self.results:
                    self.results[k] = ("rest",) + tuple(self.results[k][1:])
            if len(self.results) > self.keep * 2:
                cut = max(self.results) - self.keep
                for k in [k for k in self.results if k < cut]:
                    del self.results[k]
            for k in [k for k in self.mix if k < idx0 - 4 * self.block_frames]:
                del self.mix[k]

    def close(self):
        self.stop.set()
        with self.cv:
            self.cv.notify_all()
