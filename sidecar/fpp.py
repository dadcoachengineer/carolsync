"""
FPP pixel-overlay client (v3). Verified against FPP 10.5:

  list     GET  /api/overlays/models                       -> [{Name, StartChannel, ChannelCount, ...}]
  enable   PUT  /api/overlays/model/<name>/state  {"State":1}
  disable  PUT  /api/overlays/model/<name>/state  {"State":0}
  bulk set PUT  /api/overlays/model/<name>/data   raw RGB bytes, application/octet-stream -> 200
  clear    GET  /api/overlays/model/<name>/clear

POST /data is 404 and a JSON body to /data is 400/500, so raw PUT is the only bulk path.
The client never creates or resizes overlays: that is a live FPP config change for a human.
"""
import collections
import concurrent.futures
import http.client
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def _model(name, what):
    """the API path for one overlay model, its name percent-encoded: FPP allows spaces in names, and
    http.client refuses a space in a path (#69)."""
    return f"overlays/model/{urllib.parse.quote(name, safe='')}/{what}"


def _req(method, url, body=None, timeout=4):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, resp.read().decode(errors="ignore")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="ignore")
    except Exception as e:  # network down, timeout
        return 0, str(e)


def _put_raw(url, data, timeout=2):
    r = urllib.request.Request(url, data=data, method="PUT",
                               headers={"Content-Type": "application/octet-stream"})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0


class _KeepAlive:
    """one persistent HTTP/1.1 connection (per tree): no TCP + HTTP setup on every 20 ms frame."""

    def __init__(self, host, timeout=2):
        h, _, port = host.partition(":")
        self.h, self.port, self.timeout = h, int(port or 80), timeout
        self.c = None

    def put(self, path, body):
        for attempt in (0, 1):                       # one transparent reconnect
            try:
                if self.c is None:
                    self.c = http.client.HTTPConnection(self.h, self.port, timeout=self.timeout)
                self.c.request("PUT", path, body=body, headers={"Content-Type": "application/octet-stream",
                                                                  "Connection": "keep-alive"})
                r = self.c.getresponse(); r.read()
                if (r.getheader("Connection") or "").lower() == "close":
                    self.c.close(); self.c = None
                return r.status
            except Exception:
                try:
                    self.c.close()
                except Exception:
                    pass
                self.c = None
        return 0


class FPPClient:
    def __init__(self, host, names, log=None):
        self.host = host
        self.base = f"http://{host}/api"
        self.names = list(names)
        self.size = {}          # overlay name -> channel count FPP actually has
        self.last = {}          # name -> last bytes written (skip identical frames)
        self.errors = 0
        self.log = log or (lambda m: sys.stderr.write(m + "\n"))
        self.conns = {n: _KeepAlive(host) for n in self.names}
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(self.names)))
        self.lat = collections.deque(maxlen=500)          # ms per write round (all trees)

    def ensure(self, want=None):
        """verify overlays exist, learn their real sizes, enable them.
        want: {name: channel_count this rig renders}; mismatches are logged, not fatal."""
        code, raw = _req("GET", f"{self.base}/overlays/models")
        if code != 200:
            raise RuntimeError(f"FPP overlay list failed ({code}): {raw[:200]}")
        have = {m.get("Name"): m for m in json.loads(raw)}
        missing = [n for n in self.names if n not in have]
        if missing:
            raise RuntimeError(f"overlays not in FPP: {missing}. Create them (Pixel Overlay Models, "
                               f"Type Channel) with start/count from config.yaml, then relaunch.")
        for n in self.names:
            self.size[n] = int(have[n].get("ChannelCount") or 0)
            w = (want or {}).get(n)
            if w and self.size[n] and w != self.size[n]:
                self.log(f"[fpp] {n}: FPP has {self.size[n]} ch, rig renders {w}; "
                         f"writing the first {min(w, self.size[n])}")
            _req("PUT", f"{self.base}/{_model(n, 'state')}", {"State": 1})
        return dict(self.size)

    def write_all(self, bufs):
        """write every tree in parallel over its own keep-alive connection; returns when all are done."""
        t0 = time.perf_counter()
        futs = [self.pool.submit(self.write, n, b) for n, b in bufs.items()]
        for f in futs:
            try:
                f.result(timeout=1.0)
            except Exception:
                self.errors += 1
        self.lat.append((time.perf_counter() - t0) * 1000)

    def latency(self):
        if not self.lat:
            return 0.0, 0.0
        a = sorted(self.lat)
        return a[len(a) // 2], a[int(len(a) * 0.95) - 1 if len(a) > 1 else 0]

    def write(self, name, buf):
        n = self.size.get(name) or len(buf)
        b = buf[:n] if len(buf) >= n else buf + bytes(n - len(buf))
        if self.last.get(name) == b:
            return 200
        code = self.conns[name].put(f"/api/{_model(name, 'data')}", b)
        if code == 200:
            self.last[name] = b
        else:
            self.errors += 1
            if self.errors in (1, 10, 100) or self.errors % 1000 == 0:
                self.log(f"[fpp] write {name} -> {code} (errors so far: {self.errors})")
        return code

    def status(self):
        """(playing, playlist name) from fppd, or (None, None) if FPP did not answer."""
        code, raw = _req("GET", f"{self.base}/fppd/status", timeout=2)
        if code != 200:
            return None, None
        try:
            d = json.loads(raw)
        except ValueError:
            return None, None
        pl = (d.get("current_playlist") or {}).get("playlist") or ""
        return d.get("status_name") == "playing", pl

    def set_enabled(self, on):
        """enable overlays, or clear + disable them so the sequence owns the channels again."""
        for n in self.names:
            if not on:
                _req("GET", f"{self.base}/{_model(n, 'clear')}")
            _req("PUT", f"{self.base}/{_model(n, 'state')}", {"State": 1 if on else 0})
        self.last.clear()

    def teardown(self):
        for n in self.names:
            _req("GET", f"{self.base}/{_model(n, 'clear')}")
            _req("PUT", f"{self.base}/{_model(n, 'state')}", {"State": 0})
