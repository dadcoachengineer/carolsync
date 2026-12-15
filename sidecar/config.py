"""
config.yaml schema (pydantic v2) and loader.

  load(path)   read + validate + check the face maps -> Loaded(cfg, model, warnings)
               raises ConfigError(errors, warnings) with one line per problem, each naming the key
               and the fix. The pipeline reads Loaded.cfg: a plain dict with every default filled in,
               so the modules that consume it (engine, director, faces) are unchanged.

Defaults here must equal the .get(key, default) fallbacks in those modules; tests/test_config.py
builds each consumer both ways and compares. Numbers keep their YAML type (an int stays an int),
because some go straight into ffmpeg arguments.

Unknown keys are warnings, not errors: older code ignored them, and a typo gets a did-you-mean.
"""
import difflib
import json
import os
import re
import typing
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Optional

import yaml
from pydantic import (BaseModel, ConfigDict, Field, PlainValidator, ValidationError, WithJsonSchema,
                      field_validator, model_validator)

from faces import SHAPES, parse_ranges


class ConfigError(Exception):
    def __init__(self, errors, warnings=()):
        self.errors = list(errors)
        self.warnings = list(warnings)
        super().__init__("\n".join(self.errors))


@dataclass
class Loaded:
    cfg: dict                      # what the pipeline reads
    model: "Config"
    warnings: list = field(default_factory=list)


# ---- field types ----

def _number(gt=None, ge=None, lt=None, le=None):
    """a YAML number, type preserved (int stays int). Bools and strings are rejected."""
    def check(v):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError(f"must be a number, got {v!r}")
        if gt is not None and not v > gt:
            raise ValueError(f"must be greater than {gt}, got {v}")
        if ge is not None and not v >= ge:
            raise ValueError(f"must be {ge} or more, got {v}")
        if lt is not None and not v < lt:
            raise ValueError(f"must be less than {lt}, got {v}")
        if le is not None and not v <= le:
            raise ValueError(f"must be {le} or less, got {v}")
        return v
    js = {"type": "number"}
    for k, v in (("exclusiveMinimum", gt), ("minimum", ge), ("exclusiveMaximum", lt), ("maximum", le)):
        if v is not None:
            js[k] = v
    return Annotated[Any, PlainValidator(check), WithJsonSchema(js)]


Num = _number()
Pos = _number(gt=0)
NonNeg = _number(ge=0)
Frac = _number(ge=0, le=1)
PosInt = Annotated[int, Field(gt=0)]
Byte = Annotated[int, Field(ge=0, le=255)]
RGB = tuple[Byte, Byte, Byte]
Pair = tuple[NonNeg, NonNeg]


class Section(BaseModel):
    model_config = ConfigDict(extra="allow")


# ---- sections ----

class Upstream(Section):
    url: str
    sample_rate: PosInt = 44100
    reconnect_sec: NonNeg = 3
    metadata: bool = True

    @field_validator("url")
    @classmethod
    def _http(cls, v):
        if not re.match(r"^https?://\S+$", v):
            raise ValueError(f"must be an http:// or https:// URL, got {v!r}")
        return v


PORT_ENV = {"CAROLSYNC_PORT": 8020, "CAROLSYNC_STREAM_PORT": 8010}   # .env: the web page's and the stream's


def env_port(name, env=None):
    """the port .env sets for name (compose.yaml passes it in), else its default. A value that isn't a
    port is ignored here; port_warnings says so."""
    text = ((os.environ if env is None else env).get(name) or "").strip()
    return int(text) if _is_port(text) else PORT_ENV[name]


def _is_port(text):
    return text.isascii() and text.isdecimal() and 1 <= int(text) <= 65535


def port_warnings(env=None):
    """a warning for each port in .env that isn't one, as env_port ignores it."""
    env = os.environ if env is None else env
    out = []
    for name, default in PORT_ENV.items():
        text = (env.get(name) or "").strip()
        if text and not _is_port(text):
            out.append(f"{name}={text!r} in .env isn't a port number (1 to 65535); using {default}")
    return out


class Republish(Section):
    icecast_host: str = "127.0.0.1"
    icecast_port: Annotated[int, Field(ge=1, le=65535, default_factory=lambda: env_port("CAROLSYNC_STREAM_PORT"))]
    mount: str = "/carolsync.mp3"
    source_user: str = "source"
    source_pass: Optional[str] = None      # ICECAST_SOURCE_PASSWORD from the environment wins
    bitrate_kbps: PosInt = 128

    @field_validator("mount")
    @classmethod
    def _slash(cls, v):
        if not v.startswith("/"):
            raise ValueError(f"must start with '/', got {v!r}")
        return v


