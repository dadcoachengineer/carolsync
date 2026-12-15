#!/usr/bin/env python3
"""
Face rig: turns (mouth shape, openness, eyes) into a per-node RGB buffer for one singing
prop. Pure functions, no I/O, so the sidecar and the offline previewer share the same pixels.

Maps come from face_maps.json, built from an xLights layout by tools/import_xlights.py.
Each prop keeps its own map (node count and phoneme layout can differ per prop). Named
submodels (a bow, a hat) are "accents": painted after the outline in their own color,
only if config gives that accent a color.

Mouth shapes (xLights Papagayo set): AI E etc FV L MBP O U WQ rest
"""
import json, random

SHAPES = ("AI", "E", "etc", "FV", "L", "MBP", "O", "U", "WQ", "rest")


def parse_ranges(s):
    out = []
    for part in str(s or "").replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part:
            a, b = sorted(int(x) for x in part.split("-"))      # xLights accepts reversed ranges ("48-1")
            out.extend(range(a, b + 1))
        else:
            out.append(int(part))
    return out


def load_maps(path):
    with open(path) as fh:
        return json.load(fh)


def _scale(rgb, k):
    return (int(rgb[0] * k), int(rgb[1] * k), int(rgb[2] * k))


class FaceRig:
    """one tree. render() returns bytes of length nodes*3 (or channel_count)."""

    def __init__(self, name, fmap, colors=None, channel_count=None, seed=None):
        c = colors or {}
        self.name = name
        self.nodes = int(fmap["nodes"])
        self.n = int(channel_count or self.nodes * 3)
        off = lambda s: [(n - 1) * 3 for n in parse_ranges(s) if (n - 1) * 3 + 2 < self.n]
        self.outline = off(fmap["outline"])
        acc_rgb = c.get("accents", {}) or {}
        self.accents = [(off(rng), tuple(acc_rgb[nm])) for nm, rng in (fmap.get("accents") or {}).items()
                        if nm in acc_rgb]                # only accents that were given a color
        self.eyes_open = off(fmap["eyes_open"])
        self.eyes_closed = off(fmap["eyes_closed"])
        self.mouth = {k: off(fmap["mouth"][k]) for k in SHAPES}
        self.c_outline = tuple(c.get("outline_rgb", (10, 90, 30)))
        self.c_eyes = tuple(c.get("eyes_rgb", (170, 200, 230)))
        self.c_mouth = tuple(c.get("mouth_rgb", (255, 190, 120)))
        self.min_mouth = float(c.get("mouth_min_brightness", 0.45))
        # blink scheduler (per tree, desynchronised)
        self.rng = random.Random(seed if seed is not None else hash(name) & 0xFFFF)
        self.blink_every = tuple(c.get("blink_every_s", (3.0, 7.0)))
        self.blink_len = float(c.get("blink_len_s", 0.15))
        self._next_blink = self.rng.uniform(*self.blink_every)
        self._blink_until = -1.0

    def eyes_shut(self, t):
        """deterministic-enough blink timing driven by the caller's clock (seconds)."""
        if t >= self._next_blink:
            self._blink_until = t + self.blink_len
            self._next_blink = t + self.rng.uniform(*self.blink_every)
        return t < self._blink_until

    def render(self, shape, openness=1.0, t=None, eyes_closed=None, outline_k=1.0):
        buf = bytearray(self.n)

        def paint(offs, rgb):
            r, g, b = rgb
            for o in offs:
                buf[o] = r; buf[o + 1] = g; buf[o + 2] = b

        k_o = max(0.0, min(1.0, outline_k))
        paint(self.outline, _scale(self.c_outline, k_o) if k_o < 1 else self.c_outline)
        for offs, rgb in self.accents:
            paint(offs, _scale(rgb, k_o) if k_o < 1 else rgb)
        shut = eyes_closed if eyes_closed is not None else (self.eyes_shut(t) if t is not None else False)
        paint(self.eyes_closed if shut else self.eyes_open, self.c_eyes)
        shape = shape if shape in self.mouth else "rest"
        k = self.min_mouth + (1.0 - self.min_mouth) * max(0.0, min(1.0, openness))
        if shape in ("rest", "MBP"):
            k = max(k, 0.6)          # a closed mouth must still read as a mouth
        paint(self.mouth[shape], _scale(self.c_mouth, k))
        return bytes(buf)
