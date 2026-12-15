"""
Director: turns one analysed audio frame (shape, openness, info) into what each tree does.
Called in time order at fire time (50 Hz) by the face worker. Pure state machine, no I/O.

  voices      who sings. Median pitch of the vocal over a rolling window, decided per song section:
              below male_max_hz -> the low-voice props sing, above female_min_hz -> the high-voice props,
              in between or mostly unvoiced (choir, stacked harmony) -> all three. A new choice must
              hold for hold_ms before it takes over, and gaps never change it, so the trees do not
              flip mid-phrase. Defaults were tuned on holiday radio: typical male leads
              sit at 170-260 Hz median, choirs and sopranos around 440 Hz.
  idle        no vocal for after_s while music plays: mouths rest in a smile and the outlines pulse on
              the mix's onsets (beats), with an occasional blink on a beat. Silence: just rest.
  eyes        blinks happen in breath gaps between phrases (rarely mid-phrase), never two within
              min_gap_s, and are forced after max_gap_s. A loud vowel held for held_note_s closes the
              eyes ("singing with feeling") until the phrase ends. Each tree has its own randomness.

step(t, shape, openness, info) -> {tree: (shape, openness, eyes_closed, outline_k)}
"""
import collections
import random

VOWELS = ("AI", "E", "O", "U", "etc", "WQ", "L")


class _Eyes:
    def __init__(self, rng, c):
        self.rng = rng
        self.gap_p = c.get("gap_blink_p", 0.7)
        self.min_gap = c.get("min_blink_gap_s", 1.5)
        self.max_gap = c.get("max_blink_gap_s", 6.0)
        self.blink_s = c.get("blink_s", 0.15)
        self.idle_every = tuple(c.get("idle_blink_every_s", (3.0, 6.0)))
        self.held_s = c.get("held_note_s", 1.0)
        self.held_open = c.get("held_open_min", 0.7)
        self.last_blink = -99.0
        self.until = -1.0
        self.next_idle = rng.uniform(*self.idle_every)
        self.held_shape, self.held_since = None, None
        self.feeling = False

    def blink(self, t, jitter=0.0):
        if t - self.last_blink >= self.min_gap:
            self.last_blink = t + jitter
            self.until = t + jitter + self.blink_s
            return True
        return False

    def step(self, t, singer, vocal, shape, openness, phrase_end, beat, mode):
        """singer: this tree is singing the current section; vocal: sound right now."""
        if singer and vocal and shape in VOWELS and openness >= self.held_open:
            if shape != self.held_shape:
                self.held_shape, self.held_since = shape, t
            self.feeling = t - self.held_since >= self.held_s
        else:
            self.held_shape, self.held_since = None, None
            if self.feeling:                      # eyes opening after a held note reads as a blink
                self.feeling = False
                self.last_blink = t
        if singer:
            if phrase_end and self.rng.random() < self.gap_p:
                self.blink(t, self.rng.uniform(0.0, 0.12))
        else:                                     # listening, idle or resting: relaxed random blinks
            if mode == "idle" and beat and self.rng.random() < self._beat_p:
                self.blink(t)
            if t >= self.next_idle:
                self.blink(t)
                self.next_idle = t + self.rng.uniform(*self.idle_every)
        limit = self.max_gap if (not vocal or not singer) else self.max_gap * 1.5
        if not self.feeling and t - self.last_blink >= limit:
            self.blink(t)                         # never stare: forced, mid-phrase if it must be
        return self.feeling or (self.last_blink <= t < self.until)

    _beat_p = 0.08


class Articulator:
    """syllable articulation from the fast (unsmoothed) vocal level: close the mouth (MBP, a small
    21-24 node mouth) in the dip between syllables, reopen to the classified shape on the next one.
    Openness alone only dims the mouth, which barely reads from the street; size changes do.
      close when level < close_ratio * recent peak AND it dropped >= min_drop below that peak
      reopen when level climbs reopen_rise above the dip's floor (or the shape changes)
      closures last at least min_closed_ms and at most max_closed_ms (a long dip is a gap: the
      gate's rest/MBP takes over anyway)"""

    def __init__(self, c, frame_ms=20):
        self.on = c.get("enabled", True)
        self.ratio = c.get("close_ratio", 0.62)
        self.drop = c.get("min_drop", 0.12)
        self.rise = c.get("reopen_rise", 0.10)
        self.min_c = max(1, int(c.get("min_closed_ms", 60) / frame_ms))
        self.max_c = max(self.min_c, int(c.get("max_closed_ms", 220) / frame_ms))
        self.peak_decay = 0.5 ** (frame_ms / c.get("peak_halflife_ms", 150))
        self.peak, self.closed, self.floor, self.last_shape = 0.0, 0, 1.0, None
        self.n_closures = 0

    def step(self, shape, openness, level, vocal):
        if not self.on or not vocal or shape in ("rest", "MBP"):
            self.peak = max(level, self.peak * self.peak_decay) if vocal else 0.0
            self.closed = 0
            return shape, openness
        if self.closed:
            self.closed += 1
            self.floor = min(self.floor, level)
            reopen = (level >= self.floor + self.rise or shape != self.last_shape)
            if self.closed > self.max_c or (self.closed > self.min_c and reopen):
                self.closed = 0
                self.peak = level
                return shape, max(openness, 0.85)           # syllable onset reads bright
            return "MBP", openness
        self.peak = max(level, self.peak * self.peak_decay)
        if level < self.ratio * self.peak and self.peak - level >= self.drop:
            self.closed, self.floor, self.last_shape = 1, level, shape
            self.n_closures += 1
            return "MBP", openness
        self.last_shape = shape
        return shape, openness