class Sync(Section):
    face_offset_ms: NonNeg
    delay_ms: NonNeg = 2500
    frame_ms: Pos = 20


class Demucs(Section):
    model: str = "htdemucs"
    device: Optional[str] = None
    left_s: NonNeg = 3.0
    right_s: NonNeg = 1.0


class MidSide(Section):
    alpha: Num = 1.2


class Onsets(Section):
    sensitivity: Num = 1.6
    min_gap_ms: NonNeg = 220
    window_ms: Pos = 600


class Fallback(Section):
    max_backlog_s: Pos = 2.0
    slow_ratio: Pos = 0.9
    retry_s: NonNeg = 600


class Visemes(Section):
    window_ms: Pos = 40
    agc_halflife_sec: Pos = 6
    gate_on: NonNeg = 0.14
    gate_off: NonNeg = 0.08
    abs_floor: NonNeg = 0.004
    voiced_th: Num = 0.42
    min_hold_ms: NonNeg = 110
    vote_ms: NonNeg = 100
    min_template_score: Num = 0.35
    hold_vowel: bool = True
    phrase_end_rest: bool = True
    attack_ms: NonNeg = 30
    release_ms: NonNeg = 70


class Energy(Section):
    floor: _number(ge=0, lt=1) = 0.06
    gain: Num = 1.0
    gamma: Num = 1.3
    agc_halflife_sec: Pos = 8
    attack_ms: NonNeg = 40
    release_ms: NonNeg = 90


class Analysis(Section):
    mode: Literal["demucs", "midside", "energy"] = "demucs"
    block_s: Pos = 1.0
    keep_s: Pos = 30
    demucs: Demucs = Field(default_factory=Demucs)
    midside: MidSide = Field(default_factory=MidSide)
    onsets: Onsets = Field(default_factory=Onsets)
    fallback: Fallback = Field(default_factory=Fallback)
    visemes: Visemes = Field(default_factory=Visemes)
    energy: Energy = Field(default_factory=Energy)


class Colors(Section):
    outline_rgb: RGB = (10, 90, 30)
    eyes_rgb: RGB = (170, 200, 230)
    mouth_rgb: RGB = (255, 190, 120)
    mouth_min_brightness: Frac = 0.45
    accents: Optional[dict[str, RGB]] = None
    blink_every_s: Pair = (3.0, 7.0)
    blink_len_s: NonNeg = 0.15


class FacesSection(Section):
    maps: str
    colors: Colors = Field(default_factory=Colors)


class Voices(Section):
    mode: Literal["pitch", "all"] = "pitch"
    male_max_hz: Num = 290.0
    female_min_hz: Num = 350.0
    window_ms: Pos = 2500
    hold_ms: NonNeg = 1200
    min_voicing: Num = 0.55
    min_voiced_frac: Num = 0.45
    # normally filled from fpp.overlays[].voice; set here only to override. Left out of the
    # pipeline dict when unset so the sidecar's per-overlay defaults apply.
    low: Optional[list[str]] = None
    high: Optional[list[str]] = None
    male: Optional[list[str]] = None       # legacy names for low/high
    female: Optional[list[str]] = None


class Articulation(Section):
    enabled: bool = True
    close_ratio: Num = 0.62
    min_drop: Num = 0.12
    reopen_rise: Num = 0.10
    min_closed_ms: NonNeg = 60
    max_closed_ms: NonNeg = 220
    peak_halflife_ms: Pos = 150


class Idle(Section):
    after_s: NonNeg = 3.0
    min_mix_rms: NonNeg = 0.005
    pulse_floor: Frac = 0.55
    pulse_decay_ms: Pos = 180
    blink_on_beat_p: Frac = 0.08


class Eyes(Section):
    gap_blink_p: Frac = 0.7
    min_blink_gap_s: NonNeg = 1.5
    max_blink_gap_s: NonNeg = 6.0
    blink_s: NonNeg = 0.15
    idle_blink_every_s: Pair = (3.0, 6.0)
    held_note_s: NonNeg = 1.0
    held_open_min: Num = 0.7


