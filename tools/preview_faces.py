#!/usr/bin/env python3
"""Render every mouth shape for every prop in a face-map file to one PNG contact sheet.

Check this before pointing CarolSync at FPP: each row should look like a face, and the ten
mouths should be distinguishable.

  python tools/preview_faces.py face_maps.json preview.png [--config config.yaml]
"""
import argparse, os, sys
import cv2, numpy as np
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "sidecar")); sys.path.insert(0, HERE)
from faces import FaceRig, SHAPES, load_maps
from render import Stage


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("maps"); ap.add_argument("out")
    ap.add_argument("--config", help="use faces.colors from this config.yaml")
    a = ap.parse_args()
    maps = load_maps(a.maps)
    colors = {}
    if a.config:
        import yaml
        colors = (yaml.safe_load(open(a.config)).get("faces") or {}).get("colors") or {}
    rows = []
    for name, fmap in maps.items():
        rig = FaceRig(name, fmap, colors=colors)
        stage = Stage({name: fmap}, tree_h=160, pad=12, cap_h=40)
        tiles = [stage.frame({name: rig.render(s, 1.0, eyes_closed=False)}, caption=s) for s in SHAPES]
        tiles.append(stage.frame({name: rig.render("rest", 0.0, eyes_closed=True)}, caption="blink"))
        row = np.hstack(tiles)
        label = np.zeros((26, row.shape[1], 3), np.uint8)
        cv2.putText(label, name, (8, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (220, 220, 220), 1, cv2.LINE_AA)
        rows.append(np.vstack([label, row]))
    w = max(r.shape[1] for r in rows)
    sheet = np.vstack([np.pad(r, ((0, 0), (0, w - r.shape[1]), (0, 0))) for r in rows])
    cv2.imwrite(a.out, sheet)
    print(f"wrote {a.out} ({len(maps)} props x {len(SHAPES) + 1} frames)")


if __name__ == "__main__":
    main()
