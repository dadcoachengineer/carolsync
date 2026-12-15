#!/usr/bin/env python3
"""Build CarolSync face maps from an xLights layout (xlights_rgbeffects.xml).

Each singing prop needs, in xLights, a Custom model with a Face definition of type "NodeRange"
(Mouth-AI ... Mouth-rest, Eyes-Open, Eyes-Closed, FaceOutline). Any other submodels on the model
(a bow, a hat, a nose) are exported as named accents that can be given their own color.

  list faces:   import_xlights.py xlights_rgbeffects.xml --list
  build maps:   import_xlights.py xlights_rgbeffects.xml \\
                    --map "Singing Tree Female=SF_TreeFemale" --map "Singing Tree Male 1=SF_TreeMale1" \\
                    -o face_maps.json
  (--map "<xLights model>=<FPP pixel overlay name>"; the overlay name is what config.yaml refers to)
"""
import argparse
import json
import sys
import xml.etree.ElementTree as ET

SHAPES = ["AI", "E", "etc", "FV", "L", "MBP", "O", "U", "WQ", "rest"]


def faces_of(model):
    out = []
    for fi in model.iter("faceInfo"):
        if fi.get("Type") == "NodeRange" and any(fi.get(f"Mouth-{s}") for s in SHAPES):
            out.append(fi)
    return out


def geometry(model):
    """CustomModelCompressed: 'node,row,col;...' (node 1-based, row down, col across)."""
    raw = model.get("CustomModelCompressed")
    if raw:
        pts = []
        for e in raw.split(";"):
            if e.strip():
                n, r, c = (int(x) for x in e.split(",")[:3])
                pts.append([n, r, c])
        if pts:
            return {"w": max(p[2] for p in pts) + 1, "h": max(p[1] for p in pts) + 1, "pts": pts}
    return None


def build(model, face, overlay=None):
    geom = geometry(model)
    nodes = max(p[0] for p in geom["pts"]) if geom else None
    if not nodes:
        raise SystemExit(f"{model.get('name')}: no CustomModelCompressed node data; only Custom models are supported")
    outline = face.get("FaceOutline", "")
    accents = {}
    for sm in model.iter("subModel"):
        rng = ",".join(v for k, v in sorted(sm.attrib.items()) if k.startswith("line") and v)
        if rng and rng != outline and sm.get("type", "ranges") == "ranges":
            accents[sm.get("name")] = rng
    return {"xlights_model": model.get("name"), "face": face.get("Name"), "nodes": nodes,
            "outline": outline, "eyes_open": face.get("Eyes-Open", ""), "eyes_closed": face.get("Eyes-Closed", ""),
            "mouth": {s: face.get(f"Mouth-{s}", "") for s in SHAPES}, "accents": accents, "geom": geom}


def convert(layout, mapping, face=None):
    """mapping {xlights model name: overlay name} -> {overlay: face map}. Raises ValueError on a bad model."""
    models = {m.get("name"): m for m in ET.parse(layout).getroot().iter("model")}
    out = {}
    for model_name, overlay in mapping.items():
        if model_name not in models:
            raise ValueError(f"model {model_name!r} not in layout (try --list)")
        fs = [f for f in faces_of(models[model_name]) if face is None or f.get("Name") == face]
        if not fs:
            raise ValueError(f"model {model_name!r} has no NodeRange face definition{' named ' + face if face else ''}")
        out[overlay or model_name] = build(models[model_name], fs[0], overlay)
    return out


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
            fs = faces_of(m)
            if fs:
                g = geometry(m)
                print(f"{name!r}: {max(p[0] for p in g['pts']) if g else '?'} nodes, faces "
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
