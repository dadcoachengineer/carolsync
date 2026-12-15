"""
First-run setup: what the wizard at /setup asks for, checks and saves.

With no config.yaml, sidecar.py starts only the web server, in setup mode (server.make_setup_app). The
first visitor chooses the web password (auth.Passwords), then the wizard walks through:

  1. the radio station     probe_stream: does the address answer with audio, and what is playing
  2. FPP                   find_fpp (fpp.local, then this host's private /24) and fpp_info: its name,
                           version, pixel overlay models and playlists
  3. props                 read_layout: every model with a face in the xLights layout, drawn from its
                           real nodes, matched to FPP's overlay models by name
  4. voices, 5. playlist   chosen in the browser
  6. finish                build: config.yaml and face_maps.json, checked with config.load exactly as
                           a start would check them, then written with the access code this
                           run made (auth.save_token, for scripts and apps; the dashboard shows
                           it), unless CAROLSYNC_TOKEN is set. An existing face_maps.json is kept
                           as .bak.
                           config.yaml is written last: once it exists, the next start is a normal one.

The wizard talks to FPP read-only and never changes it.
"""
import base64
import concurrent.futures
import shutil
import ipaddress
import json
import os
import re
import socket
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import yaml

import auth
import config as cfgmod
import xlights
from faces import FaceRig
from icy import decode_title, parse_title
from version import __version__

UA = f"CarolSync/{__version__} setup"
HOST_RE = re.compile(r"^(\[[0-9a-fA-F:.]+\]|[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?)(:[0-9]{1,5})?$")
MAX_LAYOUT_BYTES = 8 * 1024 * 1024
MAX_PROPS = 64
VOICES = ("low", "high", "any")
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


class SetupError(Exception):
    """a problem to show the user, in plain words. status: the HTTP status for it."""

    def __init__(self, message, status=400, problems=None):
        super().__init__(message)
        self.status, self.problems = status, problems or []


# ---- 1. the radio station ----

def probe_stream(url, timeout=6.0, opener=urllib.request.urlopen):
    """{"ok": True, "name", "title", "type"} when the address answers with audio, else {"ok": False,
    "error"}. Reads at most one metadata interval (a few seconds of audio)."""
    url = (url or "").strip()
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return {"ok": False, "error": "That doesn't look like a stream address. It should start with http:// "
                                      "or https://."}
    req = urllib.request.Request(url, headers={"Icy-MetaData": "1", "User-Agent": UA})
    try:
        with opener(req, timeout=timeout) as r:
            ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if not (ctype.startswith("audio/") or ctype in ("application/ogg", "application/octet-stream")):
                return {"ok": False, "error": "That address answers, but with a web page, not audio. Use the "
                                              "stream's own address (it often ends in .mp3 or .aac)."}
            name = decode_title((r.headers.get("icy-name") or "").strip()) or None
            title = None
            try:
                metaint = int(r.headers.get("icy-metaint") or 0)
            except ValueError:
                metaint = 0
            if 0 < metaint <= 256 * 1024:
                _read(r, metaint)
                n = _read(r, 1)
                if n:
                    raw = parse_title(_read(r, n[0] * 16))
                    title = decode_title(raw) if raw else None
            else:
                _read(r, 4096)                            # some audio: the stream really flows
            return {"ok": True, "name": name, "title": title, "type": ctype}
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": f"The station answered with an error ({e.code}). Check the address."}
    except (urllib.error.URLError, OSError, ValueError) as e:
        reason = getattr(e, "reason", e)
        return {"ok": False, "error": f"Couldn't reach that address ({reason}). Check it, and that this "
                                      "computer is online."}


def _read(r, n):
    out = b""
    while len(out) < n:
        chunk = r.read(n - len(out))
        if not chunk:
            break
        out += chunk
    return out


# ---- 2. FPP ----

def _get_json(url, timeout):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(4 * 1024 * 1024))


