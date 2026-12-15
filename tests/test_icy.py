"""ICY metadata: strip + title callbacks against a mock upstream; title update against real Icecast."""
import io, json, os, shutil, socket, subprocess, sys, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
from icy import IcyReader, parse_title, set_title

METAINT = 1000
AUDIO = (bytes(range(256)) * 40)[:10 * METAINT]   # 10 full metaint blocks
TITLES = ["Test Artist - First Song", "A & B - Second Song", "Chorale Noël - Troisième"]


def meta(t):
    b = f"StreamTitle='{t}';".encode()
    n = -(-len(b) // 16)
    return bytes([n]) + b.ljust(n * 16, b"\0")


class Up(BaseHTTPRequestHandler):
    conns = 0
    def log_message(self, *a): pass
    def do_GET(self):
        Up.conns += 1
        assert self.headers.get("Icy-MetaData") == "1"
        self.send_response(200); self.send_header("icy-metaint", str(METAINT))
        self.send_header("Content-Type", "audio/mpeg"); self.end_headers()
        out = io.BytesIO()
        for k in range(0, len(AUDIO), METAINT):
            out.write(AUDIO[k:k + METAINT])
            i = k // METAINT
            # title changes at blocks 0, 4, 8; empty metadata (length 0) otherwise; repeat at 2
            out.write(meta(TITLES[i // 4]) if i % 4 == 0 else meta(TITLES[i // 4]) if i == 2 else b"\0")
        self.wfile.write(out.getvalue())
        # then the connection closes -> reader must reconnect


class Sink:
    def __init__(self): self.b = bytearray()
    def write(self, x): self.b += x


def test_reader_strips_metadata_reports_titles_and_reconnects():
    s = ThreadingHTTPServer(("127.0.0.1", 0), Up); threading.Thread(target=s.serve_forever, daemon=True).start()
    sink, got = Sink(), []
    r = IcyReader(f"http://127.0.0.1:{s.server_address[1]}/radio.mp3", sink, got.append, reconnect_s=0.1, log=lambda m: None)
    r.start(); time.sleep(1.0); r.stop.set(); s.shutdown()
    assert bytes(sink.b[:len(AUDIO)]) == AUDIO            # audio passes through byte-exact
    assert got[:3] == TITLES                               # each change once, in order, UTF-8 kept
    assert r.connects >= 2                                 # reconnected after upstream closed


class BrokenSink:
    """the decoder's stdin after ffmpeg died; with stop_first, shutdown asked the reader to stop just before."""

    def __init__(self, stop_first):
        self.stop_first, self.reader = stop_first, None

    def write(self, b):
        if self.stop_first:
            self.reader.stop.set()
        raise BrokenPipeError


def test_decoder_pipe_closing_is_logged_only_when_unexpected():
    s = ThreadingHTTPServer(("127.0.0.1", 0), Up); threading.Thread(target=s.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{s.server_address[1]}/radio.mp3"
    try:
        for stopping, want in ((False, ["[icy] decoder pipe closed; reader exiting"]), (True, [])):
            logs, sink = [], BrokenSink(stopping)
            r = IcyReader(url, sink, lambda t: None, reconnect_s=0.1, log=logs.append)
            sink.reader = r
            r.start(); r.join(3)
            assert not r.is_alive() and [m for m in logs if "pipe" in m] == want
    finally:
        s.shutdown()


def test_parse_title_variants():
    assert parse_title(b"StreamTitle='A - B';StreamUrl='';\0\0") == "A - B"
    assert parse_title("StreamTitle='Beyoncé - Ave';".encode("latin-1")) == "Beyoncé - Ave"
    assert parse_title(b"StreamUrl='x';") is None


@pytest.mark.skipif(not shutil.which("icecast2") or not shutil.which("ffmpeg"), reason="needs icecast2 + ffmpeg")
def test_set_title_updates_real_icecast():
    import pathlib, tempfile
    tmp_path = pathlib.Path(tempfile.mkdtemp(prefix="ice-", dir="/tmp")); os.chmod(tmp_path, 0o777)
    xml = open(os.path.join(os.path.dirname(__file__), "..", "icecast", "icecast.xml.tmpl")).read() \
        if os.path.exists(os.path.join(os.path.dirname(__file__), "..", "icecast", "icecast.xml.tmpl")) else None
    if xml is None:
        pytest.skip("icecast template not in this checkout")
    sk = socket.socket(); sk.bind(("127.0.0.1", 0)); port = sk.getsockname()[1]; sk.close()
    xml = xml.replace("${ICECAST_SOURCE_PASSWORD}", "pw").replace("${ICECAST_ADMIN_PASSWORD}", "adm") \
             .replace("<port>8000</port>", f"<port>{port}</port>").replace("/var/log/icecast2", str(tmp_path))
    cfg = tmp_path / "ice.xml"; cfg.write_text(xml); os.chmod(tmp_path, 0o777); os.chmod(cfg, 0o644)
    ice = subprocess.Popen(["su", "-s", "/bin/sh", "icecast2", "-c", f"exec icecast2 -c {cfg}"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) if os.geteuid() == 0 else \
          subprocess.Popen(["icecast2", "-c", str(cfg)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1)
    ff = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-re", "-f", "lavfi", "-i", "sine=f=440:r=44100", "-ac", "2",
                           "-c:a", "libmp3lame", "-b:a", "128k", "-content_type", "audio/mpeg", "-f", "mp3",
                           f"icecast://source:pw@127.0.0.1:{port}/carolsync.mp3"])
    try:
        time.sleep(2.5)
        assert set_title("127.0.0.1", port, "/carolsync.mp3", "source", "pw", "Chorale Noël - Troisième")
        title = None
        for _ in range(20):                      # Icecast publishes stats asynchronously
            st = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/status-json.xsl", timeout=3))["icestats"]["source"]
            title = st.get("title")
            if title:
                break
            time.sleep(0.1)
        assert title == "Chorale Noël - Troisième"
        assert not set_title("127.0.0.1", port, "/carolsync.mp3", "source", "wrong", "x")
    finally:
        ff.kill(); ice.kill()
        subprocess.run(["pkill", "-x", "icecast2"], check=False)
