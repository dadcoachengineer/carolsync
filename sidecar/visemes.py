#!/usr/bin/env python3
"""
Viseme engine: clean (or best-effort) vocal audio -> mouth shape + openness, frame by frame.

Classifier (numpy only):
  1. vocal energy with a rolling AGC  -> openness, and an active/silent gate with hysteresis
  2. normalised autocorrelation        -> voiced vs unvoiced
  3. LPC formants F1/F2 on voiced frames -> vowel family -> AI / E / O / U / etc
  4. unvoiced energy, bright spectrum  -> FV or etc ; short dips inside a phrase -> MBP
  5. minimum hold time + majority vote -> no flicker
  6. a sung note keeps its vowel: a voiced frame the templates can't place holds the run's last vowel
  7. a phrase ends at rest: lips that close (MBP) and then rest were ending the phrase, not meeting
     between syllables, so with lookahead those frames become rest (PhraseEnds)
Shapes are the xLights Papagayo set used by face_maps.json.

Separators feed it the vocal:
  DemucsSeparator  : htdemucs vocal stem, streamed in chunks with left/right context (GPU or fast CPU)
  MidSideSeparator : mid minus side, band-limited; numpy-only fallback when torch is absent
"""
import math, collections
import numpy as np

ANA_SR = 11025


def _resample(x, sr_in, sr_out):
    if sr_in == sr_out:
        return x
    n = int(round(len(x) * sr_out / sr_in))
    if n <= 1:
        return np.zeros(max(n, 0), np.float32)
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


def _lpc(x, order):
    r = np.correlate(x, x, "full")[len(x) - 1:len(x) + order]
    if r[0] <= 1e-9:
        return None
    a = np.zeros(order + 1); a[0] = 1.0; e = r[0]
    for i in range(1, order + 1):
        acc = r[i] + np.dot(a[1:i], r[i - 1:0:-1])
        k = -acc / e
        a[1:i] = a[1:i] + k * a[i - 1:0:-1]
        a[i] = k
        e *= (1 - k * k)
        if e <= 0:
            return None
    return a


def formants(frame, sr=ANA_SR, order=10):
    """return sorted plausible formant freqs (Hz) from one frame, or []"""
    x = frame - frame.mean()
    x = np.append(x[0], x[1:] - 0.95 * x[:-1]) * np.hamming(len(x))
    a = _lpc(x, order)
    if a is None:
        return []
    roots = [r for r in np.roots(a) if np.imag(r) > 0.01]
    out = []
    for r in roots:
        f = math.atan2(np.imag(r), np.real(r)) * sr / (2 * math.pi)
        bw = -0.5 * sr / math.pi * math.log(max(abs(r), 1e-9))
        if 200 < f < 4000 and bw < 450:
            out.append(f)
    return sorted(out)


def pitch(frame, sr=ANA_SR, fmin=80, fmax=1000):
    """(voicing 0..1, f0 Hz) from normalised autocorrelation"""
    x = frame - frame.mean()
    e = np.dot(x, x)
    if e < 1e-9:
        return 0.0, 0.0
    ac = np.correlate(x, x, "full")[len(x) - 1:]
    lo, hi = int(sr / fmax), min(int(sr / fmin), len(ac) - 2)
    if hi <= lo:
        return 0.0, 0.0
    k = lo + int(np.argmax(ac[lo:hi]))
    # octave guard: a sub-multiple of the best lag with a near-equal peak is the true period
    # (otherwise a 440 Hz voice can read as 220 Hz and land on the wrong tree)
    for m in (3, 2):
        km = int(round(k / m))
        if km - 2 >= lo:
            j = km - 2 + int(np.argmax(ac[km - 2:km + 3]))
            if ac[j] >= 0.85 * ac[k] and ac[j] >= ac[j - 1] and ac[j] >= ac[j + 1]:
                k = j
                break
    a, b, c = ac[k - 1], ac[k], ac[k + 1]
    d = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) != 0 else 0.0
    return float(b / ac[0]), float(sr / (k + d))


def voicing(frame, sr=ANA_SR, fmin=80, fmax=1000):
    return pitch(frame, sr, fmin, fmax)[0]