class DirectorSection(Section):
    voices: Voices = Field(default_factory=Voices)
    articulation: Articulation = Field(default_factory=Articulation)
    idle: Idle = Field(default_factory=Idle)
    eyes: Eyes = Field(default_factory=Eyes)


class Gate(Section):
    enabled: bool = True
    playlists: list[str] = Field(default_factory=lambda: ["CarolSync"])
    poll_s: Pos = 1.0


class Overlay(Section):
    name: Annotated[str, Field(min_length=1)]
    start_channel: Optional[PosInt] = None
    channel_count: Optional[PosInt] = None
    voice: Optional[Literal["low", "high", "any"]] = None


class FPP(Section):
    host: Annotated[str, Field(min_length=1)]
    overlays: Annotated[list[Overlay], Field(min_length=1)]

    @model_validator(mode="after")
    def _unique(self):
        seen, dup = set(), []
        for o in self.overlays:
            if o.name in seen and o.name not in dup:
                dup.append(o.name)
            seen.add(o.name)
        if dup:
            raise ValueError(f"overlay names must be unique; repeated: {dup}")
        return self


class ServerSection(Section):
    enabled: bool = True
    host: Annotated[str, Field(min_length=1)] = "127.0.0.1"
    port: Annotated[int, Field(ge=0, le=65535, default_factory=lambda: env_port("CAROLSYNC_PORT"))]
    stale_s: Pos = 5.0                   # /healthz: audio and FPP writes older than this are unhealthy


class MqttSection(Section):
    """Home Assistant over MQTT (ha_mqtt.py). An empty host leaves it off. The password is not here:
    MQTT_PASSWORD in .env, or the mqtt_password file the Connections card writes."""
    host: str = ""
    port: Annotated[int, Field(ge=1, le=65535)] = 1883
    username: str = ""
    topic: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")] = "carolsync"
    discovery_prefix: Annotated[str, Field(pattern=r"^[A-Za-z0-9_/-]{1,64}$")] = "homeassistant"
    tls: bool = False


class Config(Section):
    upstream: Upstream
    republish: Republish = Field(default_factory=Republish)
    sync: Sync
    analysis: Analysis = Field(default_factory=Analysis)
    faces: FacesSection
    director: DirectorSection = Field(default_factory=DirectorSection)
    gate: Gate = Field(default_factory=Gate)
    fpp: FPP
    server: ServerSection = Field(default_factory=ServerSection)
    mqtt: MqttSection = Field(default_factory=MqttSection)


# ---- error messages ----

HINTS = {
    "upstream": "the radio stream your show plays; see config.example.yaml",
    "upstream.url": "the stream URL, e.g. https://radio.example.com:8000/stream.mp3",
    "sync": "needs at least face_offset_ms; see config.example.yaml",
    "sync.face_offset_ms": "start at 2000 and calibrate it (docs/calibration.md)",
    "faces": "needs at least maps: the face_maps.json from tools/import_xlights.py",
    "faces.maps": "path to the face_maps.json made by tools/import_xlights.py",
    "mqtt.topic": "letters, numbers, - and _ only, such as carolsync",
    "fpp": "needs host and overlays; see config.example.yaml",
    "fpp.host": "your FPP's hostname or address, e.g. fpp.local",
    "fpp.overlays": "one entry per singing prop: name, start_channel, channel_count, voice",
    "fpp.overlays[].name": "the FPP pixel overlay model name",
    "fpp.overlays[].voice": "use low, high or any, or leave it out",
    "gate.playlists": 'write it as a YAML list, e.g. playlists: ["CarolSync"]',
    "analysis.mode": "demucs (GPU), midside (CPU) or energy",
}


def _path(loc):
    out = ""
    for p in loc:
        out += f"[{p}]" if isinstance(p, int) else ("." if out else "") + str(p)
    return out


def _hint(path):
    return HINTS.get(path) or HINTS.get(re.sub(r"\[\d+\]", "[]", path))


def _message(err):
    path = _path(err["loc"]) or "config"
    kind = err["type"]
    if kind == "missing":
        text = "required, not set"
    elif kind in ("model_type", "dict_type"):
        text = f"must be a section of keys, got {_short(err.get('input'))}"
    else:
        text = err["msg"].replace("Value error, ", "").replace("Input should be", "should be")
        if (kind != "value_error" and " got " not in text and "input" in err
                and not isinstance(err["input"], (dict, list))):
            text += f", got {_short(err['input'])}"
    hint = _hint(path)
    if "." not in path and "[" not in path and kind not in ("missing", "model_type", "dict_type"):
        hint = None                    # section hints describe a missing section, not other problems
    return f"{path}: {text}" + (f". Fix: {hint}" if hint else "")


