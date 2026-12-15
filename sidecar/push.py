"""The Icecast push: the ffmpeg that encodes the delayed audio and sends it to our mount.

Kept running by the main loop. check() notices a dead ffmpeg within a second and starts another
without blocking the loop. Icecast answers 403 when the mount is still held (by our previous run
for a few seconds after a restart, or by another source); a wrong password is 401. A 403 inside
BUSY_GRACE_S is expected and logs one info line; past it, one error names the likely causes.
"""
import time

BUSY_GRACE_S = 15          # Icecast's source-timeout (10 s) plus margin
RETRY_S = 1.0
BUSY_RETRY_MAX_S = 10.0
SETTLED_S = 5.0            # alive this long after starting: the mount is ours


class Push:
    def __init__(self, start, mount, log, count=None, clock=time.monotonic):
        """start(on_line) -> Popen with stdin=PIPE; count() is called for every respawn."""
        self.start, self.mount, self.log = start, mount, log
        self.count = count or (lambda: None)
        self.clock = clock
        self.proc = None
        self.state = None
        self.started = 0.0
        self.next_try = 0.0
        self.busy_since = None       # first 403 of this episode
        self.busy_logged = None      # "info" or "error" once logged for this episode
        self.retry = RETRY_S
        self._spawn()

    def _spawn(self):
        state = {"refused": False}

        def on_line(line):
            if "403 Forbidden" in line:
                state["refused"] = True
                return True
            return state["refused"] and line.startswith("Error opening output")
        self.state = state
        self.proc = self.start(on_line)
        self.started = self.clock()

    def write(self, data):
        """True if the frame went to ffmpeg. False while it is down: the frame is not sent."""
        if self.proc is None:
            return False
        try:
            self.proc.stdin.write(data)
            return True
        except (BrokenPipeError, OSError) as e:
            self._died(type(e).__name__)
            return False

    def check(self):
        """call often (the main loop does, about twice a second)."""
        now = self.clock()
        if self.proc is not None:
            if self.proc.poll() is not None:
                self._died("exited")
            elif self.busy_since is not None and now - self.started >= SETTLED_S:
                if self.busy_logged:
                    self.log(f"[run] streaming to {self.mount}")
                self.busy_since, self.busy_logged, self.retry = None, None, RETRY_S
        if self.proc is None and now >= self.next_try:
            self._spawn()
            self.count()

    def _died(self, why):
        proc, refused = self.proc, self.state["refused"]
        self.proc = None
        try:
            proc.kill()
        except OSError:
            pass
        rc = proc.poll()
        now = self.clock()
        if refused:
            if self.busy_since is None:
                self.busy_since = now
            if now - self.busy_since < BUSY_GRACE_S:
                if not self.busy_logged:
                    self.log(f"[run] Icecast still holds {self.mount} from the last run; retrying", level="info")
                    self.busy_logged = "info"
            else:
                if self.busy_logged != "error":
                    self.log(f"[run] Icecast refuses the stream at {self.mount} (403): another source is using "
                             "that mount, or Icecast's source limit is reached. Retrying every "
                             f"{BUSY_RETRY_MAX_S:.0f} s.", level="error")
                    self.busy_logged = "error"
                self.retry = min(self.retry * 2, BUSY_RETRY_MAX_S)
        else:
            self.busy_since, self.busy_logged, self.retry = None, None, RETRY_S
            self.log(f"[run] icecast push closed ({why}, ffmpeg rc={rc}); respawning push", level="warning")
        self.next_try = now + self.retry
