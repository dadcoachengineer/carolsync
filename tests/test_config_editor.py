"""config editor: masked read, checks with live/restart split, guarded atomic save, and the HTTP API."""
import json
import os
import stat
import sys

import pytest
from fastapi.testclient import TestClient

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "sidecar"))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
from config_editor import MAX_BYTES, SECRET_MASK, ConfigEditor, EditorError, digest   # noqa: E402
from server import make_app                                                          # noqa: E402

PASSWORD = "s3cret-icecast-pass"
TEXT = f"""# synthetic test config
upstream:
  url: "https://radio.example.com/stream.mp3"   # the station
republish:
  source_pass: "{PASSWORD}"   # test only
sync:
  face_offset_ms: 2000        # calibrated by eye
  delay_ms: 2500
faces:
  maps: face_maps.json
fpp:
  host: fpp.example
  overlays:
    - name: CS_Prop1
gate:
  playlists: [CarolSync]
"""


def demo_face():
    from import_xlights import convert
    return convert(os.path.join(HERE, "fixtures", "demo_layout.xml"), {"Demo Ornament": "X"})["X"]


@pytest.fixture
def setup(tmp_path):
    (tmp_path / "face_maps.json").write_text(json.dumps({"CS_Prop1": demo_face()}))
    path = tmp_path / "config.yaml"
    path.write_text(TEXT)
    seen = []
    ed = ConfigEditor(str(path), env={}, log=lambda m, **k: seen.append(m))
    return ed, path, seen


def edit(text, old, new):
    assert text.count(old) == 1, old
    return text.replace(old, new)


# ---- read ----

def test_read_masks_the_password(setup):
    ed, path, _ = setup
    r = ed.read()
    assert PASSWORD not in json.dumps(r)
    assert f"source_pass: {SECRET_MASK}" in r["text"] and r["masked"] is True
    assert "# calibrated by eye" in r["text"]                          # the file's own text
    assert r["hash"] == digest(TEXT) and r["writable"] is True and r["readonly_reason"] is None
    assert r["max_bytes"] == MAX_BYTES


def test_read_without_a_password(setup):
    ed, path, _ = setup
    path.write_text(edit(TEXT, f'  source_pass: "{PASSWORD}"   # test only\n', ""))
    r = ed.read()
    assert r["masked"] is False and r["text"] == path.read_text()


def test_read_refuses_a_password_it_cannot_hide(setup):
    ed, path, _ = setup
    path.write_text(edit(TEXT, f'source_pass: "{PASSWORD}"   # test only', f"source_pass: |\n    {PASSWORD}"))
    with pytest.raises(EditorError) as e:
        ed.read()
    assert e.value.status == 409 and "ICECAST_SOURCE_PASSWORD" in str(e.value) and PASSWORD not in str(e.value)


# ---- check ----

def test_check_unchanged(setup):
    ed, _, _ = setup
    r = ed.check(ed.read()["text"])
    notes = r.pop("notes")
    assert r == {"ok": True, "errors": [], "warnings": [], "live": [], "restart": [], "unchanged": True}
    assert notes == [f"faces.maps: face_maps.json not found here; checked {os.path.dirname(ed.path)}"
                     "/face_maps.json instead"]                         # as check.py says it


def test_check_splits_live_and_restart(setup):
    ed, _, _ = setup
    text = edit(edit(ed.read()["text"], "face_offset_ms: 2000", "face_offset_ms: 2150"),
                "delay_ms: 2500", "delay_ms: 3000")
    r = ed.check(text)
    assert r["ok"] and r["live"] == ["sync.face_offset_ms"] and r["restart"] == ["sync.delay_ms"]
    assert r["unchanged"] is False


def test_check_compares_with_the_running_config(setup):
    ed, path, _ = setup
    running = ed._base(TEXT)
    running["sync"]["face_offset_ms"] = 1900                         # a live edit the file no longer shows
    ed.running = lambda: running
    assert ed.check(ed.read()["text"])["live"] == ["sync.face_offset_ms"]


def test_check_reports_errors_and_warnings(setup):
    ed, _, _ = setup
    text = edit(ed.read()["text"], "  delay_ms: 2500", "  delay_ms: -1\n  dealy_ms: 5")
    r = ed.check(text)
    assert not r["ok"] and r["live"] == [] and r["restart"] == []
    assert any(e.startswith("sync.delay_ms:") for e in r["errors"])
    assert any("sync.dealy_ms: unknown key" in w for w in r["warnings"])