def _short(v, n=60):
    s = repr(v)
    return s if len(s) <= n else s[: n - 3] + "..."


def _section_of(annotation):
    """(Section subclass, is_list) for a field holding a section or a list of sections, else (None, False)."""
    if isinstance(annotation, type) and issubclass(annotation, Section):
        return annotation, False
    for arg in typing.get_args(annotation):
        cls, is_list = _section_of(arg)
        if cls is not None:
            return cls, is_list or typing.get_origin(annotation) is list
    return None, False


def _unknown_keys(raw, cls=None, path=""):
    """walks the raw YAML, so typos are reported even when validation fails."""
    cls = cls or Config
    out = []
    if not isinstance(raw, dict):
        return out
    fields = cls.model_fields
    for k, v in raw.items():
        p = f"{path}.{k}" if path else str(k)
        if k not in fields:
            if cls is Colors and str(k).endswith("_rgb"):         # an accent color in an older format
                hint = " (an accent color? use faces.colors.accents: {<submodel name>: [r, g, b]})"
            else:
                near = difflib.get_close_matches(str(k), list(fields), n=1, cutoff=0.6)
                hint = f" (did you mean '{near[0]}'?)" if near else ""
            out.append(f"{p}: unknown key, ignored{hint}")
            continue
        sub, is_list = _section_of(fields[k].annotation)
        if sub is None:
            continue
        if is_list and isinstance(v, list):
            for i, item in enumerate(v):
                out += _unknown_keys(item, sub, f"{p}[{i}]")
        elif not is_list:
            out += _unknown_keys(v, sub, p)
    return out


# ---- public API ----

def read_yaml(path):
    try:
        with open(path) as fh:
            text = fh.read()
    except FileNotFoundError:
        raise ConfigError([f"{path}: file not found. Copy config.example.yaml there, or set CONFIG to its path"])
    return parse_yaml(text, path)


def parse_yaml(text, path):
    """YAML text -> the raw dict, with read_yaml's errors (path names the file in messages)."""
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        problem = getattr(e, "problem", None) or str(e)
        raise ConfigError([f"{path}: YAML syntax error{where}: {problem}"])
    if raw is None:
        raise ConfigError([f"{path}: file is empty. Start from config.example.yaml"])
    if not isinstance(raw, dict):
        raise ConfigError([f"{path}: top level must be a mapping of sections, got {type(raw).__name__}"])
    return raw


def validate(raw):
    """raw dict -> (Config, warnings). Raises ConfigError on schema errors."""
    warnings = _unknown_keys(raw) + port_warnings()
    try:
        model = Config.model_validate(raw)
    except ValidationError as e:
        raise ConfigError([_message(err) for err in e.errors()], warnings)
    s = model.server
    if s.enabled and s.host not in ("127.0.0.1", "localhost", "::1"):
        warnings.append(f"server.host: {s.host} listens beyond this machine; the sidecar then requires "
                        "CAROLSYNC_TOKEN (16+ characters) in its environment, or the token file the setup wizard "
                        "writes next to config.yaml, and refuses to listen without one")
    names = [o.name for o in model.fpp.overlays]
    v = model.director.voices
    for part in ("low", "high", "male", "female"):
        for n in getattr(v, part) or []:
            if n not in names:
                warnings.append(f"director.voices.{part}: '{n}' is not an overlay in fpp.overlays; ignored")
    gate = raw.get("gate") if isinstance(raw.get("gate"), dict) else {}
    if model.gate.enabled and "playlists" not in gate:
        warnings.append(f"gate.playlists: not set, so the faces run only while an FPP playlist named "
                        f"{model.gate.playlists[0]!r} plays. Set it to your playlist names")
    warnings += _voice_split_warnings(model)
    return model, warnings


def voice_parts(model_or_cfg):
    """(low, high) prop names as the director gets them: director.voices.low/high, else the legacy
    male/female lists, else the overlays tagged voice: low/high. Accepts the model or its dict."""
    d = model_or_cfg if isinstance(model_or_cfg, dict) else to_dict(model_or_cfg)
    v = (d.get("director") or {}).get("voices") or {}
    overlays = d["fpp"]["overlays"]
    out = []
    for part, legacy in (("low", "male"), ("high", "female")):
        given = v.get(part, v.get(legacy))
        out.append(list(given) if given is not None else [o["name"] for o in overlays if o.get("voice") == part])
    return tuple(out)