_GRID = np.arange(0, 3600, 10.0)
_BAND = (_GRID >= 250) & (_GRID <= 3200)

# reference sung vowels: (F1, F2, F3) Hz, averaged across voice types
_PROTO = {"AI": (750, 1250, 2600), "E": (380, 2150, 2900), "O": (520, 900, 2500),
          "U": (340, 780, 2300), "etc": (560, 1700, 2500)}


_LOGF = np.log2(_GRID[_BAND])


def _detrend(v):
    """remove the overall spectral slope (shared by every voice) so only the formant
    bumps decide the vowel; then z-normalise."""
    p = np.polyfit(_LOGF, v, 1)
    r = v - np.polyval(p, _LOGF)
    return (r - r.mean()) / (r.std() + 1e-9)


def _proto_env(f1, f2, f3):
    e = -6.0 * np.log2(np.maximum(_GRID, 100) / 100)          # -6 dB/oct glottal tilt
    for f, a, w in ((f1, 18, 110), (f2, 14, 160), (f3, 8, 220)):
        e = e + a * np.exp(-0.5 * ((_GRID - f) / w) ** 2)
    return _detrend(e[_BAND])


_PROTO_ENV = {k: _proto_env(*v) for k, v in _PROTO.items()}


def harmonic_envelope(frame, f0, sr=ANA_SR):
    """smooth spectral envelope (dB on _GRID) through the harmonics of f0, or None."""
    if f0 <= 0:
        return None
    n = 4096
    spec = np.abs(np.fft.rfft((frame - frame.mean()) * np.hanning(len(frame)), n))
    bins = np.fft.rfftfreq(n, 1 / sr)
    hf, ha = [], []
    k = 1
    while k * f0 < 3500:
        c = k * f0
        sel = (bins > c * 0.97) & (bins < c * 1.03)
        if sel.any():
            hf.append(c); ha.append(20 * np.log10(spec[sel].max() + 1e-9))
        k += 1
    if len(hf) < 3:
        return None
    env = np.interp(_GRID, hf, ha, left=ha[0], right=ha[-1])
    g = np.exp(-0.5 * (np.arange(-30, 31) / 12.0) ** 2); g /= g.sum()
    return np.convolve(env, g, "same")


def vowel_by_template(env):
    """best-correlating reference vowel and its score"""
    v = _detrend(env[_BAND])
    scores = {k: float(np.dot(v, p) / len(v)) for k, p in _PROTO_ENV.items()}
    best = max(scores, key=scores.get)
    return best, scores[best]


def harmonic_formants(frame, f0, sr=ANA_SR):
    """F1, F2 for a sung vowel: sample the spectrum at the harmonics of f0, interpolate a
    smooth envelope through those points, take its peaks. Robust to high pitch, where LPC
    locks onto a harmonic instead of a formant."""
    if f0 <= 0:
        return []
    n = 4096
    spec = np.abs(np.fft.rfft((frame - frame.mean()) * np.hanning(len(frame)), n))
    bins = np.fft.rfftfreq(n, 1 / sr)
    hf, ha = [], []
    k = 1
    while k * f0 < 3500:
        c = k * f0
        sel = (bins > c * 0.97) & (bins < c * 1.03)
        if sel.any():
            hf.append(c); ha.append(20 * np.log10(spec[sel].max() + 1e-9))
        k += 1
    if len(hf) < 2:
        return []
    env = np.interp(_GRID, hf, ha, left=ha[0], right=ha[-1])
    g = np.exp(-0.5 * (np.arange(-30, 31) / 12.0) ** 2); g /= g.sum()     # ~120 Hz smoothing
    env = np.convolve(env, g, "same")
    r1 = (_GRID >= 250) & (_GRID <= 1000)
    f1 = float(_GRID[r1][np.argmax(env[r1])])
    r2 = (_GRID >= max(f1 + 250, 800)) & (_GRID <= 3000)
    f2 = float(_GRID[r2][np.argmax(env[r2])])
    return [f1, f2]