def check_host(host):
    host = (host or "").strip().rstrip("/")
    for prefix in ("http://", "https://"):
        if host.lower().startswith(prefix):
            host = host[len(prefix):]
    if not HOST_RE.match(host):
        raise SetupError("Type FPP's name or IP address, for example fpp.local or 192.0.2.40.")
    return host


def fpp_info(host, get=_get_json, timeout=4.0):
    """what the wizard needs from one FPP: {"host", "name", "version", "models": [{"name", "start",
    "count"}], "playlists": [...]}. Only channel-based overlay models are listed (CarolSync writes
    channels). SetupError when FPP does not answer."""
    host = check_host(host)
    base = f"http://{host}/api"
    try:
        info = get(f"{base}/system/info?simple", timeout)
        models = get(f"{base}/models", timeout)
        playlists = get(f"{base}/playlists", timeout)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise SetupError(f"FPP at {host} didn't answer ({getattr(e, 'reason', e)}). Check the address, and "
                         "that FPP is on.", status=502)
    if not isinstance(info, dict) or "Version" not in info:
        raise SetupError(f"{host} answered, but it doesn't look like FPP.", status=502)
    out = []
    for m in models if isinstance(models, list) else []:
        if not isinstance(m, dict) or (m.get("Type") or "Channel") != "Channel":
            continue
        try:
            out.append({"name": str(m["Name"]), "start": int(m["StartChannel"]), "count": int(m["ChannelCount"])})
        except (KeyError, TypeError, ValueError):
            continue
    return {"host": host, "name": str(info.get("HostName") or host), "version": str(info.get("Version")),
            "models": sorted(out, key=lambda m: m["name"].lower()),
            "playlists": sorted(str(p) for p in playlists) if isinstance(playlists, list) else []}


WIDEST = 22                                       # never ask more than a /22 (1022 addresses)


def local_subnets(routes="/proc/net/route", ip=None):
    """this host's private IPv4 network (the one its default route uses), as a list of networks: its
    real prefix from the routing table, from a /22 to a /24; a /24 when the table can't be read (not
    Linux) or the route is narrower. Finding the address sends no packet: connecting a UDP socket only picks the route."""
    if ip is None:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("192.0.2.1", 9))
                ip = s.getsockname()[0]
        except OSError:
            return []
    ip = ipaddress.ip_address(ip)
    if not ip.is_private or ip.is_loopback:
        return []
    prefix = _route_prefix(routes, ip) or 24
    prefix = min(max(prefix, WIDEST), 24)             # no wider than a /22; narrower (a /32 link) asks a /24, as before
    return [ipaddress.ip_network(f"{ip}/{prefix}", strict=False)]


def _route_prefix(routes, ip):
    """the prefix length of the most specific on-link route that holds ip, from /proc/net/route
    (addresses and masks in little-endian hex), or None."""
    try:
        with open(routes) as fh:
            lines = fh.read().splitlines()[1:]
    except OSError:
        return None
    best = None
    for line in lines:
        f = line.split()
        if len(f) < 8:
            continue
        try:
            dest = ipaddress.IPv4Address(int(f[1], 16).to_bytes(4, "little"))
            mask = ipaddress.IPv4Address(int(f[7], 16).to_bytes(4, "little"))
            net = ipaddress.ip_network(f"{dest}/{mask}")
        except ValueError:
            continue
        if net.prefixlen and ip in net and (best is None or net.prefixlen > best):
            best = net.prefixlen
    return best


def searched(subnets, names=("fpp.local", "fpp")):
    """what Find FPP asks, in words: 'fpp.local, fpp and 192.0.2.0/24'."""
    parts = list(names) + [str(n) for n in subnets]
    return ", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else "".join(parts)


