"""
ICY (Shoutcast/Icecast in-band) metadata: read it from upstream, write it to our mount.

IcyReader  pulls the upstream with `Icy-MetaData: 1`, strips the metadata blocks, writes clean audio
           bytes to a sink (ffmpeg's stdin) and calls on_title(str) when StreamTitle changes. Because
           the title arrives at its byte position in the stream, the caller can tag it with the audio
           frame being decoded at that moment and republish it exactly when that frame goes out.
           Reconnects with backoff, like ffmpeg's -reconnect did.

set_title  Icecast 2.4 admin metadata update for an MP3 mount (source credentials are accepted).

decode_title  undo XML character escapes in a title. Icecast 2.4's status-json.xsl returns
           characters outside Latin-1 as numeric entities (Noël is fine, &#339; is "oe"), and some
           stations put escapes in StreamTitle itself. Use it on any title read from Icecast before
           showing it.
"""
import base64
import re
import sys
import threading
import time
import urllib.parse
import urllib.request

from version import __version__

_TITLE = re.compile(rb"StreamTitle='(.*?)';", re.S)
_ENTITY = re.compile(r"&(#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|amp|lt|gt|quot|apos);")
_NAMED = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'"}


def decode_title(t):
    """numeric entities and the five XML named ones, each with its semicolon. Not html.unescape:
    that also expands HTML legacy names without a semicolon ("Tom &notes" -> "Tom \u00acotes")."""
    if not t or "&" not in t:
        return t

    def one(m):
        e = m.group(1)
        if e[0] != "#":
            return _NAMED[e]
        cp = int(e[2:], 16) if e[1] in "xX" else int(e[1:])
        if cp == 0 or cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
            return m.group(0)                     # not a character: leave the text alone
        return chr(cp)
    return _ENTITY.sub(one, t)


def parse_title(block):
    m = _TITLE.search(block)
    if not m:
        return None
    raw = m.group(1)
    for enc in ("utf-8", "latin-1"):
        try:
            return raw.decode(enc).strip()
        except UnicodeDecodeError:
            continue
    return None


class IcyReader(threading.Thread):
    def __init__(self, url, sink, on_title, reconnect_s=3, log=None, ua=f"CarolSync/{__version__}"):
        super().__init__(daemon=True)
        self.url, self.sink, self.on_title = url, sink, on_title
        self.reconnect_s, self.ua = reconnect_s, ua
        self.log = log or (lambda m: sys.stderr.write(m + "\n"))
        self.stop = threading.Event()
        self.title = None
        self.connects = 0

    def run(self):
        while not self.stop.is_set():
            try:
                self._session()
            except BrokenPipeError:
                if not self.stop.is_set():                # at shutdown the decoder is killed on purpose
                    self.log("[icy] decoder pipe closed; reader exiting")
                return
            except Exception as e:
                self.log(f"[icy] upstream error: {type(e).__name__}: {e}; retry in {self.reconnect_s}s")
            self.stop.wait(self.reconnect_s)

    def _session(self):
        req = urllib.request.Request(self.url, headers={"Icy-MetaData": "1", "User-Agent": self.ua})
        with urllib.request.urlopen(req, timeout=15) as r:
            self.connects += 1
            metaint = int(r.headers.get("icy-metaint") or 0)
            self.log(f"[icy] connected (metaint={metaint or 'none'})")
            if not metaint:                       # no in-band metadata: plain pass-through
                while not self.stop.is_set():
                    b = r.read(4096)
                    if not b:
                        return
                    self.sink.write(b)
            while not self.stop.is_set():
                audio, full = self._read_exact(r, metaint)
                if audio:
                    self.sink.write(audio)            # flush a partial tail too (disconnect mid-block)
                if not full:
                    return
                n = r.read(1)
                if not n:
                    return
                ln = n[0] * 16
                if ln:
                    block, full = self._read_exact(r, ln)
                    if not full:
                        return
                    t = parse_title(block)
                    if t is not None and t != self.title:
                        self.title = t
                        try:
                            self.on_title(t)
                        except Exception as e:
                            self.log(f"[icy] on_title: {e}")

    @staticmethod
    def _read_exact(r, n):
        """-> (bytes read, True if all n arrived)"""
        buf = bytearray()
        while len(buf) < n:
            b = r.read(n - len(buf))
            if not b:
                return bytes(buf), False
            buf += b
        return bytes(buf), True


def set_title(host, port, mount, user, password, title, timeout=4):
    q = urllib.parse.urlencode({"mount": mount, "mode": "updinfo", "song": title, "charset": "UTF-8"})
    req = urllib.request.Request(f"http://{host}:{port}/admin/metadata?{q}")
    tok = base64.b64encode(f"{user}:{password}".encode()).decode()
    req.add_header("Authorization", f"Basic {tok}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode(errors="ignore")
            return resp.status == 200 and "Metadata update successful" in body
    except Exception:
        return False
