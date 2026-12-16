"""sync slider backend: the running face_offset_ms vs config.yaml, validation, precedence, logging."""
import math
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
from sync_control import MAX_OFFSET_MS, SyncControl      # noqa: E402


def control(offset_ms=2000, delay_ms=2500, need_s=2.0):
    seen = []
    sync = {"face_offset": offset_ms / 1000.0, "delay_ms": delay_ms}
    c = SyncControl(sync, offset_ms, need_s, log=lambda m, level=None, **k: seen.append((level, m)))
    return c, sync, seen


def test_initial_state():
    c, _, seen = control()
    assert c.state() == {"face_offset_ms": 2000, "config_face_offset_ms": 2000, "source": "config", "delay_ms": 2500,
                         "separator_latency_ms": 2000, "budget_ok": True, "min_ms": 0, "max_ms": MAX_OFFSET_MS}
    assert seen == []


def test_web_change_applies_to_the_loops_dict_and_logs():
    c, sync, seen = control()
    st = c.from_web(2150)
    assert sync["face_offset"] == 2.15 and sync["delay_ms"] == 2500
    assert st["face_offset_ms"] == 2150 and st["config_face_offset_ms"] == 2000 and st["source"] == "web"
    assert seen == [(None, "[sync] face_offset_ms 2000 -> 2150 from the web UI (config.yaml says 2000; "
                           "a restart goes back to it)")]


def test_web_value_is_rounded():
    c, sync, _ = control()
    assert c.from_web(2149.6)["face_offset_ms"] == 2150 and sync["face_offset"] == 2.15


@pytest.mark.parametrize("bad", [True, "2000", None, [2000], math.nan, math.inf, -1, MAX_OFFSET_MS + 1])
def test_web_rejects(bad):
    c, sync, seen = control()
    with pytest.raises(ValueError):
        c.from_web(bad)
    assert sync["face_offset"] == 2.0 and c.state()["source"] == "config" and seen == []


def test_bounds_are_inclusive():
    c, _, _ = control()
    assert c.from_web(0)["face_offset_ms"] == 0
    assert c.from_web(MAX_OFFSET_MS)["face_offset_ms"] == MAX_OFFSET_MS


def test_low_budget_warns():
    c, _, seen = control(delay_ms=500, need_s=2.0)
    st = c.from_web(1000)
    assert st["budget_ok"] is False
    assert seen[-1][0] == "warning" and "below separator latency" in seen[-1][1]


def test_config_edit_of_the_offset_wins_over_the_web_value():
    c, sync, _ = control()
    c.from_web(2300)
    sync["face_offset"] = 2.2                                 # what apply_live does for the edit
    c.note_config({"sync": {"face_offset_ms": 2200}}, ["sync.face_offset_ms"])
    st = c.state()
    assert st["face_offset_ms"] == 2200 and st["config_face_offset_ms"] == 2200 and st["source"] == "config"


def test_config_edit_of_other_keys_keeps_the_web_value():
    c, sync, _ = control()
    c.from_web(2300)
    c.note_config({"sync": {"face_offset_ms": 2000}}, ["director.idle.after_s"])
    st = c.state()
    assert st["face_offset_ms"] == 2300 and st["config_face_offset_ms"] == 2000 and st["source"] == "web"


def test_setting_the_config_value_again_reads_as_config():
    c, _, _ = control()
    c.from_web(2300)
    assert c.from_web(2000)["source"] == "config"


# ---- Save: the running value into config.yaml ----

def test_save_writes_the_running_value_and_reads_as_config():
    c, _, seen = control()
    c.from_web(2300)
    written = []
    st = c.save(written.append)
    assert written == [2300]
    assert st["face_offset_ms"] == 2300 and st["config_face_offset_ms"] == 2300 and st["source"] == "config"
    assert seen[-1] == (None, "[sync] face_offset_ms 2300 saved to config.yaml; a restart keeps it")


def test_a_failed_save_changes_nothing():
    c, _, seen = control()
    c.from_web(2300)

    def refuse(ms):
        raise ValueError("not saved")
    with pytest.raises(ValueError):
        c.save(refuse)
    st = c.state()
    assert st["config_face_offset_ms"] == 2000 and st["source"] == "web" and "saved" not in seen[-1][1]
    assert not c.own_save({"sync": {"face_offset_ms": 2300}}, ["sync.face_offset_ms"])


def reload(c, sync, file_ms):
    """what the watcher does when config.yaml's offset changes to file_ms."""
    import sidecar
    sidecar.apply_config({"sync": {"face_offset_ms": file_ms}}, ["sync.face_offset_ms"], None, None, sync, 2.0, c)


def test_the_reload_a_save_causes_keeps_a_nudge_made_meanwhile():
    c, sync, _ = control()
    c.from_web(2300)
    c.save(lambda ms: None)
    c.from_web(2310)                                          # a nudge before the watcher sees the file
    reload(c, sync, 2300)
    st = c.state()
    assert sync["face_offset"] == 2.31
    assert st["face_offset_ms"] == 2310 and st["config_face_offset_ms"] == 2300 and st["source"] == "web"


def test_the_reload_a_save_causes_reports_no_offset_applied():
    import sidecar
    c, sync, _ = control()
    c.from_web(2300)
    c.save(lambda ms: None)
    assert sidecar.apply_config({"sync": {"face_offset_ms": 2300}}, ["sync.face_offset_ms"],
                                None, None, sync, 2.0, c) == []
    assert sidecar.apply_config({"sync": {"face_offset_ms": 2400}}, ["sync.face_offset_ms"],
                                None, None, sync, 2.0, c) == ["sync.face_offset_ms"]


def test_after_that_reload_a_file_edit_wins_again():
    c, sync, _ = control()
    c.from_web(2300)
    c.save(lambda ms: None)
    reload(c, sync, 2300)
    assert not c.own_save({"sync": {"face_offset_ms": 2300}}, ["sync.face_offset_ms"])
    c.from_web(2310)
    reload(c, sync, 2300)                                     # a hand edit back to the saved value
    assert sync["face_offset"] == 2.3 and c.state()["source"] == "config"


def test_a_different_value_in_the_file_wins_over_a_save():
    c, sync, _ = control()
    c.from_web(2300)
    c.save(lambda ms: None)
    reload(c, sync, 2450)                                     # edited by hand before the watcher saw the save
    st = c.state()
    assert sync["face_offset"] == 2.45 and st["config_face_offset_ms"] == 2450 and st["source"] == "config"
