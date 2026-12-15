"""FPPClient + FaceRig against a local mock of the FPP 10.5 overlay API."""
import json, os, sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
import time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
from fpp import FPPClient
from faces import FaceRig, SHAPES

MODELS = [{"Name": "CS_Prop1", "StartChannel": 1001, "ChannelCount": 756},
          {"Name": "CS_Prop2", "StartChannel": 2001, "ChannelCount": 756},
          {"Name": "CS_Prop3", "StartChannel": 3001, "ChannelCount": 756}]


class Mock(BaseHTTPRequestHandler):
    log = []

    def log_message(self, *a):
        pass

    def _ok(self, body=b"{}"):
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        Mock.log.append(("GET", self.path, None))
        self._ok(json.dumps(MODELS).encode() if self.path == "/api/overlays/models" else b"{}")

    def do_PUT(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        Mock.log.append(("PUT", self.path, body, self.headers.get("Content-Type")))
        if self.path.endswith("/data") and self.headers.get("Content-Type") != "application/octet-stream":
            self.send_response(400); self.end_headers(); return
        self._ok()


def server():
    s = HTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, f"127.0.0.1:{s.server_address[1]}"


def _demo_maps():
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
    from import_xlights import convert
    return convert(os.path.join(os.path.dirname(__file__), "fixtures", "demo_layout.xml"), {"Demo Ornament": "CS_Demo1"})


def test_rig_buffers_and_shapes():
    fmap = _demo_maps()["CS_Demo1"]
    plain = FaceRig("CS_Demo1", fmap)
    capped = FaceRig("CS_Demo1", fmap, colors={"accents": {"Cap": [200, 0, 6]}}, channel_count=330)
    assert plain.n == 318 and capped.n == 330          # overlay may be larger than the face; tail stays dark
    seen = set()
    for s in SHAPES:
        b = plain.render(s, 1.0, eyes_closed=False)
        mouth_nodes = [int(x) for x in fmap["mouth"][s].replace("-", ",").split(",")[:1]]
        assert any(b[(n - 1)*3:(n - 1)*3 + 3] for n in mouth_nodes), s      # the shape's own nodes light
        seen.add(bytes(b))
    assert len(seen) == len(SHAPES)                     # every mouth shape is distinct
    cap_node = int(fmap["accents"]["Cap"].split("-")[0])
    ring_node = int(fmap["outline"].split("-")[0])
    b = capped.render("rest", 0, eyes_closed=False)
    assert tuple(b[(cap_node - 1)*3:(cap_node - 1)*3 + 3]) == (200, 0, 6)
    assert tuple(b[(ring_node - 1)*3:(ring_node - 1)*3 + 3]) == (10, 90, 30)
    assert not any(b[318:])
    # an accent with no configured color stays dark
    b = plain.render("rest", 0, eyes_closed=False)
    assert tuple(b[(cap_node - 1)*3:(cap_node - 1)*3 + 3]) == (0, 0, 0)


def test_importer_rejects_non_face_models():
    import pytest
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
    from import_xlights import convert
    lay = os.path.join(os.path.dirname(__file__), "fixtures", "demo_layout.xml")
    with pytest.raises(ValueError):
        convert(lay, {"Plain Arch": "X"})
    with pytest.raises(ValueError):
        convert(lay, {"No Such Model": "X"})


def test_client_sizes_truncates_and_skips_repeats():
    Mock.log = []
    s, host = server()
    msgs = []
    c = FPPClient(host, [m["Name"] for m in MODELS], log=msgs.append)
    sizes = c.ensure({"CS_Prop1": 819, "CS_Prop2": 756, "CS_Prop3": 756})
    assert sizes["CS_Prop1"] == 756
    assert any("FPP has 756 ch, rig renders 819" in m for m in msgs)
    enables = [l for l in Mock.log if l[1].endswith("/state")]
    assert len(enables) == 3 and all(json.loads(l[2]) == {"State": 1} for l in enables)

    c.write("CS_Prop1", bytes(range(256)) * 3 + bytes(51))   # 819 bytes
    c.write("CS_Prop1", bytes(range(256)) * 3 + bytes(51))   # identical: skipped
    data = [l for l in Mock.log if l[1].endswith("/data")]
    assert len(data) == 1 and len(data[0][2]) == 756 and data[0][3] == "application/octet-stream"

    c.teardown()
    assert sum(1 for l in Mock.log if l[1].endswith("/clear")) == 3
    s.shutdown()


def test_model_names_with_spaces_are_written(monkeypatch):
    """#69: a space (or a slash) in an FPP model name is percent-encoded in every URL."""
    monkeypatch.setattr(sys.modules[__name__], "MODELS", [{"Name": "Caroler Left", "StartChannel": 1, "ChannelCount": 9},
                                                           {"Name": "A/B", "StartChannel": 20, "ChannelCount": 9}])
    Mock.log = []
    s, host = server()
    c = FPPClient(host, ["Caroler Left", "A/B"], log=lambda m: None)
    c.ensure({"Caroler Left": 9, "A/B": 9})
    c.write("Caroler Left", bytes(9))
    c.teardown()
    paths = [l[1] for l in Mock.log if l[1] != "/api/overlays/models"]
    assert "/api/overlays/model/Caroler%20Left/state" in paths and "/api/overlays/model/A%2FB/state" in paths
    assert "/api/overlays/model/Caroler%20Left/data" in paths and "/api/overlays/model/Caroler%20Left/clear" in paths
    assert c.errors == 0
    s.shutdown()


def test_missing_overlay_is_fatal():
    s, host = server()
    c = FPPClient(host, ["CS_Prop1", "CS_Nope"])
    try:
        c.ensure()
        assert False, "should raise"
    except RuntimeError as e:
        assert "CS_Nope" in str(e)
    s.shutdown()


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)


class Slow(Mock):
    protocol_version = "HTTP/1.1"                 # keep-alive, like FPP's web server
    def do_PUT(self):
        time.sleep(0.06)
        return Mock.do_PUT(self)


def test_trees_are_written_in_parallel_over_keepalive():
    Mock.log = []
    s = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    c = FPPClient(f"127.0.0.1:{s.server_address[1]}", [m["Name"] for m in MODELS])
    c.ensure()
    for k in range(5):
        c.write_all({m["Name"]: bytes([k]) * 756 for m in MODELS})
    p50, p95 = c.latency()
    assert p50 < 120, p50                              # sequential would be ~180 ms
    assert sum(1 for l in Mock.log if l[1].endswith("/data")) == 15 and c.errors == 0
    s.shutdown()