def test_unknown_keys_are_neither_live_nor_restart(setup):
    ed, _, _ = setup
    text = edit(ed.read()["text"], "  delay_ms: 2500", "  delay_ms: 2500\n  dealy_ms: 1\nextra:\n  thing: 2")
    r = ed.check(text)
    assert r["ok"] and r["live"] == [] and r["restart"] == []
    assert sorted(w.split(":")[0] for w in r["warnings"]) == ["extra", "sync.dealy_ms"]


def test_check_yaml_syntax_error_names_the_line(setup):
    ed, _, _ = setup
    r = ed.check("sync: [\n")
    assert not r["ok"] and "YAML syntax error at line 2" in r["errors"][0]


def test_check_never_echoes_the_password(setup):
    ed, _, _ = setup
    text = edit(ed.read()["text"], 'url: "https://radio.example.com/stream.mp3"', f'url: "ftp://{PASSWORD}"')
    r = ed.check(text)
    assert not r["ok"] and "ftp://********" in r["errors"][0]
    assert PASSWORD not in json.dumps(r)


def test_check_size_limit(setup):
    ed, _, _ = setup
    with pytest.raises(EditorError) as e:
        ed.check("#" * (MAX_BYTES + 1))
    assert e.value.status == 413


# ---- save ----

def test_save_writes_keeps_comments_password_and_a_backup(setup):
    ed, path, seen = setup
    os.chmod(path, 0o600)
    r0 = ed.read()
    text = edit(r0["text"], "face_offset_ms: 2000", "face_offset_ms: 2150")
    r = ed.save(text, r0["hash"])
    assert r["saved"] is True and r["ok"] and r["live"] == ["sync.face_offset_ms"]
    disk = path.read_text()
    assert disk == edit(TEXT, "face_offset_ms: 2000", "face_offset_ms: 2150")    # password restored, comments kept
    assert (path.parent / "config.yaml.bak").read_text() == TEXT
    assert r["hash"] == digest(disk) and stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert seen == [f"[config] saved from the web UI: config.yaml ({len(disk.encode())} bytes; previous kept as "
                    "config.yaml.bak)"]
    assert not [f for f in os.listdir(path.parent) if f.endswith(".tmp")]


def test_save_a_new_password(setup):
    ed, path, _ = setup
    r0 = ed.read()
    text = edit(r0["text"], f"source_pass: {SECRET_MASK}", 'source_pass: "another-secret-value"')
    assert ed.save(text, r0["hash"])["saved"]
    assert 'source_pass: "another-secret-value"' in path.read_text() and PASSWORD not in path.read_text()


MASKED = f"source_pass: {SECRET_MASK}"


@pytest.mark.parametrize("masked_line", [
    MASKED,                                                    # hint comment deleted
    MASKED + "  # my note",                                     # hint comment replaced
    MASKED + "  # hidden by the web UI; leave this line as is to keep the current value  ",  # trailing spaces
    "source_pass: '********'",
    "source_pass: ********",
])
def test_save_restores_the_password_however_the_comment_was_edited(setup, masked_line):
    """only the mask has to survive: a deleted or edited hint comment must not save ******** as the password."""
    ed, path, _ = setup
    r0 = ed.read()
    line = next(l for l in r0["text"].splitlines() if l.strip().startswith("source_pass:"))
    text = edit(r0["text"], line, "  " + masked_line)
    text = edit(text, "face_offset_ms: 2000", "face_offset_ms: 2150")
    r = ed.save(text, r0["hash"])
    assert r["saved"] is True
    disk = path.read_text()
    assert f'source_pass: "{PASSWORD}"' in disk and "********" not in disk


def test_save_refuses_the_mask_when_there_is_no_password_to_restore(setup):
    ed, path, _ = setup
    no_pw = "\n".join(l for l in TEXT.splitlines() if "source_pass" not in l) + "\n"
    path.write_text(no_pw)
    r0 = ed.read()
    text = edit(r0["text"], "republish:\n", f"republish:\n  {MASKED}\n")
    r = ed.save(text, r0["hash"])
    assert r["saved"] is False and any("still the editor's mask" in e for e in r["errors"])
    assert path.read_text() == no_pw


