"""
Docker healthcheck: exit 0 when CarolSync is healthy, 1 when not.

Healthy means /healthz answers 200, or answers 503 because CarolSync is waiting in setup mode
("setup": true): it is doing what it should until someone finishes the setup wizard. /healthz
itself still answers 503 then, so monitors don't call an unconfigured CarolSync healthy.
"""
import json
import os
import sys
import urllib.error
import urllib.request

import yaml


def health_url(env=os.environ):
    """/healthz on the port CarolSync listens on: server.port in config.yaml, else CAROLSYNC_PORT
    from .env, else 8020 (config.py's order; issue #48). Kept to yaml so the check starts fast."""
    port = None
    try:
        with open(env.get("CONFIG", "/config/config.yaml")) as fh:
            server = (yaml.safe_load(fh) or {}).get("server") or {}
        port = server.get("port") if isinstance(server, dict) else None
    except (OSError, ValueError, yaml.YAMLError, AttributeError):    # ValueError: not UTF-8
        pass
    port = _port(port) or _port(env.get("CAROLSYNC_PORT")) or 8020
    return f"http://127.0.0.1:{port}/healthz"


def _port(v):
    """v as a port number (an int, or digits as config.py accepts "8020"), or None."""
    if isinstance(v, bool):
        return None
    text = str(v).strip() if isinstance(v, (int, str)) else ""
    return int(text) if text.isascii() and text.isdecimal() and 1 <= int(text) <= 65535 else None


def check(url=None, opener=urllib.request.urlopen):
    url = url or health_url()
    try:
        with opener(url, timeout=4):
            return 0
    except urllib.error.HTTPError as e:
        try:
            return 0 if e.code == 503 and json.load(e).get("setup") is True else 1
        except (ValueError, AttributeError):
            return 1
    except OSError:
        return 1


if __name__ == "__main__":
    sys.exit(check())