def local_ips():
    """addresses to print in the setup link: this host's default-route IPv4, if any."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            return [s.getsockname()[0]]
    except OSError:
        return []


def find_fpp(get=_get_json, subnets=None, names=("fpp.local", "fpp"), timeout=0.8, workers=None):
    """FPP systems that answer on this network: [{"host", "name", "version"}], named ones first. Asks
    each address in this host's private network (local_subnets) for /api/system/info, a few dozen at
    a time: more at once on a wider network, so a /22 takes about as long as a /24 did."""
    subnets = local_subnets() if subnets is None else subnets
    if workers is None:
        workers = min(256, max(64, sum(n.num_addresses for n in subnets) // 4))
    hosts = list(names) + [str(h) for net in subnets for h in net.hosts()]
    found, seen = [], set()

    def ask(host):
        try:
            info = get(f"http://{host}/api/system/info?simple", timeout)
        except (urllib.error.URLError, OSError, ValueError):
            return None
        if isinstance(info, dict) and "Version" in info and "HostName" in info:
            return host, info
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for res in pool.map(ask, hosts):
            if not res:
                continue
            host, info = res
            key = info.get("uuid") or info.get("HostName")
            if key in seen:
                continue
            seen.add(key)
            found.append({"host": host, "name": str(info["HostName"]), "version": str(info["Version"])})
    return found


# ---- 3. props ----

def read_layout(xml_text, fpp_models=()):
    """every model with a face in an xLights layout: [{"name", "usable", "reason", "nodes", "grid",
    "px", "overlay", "accents"}]. grid is the node layout, px a resting face as RGB bytes (base64) to
    draw on it, overlay the FPP overlay model it matches by name ({"name", "start", "count", "fits"})
    or None, and accents the names of its parts that aren't the face (a bow, a hat), which need a color."""
    if not isinstance(xml_text, str) or not xml_text.strip():
        raise SetupError("Choose your xLights layout file (xlights_rgbeffects.xml).")
    try:
        data = xml_text.encode()
    except UnicodeEncodeError:
        raise SetupError("That file isn't an xLights layout. In your xLights show folder, choose "
                         "xlights_rgbeffects.xml.")
    if len(data) > MAX_LAYOUT_BYTES:
        raise SetupError("That file is too large to be the props from an xLights layout.", status=413)
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise SetupError("That file isn't an xLights layout. In your xLights show folder, choose "
                         "xlights_rgbeffects.xml.")
    props = xlights.scan(root)
    if not props:
        raise SetupError("No props with singing faces in that layout. In xLights, give each singing prop a "
                         "face on the Faces tab (Node Ranges), then save the layout and try again.")
    if len(props) > MAX_PROPS:
        raise SetupError(f"That layout has {len(props)} props with faces; CarolSync handles up to {MAX_PROPS}.")
    out = []
    for p in props:
        entry = {"name": p["name"], "usable": p["usable"], "reason": p["reason"], "nodes": p["nodes"],
                 "grid": None, "px": None, "overlay": None, "accents": []}
        if p["usable"]:
            m = p["map"]
            g = m["geom"]
            entry["grid"] = {"w": g["w"], "h": g["h"], "pts": g["pts"]}
            rig = FaceRig(p["name"], m)
            entry["px"] = base64.b64encode(rig.render("rest", 1.0, eyes_closed=False)[:rig.nodes * 3]).decode()
            entry["overlay"] = match_overlay(p["name"], p["nodes"], fpp_models)
            entry["accents"] = sorted(m.get("accents") or {})
        out.append(entry)
    return out, {p["name"]: p["map"] for p in props if p["usable"]}


def _norm(name):
    return re.sub(r"[^a-z0-9]+", "", name.lower())


def match_overlay(prop, nodes, fpp_models):
    """the FPP overlay model named like the xLights model (exactly, then ignoring case, spaces and
    punctuation, as xLights FPP Connect and FPP rename models), with fits: big enough for the face."""
    for same in (lambda m: m["name"] == prop, lambda m: _norm(m["name"]) == _norm(prop)):
        for m in fpp_models:
            if same(m):
                return dict(m, fits=m["count"] >= nodes * 3)
    return None


# ---- 6. finish ----

def gpu_available():
    try:
        import torch
        return bool(torch.cuda.is_available())
    except Exception:            # no torch, or a broken CUDA install: setup goes on, in CPU mode
        return False


