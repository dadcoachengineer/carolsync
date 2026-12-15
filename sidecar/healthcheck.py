"""
Docker healthcheck: exit 0 when CarolSync is healthy, 1 when not.

Healthy means /healthz answers 200, or answers 503 because CarolSync is waiting in setup mode
("setup": true): it is doing what it should until someone finishes the setup wizard. /healthz
itself still answers 503 then, so monitors don't call an unconfigured CarolSync healthy.
"""
import json
import sys
import urllib.error
import urllib.request

URL = "http://127.0.0.1:8020/healthz"   # the port must match server.port in config.yaml


def check(url=URL, opener=urllib.request.urlopen):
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
