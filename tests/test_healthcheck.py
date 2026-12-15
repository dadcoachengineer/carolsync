"""The Docker healthcheck: healthy on 200 and in setup mode, unhealthy otherwise."""
import io
import json
import os
import pathlib
import sys
import urllib.error

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
import healthcheck                                        # noqa: E402


class Ok:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def answers(code, body=b""):
    def opener(url, timeout):
        assert url == healthcheck.health_url() and timeout == 4
        if code == 200:
            return Ok()
        raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(body))
    return opener


def refused(url, timeout):
    raise urllib.error.URLError(ConnectionRefusedError())


def test_healthy_when_healthz_answers_200():
    assert healthcheck.check(opener=answers(200)) == 0


def test_setup_mode_counts_as_healthy():
    body = json.dumps({"ok": False, "setup": True, "app": "carolsync"}).encode()
    assert healthcheck.check(opener=answers(503, body)) == 0


def test_unhealthy_otherwise():
    assert healthcheck.check(opener=answers(503, json.dumps({"ok": False}).encode())) == 1
    assert healthcheck.check(opener=answers(503, b"not json")) == 1
    assert healthcheck.check(opener=answers(500, json.dumps({"setup": True}).encode())) == 1
    assert healthcheck.check(opener=refused) == 1


def test_compose_uses_it():
    compose = yaml.safe_load((pathlib.Path(__file__).parent.parent / "compose.yaml").read_text())
    assert compose["services"]["sidecar"]["healthcheck"]["test"] == ["CMD", "python", "healthcheck.py"]


def test_the_port_comes_from_config_then_env(tmp_path):
    cfg = tmp_path / "config.yaml"
    env = {"CONFIG": str(cfg)}
    assert healthcheck.health_url(env) == "http://127.0.0.1:8020/healthz"          # no config yet
    assert healthcheck.health_url(dict(env, CAROLSYNC_PORT="8030")) == "http://127.0.0.1:8030/healthz"
    assert healthcheck.health_url(dict(env, CAROLSYNC_PORT="nope")) == "http://127.0.0.1:8020/healthz"
    cfg.write_text("server:\n  host: 0.0.0.0\n")
    assert healthcheck.health_url(dict(env, CAROLSYNC_PORT="8030")) == "http://127.0.0.1:8030/healthz"
    cfg.write_text("server:\n  port: 8040\n")
    assert healthcheck.health_url(dict(env, CAROLSYNC_PORT="8030")) == "http://127.0.0.1:8040/healthz"
    cfg.write_text(": not yaml [")
    assert healthcheck.health_url(env) == "http://127.0.0.1:8020/healthz"
    cfg.write_text('server:\n  port: "8050"\n')                       # quoted, as config.py accepts it
    assert healthcheck.health_url(env) == "http://127.0.0.1:8050/healthz"
    cfg.write_bytes(b"server:\n  port: 8050  # \xff\n")                  # not UTF-8
    assert healthcheck.health_url(dict(env, CAROLSYNC_PORT="8030")) == "http://127.0.0.1:8030/healthz"
    cfg.write_text("- a list\n")
    assert healthcheck.health_url(env) == "http://127.0.0.1:8020/healthz"
