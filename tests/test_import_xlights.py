"""The importer reads every node-based face format xLights saves, on Custom, Matrix and Tree models.
Layouts here are synthetic; expected node positions are worked out by hand from xLights' rules."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
from import_xlights import SHAPES, convert  # noqa: E402
from faces import parse_ranges  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
MOUTHS = " ".join(f'Mouth-{s}="{i % 3 + 1}"' for i, s in enumerate(SHAPES))


def layout(tmp_path, *models):
    p = tmp_path / "xlights_rgbeffects.xml"
    p.write_text("<xrgb><models>" + "".join(models) + "</models></xrgb>")
    return str(p)


def model(attrs, face='<faceInfo Name="F" Type="NodeRange" ' + MOUTHS + ' Eyes-Open="4" Eyes-Closed="5" FaceOutline="6"/>',
          extra=""):
    return f'<model name="M" {attrs}>{face}{extra}</model>'


def grid(fmap):
    """{node: (row, col)}"""
    return {n: (r, c) for n, r, c in fmap["geom"]["pts"]}


def one(tmp_path, *models, **kw):
    return convert(layout(tmp_path, *models), {"M": "CS_M"}, **kw)["CS_M"]


def test_demo_layout_output_is_unchanged():
    with open(os.path.join(FIX, "demo_face_maps.json")) as fh:
        assert convert(os.path.join(FIX, "demo_layout.xml"), {"Demo Ornament": "CS_Demo1"}) == json.load(fh)


def test_full_grid_custom_model_reads_like_the_compressed_one(tmp_path):
    # xLights saves a dense Custom model as the full grid (CustomModel) instead of CustomModelCompressed
    full = one(tmp_path, model('DisplayAs="Custom" CustomWidth="3" CustomHeight="2" CustomModel="1,2,3;6,,4"'))
    cmp = one(tmp_path, model('DisplayAs="Custom" parm1="3" parm2="2" '
                              'CustomModelCompressed="1,0,0;2,0,1;3,0,2;6,1,0;4,1,2"'))
    assert grid(full) == grid(cmp) == {1: (0, 0), 2: (0, 1), 3: (0, 2), 6: (1, 0), 4: (1, 2)}
    assert full["geom"]["w"] == 3 and full["geom"]["h"] == 2 and full["nodes"] == 6


def test_custom_model_layers_flatten_to_the_front_view(tmp_path):
    f = one(tmp_path, model('DisplayAs="Custom" Depth="2" CustomModel="1,2;3,|4,;,5"'))
    assert grid(f) == {1: (0, 0), 2: (0, 1), 3: (1, 0), 4: (0, 0), 5: (1, 1)}
    assert f["nodes"] == 5


def test_size_fields_widen_the_grid_beyond_the_last_node(tmp_path):
    g = one(tmp_path, model('DisplayAs="Custom" CustomWidth="10" CustomHeight="8" '
                            'CustomModelCompressed="1,0,0;2,1,1;3,2,2;4,3,3;5,4,4;6,5,5"'))["geom"]
    assert (g["w"], g["h"]) == (10, 8)


def test_single_node_face_resolves_default_and_custom_node_names(tmp_path):
    face = ('<faceInfo Name="F" Type="SingleNode" Mouth-AI="Node 1,Lip,Node 9" Mouth-O="Node 2" '
            'Eyes-Open="Left Eye,Right Eye" Eyes-Closed="" FaceOutline="Node 6,Node 5"/>')
    f = one(tmp_path, model('DisplayAs="Custom" NodeNames=",Lip,,Left Eye,Right Eye" '
                            'CustomModel="1,2,3;4,5,6"', face))
    assert f["mouth"]["AI"] == "1-2"                 # "Lip" is node 2; node 9 doesn't exist and is skipped
    assert f["mouth"]["O"] == "2"                     # "Node 2" still works when the node has its own name
    assert f["eyes_open"] == "4-5" and f["eyes_closed"] == "" and f["outline"] == "5-6"
    assert f["mouth"]["rest"] == ""


def test_face_with_no_type_is_read_as_single_node(tmp_path):
    face = '<faceInfo Name="Old" Mouth-AI="Node 3" Mouth-O="Node 1"/>'
    f = one(tmp_path, model('DisplayAs="Custom" CustomModel="1,2,3"', face))
    assert f["mouth"]["AI"] == "3" and f["mouth"]["O"] == "1"


def test_reversed_and_overlapping_ranges_are_normalized(tmp_path):
    face = f'<faceInfo Name="F" Type="NodeRange" {MOUTHS} FaceOutline="6-4,1,2-3" Eyes-Open="3-1"/>'
    f = one(tmp_path, model('DisplayAs="Custom" CustomModel="1,2,3;4,5,6"', face))
    assert f["outline"] == "1-6" and f["eyes_open"] == "1-3"
    assert parse_ranges("3-1,5") == [1, 2, 3, 5]      # the sidecar reads reversed ranges too


def test_vertical_matrix_strings_start_bottom_left(tmp_path):
    f = one(tmp_path, model('DisplayAs="Vert Matrix" NumStrings="2" NodesPerString="3"'))
    assert grid(f) == {1: (2, 0), 2: (1, 0), 3: (0, 0), 4: (2, 1), 5: (1, 1), 6: (0, 1)}
    assert (f["geom"]["w"], f["geom"]["h"], f["nodes"]) == (2, 3, 6)


def test_vertical_matrix_zigzags_between_strands_of_one_string(tmp_path):
    f = one(tmp_path, model('DisplayAs="Matrix" Vertical="true" parm1="1" parm2="6" parm3="2"'))
    assert grid(f) == {1: (2, 0), 2: (1, 0), 3: (0, 0), 4: (0, 1), 5: (1, 1), 6: (2, 1)}


def test_vertical_matrix_no_zig_restarts_each_strand(tmp_path):
    f = one(tmp_path, model('DisplayAs="Matrix" Vertical="true" parm1="1" parm2="6" parm3="2" NoZig="true"'))
    assert grid(f) == {1: (2, 0), 2: (1, 0), 3: (0, 0), 4: (2, 1), 5: (1, 1), 6: (0, 1)}


def test_vertical_matrix_from_top_right(tmp_path):
    f = one(tmp_path, model('DisplayAs="Vert Matrix" parm1="2" parm2="2" StartSide="T" Dir="R"'))
    assert grid(f) == {1: (0, 1), 2: (1, 1), 3: (0, 0), 4: (1, 0)}


def test_vertical_matrix_alternate_nodes(tmp_path):
    # alternate nodes: up the strand on the even positions, back down on the odd ones
    f = one(tmp_path, model('DisplayAs="Vert Matrix" parm1="1" parm2="4" AlternateNodes="true"'))
    assert grid(f) == {1: (3, 0), 2: (1, 0), 3: (0, 0), 4: (2, 0)}


def test_horizontal_matrix_strings_run_across_from_the_bottom(tmp_path):
    f = one(tmp_path, model('DisplayAs="Matrix" NumStrings="2" NodesPerString="3"'))
    assert grid(f) == {1: (1, 0), 2: (1, 1), 3: (1, 2), 4: (0, 0), 5: (0, 1), 6: (0, 2)}
    assert (f["geom"]["w"], f["geom"]["h"]) == (3, 2)


def test_trees_lay_out_as_vertical_matrices_unless_horizontal(tmp_path):
    old = one(tmp_path, model('DisplayAs="Tree 360" parm1="2" parm2="2"'))
    new = one(tmp_path, model('DisplayAs="Tree" TreeType="1" NumStrings="2" NodesPerString="2"'))
    across = one(tmp_path, model('DisplayAs="Tree" StrandDir="Horizontal" NumStrings="2" NodesPerString="2"'))
    assert grid(old) == grid(new) == {1: (1, 0), 2: (0, 0), 3: (1, 1), 4: (0, 1)}
    assert grid(across) == {1: (1, 0), 2: (1, 1), 3: (0, 0), 4: (0, 1)}


@pytest.mark.parametrize("attrs,face,words", [
    ('DisplayAs="Arches" parm1="1" parm2="50"', None, "Custom, Matrix and Tree"),
    ('DisplayAs="Custom" StringType="4 Channel RGBW" CustomModel="1,2"', None, "RGB pixels only"),
    ('DisplayAs="Custom" StringType="Single Color Red" CustomModel="1,2"', None, "RGB pixels only"),
    ('DisplayAs="Matrix" parm1="2" parm2="2"',
     '<faceInfo Name="P" Type="Matrix" Mouth-AI-EyesOpen="ai.png"/>', "picture files"),
    ('DisplayAs="Custom" CustomModel="1,2"', '<faceInfo Name="X" Type="NodeRange" Eyes-Open="1"/>', "no Node Ranges"),
])
def test_unusable_props_get_a_plain_reason(tmp_path, attrs, face, words):
    with pytest.raises(ValueError, match=words):
        one(tmp_path, model(attrs, face) if face else model(attrs))


def test_rgb_string_types_are_accepted(tmp_path):
    for t in ("RGB Nodes", "GRB Nodes", "BGR Nodes", "3 Channel RGB"):
        assert one(tmp_path, model(f'DisplayAs="Custom" StringType="{t}" CustomModel="1,2,3"'))["nodes"] == 3


def test_accent_submodels_are_normalized_and_skip_the_outline(tmp_path):
    extra = ('<subModel name="Bow" type="ranges" line0="9-8" line1="7"/>'
             '<subModel name="Ring" type="ranges" line0="6"/>'
             '<subModel name="Odd" type="subbuffer" line0="7"/>')
    f = one(tmp_path, model('DisplayAs="Custom" CustomModel="1,2,3;4,5,6;7,8,9"', extra=extra))
    assert f["accents"] == {"Bow": "7-9"}


def test_submodels_made_only_of_face_parts_are_not_accents(tmp_path):
    """vendor models often name their eyes and mouth as submodels too; colored as accents, they
    would paint over the face (field report on v0.4.0-rc.2)"""
    extra = ('<subModel name="Eyes Open" type="ranges" line0="4"/>'
             '<subModel name="Eyes Closed" type="ranges" line0="5"/>'
             '<subModel name="Mouth Open" type="ranges" line0="3,1-2"/>'
             '<subModel name="Whole Face" type="ranges" line0="1-6"/>'
             '<subModel name="Hat" type="ranges" line0="6-8"/>')
    f = one(tmp_path, model('DisplayAs="Custom" CustomModel="1,2,3;4,5,6;7,8,9"', extra=extra))
    assert f["accents"] == {"Hat": "6-8"}          # partly outline, partly not: still its own part
