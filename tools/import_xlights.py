#!/usr/bin/env python3
"""Build CarolSync face maps from an xLights layout (xlights_rgbeffects.xml).

Each singing prop needs, in xLights, a face definition (Faces tab) of type "Node Ranges" or "Single
Nodes" (Mouth-AI ... Mouth-rest, Eyes-Open, Eyes-Closed, FaceOutline), on a Custom, Matrix or Tree
model with RGB pixels. A vendor prop downloaded through xLights is a Custom model with its face
already defined. Any other submodels on the model (a bow, a hat, a nose), except ones made only of the
face's own nodes (an "Eyes Open" submodel, say), are exported as named accents that can be given
their own color. Faces drawn with picture files ("Matrix" faces) can't be
lip-synced node by node and are refused.

  list faces:   import_xlights.py xlights_rgbeffects.xml --list
  build maps:   import_xlights.py xlights_rgbeffects.xml \\
                    --map "Singing Tree Female=SF_TreeFemale" --map "Singing Tree Male 1=SF_TreeMale1" \\
                    -o face_maps.json
  (--map "<xLights model>=<FPP pixel overlay name>"; the overlay name is what config.yaml refers to)
"""
import argparse
import json
import os
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sidecar"))
from xlights import (NODE_FACES, PARTS, SHAPES, build, channels_per_node, convert,  # noqa: E402
                     face_type, faces_of, geometry, picture_faces_of, ranges, scan)

__all__ = ["NODE_FACES", "PARTS", "SHAPES", "build", "channels_per_node", "convert", "face_type", "faces_of",
           "geometry", "picture_faces_of", "ranges", "scan"]     # the importer API, for tests and scripts


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("layout")
    ap.add_argument("--list", action="store_true", help="list models that have a NodeRange face")
    ap.add_argument("--map", action="append", default=[], metavar="MODEL=OVERLAY")
    ap.add_argument("--face", help="face definition name, when a model has several")
    ap.add_argument("-o", "--out", default="face_maps.json")
    a = ap.parse_args()
    root = ET.parse(a.layout).getroot()
    models = {m.get("name"): m for m in root.iter("model")}
    if a.list or not a.map:
        for name, m in models.items():
            fs, pics = faces_of(m), picture_faces_of(m)
            if not fs and not pics:
                continue
            g = geometry(m)
            if pics and not fs:
                print(f"{name!r}: face {[f.get('Name') for f in pics]} uses picture files; can't be used")
            elif not g:
                print(f"{name!r}: a {m.get('DisplayAs')} model; only Custom, Matrix and Tree models can be used")
            else:
                print(f"{name!r}: {max(p[0] for p in g['pts'])} nodes, faces "
                      f"{[f.get('Name') for f in fs]}, submodels {[s.get('name') for s in m.iter('subModel')]}")
        return
    mapping = dict(spec.partition("=")[::2] for spec in a.map)
    try:
        out = convert(a.layout, mapping, a.face)
    except ValueError as e:
        raise SystemExit(str(e))
    for ov, e in out.items():
        print(f"{e['xlights_model']} -> {ov}: {e['nodes']} nodes ({e['nodes'] * 3} channels for start_channel/"
              f"channel_count in config), accents {list(e['accents'])}", file=sys.stderr)
    json.dump(out, open(a.out, "w"), indent=1)
    print(f"wrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