def test_read_refuses_a_commented_out_password(setup):
    ed, path, _ = setup
    path.write_text(TEXT.replace("republish:\n", "republish:\n  # source_pass: an-old-password-value\n"))
    with pytest.raises(EditorError) as e:
        ed.read()
    assert e.value.status == 409 and "commented-out source_pass" in str(e.value)


def test_read_refuses_a_password_set_through_an_anchor(setup):
    ed, path, _ = setup
    text = TEXT.replace(f'source_pass: "{PASSWORD}"', "source_pass: *pw").replace(
        "republish:\n", f"x_note: &pw {PASSWORD}\nrepublish:\n")
    path.write_text(text)
    with pytest.raises(EditorError) as e:
        ed.read()
    assert e.value.status == 409


@pytest.mark.parametrize("call", ["check", "save"])
def test_yaml_aliases_are_refused_without_expanding_them(setup, call):
    """nested aliases expand exponentially on load: refused from the event stream, before any load."""
    import time
    ed, path, _ = setup
    bomb = "a: &a [x, x, x, x, x, x, x, x, x]\n" + "".join(
        f"{chr(98 + i)}: &{chr(98 + i)} [{', '.join(['*' + chr(97 + i)] * 9)}]\n" for i in range(9))
    t = time.monotonic()
    with pytest.raises(EditorError) as e:
        ed.check(bomb) if call == "check" else ed.save(bomb, digest(TEXT))
    assert e.value.status == 422 and "anchors and aliases" in str(e.value)
    assert time.monotonic() - t < 1.0 and path.read_text() == TEXT


def test_backup_keeps_the_config_file_permissions(setup):
    ed, path, _ = setup
    os.chmod(path, 0o600)
    (path.parent / "config.yaml.bak").write_text("old")
    os.chmod(path.parent / "config.yaml.bak", 0o644)          # an older, looser backup
    r0 = ed.read()
    assert ed.save(edit(r0["text"], "face_offset_ms: 2000", "face_offset_ms: 2150"), r0["hash"])["saved"]
    assert stat.S_IMODE(os.stat(path.parent / "config.yaml.bak").st_mode) == 0o600


def test_save_refuses_a_config_the_sidecar_would_not_load(setup):
    """no source_pass and no ICECAST_SOURCE_PASSWORD: config.load refuses it, so the editor must too."""
    ed, path, _ = setup
    r0 = ed.read()
    line = next(l for l in r0["text"].splitlines() if l.strip().startswith("source_pass:"))
    no_pw = edit(r0["text"], "republish:\n" + line + "\n", "")              # the whole section goes
    r = ed.save(no_pw, r0["hash"])
    assert r["saved"] is False and any(e.startswith("republish.source_pass: no Icecast source password")
                                       for e in r["errors"])
    assert path.read_text() == TEXT
    ed.env = {"ICECAST_SOURCE_PASSWORD": "from-the-environment"}
    assert ed.save(no_pw, r0["hash"])["saved"] is True


def test_save_refuses_errors(setup):
    ed, path, _ = setup
    r0 = ed.read()
    r = ed.save(edit(r0["text"], "face_offset_ms: 2000", "face_offset_ms: soon"), r0["hash"])
    assert r["saved"] is False and not r["ok"] and r["errors"]
    assert path.read_text() == TEXT and not (path.parent / "config.yaml.bak").exists()


def test_save_conflict_when_the_file_changed(setup):
    ed, path, _ = setup
    r0 = ed.read()
    path.write_text(edit(TEXT, "delay_ms: 2500", "delay_ms: 2600"))          # edited on disk meanwhile
    with pytest.raises(EditorError) as e:
        ed.save(edit(r0["text"], "face_offset_ms: 2000", "face_offset_ms: 2150"), r0["hash"])
    assert e.value.status == 409 and "changed on disk" in str(e.value)
    assert "delay_ms: 2600" in path.read_text()


def test_save_unchanged_is_a_no_op(setup):
    ed, path, seen = setup
    r0 = ed.read()
    r = ed.save(r0["text"], r0["hash"])
    assert r["saved"] is False and r["ok"] and r["unchanged"] and seen == []
    assert not (path.parent / "config.yaml.bak").exists()


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores permissions")
def test_read_only_folder(setup):
    ed, path, _ = setup
    os.chmod(path.parent, 0o555)
    try:
        r = ed.read()
        assert r["writable"] is False and "can't write its config folder" in r["readonly_reason"]
        with pytest.raises(EditorError) as e:
            ed.save(edit(r["text"], "face_offset_ms: 2000", "face_offset_ms: 2150"), r["hash"])
        assert e.value.status == 403
    finally:
        os.chmod(path.parent, 0o755)
    assert path.read_text() == TEXT


