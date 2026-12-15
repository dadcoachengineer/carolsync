"""Read singing-face props from an xLights layout (xlights_rgbeffects.xml) into CarolSync face maps.

Each singing prop needs, in xLights, a face definition (Faces tab) of type "Node Ranges" or "Single
Nodes" (Mouth-AI ... Mouth-rest, Eyes-Open, Eyes-Closed, FaceOutline), on a Custom, Matrix or Tree
model with RGB pixels. A vendor prop downloaded through xLights is a Custom model with its face
already defined. Any other submodels on the model (a bow, a hat, a nose), except ones made only of
face nodes, become named accents that
can be given their own color. Faces drawn with picture files ("Matrix" faces) can't be lip-synced
node by node and are refused.

Used by the setup wizard (setup_wizard.py) and the command line (tools/import_xlights.py).
"""
import xml.etree.ElementTree as ET

SHAPES = ["AI", "E", "etc", "FV", "L", "MBP", "O", "U", "WQ", "rest"]
PARTS = ["FaceOutline", "Eyes-Open", "Eyes-Closed"] + [f"Mouth-{s}" for s in SHAPES]
NODE_FACES = ("NodeRange", "SingleNode", "Coro")    # xLights reads a missing Type as SingleNode
MAX_NODES = 100_000                                 # far beyond any singing prop; refuses corrupt sizes


def face_type(fi):
    return fi.get("Type") or "SingleNode"


def faces_of(model):
    """the model's faces that light individual nodes and define at least one mouth"""
    return [fi for fi in model.iter("faceInfo")
            if face_type(fi) in NODE_FACES and any(fi.get(f"Mouth-{s}") for s in SHAPES)]


def picture_faces_of(model):
    return [fi for fi in model.iter("faceInfo") if face_type(fi) not in NODE_FACES]


def channels_per_node(string_type):
    """channels per node for an xLights StringType (Model::GetNodeChannelCount)"""
    t = string_type or "RGB Nodes"
    if t.startswith("Single Color") or t in ("Strobes", "Strobes White 3fps", "Node Single Color"):
        return 1
    if t == "RGBWW Nodes":
        return 5
    if t in ("4 Channel RGBW", "4 Channel WRGB") or (len(t) > 3 and "W" in (t[0], t[3])):
        return 4
    if t == "Superstring":
        return None
    return 3


def _int(model, *names, default=0):
    for n in names:
        v = model.get(n)
        if v not in (None, ""):
            try:
                return int(float(v))
            except ValueError:
                pass
    return default


def custom_points(model):
    """[[node, row, col], ...] of a Custom model, from CustomModelCompressed ("node,row,col[,layer];...",
    0-based row and col) or, when xLights saved the full grid instead (it does for dense models),
    CustomModel (layers by "|", rows by ";", cells by ","; a cell holds a 1-based node number or is
    empty). Layers of a 3D model are flattened to the front view."""
    pts = []
    raw = model.get("CustomModelCompressed")
    if raw:
        for e in raw.split(";"):
            f = e.strip().split(",")
            if len(f) >= 3 and all(x.strip().lstrip("-").isdigit() for x in f[:3]):
                pts.append([int(f[0]), int(f[1]), int(f[2])])
        return pts
    for layer in (model.get("CustomModel") or "").split("|"):
        for r, row in enumerate(layer.split(";")):
            for c, cell in enumerate(row.split(",")):
                if cell.strip().isdigit() and int(cell) > 0:
                    pts.append([int(cell), r, c])
    return pts


def matrix_points(model):
    """node positions of a Matrix or Tree model, as xLights lays out its render buffer
    (MatrixModel::InitVMatrix / InitHMatrix), with row 0 at the top. Returns (pts, w, h)."""
    strings = max(1, _int(model, "NumStrings", "parm1", default=1))
    per_string = max(1, _int(model, "NodesPerString", "parm2", default=1))
    strands = min(max(1, _int(model, "StrandsPerString", "parm3", default=1)), per_string)
    kind = model.get("DisplayAs") or ""
    if "Tree" in kind:
        vertical = (model.get("StrandDir") or "Vertical") == "Vertical"
    else:
        vertical = kind == "Vert Matrix" or model.get("Vertical") == "true"
    bot_to_top = (model.get("StartSide") or "B") == "B"
    l_to_r = (model.get("Dir") or "L") != "R"
    alternate = model.get("AlternateNodes") == "true"
    no_zig = model.get("NoZig") == "true"
    if strings * per_string > MAX_NODES:
        raise ValueError(f"{model.get('name')!r}: {strings} x {per_string} nodes is more than {MAX_NODES}; "
                         "that is not a singing prop")
    n_strands = strings * strands
    per_strand = per_string // strands
    per_string = per_strand * strands

    def along(i, forward, seg):
        """position of the i-th node along a strand of per_strand nodes"""
        if alternate:
            p = i * 2 if i + 1 <= (per_strand + 1) // 2 else (per_strand - (i + 1)) * 2 + 1
            return p if forward else per_strand - 1 - p
        if not no_zig and seg % 2:
            forward = not forward
        return i if forward else per_strand - i - 1

    pts = []
    for s in range(n_strands):
        string, seg = divmod(s, strands)
        for i in range(per_strand):
            node = string * per_string + seg * per_strand + i + 1
            if vertical:
                x = s if l_to_r else n_strands - s - 1
                y = along(i, bot_to_top, seg)
                pts.append([node, per_strand - 1 - y, x])
            else:
                x = along(i, l_to_r, seg)
                y = s if bot_to_top else n_strands - s - 1
                pts.append([node, n_strands - 1 - y, x])
    w, h = (n_strands, per_strand) if vertical else (per_strand, n_strands)
    return pts, w, h


