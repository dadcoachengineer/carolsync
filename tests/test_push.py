"""The Icecast push supervisor (issue #79): a dead ffmpeg is noticed by check() and respawned without
blocking, and a 403 (mount still held) is reported in one plain line, not as an error, unless it lasts."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
import push as pushmod
from push import Push, BUSY_GRACE_S


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class Stdin:
    def __init__(self, proc):
        self.proc, self.data = proc, []

    def write(self, b):
        if self.proc.rc is not None:
            raise BrokenPipeError
        self.data.append(b)


class FakeProc:
    def __init__(self):
        self.rc = None
        self.stdin = Stdin(self)

    def poll(self):
        return self.rc

    def kill(self):
        if self.rc is None:
            self.rc = -9


class World:
    """start() hands out FakeProcs; refuse() makes the newest one print Icecast's 403 lines and exit."""
    def __init__(self):
        self.procs, self.hooks, self.logs, self.respawns = [], [], [], 0
        self.clock = Clock()

    def start(self, on_line):
        p = FakeProc()
        self.procs.append(p); self.hooks.append(on_line)
        return p

    def log(self, m, level=None):
        self.logs.append((level, m))

    def push(self):
        return Push(self.start, "/carolsync.mp3", self.log, count=self.count, clock=self.clock)

    def count(self):
        self.respawns += 1

    def refuse(self):
        shown = [line for line in (
            "[http @ 0x1] HTTP error 403 Forbidden",
            "[out#0/mp3 @ 0x2] Error opening output icecast://source:********@h:8000/carolsync.mp3: "
            "Server returned 403 Forbidden (access denied)",
            "Error opening output file icecast://source:********@h:8000/carolsync.mp3.",
            "Error opening output files: Server returned 403 Forbidden (access denied)") if not self.hooks[-1](line)]
        self.procs[-1].rc = 8
        return shown


def test_frames_go_to_ffmpeg():
    w = World(); p = w.push()
    assert p.write(b"abc") and w.procs[0].stdin.data == [b"abc"]


def test_a_dead_push_is_noticed_by_check_and_respawned_after_a_second():
    w = World(); p = w.push()
    w.procs[0].rc = 1
    p.check()
    assert p.proc is None and not p.write(b"x")                  # frames are dropped, the loop goes on
    assert w.logs == [("warning", "[run] icecast push closed (exited, ffmpeg rc=1); respawning push")]
    w.clock.t += 0.5; p.check()
    assert len(w.procs) == 1
    w.clock.t += 0.5; p.check()
    assert len(w.procs) == 2 and w.respawns == 1 and p.write(b"y")


def test_a_broken_pipe_on_write_respawns_too():
    w = World(); p = w.push()
    w.procs[0].rc = 0
    assert not p.write(b"x")
    assert "BrokenPipeError" in w.logs[0][1]
    w.clock.t += 1; p.check()
    assert len(w.procs) == 2


def test_403_after_a_restart_is_one_info_line_and_ffmpegs_lines_are_held_back():
    w = World(); p = w.push()
    assert w.refuse() == []                                      # none of ffmpeg's four lines shown
    p.check()
    assert w.logs == [("info", "[run] Icecast still holds /carolsync.mp3 from the last run; retrying")]
    w.clock.t += 1; p.check()                                    # second try: still held
    w.refuse(); p.check()
    w.clock.t += 1; p.check()                                    # third try: Icecast has let go
    assert len(w.procs) == 3 and w.procs[-1].rc is None
    w.clock.t += pushmod.SETTLED_S; p.check()
    assert w.logs == [("info", "[run] Icecast still holds /carolsync.mp3 from the last run; retrying"),
                      (None, "[run] streaming to /carolsync.mp3")]


def test_a_403_that_lasts_is_one_error_and_retries_back_off():
    w = World(); p = w.push()
    starts = []
    while w.clock.t < 100 + BUSY_GRACE_S + 60:
        if p.proc is not None and p.proc.rc is None:
            starts.append(w.clock.t); w.refuse()
        p.check(); w.clock.t += 0.5
    errors = [m for lvl, m in w.logs if lvl == "error"]
    assert len(errors) == 1 and "another source is using that mount" in errors[0]
    assert [lvl for lvl, _ in w.logs] == ["info", "error"]
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert gaps[0] <= 1.5 and max(gaps) <= pushmod.BUSY_RETRY_MAX_S + 0.5 and gaps[-1] >= 8


def test_other_ffmpeg_lines_still_show():
    w = World(); w.push()
    assert w.hooks[0]("[mp3 @ 0x3] something else went wrong") is False
    assert w.hooks[0]("Error opening output files: Connection refused") is False   # not a 403


def test_a_wrong_password_is_not_mistaken_for_a_held_mount():
    w = World(); p = w.push()
    assert w.hooks[0]("Server returned 401 Unauthorized (authorization failed)") is False
    w.procs[0].rc = 8; p.check()
    assert w.logs[0][0] == "warning"