def build(draft, maps, fpp, gpu, maps_path):
    """(config text, face maps) from the wizard's answers. draft: {"stream", "playlist", "props":
    [{"name", "overlay", "voice"}], "accents": {name: "#rrggbb"}}; maps: read_layout's face maps; fpp:
    fpp_info; maps_path: where face_maps.json will be. SetupError with the problems when something
    doesn't add up. An accent with no color stays dark, as config.yaml would have it."""
    if not isinstance(draft, dict):
        raise SetupError("Nothing to save.")
    problems = []
    chosen = draft.get("props") if isinstance(draft.get("props"), list) else []
    models = {m["name"]: m for m in fpp["models"]}
    overlays, out_maps, used = [], {}, set()
    for p in chosen:
        if not isinstance(p, dict):
            continue
        name, overlay, voice = p.get("name"), p.get("overlay"), p.get("voice") or "any"
        if not all(isinstance(v, str) for v in (name, overlay, voice)):
            problems.append("A prop's answers aren't names. Choose the layout again.")
            continue
        if name not in maps:
            problems.append(f"{name}: not in the layout you chose. Choose the layout again.")
            continue
        if overlay not in models:
            problems.append(f"{name}: pick the FPP overlay model it should use.")
            continue
        if overlay in used:
            problems.append(f"{name}: FPP model {overlay} is already used by another prop.")
            continue
        if voice not in VOICES:
            problems.append(f"{name}: voice must be low, high or any.")
            continue
        m, need = models[overlay], maps[name]["nodes"] * 3
        if m["count"] < need:
            problems.append(f"{name}: FPP model {overlay} has {m['count']} channels; the face needs {need}. "
                            "Make the FPP model match the prop in xLights.")
            continue
        used.add(overlay)
        out_maps[overlay] = maps[name]
        overlays.append({"name": overlay, "start_channel": m["start"], "channel_count": m["count"],
                         "voice": voice})
    if not overlays and not problems:
        problems.append("Choose at least one prop to sing.")
    if not (isinstance(draft.get("stream"), str) and draft["stream"].strip()):
        problems.append("Add the radio station's stream address.")
    playlist = draft.get("playlist")
    if playlist not in fpp["playlists"]:
        problems.append("Pick the FPP playlist that plays the radio.")
    colors, raw = {}, draft.get("accents")
    used_accents = {a for m in out_maps.values() for a in (m.get("accents") or {})}
    for name, value in (raw.items() if isinstance(raw, dict) else []):
        if name not in used_accents:
            continue                                   # a prop that was unticked after choosing it
        if not (isinstance(value, str) and HEX_RE.match(value)):
            problems.append(f"{name}: choose its color again.")
            continue
        colors[name] = [int(value[i:i + 2], 16) for i in (1, 3, 5)]
    if problems:
        raise SetupError("Some answers need another look.", status=422, problems=problems)
    faces = {"maps": maps_path}
    if colors:
        faces["colors"] = {"accents": dict(sorted(colors.items()))}
    cfg = {
        "upstream": {"url": draft["stream"].strip()},
        "faces": faces,
        "fpp": {"host": fpp["host"], "overlays": overlays},
        "gate": {"enabled": True, "playlists": [playlist]},
        "sync": {"face_offset_ms": 2000},
        "server": {"host": "0.0.0.0"},                # port: CAROLSYNC_PORT in .env, else 8020
        "analysis": {"mode": "demucs" if gpu else "midside"},
    }
    head = (f"# CarolSync config, written by the setup wizard (CarolSync {__version__}).\n"
            "# Every other setting uses its default; see config.example.yaml for all of them.\n"
            "# Next: line the mouths up with your speakers with the Sync slider (docs/calibration.md).\n"
            "# Check it: docker compose run --rm --no-deps sidecar python check.py\n\n")
    return head + yaml.safe_dump(cfg, sort_keys=False, default_flow_style=False), out_maps