def _voice_split_warnings(model):
    """the director splits low and high voices only with at least one prop of each; otherwise every
    prop sings every part. Worth a warning when that is probably not what the config meant."""
    overlays = model.fpp.overlays
    if model.director.voices.mode != "pitch" or len(overlays) < 2:
        return []
    low, high = voice_parts(model)
    if low and high:
        return []
    if all(o.voice == "any" for o in overlays):
        return []                                  # everyone sings everything, on purpose
    if not low and not high:
        return ["fpp.overlays: no overlay has voice: low or voice: high, so every prop sings every part. "
                "Tag them (voice: low for male leads, voice: high for sopranos and choirs), or voice: any "
                "to keep everyone singing"]
    have, missing = ("low", "high") if low else ("high", "low")
    return [f"fpp.overlays: props are tagged voice: {have} but none voice: {missing}, so the low/high split "
            f"is off and every prop sings every part. Tag at least one prop voice: {missing}"]


def to_dict(model):
    """the plain dict the pipeline reads: every default filled, unknown keys passed through."""
    d = model.model_dump()
    voices = d["director"]["voices"]
    for part in ("low", "high", "male", "female"):
        if voices.get(part) is None:
            voices.pop(part, None)
    return d


def read_maps(path):
    try:
        with open(path) as fh:
            maps = json.load(fh)
    except FileNotFoundError:
        raise ConfigError([f"faces.maps: file not found: {path}. Generate it with tools/import_xlights.py"])
    except (OSError, ValueError) as e:
        raise ConfigError([f"faces.maps: cannot read {path}: {e}"])
    if not isinstance(maps, dict):
        raise ConfigError([f"faces.maps: {path} must map overlay names to faces"])
    return maps


def check_face_maps(model, maps, maps_path="face maps"):
    """overlays vs face maps -> (errors, warnings)."""
    errors, warnings = [], []
    spans = []                                    # (start, end, overlay path) for the overlap check
    used_accents = set()
    for i, o in enumerate(model.fpp.overlays):
        p = f"fpp.overlays[{i}]"
        fmap = maps.get(o.name)
        if fmap is None:
            errors.append(f"{p}.name: '{o.name}' has no face in {maps_path} (it covers {sorted(maps)}). "
                          f"Fix: re-run tools/import_xlights.py with --map \"<xLights model>={o.name}\"")
            continue
        problems = _map_problems(fmap)
        if problems:
            errors += [f"{maps_path}: face '{o.name}' {m}" for m in problems]
            continue
        need = int(fmap["nodes"]) * 3
        used_accents.update((fmap.get("accents") or {}).keys())
        for k in sorted(set(fmap) - FACE_KEYS, key=str):
            hint = (f". A submodel to light goes under \"accents\" (\"accents\": {{\"{k}\": ...}}) with a color in "
                    f"faces.colors.accents" if isinstance(fmap[k], str) else "")
            warnings.append(f"{maps_path}: face '{o.name}' has '{k}', which CarolSync does not use; ignored{hint}")
        if o.channel_count is not None and o.channel_count < need:
            errors.append(f"{p}.channel_count: {o.channel_count} is less than the face needs "
                          f"({fmap['nodes']} nodes x 3 = {need}); nodes past channel {o.channel_count} would "
                          f"never light. Fix: set channel_count: {need}, or leave it out to use nodes x 3")
        if o.start_channel is not None:
            spans.append((o.start_channel, o.start_channel + (o.channel_count or need) - 1, p, o.name))
    spans.sort()
    for a, b in zip(spans, spans[1:]):
        if b[0] <= a[1]:
            warnings.append(f"{b[2]}: '{b[3]}' channels {b[0]}-{b[1]} overlap '{a[3]}' channels {a[0]}-{a[1]}")
    for name in (model.faces.colors.accents or {}):
        if name not in used_accents:
            warnings.append(f"faces.colors.accents.{name}: no face in {maps_path} has an accent named "
                            f"'{name}'; it will not light")
    return errors, warnings


FACE_KEYS = {"xlights_model", "face", "nodes", "outline", "eyes_open", "eyes_closed", "mouth", "accents", "geom"}