class VisemeClassifier:
    def __init__(self, cfg=None, frame_ms=20):
        c = cfg or {}
        self.frame_ms = frame_ms
        self.win = int(ANA_SR * c.get("window_ms", 40) / 1000)
        self.buf = np.zeros(self.win, np.float32)
        self.peak = 1e-4
        self.decay = 0.5 ** (frame_ms / 1000.0 / c.get("agc_halflife_sec", 6))
        self.on_th = c.get("gate_on", 0.14)      # fraction of rolling peak
        self.off_th = c.get("gate_off", 0.08)
        self.abs_floor = c.get("abs_floor", 0.004)   # ~ -48 dBFS: below this it is silence, whatever the AGC says
        self.voiced_th = c.get("voiced_th", 0.42)
        self.hold = max(1, int(c.get("min_hold_ms", 110) / frame_ms))
        self.vote = collections.deque(maxlen=max(1, int(c.get("vote_ms", 100) / frame_ms)))
        self.min_score = c.get("min_template_score", 0.35)
        # a sung note keeps its vowel: a frame the templates can't place holds the last vowel they
        # did place in this run, instead of falling to etc. A dip or an unvoiced frame ends the run.
        self.hold_vowel = bool(c.get("hold_vowel", True))
        self.run_vowel = None
        self.a = 1 - math.exp(-frame_ms / max(1, c.get("attack_ms", 30)))
        self.r = 1 - math.exp(-frame_ms / max(1, c.get("release_ms", 70)))
        self.active = False
        self.open = 0.0
        self.cur, self.held = "rest", 0
        self.gap = 0
        self.last = {}

    def _vowel(self, fs):
        """sung-vowel regions (F1, F2 in Hz): i/e -> E, a -> AI, o -> O, u -> U, else etc"""
        if len(fs) < 2:
            return "etc"
        f1, f2 = fs[0], fs[1]
        if f2 >= 1750 and f1 < 650:
            return "E"
        if f1 >= 650 and f2 >= 1000:
            return "AI"
        if f2 < 1100:
            return "U" if f1 < 430 else "O"
        if f1 >= 600:
            return "AI"
        return "etc"

    def push(self, vocal, sr):
        """vocal: mono float32 samples for ONE frame (frame_ms) at rate sr."""
        x = _resample(np.asarray(vocal, np.float32), sr, ANA_SR)
        self.buf = np.concatenate([self.buf, x])[-self.win:]
        rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
        self.peak = max(rms, self.peak * self.decay, self.abs_floor * 4)
        rel = rms / self.peak
        if self.active and (rel < self.off_th or rms < self.abs_floor):
            self.active = False
        elif not self.active and rel > self.on_th and rms >= self.abs_floor:
            self.active = True
        target = min(1.0, max(0.0, (rel - self.off_th) / (1 - self.off_th))) ** 0.8 if self.active else 0.0
        self.open += (target - self.open) * (self.a if target > self.open else self.r)

        v, f0 = pitch(self.buf)
        if not self.active:
            self.gap += 1
            self.run_vowel = None
            # a short dip inside a phrase = lips meeting; a long one = mouth at rest
            raw = "MBP" if self.gap <= max(2, int(120 / self.frame_ms)) else "rest"
            fs = []
        else:
            self.gap = 0
            if v >= self.voiced_th:
                env = harmonic_envelope(self.buf, f0)
                if env is None:
                    fs, raw = [], "etc"
                else:
                    raw, score = vowel_by_template(env)
                    if score >= self.min_score:
                        self.run_vowel = raw
                    elif self.hold_vowel and self.run_vowel is not None:
                        raw = self.run_vowel
                    else:
                        raw = "etc"
                    fs = harmonic_formants(self.buf, f0)   # diagnostics only
            else:
                fs = []
                self.run_vowel = None
                spec = np.abs(np.fft.rfft(self.buf * np.hanning(len(self.buf))))
                f = np.fft.rfftfreq(len(self.buf), 1 / ANA_SR)
                hi = spec[f > 2500].sum() / max(spec.sum(), 1e-9)
                raw = "FV" if hi > 0.45 else "etc"
        self.vote.append(raw)
        best = collections.Counter(self.vote).most_common(1)[0][0]
        self.held += 1
        if best != self.cur and (self.held >= self.hold or best in ("rest", "MBP")):
            self.cur, self.held = best, 0
        self.last = {"rms": rms, "rel": rel, "voicing": v, "f0": f0, "active": self.active,
                     "formants": fs[:2], "raw": raw}
        return self.cur, self.open


