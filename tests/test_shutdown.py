"""regression (#6): SIGTERM/SIGINT must stop the sidecar, and clear the overlays, even while the
upstream is down and the main thread is blocked reading the decoder."""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml

HERE = os.path.dirname(__file__)
SIDECAR = os.path.join(HERE, "..", "sidecar")
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


class FPP(BaseHTTPRequestHandler):
    calls = []

    def log_message(self, *a):
        pass

    def _send(self, body=b"{}"):
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        FPP.calls.append(("GET", self.path))
        if self.path == "/api/overlays/models":
            return self._send(json.dumps([{"Name": "CS_Prop1", "ChannelCount": 318}]).encode())
        if self.path == "/api/fppd/status":
            return self._send(json.dumps({"status_name": "idle", "current_playlist": {}}).encode())
        self._send()

    def do_PUT(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        FPP.calls.append(("PUT", self.path, body))
        self._send()


def closed_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    return port


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_signal_stops_the_sidecar_while_upstream_is_down(tmp_path, sig):
    from import_xlights import convert
    face = convert(os.path.join(HERE, "fixtures", "demo_layout.xml"), {"Demo Ornament": "CS_Prop1"})["CS_Prop1"]
    (tmp_path / "face_maps.json").write_text(json.dumps({"CS_Prop1": face}))
    fpp = ThreadingHTTPServer(("127.0.0.1", 0), FPP)
    threading.Thread(target=fpp.serve_forever, daemon=True).start()
    FPP.calls = []
    cfg = {"upstream": {"url": f"http://127.0.0.1:{closed_port()}/stream.mp3", "reconnect_sec": 1},
           "republish": {"icecast_port": closed_port()},
           "sync": {"face_offset_ms": 500, "delay_ms": 500},
           "analysis": {"mode": "midside"},
           "faces": {"maps": str(tmp_path / "face_maps.json")},
           "server": {"enabled": False},
           "fpp": {"host": f"127.0.0.1:{fpp.server_address[1]}", "overlays": [{"name": "CS_Prop1"}]}}
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(cfg))
    env = dict(os.environ, CONFIG=str(tmp_path / "config.yaml"), ICECAST_SOURCE_PASSWORD="x", LOG_FORMAT="human")
    log = open(tmp_path / "sidecar.log", "w+")
    p = subprocess.Popen([sys.executable, "-u", "sidecar.py"], cwd=SIDECAR, env=env, stdout=log, stderr=log)
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:                 # running, and the upstream has failed at least once
            text = (tmp_path / "sidecar.log").read_text()
            if "[run] streaming" in text and "[icy] upstream error" in text:
                break
            assert p.poll() is None, text
            time.sleep(0.1)
        else:
            pytest.fail("sidecar never reached the blocked state:\n" + (tmp_path / "sidecar.log").read_text())
        time.sleep(0.5)                                     # main thread now blocked reading the decoder
        n_before = len(FPP.calls)
        p.send_signal(sig)
        try:
            rc = p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pytest.fail("sidecar ignored the signal with the upstream down (#6)")
        text = (tmp_path / "sidecar.log").read_text()
        assert rc == 0 and "[run] stopped" in text, text
        teardown = FPP.calls[n_before:]
        assert ("GET", "/api/overlays/model/CS_Prop1/clear") in teardown            # overlays cleared
        assert ("PUT", "/api/overlays/model/CS_Prop1/state", b'{"State": 0}') in teardown
    finally:
        if p.poll() is None:
            p.kill()
        log.close()
        fpp.shutdown()