def _map_problems(fmap):
    if not isinstance(fmap, dict):
        return ["is not a mapping"]
    out = []
    nodes = fmap.get("nodes")
    if isinstance(nodes, bool) or not isinstance(nodes, int) or nodes <= 0:
        out.append(f"has no valid node count (nodes: {nodes!r})")
    for k in ("outline", "eyes_open", "eyes_closed"):
        if k not in fmap:
            out.append(f"is missing '{k}'")
    mouth = fmap.get("mouth")
    if not isinstance(mouth, dict):
        out.append("is missing 'mouth'")
        mouth = {}
    else:
        missing = [s for s in SHAPES if s not in mouth]
        if missing:
            out.append(f"is missing mouth shapes {missing}")
    ranges = [(k, fmap.get(k)) for k in ("outline", "eyes_open", "eyes_closed")]
    ranges += [(f"mouth.{s}", mouth.get(s)) for s in SHAPES]
    ranges += [(f"accents.{n}", r) for n, r in (fmap.get("accents") or {}).items()]
    for k, r in ranges:
        try:
            parse_ranges(r)
        except ValueError:
            out.append(f"has a bad node range in {k}: {r!r}")
    return out


EXPOSED = "server.host: "                         # the warning validate() gives for a non-localhost host
MIN_TOKEN = 16                                    # as auth.MIN_TOKEN; auth imports FastAPI, check.py shouldn't


def _token_is_set(config_file, env):
    """CAROLSYNC_TOKEN, or the token file the setup wizard writes next to config.yaml, long enough to use."""
    t = (env.get("CAROLSYNC_TOKEN") or "").strip()   # set, it is the token even if too short (auth.load_token)
    if not t:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(config_file)), "token")) as fh:
                t = fh.read().strip()
        except OSError:
            t = ""
    return len(t) >= MIN_TOKEN


def _drop_exposed(warnings, config_file, env):
    """no warning about listening beyond this machine when the token it asks for is there (issue #58)."""
    if env is None or not _token_is_set(config_file, env):
        return warnings
    return [w for w in warnings if not (w.startswith(EXPOSED) and "listens beyond this machine" in w)]


def review(raw, config_file, maps=None, check_maps=True, env=os.environ):
    """everything check.py reports for a raw config dict: (model or None, errors, warnings, notes).
    faces.maps usually holds the container path; when it does not exist here, the file of the same
    name next to config_file is checked instead. maps overrides; check_maps=False skips them."""
    notes, warnings, errors, model = [], [], [], None
    try:
        model, warnings = validate(raw)
        warnings = _drop_exposed(warnings, config_file, env)
        if check_maps:
            mp = maps or model.faces.maps
            if not maps and not os.path.exists(mp):
                local = os.path.join(os.path.dirname(os.path.abspath(config_file)), os.path.basename(mp))
                if os.path.exists(local):
                    notes.append(f"faces.maps: {mp} not found here; checked {local} instead")
                    mp = local
            e2, w2 = check_face_maps(model, read_maps(mp), mp)
            errors += e2
            warnings += w2
        if not (env.get("ICECAST_SOURCE_PASSWORD") or model.republish.source_pass):
            warnings.append("republish.source_pass: not set here; the sidecar needs ICECAST_SOURCE_PASSWORD "
                            "from .env at runtime")
    except ConfigError as e:
        errors += e.errors
        warnings += e.warnings
    return model, errors, warnings, notes


def load(path, maps_path=None, check_maps=True, env=None):
    """read, validate and cross-check config.yaml. env: the process environment, given only when
    starting the pipeline (it then requires an Icecast source password)."""
    model, warnings = validate(read_yaml(path))
    warnings = _drop_exposed(warnings, path, env)
    errors = []
    if check_maps:
        mp = maps_path or model.faces.maps
        try:
            maps = read_maps(mp)
        except ConfigError as e:
            raise ConfigError(e.errors, warnings)
        e2, w2 = check_face_maps(model, maps, mp)
        errors += e2
        warnings += w2
    if env is not None and not (env.get("ICECAST_SOURCE_PASSWORD") or model.republish.source_pass):
        errors.append("republish.source_pass: no Icecast source password. "
                      "Fix: set ICECAST_SOURCE_PASSWORD in .env")
    if errors:
        raise ConfigError(errors, warnings)
    return Loaded(to_dict(model), model, warnings)


def config_path(env=os.environ):
    return env.get("CONFIG", "/config/config.yaml")