class PhraseEnds:
    """A mouth that closes (MBP) and then goes to rest was ending a phrase; between syllables the lips
    close and the voice comes back. Fed each frame's shape in order; returns the frames of an MBP run
    that ended in rest, for the caller to show as rest. On props that draw MBP wider than rest, every
    phrase used to end with a flash."""

    def __init__(self):
        self.run = []

    def push(self, idx, shape):
        if shape == "MBP":
            self.run.append(idx)
            return []
        done, self.run = self.run, []
        return done if shape == "rest" else []


class MidSideSeparator:
    """numpy fallback: centre-panned, band-limited estimate of the vocal (no latency)."""
    latency_s = 0.0
    align_s = 0.0

    def __init__(self, sr, alpha=1.2):
        self.sr, self.alpha = sr, alpha

    def process(self, stereo):
        """stereo: float32 (n,2) -> mono vocal estimate (n,)"""
        m = stereo.mean(1); s = (stereo[:, 0] - stereo[:, 1]) / 2
        n = len(m)
        if n < 16:
            return m
        M, S = np.fft.rfft(m), np.fft.rfft(s)
        f = np.fft.rfftfreq(n, 1 / self.sr)
        mag = np.maximum(np.abs(M) - self.alpha * np.abs(S), 0)
        mag[(f < 180) | (f > 5000)] = 0
        return np.fft.irfft(mag * np.exp(1j * np.angle(M)), n).astype(np.float32)


class DemucsSeparator:
    """htdemucs vocal stem, streamed. Each call to process() takes `chunk_s` of new stereo audio
    and returns the vocal for the span that ended `right_s` ago.
      align_s   = right_s: output sample i lines up with input sample i - align_s*sr
                  (verified: corr 0.995 / 19.3 dB vs the offline stem, no seam artifacts)
      latency_s = chunk_s + right_s: worst-case age of a sample when its vocal comes out
    Compute is ~3.4 s per 1 s chunk on 2 CPU threads, so CPU is NOT real time: use CUDA, or
    fall back to MidSideSeparator. sync.delay_ms must exceed (latency_s + compute)."""

    def __init__(self, sr, chunk_s=1.0, left_s=3.0, right_s=1.0, device=None, model="htdemucs"):
        import torch
        from demucs.pretrained import get_model
        from demucs.apply import apply_model
        self.torch, self.apply_model = torch, apply_model
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.model = get_model(model).to(self.device).eval()
        self.msr = self.model.samplerate
        self.vi = self.model.sources.index("vocals")
        self.sr = sr
        self.chunk, self.left, self.right = chunk_s, left_s, right_s
        self.latency_s = chunk_s + right_s
        self.align_s = right_s
        self.hist = np.zeros((0, 2), np.float32)
        # warm-up: the first CUDA call pays kernel/cuDNN setup (seconds); do it before streaming
        z = self.torch.zeros(1, 2, int((left_s + right_s + chunk_s) * self.msr), device=self.device)
        with self.torch.no_grad():
            self.apply_model(self.model, z, split=True, overlap=0.1, progress=False)

    def process(self, stereo):
        """append new stereo (n,2) at self.sr; returns vocal mono for an older span of equal
        length once enough context exists, else zeros."""
        n = len(stereo)
        self.hist = np.concatenate([self.hist, stereo.astype(np.float32)])
        need = int((self.left + self.right) * self.sr) + n
        if len(self.hist) < need:
            return np.zeros(n, np.float32)
        self.hist = self.hist[-need:]
        x = self.hist.T
        if self.sr != self.msr:
            x = np.stack([_resample(c, self.sr, self.msr) for c in x])
        t = self.torch.from_numpy(np.ascontiguousarray(x))[None].to(self.device)
        with self.torch.no_grad():
            out = self.apply_model(self.model, t, split=True, overlap=0.1, progress=False)[0, self.vi]
        v = out.mean(0).cpu().numpy()
        if self.sr != self.msr:
            v = _resample(v, self.msr, self.sr)
        a = int(self.left * self.sr)
        return v[a:a + n].astype(np.float32)
