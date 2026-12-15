#!/usr/bin/env python3
"""Offline renderer: per-prop RGB buffers -> image of the props as laid out in xLights
(node positions from CustomModelCompressed). Stands in for FPP + the yard."""
import os, sys
import numpy as np, cv2
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
BG = (23, 15, 11)          # BGR dark navy


class Stage:
    def __init__(self, maps, tree_h=340, pad=30, cap_h=70, order=None):
        self.maps = maps
        self.tree_h, self.pad, self.cap_h = tree_h, pad, cap_h
        self.slots = []
        x = pad
        for name in (order or list(maps)):
            g = self.maps[name]["geom"]
            s = tree_h / max(g["h"], g["w"])
            w = int(g["w"] * s)
            pos = np.array([[x + int(p[2] * s), pad + int(p[1] * s)] for p in g["pts"]], dtype=np.int32)
            nodes = np.array([p[0] for p in g["pts"]], dtype=np.int32)
            self.slots.append((name, pos, nodes, x, w))
            x += w + pad
        self.W = x
        self.H = pad + tree_h + pad + cap_h
        self.r = max(3, int(tree_h / 80))
        base = np.full((self.H, self.W, 3), BG, np.uint8)
        for name, pos, nodes, x0, w in self.slots:          # unlit bulbs, drawn once
            for (px, py) in pos:
                cv2.circle(base, (int(px), int(py)), self.r, (52, 46, 42), -1, cv2.LINE_AA)
        self.base = base

    def frame(self, bufs, caption=None, sub=None):
        lit = np.zeros_like(self.base)
        for name, pos, nodes, x0, w in self.slots:
            b = bufs.get(name)
            if b is None:
                continue
            arr = np.frombuffer(b, np.uint8)
            for (px, py), n in zip(pos, nodes):
                o = (n - 1) * 3
                if o + 2 >= len(arr):
                    continue
                r, g, bl = int(arr[o]), int(arr[o + 1]), int(arr[o + 2])
                if r | g | bl:
                    cv2.circle(lit, (int(px), int(py)), self.r, (bl, g, r), -1, cv2.LINE_AA)
        small = cv2.resize(lit, (self.W // 4, self.H // 4), interpolation=cv2.INTER_AREA)
        glow = cv2.resize(cv2.GaussianBlur(small, (0, 0), 2.2), (self.W, self.H), interpolation=cv2.INTER_LINEAR)
        img = cv2.add(self.base, cv2.addWeighted(glow, 1.6, lit, 1.0, 0))
        if caption:
            cv2.putText(img, caption, (self.pad, self.H - self.cap_h + 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (235, 235, 235), 1, cv2.LINE_AA)
        if sub:
            cv2.putText(img, sub, (self.pad, self.H - self.cap_h + 58), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (170, 170, 170), 1, cv2.LINE_AA)
        return img
