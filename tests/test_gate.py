"""the playlist gate: faces drive the trees only during the interstitial; the show owns them otherwise."""
import json, os, sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
from sidecar import Faces

MODELS = [{"Name": n, "ChannelCount": c} for n, c in
          (("CS_Prop1", 819), ("CS_Prop2", 756), ("CS_Prop3", 756))]
def _demo_maps_file():
    import tempfile
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
    from import_xlights import convert
    lay = os.path.join(os.path.dirname(__file__), "fixtures", "demo_layout.xml")
    one = convert(lay, {"Demo Ornament": "CS_Prop1"})["CS_Prop1"]
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w") as fh:
        json.dump({n: one for n in ("CS_Prop1", "CS_Prop2", "CS_Prop3")}, fh)
    return path


STATE = {"playlist": "", "status": "idle", "up": True}
LOG = []


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _send(self, code, body=b"{}"):
        self.send_response(code); self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not STATE["up"]:
            return self._send(503)
        if self.path == "/api/overlays/models":
            return self._send(200, json.dumps(MODELS).encode())
        if self.path == "/api/fppd/status":
            return self._send(200, json.dumps({"status_name": STATE["status"],
                              "current_playlist": {"playlist": STATE["playlist"]}}).encode())
        LOG.append(("GET", self.path)); self._send(200)

    def do_PUT(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        LOG.append(("PUT", self.path, body if self.path.endswith("/state") else len(body)))
        self._send(200)


def setup():
    s = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    cfg = {"fpp": {"host": f"127.0.0.1:{s.server_address[1]}",
                   "overlays": [{"name": m["Name"], "channel_count": m["ChannelCount"]} for m in MODELS]},
           "faces": {"maps": _demo_maps_file()}, "gate": {"playlists": ["CarolSync"]}}
    return s, Faces(cfg)


def states():
    return [json.loads(l[2])["State"] for l in LOG if l[0] == "PUT" and l[1].endswith("/state")]


def data_writes():
    return sum(1 for l in LOG if l[0] == "PUT" and l[1].endswith("/data"))


def test_gate_follows_playlist_and_fails_closed():
    STATE.update(playlist="", status="idle", up=True)
    s, f = setup()
    # starts closed: ensure() enables, then the gate disables (sequence owns the trees)
    assert states()[-3:] == [0, 0, 0] and not f.gate.open
    f.show("AI", 1.0); assert data_writes() == 0

    STATE.update(playlist="CarolSync", status="playing"); f.gate.check()
    assert f.gate.open and states()[-3:] == [1, 1, 1]
    f.show("AI", 1.0); assert data_writes() == 3

    STATE.update(playlist="Christmas"); LOG.clear(); f.gate.check()   # a sequenced show starts
    assert not f.gate.open and states() == [0, 0, 0]
    assert sum(1 for l in LOG if l[1].endswith("/clear")) == 3
    f.show("O", 1.0); assert data_writes() == 0

    STATE.update(playlist="CarolSync"); f.gate.check(); assert f.gate.open
    STATE["up"] = False; f.gate.check()                                # FPP unreachable -> closed
    assert not f.gate.open
    STATE["up"] = True
    f.show("AI", 1.0); assert data_writes() == 0
    s.shutdown()


def test_reopen_rewrites_even_if_frame_unchanged():
    STATE.update(playlist="CarolSync", status="playing", up=True)
    s, f = setup(); f.gate.check()
    f.show("rest", 0.0); n1 = data_writes()
    STATE["playlist"] = "Christmas"; f.gate.check()
    STATE["playlist"] = "CarolSync"; f.gate.check()
    f.show("rest", 0.0)                                  # same pixels, but overlay was cleared
    assert data_writes() == n1 + 3
    s.shutdown()


def test_validated_config_drives_the_same_pipeline():
    """the schema's filled-in dict (what the sidecar now reads) works end to end, voice tags included."""
    import config as cfgmod
    STATE.update(playlist="CarolSync", status="playing", up=True)
    s = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    raw = {"upstream": {"url": "https://radio.example.com/s.mp3"}, "sync": {"face_offset_ms": 2000},
           "faces": {"maps": _demo_maps_file()},
           "fpp": {"host": f"127.0.0.1:{s.server_address[1]}",
                   "overlays": [{"name": m["Name"], "channel_count": m["ChannelCount"],
                                 "voice": v} for m, v in zip(MODELS, ("high", "low", "low"))]},
           "gate": {"playlists": ["CarolSync"]}}
    model, warnings = cfgmod.validate(raw)
    assert warnings == []
    f = Faces(cfgmod.to_dict(model))
    assert f.director.male == ["CS_Prop2", "CS_Prop3"] and f.director.female == ["CS_Prop1"]
    f.gate.check(); assert f.gate.open
    before = data_writes()
    f.show("AI", 1.0); assert data_writes() == before + 3
    s.shutdown()


def test_telemetry_records_the_plan_always_and_writes_only_when_open():
    from telemetry import Telemetry
    STATE.update(playlist="", status="idle", up=True)
    s, _ = setup()
    tel = Telemetry()
    cfg = {"fpp": {"host": f"127.0.0.1:{s.server_address[1]}",
                   "overlays": [{"name": m["Name"], "channel_count": m["ChannelCount"]} for m in MODELS]},
           "faces": {"maps": _demo_maps_file()}, "gate": {"playlists": ["CarolSync"]}}
    f = Faces(cfg, tel)
    tel.attach(faces=f)
    f.show("AI", 1.0)                                         # gate closed: planned, not written
    props = tel.snapshot()["props"]
    assert set(props) == {"CS_Prop1", "CS_Prop2", "CS_Prop3"} and all(p and not p["lit"] for p in props.values())
    assert tel.age("fpp_write") is None
    STATE.update(playlist="CarolSync", status="playing"); f.gate.check()
    f.show("AI", 1.0)
    assert tel.age("fpp_write") is not None and all(p["lit"] for p in tel.snapshot()["props"].values())
    tel.marks.clear()
    real = f.fpp.write_all

    def failing(bufs):
        real(bufs)
        f.fpp.errors += 1                                     # a prop's write failed this round
    f.fpp.write_all = failing
    f.show("O", 1.0)
    assert tel.age("fpp_write") is None                       # a failed round is not "fresh" for /healthz
    s.shutdown()


def test_hot_reconfigure_swaps_director_and_rigs():
    STATE.update(playlist="CarolSync", status="playing", up=True)
    s, f = setup(); f.gate.check()
    f.show("rest", 0.0); n1 = data_writes()
    f.show("rest", 0.0); assert data_writes() == n1                  # identical frame: skipped
    d0, sizes = f.director, {n: r.n for n, r in f.rigs.items()}
    f.reconfigure(colors={"outline_rgb": [200, 0, 0]})
    assert f.director is d0 and {n: r.n for n, r in f.rigs.items()} == sizes
    assert f.rigs["CS_Prop1"].c_outline == (200, 0, 0)
    f.show("rest", 0.0); assert data_writes() == n1 + 3               # new colors reach FPP
    f.reconfigure(director={"idle": {"after_s": 9.0}})
    assert f.director is not d0 and f.director.idle_after == 9.0 and f.director.names == list(sizes)
    s.shutdown()


if __name__ == "__main__":
    test_gate_follows_playlist_and_fails_closed(); test_reopen_rewrites_even_if_frame_unchanged(); print("ok")