class Director:
    def __init__(self, names, cfg=None, seed=None, frame_ms=20):
        c = cfg or {}
        v, i, e = c.get("voices", {}), c.get("idle", {}), c.get("eyes", {})
        self.names = list(names)
        self.mode_voices = v.get("mode", "pitch")
        # voice parts come from each overlay's `voice:` (low|high|any), passed in by the sidecar;
        # with no low or no high prop, everyone sings everything
        self.male = [n for n in v.get("low", v.get("male", [])) if n in self.names]
        self.female = [n for n in v.get("high", v.get("female", [])) if n in self.names]
        self.male_max = v.get("male_max_hz", 290.0)
        self.female_min = v.get("female_min_hz", 350.0)
        self.min_voicing = v.get("min_voicing", 0.55)
        self.min_voiced_frac = v.get("min_voiced_frac", 0.45)
        self.win = collections.deque(maxlen=max(5, int(v.get("window_ms", 2500) / frame_ms)))
        self.hold = v.get("hold_ms", 1200) / 1000.0
        self.idle_after = i.get("after_s", 3.0)
        self.min_mix = i.get("min_mix_rms", 0.005)
        self.floor = i.get("pulse_floor", 0.55)
        self.decay = i.get("pulse_decay_ms", 180) / 1000.0
        _Eyes._beat_p = i.get("blink_on_beat_p", 0.08)
        r = random.Random(seed)
        self.eyes = {n: _Eyes(random.Random(r.random()), e) for n in self.names}
        self.art = Articulator(c.get("articulation", {}), frame_ms)
        self.who = "all"
        self.cand, self.cand_since = "all", 0.0
        self.last_vocal = -99.0
        self.was_vocal = False
        self.last_beat = -99.0
        self.mode = "rest"

    def voice_of(self, name):
        """the part a prop sings, as config names it: "low" or "high" while the pitch split is on, "any"
        for an untagged prop then (it sings only when everyone does), and "all" when there is no split
        (mode is not pitch, or no prop is low or none is high)."""
        if self.mode_voices != "pitch" or not self.male or not self.female:
            return "all"
        return "low" if name in self.male else "high" if name in self.female else "any"

    def new_song(self):
        """song boundary (ICY title change at its exact frame): forget the old lead. Everyone sings
        until the new song's pitch is clear, then the lead takes over."""
        self.win.clear()
        self.who = self.cand = "all"

    def _assign(self, t, vocal, info):
        if vocal:
            ok = info.get("voicing", 0.0) >= self.min_voicing and info.get("f0", 0.0) > 0
            self.win.append(info["f0"] if ok else None)
        if self.mode_voices != "pitch" or not self.male or not self.female:
            self.who = "all"
            return
        if not vocal or len(self.win) < self.win.maxlen // 3:
            return                                # gaps and the first instants never re-assign
        f0s = sorted(x for x in self.win if x is not None)
        if len(f0s) < self.min_voiced_frac * len(self.win):
            cand = "all"
        else:
            med = f0s[len(f0s) // 2]
            cand = "male" if med < self.male_max else "female" if med > self.female_min else "all"
        if cand != self.cand:
            self.cand, self.cand_since = cand, t
        if cand != self.who and t - self.cand_since >= self.hold:
            self.who = cand

    def step(self, t, shape, openness, info=None):
        info = info or {}
        if info.get("song_start"):
            self.new_song()
        vocal = bool(info.get("vocal", openness > 0.15))
        phrase_end = self.was_vocal and not vocal
        self.was_vocal = vocal
        if vocal:
            self.last_vocal = t
        beat = bool(info.get("onset"))
        if beat:
            self.last_beat = t
        music = info.get("mix_rms", 0.0) >= self.min_mix
        if t - self.last_vocal < self.idle_after:
            self.mode = "singing"
        else:
            self.mode = "idle" if music else "rest"
            self.win.clear()                      # a new vocal section decides afresh
        self._assign(t, vocal, info)
        singers = set(self.names) if self.who == "all" else set(self.male if self.who == "male" else self.female)
        if self.mode == "singing":
            shape, openness = self.art.step(shape, openness, float(info.get("level", openness)), vocal)

        if self.mode == "idle":
            k = self.floor + (1 - self.floor) * max(0.0, 1 - (t - self.last_beat) / self.decay)
        else:
            k = 1.0
        out = {}
        for n in self.names:
            sings = self.mode == "singing" and n in singers
            s, o = (shape, openness) if sings else ("rest", 0.0)
            shut = self.eyes[n].step(t, sings, vocal, s, o, phrase_end, beat, self.mode)
            out[n] = (s, o, shut, k)
        return out