# ---- HTTP ----

def client(ed, token=None, base="http://127.0.0.1:8020"):
    return TestClient(make_app(lambda: {}, token=token, editor=ed), base_url=base)


def test_api_round_trip(setup):
    ed, path, _ = setup
    c = client(ed)
    r0 = c.get("/api/config").json()
    text = edit(r0["text"], "face_offset_ms: 2000", "face_offset_ms: 2150")
    chk = c.post("/api/config/check", json={"text": text})
    assert chk.status_code == 200 and chk.json()["live"] == ["sync.face_offset_ms"]
    r = c.put("/api/config", json={"text": text, "base": r0["hash"]})
    assert r.status_code == 200 and r.json()["saved"] is True
    assert "face_offset_ms: 2150" in path.read_text()
    again = c.put("/api/config", json={"text": text, "base": r0["hash"]})
    assert again.status_code == 409
    for resp in (r0, chk.json(), r.json(), again.json()):
        assert PASSWORD not in json.dumps(resp)


def test_api_errors_are_422(setup):
    ed, path, _ = setup
    c = client(ed)
    r0 = c.get("/api/config").json()
    r = c.put("/api/config", json={"text": "sync: [\n", "base": r0["hash"]})
    assert r.status_code == 422 and r.json()["saved"] is False and path.read_text() == TEXT


@pytest.mark.parametrize("kwargs, code", [
    ({"json": {"text": 5}}, 400),
    ({"json": {"txt": "x"}}, 400),
    ({"json": {"text": "x"}}, 400),                                        # PUT without base
    ({"content": b"{", "headers": {"Content-Type": "application/json"}}, 400),
    ({"content": b"text=x", "headers": {"Content-Type": "application/x-www-form-urlencoded"}}, 415),
    ({"json": {"text": "#" * (MAX_BYTES + 1), "base": "x"}}, 413),
])
def test_api_rejects(setup, kwargs, code):
    ed, path, _ = setup
    assert client(ed).put("/api/config", **kwargs).status_code == code
    assert path.read_text() == TEXT


def test_api_needs_the_token(setup):
    ed, path, _ = setup
    c = client(ed, token="editor-test-token-0123456789", base="http://cs.lan:8020")
    assert c.get("/api/config").status_code == 401
    assert c.post("/api/config/check", json={"text": "x"}).status_code == 401
    r0 = ed.read()
    assert c.put("/api/config", json={"text": r0["text"], "base": r0["hash"]}).status_code == 401


def test_api_absent_without_an_editor():
    assert TestClient(make_app(lambda: {}), base_url="http://127.0.0.1:8020").get("/api/config").status_code == 404


def test_a_saved_edit_reaches_the_hot_reload_watcher(setup):
    """the editor's atomic rename is a new file for the watcher, which then applies the live keys."""
    import config as cfgmod
    from reload import ConfigWatcher, signature
    ed, path, _ = setup
    path.write_text(edit(TEXT, "maps: face_maps.json", f"maps: {path.parent / 'face_maps.json'}"))
    running = cfgmod.load(str(path), env={"ICECAST_SOURCE_PASSWORD": "x"}).cfg
    applied, logs = [], []
    w = ConfigWatcher(str(path), running, apply=lambda new, paths: applied.append(paths),
                      log=lambda m, **k: logs.append(m), settle_s=0, env={"ICECAST_SOURCE_PASSWORD": "x"},
                      sig=signature(str(path)))
    ed.running = lambda: w.running
    r0 = ed.read()
    text = edit(r0["text"], "face_offset_ms: 2000", "face_offset_ms: 2150")
    assert ed.check(text)["live"] == ["sync.face_offset_ms"]
    assert ed.save(text, r0["hash"])["saved"]
    assert w.poll() is True
    assert applied == [["sync.face_offset_ms"]] and w.running["sync"]["face_offset_ms"] == 2150
    assert ed.check(text)["unchanged"] and ed.check(text)["live"] == []
