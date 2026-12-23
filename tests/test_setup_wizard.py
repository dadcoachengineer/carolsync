"""first-run setup: stream probe, FPP lookup, layout reading, the saved config, and the setup app."""
import base64
import io
import json
import os
import stat
import sys
import urllib.error

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
import auth                                               # noqa: E402
import config as cfgmod                                   # noqa: E402
import setup_wizard as sw                                 # noqa: E402
from server import make_setup_app                         # noqa: E402

LAYOUT = os.path.join(os.path.dirname(__file__), "fixtures", "demo_layout.xml")
CODE = "ABCD-EFGH-JKMN-PQRS-TUVW"
ENV = {"ICECAST_SOURCE_PASSWORD": "pw-for-tests"}
HOST = "192.0.2.40"
DEMO = "Demo Ornament"


def layout_xml():
    with open(LAYOUT) as fh:
        return fh.read()


# ---- fakes ----

class FakeResponse(io.BytesIO):
    def __init__(self, body, headers):
        super().__init__(body)
        self.headers = headers

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener_for(body=b"", headers=None, error=None):
    def opener(req, timeout):
        if error:
            raise error
        return FakeResponse(body, headers or {})
    return opener


def icy_stream(title, metaint=16):
    meta = f"StreamTitle='{title}';".encode()
    meta += b"\0" * (-len(meta) % 16)
    return b"\xff" * metaint + bytes([len(meta) // 16]) + meta + b"\xff" * 64


def fpp_api(models=None, playlists=("Radio", "Halloween"), info=None, down=()):
    """a get(url, timeout) answering like FPP at HOST (and fpp.local, the same system)."""
    info = info if info is not None else {"HostName": "fpp-test", "Version": "9.1", "uuid": "u-1"}
    models = models if models is not None else [
        {"Name": "Demo Ornament", "Type": "Channel", "StartChannel": 1, "ChannelCount": 318},
        {"Name": "Small", "StartChannel": 400, "ChannelCount": 30},
        {"Name": "Matrix FB", "Type": "FB", "StartChannel": 1, "ChannelCount": 3000},
    ]

    def get(url, timeout):
        host = url.split("/")[2]
        if host in down or host not in (HOST, "fpp.local"):
            raise urllib.error.URLError("timed out")
        if "/api/system/info" in url:
            return info
        if url.endswith("/api/models"):
            return models
        if url.endswith("/api/playlists"):
            return list(playlists)
        raise urllib.error.URLError("not found")
    return get


# ---- stream ----

def test_probe_stream_reads_name_and_title():
    r = sw.probe_stream("http://radio.example/stream.mp3", opener=opener_for(
        icy_stream("Carol &amp; Co - Noel"), {"Content-Type": "audio/mpeg", "icy-metaint": "16", "icy-name": "Test FM"}))
    assert r == {"ok": True, "name": "Test FM", "title": "Carol & Co - Noel", "type": "audio/mpeg"}


def test_probe_stream_without_metadata_is_still_ok():
    r = sw.probe_stream("https://radio.example/s", opener=opener_for(b"\xff" * 100, {"Content-Type": "audio/aac"}))
    assert r["ok"] and r["title"] is None


@pytest.mark.parametrize("url, opener, words", [
    ("ftp://radio.example/s", opener_for(), "http://"),
    ("not a url", opener_for(), "http://"),
    ("http://radio.example/", opener_for(b"<html>", {"Content-Type": "text/html"}), "web page"),
    ("http://radio.example/s", opener_for(error=urllib.error.URLError("refused")), "Couldn't reach"),
    ("http://radio.example/s", opener_for(error=urllib.error.HTTPError("u", 404, "nf", {}, None)), "(404)"),
])
def test_probe_stream_explains_failures(url, opener, words):
    r = sw.probe_stream(url, opener=opener)
    assert r["ok"] is False and words in r["error"]


# ---- FPP ----

@pytest.mark.parametrize("given, host", [
    ("fpp.local", "fpp.local"), ("http://192.0.2.40/", "192.0.2.40"), (" FPP-1:8080 ", "FPP-1:8080"),
    ("[2001:db8::1]", "[2001:db8::1]"),
])
def test_check_host_accepts_names_and_addresses(given, host):
    assert sw.check_host(given) == host


@pytest.mark.parametrize("bad", ["", "fpp local", "fpp/../x", "a@b", "-fpp", "http://"])
def test_check_host_refuses_anything_else(bad):
    with pytest.raises(sw.SetupError):
        sw.check_host(bad)


def test_fpp_info_lists_channel_models_and_playlists():
    info = sw.fpp_info(HOST, get=fpp_api())
    assert info["host"] == HOST and info["name"] == "fpp-test" and info["version"] == "9.1"
    assert info["models"] == [{"name": "Demo Ornament", "start": 1, "count": 318},
                              {"name": "Small", "start": 400, "count": 30}]       # the FB model is left out
    assert info["playlists"] == ["Halloween", "Radio"]


def test_fpp_info_skips_malformed_models():
    info = sw.fpp_info(HOST, get=fpp_api(models=[{"Name": "x"}, "junk", {"Name": "ok", "StartChannel": "5",
                                                                           "ChannelCount": 9}]))
    assert info["models"] == [{"name": "ok", "start": 5, "count": 9}]


def test_fpp_info_says_when_fpp_is_not_there():
    with pytest.raises(sw.SetupError) as e:
        sw.fpp_info("192.0.2.99", get=fpp_api())
    assert e.value.status == 502 and "didn't answer" in str(e.value)
    with pytest.raises(sw.SetupError) as e:
        sw.fpp_info(HOST, get=fpp_api(info={"hello": "world"}))
    assert "doesn't look like FPP" in str(e.value)


def test_find_fpp_scans_names_and_subnet_once_per_system():
    import ipaddress
    found = sw.find_fpp(get=fpp_api(), subnets=[ipaddress.ip_network("192.0.2.0/26")], workers=8)
    assert found == [{"host": "fpp.local", "name": "fpp-test", "version": "9.1"}]   # HOST is the same uuid


# a routing table as /proc/net/route prints it: the default route, a /22 LAN and a /24 inside it
ROUTES = """Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT
eth0\t00000000\t010010AC\t0003\t0\t0\t0\t00000000\t0\t0\t0
eth0\t000010AC\t00000000\t0001\t0\t0\t0\t00FCFFFF\t0\t0\t0
eth1\t000A10AC\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0
"""


def test_local_subnets_uses_the_real_prefix_up_to_a_22(tmp_path):
    import ipaddress
    routes = tmp_path / "route"
    routes.write_text(ROUTES)                                   # 172.16.0.0/22 and 172.16.10.0/24
    assert sw.local_subnets(str(routes), ip="172.16.2.7") == [ipaddress.ip_network("172.16.0.0/22")]
    assert sw.local_subnets(str(routes), ip="172.16.10.9") == [ipaddress.ip_network("172.16.10.0/24")]
    routes.write_text(ROUTES.replace("00FCFFFF", "0000FFFF"))   # a /16: still only a /22 is asked
    assert sw.local_subnets(str(routes), ip="172.16.2.7") == [ipaddress.ip_network("172.16.0.0/22")]
    assert sw.local_subnets(str(tmp_path / "none"), ip="172.16.2.7") == [ipaddress.ip_network("172.16.2.0/24")]
    routes.write_text(ROUTES + "eth2\t070210AC\t00000000\t0005\t0\t0\t0\tFFFFFFFF\t0\t0\t0\n")
    assert sw.local_subnets(str(routes), ip="172.16.2.7") == [ipaddress.ip_network("172.16.2.0/24")]   # a /32 link
    assert sw.local_subnets(str(routes), ip="8.8.8.8") == []              # a public address: nothing to scan


def test_searched_names_what_find_asks():
    import ipaddress
    assert sw.searched([ipaddress.ip_network("192.0.2.0/24")]) == "fpp.local, fpp and 192.0.2.0/24"
    assert sw.searched([]) == "fpp.local and fpp"


def test_wizard_find_says_what_it_searched(monkeypatch, tmp_path):
    import ipaddress
    monkeypatch.setattr(sw, "local_subnets", lambda: [ipaddress.ip_network("192.0.2.0/30")])
    w = sw.Wizard(str(tmp_path / "config.yaml"), "code", get=fpp_api(down=(HOST, "fpp.local", "fpp")))
    assert w.find() == {"found": [], "searched": "fpp.local, fpp and 192.0.2.0/30"}


def test_find_fpp_with_nothing_there():
    assert sw.find_fpp(get=fpp_api(down=(HOST, "fpp.local")), subnets=[]) == []


# ---- layout ----

def test_read_layout_draws_each_prop_and_matches_fpp():
    models = sw.fpp_info(HOST, get=fpp_api())["models"]
    props, maps = sw.read_layout(layout_xml(), models)
    p = next(p for p in props if p["name"] == DEMO)
    assert p["usable"] and p["nodes"] == 106 and p["reason"] is None
    assert p["grid"]["w"] > 0 and len(p["grid"]["pts"]) == 106
    px = base64.b64decode(p["px"])
    assert len(px) == 106 * 3 and any(px)                     # the resting face is lit
    assert p["overlay"] == {"name": DEMO, "start": 1, "count": 318, "fits": True}
    assert set(maps) == {DEMO} and maps[DEMO]["nodes"] == 106


def test_match_overlay_by_name_ignoring_case_and_punctuation():
    models = [{"name": "demo_ornament", "start": 1, "count": 300}, {"name": "Other", "start": 1, "count": 999}]
    assert sw.match_overlay("Demo Ornament", 106, models) == dict(models[0], fits=False)
    assert sw.match_overlay("Nope", 106, models) is None
    exact = [{"name": "Demo Ornament", "start": 9, "count": 318}] + models
    assert sw.match_overlay("Demo Ornament", 106, exact)["start"] == 9


@pytest.mark.parametrize("xml, words", [
    ("", "Choose your xLights layout"),
    ("<not xml", "isn't an xLights layout"),
    ("<xrgb><models><model name='x' DisplayAs='Custom'/></models></xrgb>", "No props with singing faces"),
])
def test_read_layout_explains_bad_files(xml, words):
    with pytest.raises(sw.SetupError) as e:
        sw.read_layout(xml)
    assert words in str(e.value)


def test_read_layout_refuses_text_that_is_not_utf8():
    with pytest.raises(sw.SetupError, match="isn't an xLights layout"):
        sw.read_layout("<xrgb>\ud800</xrgb>")


def test_read_layout_refuses_an_absurd_matrix():
    xml = ("<xrgb><models><model name='Huge' DisplayAs='Horiz Matrix' StringType='RGB Nodes' parm1='100000' "
           "parm2='100000'><faceInfo Name='F' Type='NodeRange' Mouth-AI='1-2'/></model></models></xrgb>")
    props, maps = sw.read_layout(xml)
    assert props[0]["usable"] is False and "not a singing prop" in props[0]["reason"] and maps == {}


def test_read_layout_refuses_huge_files():
    with pytest.raises(sw.SetupError) as e:
        sw.read_layout("<x>" + " " * sw.MAX_LAYOUT_BYTES + "</x>")
    assert e.value.status == 413


# ---- build ----

def answers(**over):
    d = {"stream": "http://radio.example/s.mp3", "playlist": "Radio",
         "props": [{"name": DEMO, "overlay": DEMO, "voice": "low"}]}
    d.update(over)
    return d


def built(draft, gpu=False):
    fpp = sw.fpp_info(HOST, get=fpp_api())
    _, maps = sw.read_layout(layout_xml(), fpp["models"])
    return sw.build(draft, maps, fpp, gpu, "/config/face_maps.json")


def test_build_writes_only_what_the_wizard_asked():
    import yaml
    text, maps = built(answers())
    cfg = yaml.safe_load(text)
    assert cfg["upstream"] == {"url": "http://radio.example/s.mp3"}
    assert cfg["fpp"] == {"host": HOST, "overlays": [{"name": DEMO, "start_channel": 1, "channel_count": 318,
                                                      "voice": "low"}]}
    assert cfg["gate"] == {"enabled": True, "playlists": ["Radio"]} and cfg["sync"] == {"face_offset_ms": 2000}
    assert cfg["analysis"] == {"mode": "midside"} and cfg["faces"] == {"maps": "/config/face_maps.json"}
    assert cfg["server"] == {"host": "0.0.0.0"}               # the port is .env's (issue #48)
    assert set(maps) == {DEMO}
    assert yaml.safe_load(built(answers(), gpu=True)[0])["analysis"]["mode"] == "demucs"


@pytest.mark.parametrize("over, words", [
    ({"props": []}, "at least one prop"),
    ({"props": [{"name": "Ghost", "overlay": DEMO}]}, "not in the layout"),
    ({"props": [{"name": DEMO, "overlay": "Missing"}]}, "pick the FPP overlay"),
    ({"props": [{"name": DEMO, "overlay": "Small"}]}, "has 30 channels; the face needs 318"),
    ({"props": [{"name": DEMO, "overlay": DEMO, "voice": "tenor"}]}, "low, high or any"),
    ({"props": [{"name": DEMO, "overlay": DEMO}, {"name": DEMO, "overlay": DEMO}]}, "already used"),
    ({"props": [{"name": DEMO, "overlay": {"name": DEMO}}]}, "aren't names"),
    ({"props": [{"name": [DEMO], "overlay": DEMO, "voice": 1}]}, "aren't names"),
    ({"stream": " "}, "stream address"),
    ({"playlist": "Nope"}, "playlist"),
    ({"playlist": {"name": "Radio"}}, "playlist"),
])
def test_build_lists_problems_in_plain_words(over, words):
    with pytest.raises(sw.SetupError) as e:
        built(answers(**over))
    assert e.value.status == 422 and any(words in p for p in e.value.problems), e.value.problems


def test_read_layout_lists_each_props_accents():
    props, maps = sw.read_layout(layout_xml())
    demo = next(p for p in props if p["name"] == DEMO)
    assert demo["accents"] == sorted(maps[DEMO].get("accents") or {}) and demo["accents"]


def test_build_writes_accent_colors_so_a_bow_is_not_dark():
    import yaml
    accent = sw.read_layout(layout_xml())[1][DEMO]["accents"]
    name = sorted(accent)[0]
    cfg = yaml.safe_load(built(answers(accents={name: "#FF8800", "NotInTheLayout": "#000000"}))[0])
    assert cfg["faces"]["colors"] == {"accents": {name: [255, 136, 0]}}


@pytest.mark.parametrize("value", ["red", "#ff880", "#gg0000", 255, None])
def test_build_refuses_a_color_it_cannot_read(value):
    name = sorted(sw.read_layout(layout_xml())[1][DEMO]["accents"])[0]
    with pytest.raises(sw.SetupError) as e:
        built(answers(accents={name: value}))
    assert any("choose its color again" in p for p in e.value.problems)


# ---- finish ----

def wizard(tmp_path, env=ENV):
    w = sw.Wizard(str(tmp_path / "config.yaml"), CODE, gpu=False, env=dict(env), get=fpp_api())
    w.use_fpp(HOST)
    w.layout(layout_xml())
    return w


def test_finish_writes_a_config_that_starts(tmp_path):
    w = wizard(tmp_path)
    r = w.finish(answers())
    assert r["ok"] is True and w.done.is_set()
    loaded = cfgmod.load(str(tmp_path / "config.yaml"), maps_path=str(tmp_path / "face_maps.json"), env=ENV)
    assert loaded.cfg["fpp"]["overlays"][0]["name"] == DEMO
    assert "token" not in r                                                    # never sent back
    assert auth.load_token({}, str(tmp_path / "config.yaml")) == CODE          # the code this run signs in with
    assert stat.S_IMODE(os.stat(tmp_path / "token").st_mode) == 0o600
    assert stat.S_IMODE(os.stat(tmp_path / "config.yaml").st_mode) == 0o644    # no secrets in it
    assert sorted(os.listdir(tmp_path)) == ["config.yaml", "face_maps.json", "token"]   # no scratch left


def test_finish_with_accent_colors_starts_without_accent_warnings(tmp_path):
    w = wizard(tmp_path)
    name = sorted(w.maps[DEMO]["accents"])[0]
    w.finish(answers(accents={name: "#c00000"}))
    loaded = cfgmod.load(str(tmp_path / "config.yaml"), maps_path=str(tmp_path / "face_maps.json"), env=ENV)
    assert tuple(loaded.cfg["faces"]["colors"]["accents"][name]) == (192, 0, 0)
    assert not [m for m in loaded.warnings if "accent" in m], loaded.warnings


def test_finish_keeps_an_env_token(tmp_path):
    w = wizard(tmp_path, env=dict(ENV, CAROLSYNC_TOKEN=CODE))
    assert w.finish(answers())["ok"] is True
    assert not (tmp_path / "token").exists()


def test_finish_keeps_existing_face_maps_as_bak(tmp_path):
    (tmp_path / "face_maps.json").write_text('{"hand": "tuned"}')
    wizard(tmp_path).finish(answers())
    assert (tmp_path / "face_maps.json.bak").read_text() == '{"hand": "tuned"}'
    assert DEMO in json.loads((tmp_path / "face_maps.json").read_text())


def test_finish_explains_a_failed_write(tmp_path, monkeypatch):
    w = wizard(tmp_path)

    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(sw, "_write", full)
    with pytest.raises(sw.SetupError) as e:
        w.finish(answers())
    assert e.value.status == 500 and "No space left" in str(e.value) and not w.done.is_set()


def test_save_token_survives_a_leftover_temp_file(tmp_path):
    path = str(tmp_path / "config.yaml")
    (tmp_path / f"token.{os.getpid()}.tmp").write_text("stale")
    auth.save_token(path, "fresh-token-for-tests-only")
    assert auth.load_token({}, path) == "fresh-token-for-tests-only"
    assert os.listdir(tmp_path) == ["token"]


def test_finish_only_once_and_never_over_a_config(tmp_path):
    w = wizard(tmp_path)
    w.finish(answers())
    with pytest.raises(sw.SetupError) as e:
        w.finish(answers())
    assert e.value.status == 409
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "config.yaml").write_text("# hand made\n")
    w2 = sw.Wizard(str(tmp_path / "other" / "config.yaml"), CODE, gpu=False, env=ENV, get=fpp_api())
    w2.use_fpp(HOST)
    w2.layout(layout_xml())
    with pytest.raises(sw.SetupError) as e:
        w2.finish(answers())
    assert e.value.status == 409 and (tmp_path / "other" / "config.yaml").read_text() == "# hand made\n"


def test_finish_needs_fpp_and_the_icecast_password(tmp_path):
    w = sw.Wizard(str(tmp_path / "config.yaml"), CODE, gpu=False, env=ENV, get=fpp_api())
    with pytest.raises(sw.SetupError, match="Connect to FPP first"):
        w.finish(answers())
    w = wizard(tmp_path, env={})
    assert w.state()["icecast_password"] is False
    with pytest.raises(sw.SetupError, match="ICECAST_SOURCE_PASSWORD"):
        w.finish(answers())
    assert os.listdir(tmp_path) == []


def test_finish_writes_nothing_when_answers_are_wrong(tmp_path):
    w = wizard(tmp_path)
    with pytest.raises(sw.SetupError):
        w.finish(answers(playlist="Nope"))
    assert os.listdir(tmp_path) == [] and not w.done.is_set()


# ---- tokens ----

def test_load_token_prefers_env_then_file(tmp_path):
    path = str(tmp_path / "config.yaml")
    assert auth.load_token({}, path) is None
    auth.save_token(path, "file-token-for-tests-only")
    assert auth.load_token({}, path) == "file-token-for-tests-only"
    assert auth.load_token({"CAROLSYNC_TOKEN": "env-token-for-tests-only"}, path) == "env-token-for-tests-only"
    (tmp_path / "token").write_text("  \n")
    assert auth.load_token({}, path) is None


def test_setup_codes_are_long_and_easy_to_read():
    codes = {auth.new_setup_code() for _ in range(50)}
    assert len(codes) == 50
    for c in codes:
        parts = c.split("-")
        assert len(parts) == 5 and all(len(p) == 4 for p in parts) and len(c) >= auth.MIN_TOKEN
        assert set(c.replace("-", "")) <= set(auth.SETUP_ALPHABET)


# ---- the setup app ----

def client(tmp_path):
    w = sw.Wizard(str(tmp_path / "config.yaml"), CODE, gpu=False, env=ENV, get=fpp_api(),
                  opener=opener_for(b"\xff" * 64, {"Content-Type": "audio/mpeg"}))
    app = make_setup_app(w, CODE, passwords=auth.Passwords(str(tmp_path / "config.yaml")))
    return TestClient(app, base_url="http://192.0.2.5:8020"), w


PW = "correct horse battery"


def test_setup_app_ui_files_are_checked_for_a_newer_copy(tmp_path):
    c, _ = client(tmp_path)
    r = c.get("/ui/app.css")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"


def test_setup_app_first_visitor_chooses_the_password(tmp_path):
    c, _ = client(tmp_path)
    assert c.get("/healthz").status_code == 503
    assert c.get("/api/setup").status_code == 401
    assert c.get("/", headers={"Accept": "text/html"}, follow_redirects=False).headers["location"] == "/login"
    page = c.get("/login").text
    assert "Welcome to CarolSync" in page and "code" not in page.lower()        # no code to look up anywhere
    short = c.post("/login", data={"password": "short", "confirm": "short"}, follow_redirects=False)
    assert short.status_code == 303 and "at+least+8" in short.headers["location"]
    other = c.post("/login", data={"password": PW, "confirm": PW + "x"}, follow_redirects=False)
    assert "match" in other.headers["location"] and not (tmp_path / "web_password").exists()
    r = c.post("/login", data={"password": PW, "confirm": PW}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert stat.S_IMODE(os.stat(tmp_path / "web_password").st_mode) == 0o600
    assert PW not in (tmp_path / "web_password").read_text()
    assert c.get("/api/setup").json()["icecast_password"] is True              # signed in
    assert "setup.js" in c.get("/").text
    assert "Content-Security-Policy" in c.get("/").headers


def test_setup_app_second_visitor_needs_the_password(tmp_path):
    first, w = client(tmp_path)
    first.post("/login", data={"password": PW, "confirm": PW})
    second = TestClient(first.app, base_url="http://192.0.2.5:8020")
    assert "Welcome to CarolSync" not in second.get("/login").text
    taken = second.post("/login", json={"password": "mine-instead!"})          # can't set a second one
    assert taken.status_code == 401 and second.get("/api/setup").status_code == 401
    assert second.post("/login", json={"password": PW}).status_code == 204
    assert second.get("/api/setup").status_code == 200


def test_setup_app_walks_through_and_saves(tmp_path):
    c, w = client(tmp_path)
    c.post("/login", data={"password": PW, "confirm": PW})
    h = {}
    assert c.post("/api/setup/stream", json={"url": "http://radio.example/s"}, headers=h).json()["ok"] is True
    assert c.post("/api/setup/fpp", json={"host": HOST}, headers=h).json()["name"] == "fpp-test"
    props = c.post("/api/setup/layout", json={"xml": layout_xml()}, headers=h).json()["props"]
    assert props[0]["overlay"]["fits"] is True
    bad = c.post("/api/setup/finish", json=answers(playlist="Nope"), headers=h)
    assert bad.status_code == 422 and bad.json()["problems"]
    done = c.post("/api/setup/finish", json=answers(), headers=h)
    assert done.json() == {"ok": True}
    assert w.done.is_set() and (tmp_path / "config.yaml").exists()
    # after the restart the full app checks the same token and password: this browser stays signed in
    stored = auth.Passwords(str(tmp_path / "config.yaml")).stored()
    assert c.cookies.get(auth.COOKIE) == auth.session_value(auth.load_token({}, str(tmp_path / "config.yaml")), stored)


def test_setup_app_refuses_bad_requests(tmp_path):
    c, _ = client(tmp_path)
    h = {"Authorization": f"Bearer {CODE}"}
    assert c.post("/api/setup/fpp", content="nope", headers=dict(h, **{"Content-Type": "application/json"})
                  ).status_code == 400
    assert c.post("/api/setup/fpp", json=[1], headers=h).status_code == 400
    assert c.post("/api/setup/fpp", data={"host": HOST}, headers=h).status_code == 415
    assert c.post("/api/setup/fpp", json={"host": "bad host"}, headers=h).status_code == 400
    assert c.post("/api/setup/finish", json=answers(), headers=h).status_code == 409   # no FPP yet
    big = {"xml": "x" * (sw.MAX_LAYOUT_BYTES * 2 + 10)}
    assert c.post("/api/setup/layout", json=big, headers=h).status_code == 413


def test_setup_refuses_a_short_env_token(monkeypatch):
    import sidecar
    seen = []
    monkeypatch.setattr(sidecar, "log", lambda m, level=None, **k: seen.append((level, m)))
    monkeypatch.setenv("CAROLSYNC_TOKEN", "short")
    sidecar.run_setup("/nonexistent/config.yaml")
    assert seen[-1][0] == "error" and "shorter than 16" in seen[-1][1]


def test_sidecar_starts_setup_when_there_is_no_config(tmp_path, monkeypatch):
    import sidecar
    calls = []
    monkeypatch.setenv("CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setattr(sidecar, "run_setup", lambda path: calls.append(path))
    with pytest.raises(SystemExit) as e:
        sidecar.main()
    assert e.value.code == 2 and calls == [str(tmp_path / "config.yaml")]


def test_written_maps_are_json(tmp_path):
    w = wizard(tmp_path)
    w.finish(answers())
    with open(tmp_path / "face_maps.json") as fh:
        assert DEMO in json.load(fh)


def test_setup_logs_the_address_but_never_a_code(tmp_path, monkeypatch):
    import server
    import sidecar
    seen, made = [], {}

    class FakeServer:
        def __init__(self, app, host, port, log=None):
            made["app"], self.port = app, port

        def start(self):
            return True

        def stop(self):
            pass

    class DoneWizard(sw.Wizard):
        def __init__(self, path, token, **kw):
            super().__init__(path, token, **kw)
            made["token"] = token
            self.done.set()                                   # as if the browser saved at once

    monkeypatch.setattr(sidecar, "log", lambda m, level=None, **k: seen.append(m))
    monkeypatch.setattr(server, "Server", FakeServer)
    monkeypatch.setattr(sw, "Wizard", DoneWizard)
    monkeypatch.setattr(sidecar.time, "sleep", lambda s: None)
    monkeypatch.setattr(sidecar.os, "execv", lambda *a: (_ for _ in ()).throw(SystemExit(0)))
    monkeypatch.delenv("CAROLSYNC_TOKEN", raising=False)
    monkeypatch.setenv("CAROLSYNC_SETUP_HOST", "127.0.0.1")
    path = str(tmp_path / "config.yaml")
    with pytest.raises(SystemExit):
        sidecar.run_setup(path)
    assert "[setup]   http://127.0.0.1:8020/" in seen
    assert "[setup] the first browser to open it chooses the web password" in seen
    assert all(made["token"] not in m for m in seen)
    first = made["token"]
    auth.save_token(path, first)                              # a restart before the wizard saved config.yaml
    auth.Passwords(path).create("correct horse battery")
    seen.clear()
    with pytest.raises(SystemExit):
        sidecar.run_setup(path)
    assert made["token"] == first and "[setup] sign in with the web password you chose" in seen


def test_wizard_tells_the_page_the_stream_port(tmp_path):
    w = sw.Wizard(str(tmp_path / "config.yaml"), "code", gpu=False, env={"CAROLSYNC_STREAM_PORT": "8011"})
    assert w.state()["stream_port"] == 8011
    assert sw.Wizard(str(tmp_path / "config.yaml"), "code", gpu=False, env={}).state()["stream_port"] == 8010


def test_setup_mode_listens_on_carolsync_port(monkeypatch, tmp_path):
    import server
    import sidecar
    ports = []

    class FakeServer:
        def __init__(self, app, host, port, log=None):
            ports.append(port)

        def start(self):
            return False                                  # stop run_setup right there
    monkeypatch.setattr(sidecar, "log", lambda m, level=None, **k: None)
    monkeypatch.setattr(server, "Server", FakeServer)
    monkeypatch.setenv("CAROLSYNC_SETUP_HOST", "127.0.0.1")
    monkeypatch.delenv("CAROLSYNC_SETUP_PORT", raising=False)
    monkeypatch.setenv("CAROLSYNC_PORT", "8030")
    sidecar.run_setup(str(tmp_path / "config.yaml"))
    monkeypatch.setenv("CAROLSYNC_SETUP_PORT", "8040")
    sidecar.run_setup(str(tmp_path / "config.yaml"))
    assert ports == [8030, 8040]
