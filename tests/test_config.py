"""config.yaml schema: defaults match the modules that read them, errors name the key and the fix."""
import collections
import json
import os
import subprocess
import sys

import pytest
import yaml

HERE = os.path.dirname(__file__)
ROOT = os.path.join(HERE, "..")
sys.path.insert(0, os.path.join(ROOT, "sidecar"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import config as cfgmod                                     # noqa: E402
from director import Director                               # noqa: E402
from engine import Analyzer, EnergyClassifier, OnsetDetector  # noqa: E402
from faces import FaceRig                                   # noqa: E402
from visemes import VisemeClassifier                        # noqa: E402

EXAMPLE = os.path.join(ROOT, "config.example.yaml")
MINIMAL = {
    "upstream": {"url": "https://radio.example.com/stream.mp3"},
    "sync": {"face_offset_ms": 2000},
    "faces": {"maps": "face_maps.json"},
    "fpp": {"host": "fpp.example", "overlays": [{"name": "CS_Prop1"}]},
    "gate": {"playlists": ["CarolSync"]},
}


def demo_face():
    from import_xlights import convert
    return convert(os.path.join(HERE, "fixtures", "demo_layout.xml"), {"Demo Ornament": "X"})["X"]


def write(tmp_path, cfg, maps=None):
    cfg = json.loads(json.dumps(cfg))
    if maps is not None:
        mp = tmp_path / "face_maps.json"
        mp.write_text(json.dumps(maps))
        cfg["faces"]["maps"] = str(mp)
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump(cfg))
    return str(p)


def defaults():
    model, warnings = cfgmod.validate(MINIMAL)
    assert warnings == []
    return cfgmod.to_dict(model)


def simple(obj):
    """an object's plain settings: numbers, strings, tuples, and deque sizes."""
    out = {}
    for k, v in vars(obj).items():
        if isinstance(v, (bool, int, float, str, tuple, list)) or v is None:
            out[k] = v
        elif isinstance(v, collections.deque):
            out[k] = ("deque", v.maxlen)
    return out


# ---- the shipped example ----

def test_example_config_is_valid_and_has_no_unknown_keys():
    model, warnings = cfgmod.validate(cfgmod.read_yaml(EXAMPLE))
    assert warnings == []
    assert model.gate.playlists == ["CarolSync"]


def test_schema_defaults_match_the_example():
    """the example documents the defaults; a drift between the two is a bug in one of them."""
    ex = cfgmod.to_dict(cfgmod.validate(cfgmod.read_yaml(EXAMPLE))[0])
    d = defaults()
    for section in ("analysis", "director", "gate", "server"):
        assert ex[section] == d[section], section
    assert ex["faces"]["colors"] == d["faces"]["colors"]
    assert {k: ex["sync"][k] for k in ("delay_ms", "frame_ms")} == {k: d["sync"][k] for k in ("delay_ms", "frame_ms")}
    assert {k: v for k, v in ex["republish"].items() if k != "source_pass"} == \
           {k: v for k, v in d["republish"].items() if k != "source_pass"}
    assert {k: v for k, v in ex["upstream"].items() if k != "url"} == \
           {k: v for k, v in d["upstream"].items() if k != "url"}


# ---- schema defaults == the modules' own fallbacks (behaviour unchanged) ----

def test_viseme_energy_onset_defaults_match_code():
    a = defaults()["analysis"]
    assert simple(VisemeClassifier(a["visemes"], 20)) == simple(VisemeClassifier({}, 20))
    assert simple(EnergyClassifier(a["energy"], 20)) == simple(EnergyClassifier({}, 20))
    assert simple(OnsetDetector(44100, 20, a["onsets"])) == simple(OnsetDetector(44100, 20, None))


def test_analyzer_defaults_match_code():
    a = dict(defaults()["analysis"], mode="midside")       # midside: no torch needed
    x, y = Analyzer(44100, 20, a), Analyzer(44100, 20, {"mode": "midside"})
    try:
        for k in ("block_frames", "max_backlog", "slow_ratio", "retry_s", "keep", "mode"):
            assert getattr(x, k) == getattr(y, k), k
        assert x.sep.alpha == y.sep.alpha
    finally:
        x.close(); y.close()


def test_director_defaults_match_code():
    names = ["A", "B"]
    x = Director(names, defaults()["director"], seed=1)
    y = Director(names, {}, seed=1)
    assert simple(x) == simple(y)
    assert simple(x.art) == simple(y.art)
    for n in names:
        assert simple(x.eyes[n]) == simple(y.eyes[n])


def test_face_colors_defaults_match_code():
    fmap = demo_face()
    x = FaceRig("A", fmap, defaults()["faces"]["colors"], seed=1)
    y = FaceRig("A", fmap, {}, seed=1)
    assert simple(x) == simple(y)
    assert x.render("O", 0.7, eyes_closed=False) == y.render("O", 0.7, eyes_closed=False)


def test_gate_default_playlist_is_carolsync():
    import sidecar
    no_gate = {k: v for k, v in MINIMAL.items() if k != "gate"}
    filled = cfgmod.to_dict(cfgmod.validate(no_gate)[0])
    assert sidecar.Gate(None, {}).allow == {"CarolSync"} == sidecar.Gate(None, filled).allow


def test_voice_parts_are_left_to_the_overlays():
    """unset low/high must not reach the pipeline, or the sidecar's per-overlay voice tags are ignored."""
    v = defaults()["director"]["voices"]
    assert not {"low", "high", "male", "female"} & set(v)
    cfg = dict(MINIMAL, director={"voices": {"low": ["CS_Prop1"]}})
    assert cfgmod.to_dict(cfgmod.validate(cfg)[0])["director"]["voices"]["low"] == ["CS_Prop1"]


def test_every_key_the_sidecar_indexes_is_filled():
    """sidecar.py reads these with cfg[...]; a minimal config used to KeyError on them."""
    d = defaults()
    for sec, keys in {"upstream": ("url", "sample_rate"), "sync": ("face_offset_ms", "delay_ms", "frame_ms"),
                      "republish": ("icecast_host", "icecast_port", "mount", "source_user", "source_pass",
                                    "bitrate_kbps")}.items():
        for k in keys:
            assert k in d[sec], f"{sec}.{k}"


def test_number_types_are_preserved():
    """ints go into ffmpeg arguments via str(): 128 must not become 128.0."""
    cfg = dict(MINIMAL, upstream=dict(MINIMAL["upstream"], reconnect_sec=2.5), sync={"face_offset_ms": 1750})
    d = cfgmod.to_dict(cfgmod.validate(cfg)[0])
    assert type(d["republish"]["bitrate_kbps"]) is int and type(d["upstream"]["sample_rate"]) is int
    assert d["upstream"]["reconnect_sec"] == 2.5 and type(d["sync"]["face_offset_ms"]) is int


def test_unknown_keys_pass_through():
    cfg = dict(MINIMAL, analysis={"future_knob": 3})
    model, warnings = cfgmod.validate(cfg)
    assert cfgmod.to_dict(model)["analysis"]["future_knob"] == 3
    assert warnings == ["analysis.future_knob: unknown key, ignored"]


def test_no_exposed_warning_when_the_token_is_there(tmp_path):
    path = tmp_path / "config.yaml"
    raw = dict(MINIMAL, server={"host": "0.0.0.0"})
    exposed = lambda w: [x for x in w if "listens beyond this machine" in x]          # noqa: E731
    assert len(exposed(cfgmod.review(raw, str(path), check_maps=False, env={})[2])) == 1
    assert exposed(cfgmod.review(raw, str(path), check_maps=False, env={"CAROLSYNC_TOKEN": "t" * 16})[2]) == []
    assert len(exposed(cfgmod.review(raw, str(path), check_maps=False, env={"CAROLSYNC_TOKEN": "short"})[2])) == 1
    (tmp_path / "token").write_text("w" * 32 + "\n")
    assert exposed(cfgmod.review(raw, str(path), check_maps=False, env={})[2]) == []
    short = {"CAROLSYNC_TOKEN": "short"}                  # it wins over the file, and won't start: keep warning
    assert len(exposed(cfgmod.review(raw, str(path), check_maps=False, env=short)[2])) == 1


def test_server_section():
    d = defaults()["server"]
    assert d == {"enabled": True, "host": "127.0.0.1", "port": 8020, "stale_s": 5.0}
    _, w = cfgmod.validate(dict(MINIMAL, server={"host": "0.0.0.0"}))
    assert len(w) == 1 and w[0].startswith("server.host: 0.0.0.0 listens beyond this machine; the sidecar "
                                           "then requires CAROLSYNC_TOKEN")
    _, w = cfgmod.validate(dict(MINIMAL, server={"host": "0.0.0.0", "enabled": False}))
    assert w == []
    e = errors_of(dict(MINIMAL, server={"port": 70000}))
    assert e.errors[0].startswith("server.port: should be less than or equal to 65535")


# ---- errors name the key and the fix ----

def errors_of(cfg):
    with pytest.raises(cfgmod.ConfigError) as e:
        cfgmod.validate(cfg)
    return e.value


def test_missing_required_keys():
    e = errors_of({"sync": {}, "faces": {"maps": "m"}, "fpp": {"host": "h", "overlays": [{"name": "A"}]}})
    assert any(m.startswith("upstream: required, not set") for m in e.errors)
    assert any(m.startswith("sync.face_offset_ms: required, not set") and "calibration" in m for m in e.errors)


def test_bad_values_name_key_value_and_fix():
    cfg = dict(MINIMAL, fpp={"host": "h", "overlays": [{"name": "A"}, {"name": "B", "voice": "hi"}]},
               gate={"playlists": "CarolSync"}, analysis={"mode": "gpu"})
    e = errors_of(cfg)
    assert "fpp.overlays[1].voice: should be 'low', 'high' or 'any', got 'hi'. Fix: use low, high or any, " \
           "or leave it out" in e.errors
    assert any(m.startswith("gate.playlists:") and 'playlists: ["CarolSync"]' in m for m in e.errors)
    assert any(m.startswith("analysis.mode:") and "'gpu'" in m for m in e.errors)


def test_numbers_must_be_numbers():
    e = errors_of(dict(MINIMAL, sync={"face_offset_ms": "2000", "frame_ms": 0}))
    assert any(m.startswith("sync.face_offset_ms: must be a number, got '2000'") for m in e.errors)
    assert any(m.startswith("sync.frame_ms: must be greater than 0") for m in e.errors)


def test_typo_is_reported_even_when_validation_fails():
    e = errors_of(dict(MINIMAL, director={"eyse": {}}, sync={}))
    assert e.warnings == ["director.eyse: unknown key, ignored (did you mean 'eyes'?)"]


def test_duplicate_overlay_names():
    e = errors_of(dict(MINIMAL, fpp={"host": "h", "overlays": [{"name": "A"}, {"name": "A"}]}))
    assert e.errors == ["fpp: overlay names must be unique; repeated: ['A']"]


def test_voice_names_not_in_overlays_warn():
    _, w = cfgmod.validate(dict(MINIMAL, director={"voices": {"high": ["Nope"]}}))
    assert w == ["director.voices.high: 'Nope' is not an overlay in fpp.overlays; ignored"]


def test_unset_gate_playlists_warn_with_the_default_name():
    no_gate = {k: v for k, v in MINIMAL.items() if k != "gate"}
    assert cfgmod.validate(no_gate)[1] == [
        "gate.playlists: not set, so the faces run only while an FPP playlist named 'CarolSync' plays. "
        "Set it to your playlist names"]
    assert cfgmod.validate(dict(no_gate, gate={"poll_s": 2}))[1][0].startswith("gate.playlists: not set")
    assert cfgmod.validate(dict(no_gate, gate={"enabled": False}))[1] == []       # no gate, nothing to name


def props(*voices):
    return dict(MINIMAL, fpp={"host": "h", "overlays": [dict({"name": f"P{i}"}, **({"voice": v} if v else {}))
                                                       for i, v in enumerate(voices)]})


def test_untagged_props_warn_that_everyone_sings_everything():
    w = cfgmod.validate(props(None, None, None))[1]
    assert len(w) == 1 and w[0].startswith("fpp.overlays: no overlay has voice: low or voice: high, "
                                           "so every prop sings every part")


def test_one_sided_voice_tags_warn():
    assert cfgmod.validate(props("low", "low", None))[1] == [
        "fpp.overlays: props are tagged voice: low but none voice: high, so the low/high split is off and "
        "every prop sings every part. Tag at least one prop voice: high"]
    assert "but none voice: low" in cfgmod.validate(props("high", "any"))[1][0]


@pytest.mark.parametrize("cfg", [
    props("low", "high"),                                    # a split
    props("low", "high", None, "any"),                       # a split, the rest sing everything
    props("any", "any"),                                     # everyone sings everything, on purpose
    props(None),                                             # one prop: nothing to split
    dict(props(None, None), director={"voices": {"mode": "all"}}),
    dict(props(None, None), director={"voices": {"male": ["P0"], "female": ["P1"]}}),    # legacy names
    dict(props(None, None), director={"voices": {"low": ["P0"], "high": ["P1"]}}),
])
def test_voice_split_configs_that_do_not_warn(cfg):
    assert cfgmod.validate(cfg)[1] == []


def test_voice_parts_resolve_like_the_director():
    assert cfgmod.voice_parts(cfgmod.validate(props("low", "high", "low"))[0]) == (["P0", "P2"], ["P1"])
    legacy = dict(props("high", None), director={"voices": {"male": ["P0"], "female": ["P1"]}})
    assert cfgmod.voice_parts(cfgmod.validate(legacy)[0]) == (["P0"], ["P1"])         # explicit lists win
    mixed = dict(props("low", "high"), director={"voices": {"high": ["P0"]}})
    assert cfgmod.voice_parts(cfgmod.validate(mixed)[0]) == (["P0"], ["P0"])


def test_sidecar_director_honors_the_legacy_male_female_lists():
    """the director got an empty low/high from the (absent) tags, which hid director.voices.male/female."""
    import types
    import sidecar
    overlays = [{"name": "P0"}, {"name": "P1"}, {"name": "P2"}]
    stub = types.SimpleNamespace(overlays=overlays)
    d = sidecar.Faces._director(stub, {"voices": {"male": ["P1", "P2"], "female": ["P0"]}})
    assert d.male == ["P1", "P2"] and d.female == ["P0"]
    tagged = types.SimpleNamespace(overlays=[{"name": "P0", "voice": "high"}, {"name": "P1", "voice": "low"}])
    d = sidecar.Faces._director(tagged, {})
    assert d.male == ["P1"] and d.female == ["P0"]


def test_old_style_accent_color_points_to_accents():
    cfg = dict(MINIMAL, faces={"maps": "x", "colors": {"bow_rgb": [200, 0, 6]}})
    w = cfgmod.validate(cfg)[1]
    assert w == ["faces.colors.bow_rgb: unknown key, ignored (an accent color? use faces.colors.accents: "
                 "{<submodel name>: [r, g, b]})"]
    w = cfgmod.validate(dict(MINIMAL, upstream={"url": "https://r.example/s", "sample_rat": 1}))[1]
    assert w == ["upstream.sample_rat: unknown key, ignored (did you mean 'sample_rate'?)"]    # others unchanged


# ---- files ----

def test_yaml_file_errors(tmp_path):
    with pytest.raises(cfgmod.ConfigError, match="file not found"):
        cfgmod.read_yaml(str(tmp_path / "missing.yaml"))
    (tmp_path / "empty.yaml").write_text("")
    with pytest.raises(cfgmod.ConfigError, match="empty"):
        cfgmod.read_yaml(str(tmp_path / "empty.yaml"))
    (tmp_path / "bad.yaml").write_text("upstream:\n  url: [unclosed\n")
    with pytest.raises(cfgmod.ConfigError, match=r"YAML syntax error at line \d+"):
        cfgmod.read_yaml(str(tmp_path / "bad.yaml"))
    (tmp_path / "list.yaml").write_text("- a\n- b\n")
    with pytest.raises(cfgmod.ConfigError, match="top level must be a mapping"):
        cfgmod.read_yaml(str(tmp_path / "list.yaml"))


# ---- overlays vs face maps ----

def load_errors(tmp_path, overlays, maps, **extra):
    cfg = dict(MINIMAL, fpp={"host": "h", "overlays": overlays}, **extra)
    try:
        return [], cfgmod.load(write(tmp_path, cfg, maps)).warnings
    except cfgmod.ConfigError as e:
        return e.errors, e.warnings


def test_maps_ok(tmp_path):
    face = demo_face()                                          # 106 nodes, 318 channels
    errs, warns = load_errors(tmp_path, [{"name": "A", "channel_count": 318, "voice": "low"}, {"name": "B", "channel_count": 330, "voice": "high"}],
                              {"A": face, "B": face})
    assert errs == [] and warns == []


def test_overlay_without_face(tmp_path):
    errs, _ = load_errors(tmp_path, [{"name": "A"}, {"name": "Ghost"}], {"A": demo_face()})
    assert len(errs) == 1 and errs[0].startswith("fpp.overlays[1].name: 'Ghost' has no face")
    assert '--map "<xLights model>=Ghost"' in errs[0]


def test_channel_count_below_nodes_is_an_error(tmp_path):
    errs, _ = load_errors(tmp_path, [{"name": "A", "channel_count": 300}], {"A": demo_face()})
    assert len(errs) == 1 and errs[0].startswith("fpp.overlays[0].channel_count: 300 is less than the face needs "
                                                 "(106 nodes x 3 = 318)")


def test_overlapping_channels_warn(tmp_path):
    face = demo_face()
    _, warns = load_errors(tmp_path, [{"name": "A", "start_channel": 1, "voice": "low"}, {"name": "B", "start_channel": 301, "voice": "high"}],
                           {"A": face, "B": face})
    assert warns == ["fpp.overlays[1]: 'B' channels 301-618 overlap 'A' channels 1-318"]


def test_accent_color_without_a_submodel_warns(tmp_path):
    face = demo_face()                                          # the demo face has a 'Cap' accent
    cfg_faces = {"maps": "x", "colors": {"accents": {"Cap": [200, 0, 6], "Bow": [1, 2, 3]}}}
    _, warns = load_errors(tmp_path, [{"name": "A"}], {"A": face}, faces=cfg_faces)
    assert len(warns) == 1 and warns[0].startswith("faces.colors.accents.Bow: no face in")


def test_face_map_keys_carolsync_ignores_warn(tmp_path):
    face = demo_face()
    face["bow"] = "40-45"                                       # an older map's accent
    face["notes"] = {"by": "hand"}
    _, warns = load_errors(tmp_path, [{"name": "A"}], {"A": face})
    bow = [w for w in warns if "'bow'" in w]
    assert len(bow) == 1 and bow[0].endswith("face 'A' has 'bow', which CarolSync does not use; ignored. "
                                             "A submodel to light goes under \"accents\" (\"accents\": "
                                             "{\"bow\": ...}) with a color in faces.colors.accents")
    assert any(w.endswith("face 'A' has 'notes', which CarolSync does not use; ignored") for w in warns)


def test_imported_faces_have_only_known_keys(tmp_path):
    _, warns = load_errors(tmp_path, [{"name": "A"}], {"A": demo_face()})
    assert warns == []


def test_broken_face_map(tmp_path):
    face = demo_face()
    del face["mouth"]["O"]
    face["outline"] = "1-x"
    errs, _ = load_errors(tmp_path, [{"name": "A"}], {"A": face})
    assert any("missing mouth shapes ['O']" in m for m in errs)
    assert any("bad node range in outline" in m for m in errs)


def test_missing_maps_file(tmp_path):
    p = write(tmp_path, dict(MINIMAL, faces={"maps": str(tmp_path / "nope.json")}))
    with pytest.raises(cfgmod.ConfigError, match="faces.maps: file not found"):
        cfgmod.load(p)


def test_source_password_required_at_runtime(tmp_path):
    p = write(tmp_path, MINIMAL, {"CS_Prop1": demo_face()})
    with pytest.raises(cfgmod.ConfigError, match="ICECAST_SOURCE_PASSWORD"):
        cfgmod.load(p, env={})
    assert cfgmod.load(p, env={"ICECAST_SOURCE_PASSWORD": "x"}).cfg["fpp"]["host"] == "fpp.example"
    assert cfgmod.load(p).cfg                                   # check-only: not required


# ---- check.py and the sidecar entry point ----

def run_check(*args, env=None):
    e = {k: v for k, v in os.environ.items() if k != "ICECAST_SOURCE_PASSWORD"}
    e.update(env or {})
    return subprocess.run([sys.executable, os.path.join(ROOT, "sidecar", "check.py"), *args],
                          capture_output=True, text=True, env=e)


def test_check_cli_ok_and_failed(tmp_path):
    r = run_check(EXAMPLE, "--no-maps", env={"ICECAST_SOURCE_PASSWORD": "x"})
    assert r.returncode == 0 and r.stdout.strip().endswith("OK (0 errors, 0 warnings)")
    bad = write(tmp_path, dict(MINIMAL, sync={}))
    r = run_check(bad, "--no-maps")
    assert r.returncode == 1 and "error: sync.face_offset_ms: required, not set" in r.stdout
    r = run_check(EXAMPLE, "--no-maps")                         # example has the placeholder password
    assert r.returncode == 0
    r = run_check(write(tmp_path, MINIMAL), "--no-maps")         # no password anywhere: warn, still OK
    assert r.returncode == 0 and "warning: republish.source_pass: not set here" in r.stdout


def test_check_cli_finds_maps_next_to_config(tmp_path):
    """faces.maps holds the container path; check.py falls back to the file beside config.yaml."""
    (tmp_path / "face_maps.json").write_text(json.dumps({"CS_Prop1": demo_face()}))
    p = write(tmp_path, dict(MINIMAL, faces={"maps": "/config/face_maps.json"}))
    r = run_check(p, env={"ICECAST_SOURCE_PASSWORD": "x"})
    assert r.returncode == 0, r.stdout
    assert "note: faces.maps: /config/face_maps.json not found here" in r.stdout


def test_sidecar_exits_2_on_config_errors(tmp_path, monkeypatch, capsys):
    import sidecar
    monkeypatch.setenv("CONFIG", write(tmp_path, dict(MINIMAL, sync={})))
    with pytest.raises(SystemExit) as e:
        sidecar.load_cfg()
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert "[config] error: sync.face_offset_ms: required, not set" in err


def test_ports_default_from_env(monkeypatch):
    monkeypatch.delenv("CAROLSYNC_PORT", raising=False)
    monkeypatch.delenv("CAROLSYNC_STREAM_PORT", raising=False)
    m, w = cfgmod.validate(MINIMAL)
    assert (m.server.port, m.republish.icecast_port) == (8020, 8010) and w == []
    monkeypatch.setenv("CAROLSYNC_PORT", "8030")
    monkeypatch.setenv("CAROLSYNC_STREAM_PORT", "8011")
    m, w = cfgmod.validate(MINIMAL)
    assert (m.server.port, m.republish.icecast_port) == (8030, 8011) and w == []
    m, _ = cfgmod.validate(dict(MINIMAL, server={"port": 8050}, republish={"icecast_port": 8060}))
    assert (m.server.port, m.republish.icecast_port) == (8050, 8060)              # config.yaml wins
    for bad in ("80x", "\u00b2", "70000", "0"):
        monkeypatch.setenv("CAROLSYNC_PORT", bad)
        m, w = cfgmod.validate(MINIMAL)
        assert m.server.port == 8020 and w == [f"CAROLSYNC_PORT={bad!r} in .env isn't a port number (1 to 65535); using 8020"]