class Wizard:
    """the state of one setup session: the last FPP and layout read, and the finish. done is set
    once config.yaml is written."""

    def __init__(self, config_path, token, gpu=None, env=os.environ, get=_get_json, opener=urllib.request.urlopen):
        self.path, self.token, self.env = config_path, token, env
        self.get, self.opener = get, opener
        self.gpu = gpu_available() if gpu is None else gpu
        self.fpp, self.maps = None, {}
        self.done = threading.Event()
        self.lock = threading.Lock()

    def state(self):
        """what the welcome step shows: the version, whether a GPU was found, and whether the Icecast
        password is set (the config can't start without it); and the stream's port, for the last step."""
        return {"version": __version__, "gpu": self.gpu, "icecast_password": self._icecast_ok(),
                "stream_port": cfgmod.env_port("CAROLSYNC_STREAM_PORT", self.env)}

    def _icecast_ok(self):
        return bool((self.env.get("ICECAST_SOURCE_PASSWORD") or "").strip())

    def stream(self, url):
        return probe_stream(url, opener=self.opener)

    def find(self):
        subnets = local_subnets()
        return {"found": find_fpp(get=self.get, subnets=subnets), "searched": searched(subnets)}

    def use_fpp(self, host):
        info = fpp_info(host, get=self.get)
        with self.lock:
            self.fpp = info
        return info

    def layout(self, xml_text):
        with self.lock:
            models = self.fpp["models"] if self.fpp else []
        props, maps = read_layout(xml_text, models)
        with self.lock:
            self.maps = maps
        return {"props": props}

    def finish(self, draft):
        with self.lock:
            if self.done.is_set():
                raise SetupError("Setup is already saved. CarolSync is restarting.", status=409)
            if not self.fpp:
                raise SetupError("Connect to FPP first.", status=409)
            if not self._icecast_ok():
                raise SetupError("ICECAST_SOURCE_PASSWORD isn't set in .env, so CarolSync couldn't start the "
                                 "stream. Run install.sh, or add it to .env and restart.", status=409)
            fpp = fpp_info(self.fpp["host"], get=self.get)     # fresh: models may have changed meanwhile
            folder = os.path.dirname(os.path.abspath(self.path))
            maps_path = os.path.join(folder, "face_maps.json")
            text, maps = build(draft, self.maps, fpp, self.gpu, maps_path)
            if os.path.exists(self.path):
                raise SetupError("config.yaml already exists; CarolSync is set up.", status=409)
            if not os.access(folder, os.W_OK):
                raise SetupError(f"CarolSync can't write to its config folder ({folder}). Run install.sh, or "
                                 "see docs/web-ui.md on letting it save.", status=500)
            self._check(text, maps, folder)
            token = None if auth.token_from_env(self.env) else self.token
            try:
                if os.path.exists(maps_path):
                    shutil.copy2(maps_path, maps_path + ".bak")
                _write(maps_path, json.dumps(maps, indent=1) + "\n", 0o644)
                if token:
                    auth.save_token(self.path, token)
                _write(self.path, text, 0o644)          # no secrets in it: the password stays in .env
            except OSError as e:
                raise SetupError(f"CarolSync couldn't save to {folder} ({e.strerror or e}). Nothing is set up "
                                 "yet; fix that and press Save again.", status=500)
            self.done.set()
        return {"ok": True}

    def _check(self, text, maps, folder):
        """the same checks a start runs, on copies in a scratch folder."""
        with tempfile.TemporaryDirectory(dir=folder, prefix=".setup-") as tmp:
            tmp_maps = os.path.join(tmp, "face_maps.json")
            with open(tmp_maps, "w") as fh:
                json.dump(maps, fh)
            cfg_path = os.path.join(tmp, "config.yaml")
            with open(cfg_path, "w") as fh:
                fh.write(text)
            try:
                cfgmod.load(cfg_path, maps_path=tmp_maps, env=self.env)
            except cfgmod.ConfigError as e:
                raise SetupError("CarolSync couldn't use these answers.", status=422, problems=list(e.errors))


def _write(path, text, mode):
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