def geometry(model):
    """{"w", "h", "pts": [[node, row, col], ...]} (node 1-based, row down, col across), or None when
    the model type is not supported"""
    kind = model.get("DisplayAs") or ""
    if kind == "Custom":
        pts = custom_points(model)
        if not pts:
            return None
        w = max(_int(model, "CustomWidth", "parm1"), max(p[2] for p in pts) + 1)
        h = max(_int(model, "CustomHeight", "parm2"), max(p[1] for p in pts) + 1)
        return {"w": w, "h": h, "pts": pts}
    if "Matrix" in kind or "Tree" in kind:
        pts, w, h = matrix_points(model)
        return {"w": w, "h": h, "pts": pts}
    return None


def ranges(nodes):
    """sorted unique node numbers -> "1-3,7" """
    out, run = [], None
    for n in sorted(set(nodes)):
        if run and n == run[1] + 1:
            run[1] = n
        else:
            run = [n, n]
            out.append(run)
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in out)


def parse_range_list(s):
    """xLights node ranges ("1-48,52", reversed ranges allowed) -> node numbers"""
    out = []
    for part in (s or "").replace(" ", "").split(","):
        a, _, b = part.partition("-")
        if a.isdigit() and (not b or b.isdigit()):
            lo, hi = sorted((int(a), int(b or a)))
            out.extend(range(lo, hi + 1))
    return out


def node_names(model, count):
    """name -> node number, as xLights' faces effect resolves single-node faces: "Node N" always,
    plus the model's own name for node N from NodeNames (comma-separated, by node)"""
    names = {f"Node {n}": n for n in range(1, count + 1)}
    for i, nm in enumerate((model.get("NodeNames") or "").split(",")):
        if nm and i < count:
            names[nm] = i + 1
    return names


def face_nodes(model, face, nodes):
    """{part: "ranges"} for the face's outline, eyes and mouths, whatever its type"""
    if face_type(face) == "NodeRange":
        return {k: ranges(parse_range_list(face.get(k))) for k in PARTS}
    names = node_names(model, nodes)
    return {k: ranges(names[v] for v in (face.get(k) or "").split(",") if v in names) for k in PARTS}


def build(model, face, overlay=None):
    name = model.get("name")
    cpn = channels_per_node(model.get("StringType"))
    if cpn != 3:
        raise ValueError(f"{name}: its pixels are {model.get('StringType')}; CarolSync drives RGB pixels only")
    geom = geometry(model)
    if not geom:
        kind = model.get("DisplayAs") or "unknown"
        raise ValueError(f"{name}: a {kind} model; CarolSync reads faces on Custom, Matrix and Tree models")
    nodes = max(p[0] for p in geom["pts"])
    parts = face_nodes(model, face, nodes)
    accents = {}
    on_face = {n for v in parts.values() for n in parse_range_list(v)}
    for sm in model.iter("subModel"):
        sub = {n for k, v in sorted(sm.attrib.items()) if k.startswith("line") and v for n in parse_range_list(v)}
        # a submodel that only names face parts (an outline, "Eyes Open", "Mouth O") is not an accent:
        # colored, it would paint over the eyes and mouth
        if sub and not sub <= on_face and sm.get("type", "ranges") == "ranges":
            accents[sm.get("name")] = ranges(sub)
    return {"xlights_model": name, "face": face.get("Name"), "nodes": nodes,
            "outline": parts["FaceOutline"], "eyes_open": parts["Eyes-Open"], "eyes_closed": parts["Eyes-Closed"],
            "mouth": {s: parts[f"Mouth-{s}"] for s in SHAPES}, "accents": accents, "geom": geom}


def convert(layout, mapping, face=None):
    """mapping {xlights model name: overlay name} -> {overlay: face map}. Raises ValueError on a bad model."""
    models = {m.get("name"): m for m in ET.parse(layout).getroot().iter("model")}
    out = {}
    for model_name, overlay in mapping.items():
        if model_name not in models:
            raise ValueError(f"model {model_name!r} not in layout (try --list)")
        m = models[model_name]
        fs = [f for f in faces_of(m) if face is None or f.get("Name") == face]
        if not fs:
            if any(face is None or f.get("Name") == face for f in picture_faces_of(m)):
                raise ValueError(f"model {model_name!r}: its face is drawn with picture files, which can't be "
                                 "lip-synced node by node. Give it a Node Ranges face in xLights.")
            raise ValueError(f"model {model_name!r} has no Node Ranges or Single Nodes face"
                             f"{' named ' + face if face else ''}")
        out[overlay or model_name] = build(m, fs[0], overlay)
    return out


def scan(root):
    """every model in a parsed layout that has a face: [{"name", "usable", "reason", "nodes", "faces",
    "map"}], where map is the face map built from its first usable face (None when unusable) and
    reason says, in plain words, why a model can't be used."""
    out = []
    for m in root.iter("model"):
        fs, pics = faces_of(m), picture_faces_of(m)
        if not fs and not pics:
            continue
        entry = {"name": m.get("name") or "", "usable": False, "reason": None, "nodes": None,
                 "faces": [f.get("Name") for f in fs], "map": None}
        if not fs:
            entry["reason"] = "Its face is drawn with pictures; CarolSync needs a Node Ranges face."
        else:
            try:
                entry["map"] = build(m, fs[0])
                entry["usable"], entry["nodes"] = True, entry["map"]["nodes"]
            except ValueError as e:
                entry["reason"] = str(e).split(": ", 1)[-1]
        out.append(entry)
    return out
