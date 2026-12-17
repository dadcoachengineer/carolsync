"""regression: face updates must play at 50 Hz, each at its own fire time (spike drained to ~2 Hz)."""
import os, sys, queue, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
import sidecar


class Faces:
    def __init__(self): self.at = []
    def show(self, shape, op): self.at.append((time.monotonic(), op))


class An:
    def result(self, idx): return ("O", float(idx))


def run(n, offset, gap=0.02):
    f, q, stop = Faces(), queue.Queue(), threading.Event()
    st = sidecar.Telemetry()
    threading.Thread(target=sidecar.face_worker, args=(f, An(), q, stop, st), daemon=True).start()
    sent = {}
    for i in range(n):                         # producer at frame rate, like the push loop
        t = time.monotonic(); sent[i] = t + offset; q.put((t + offset, i))
        time.sleep(gap)
    time.sleep(offset + 0.3); stop.set()
    return f.at, sent


def test_every_update_plays_on_time_with_large_offset():
    at, sent = run(100, 1.0)
    assert len(at) >= 95, len(at)                       # not one per offset period
    errs = [t - sent[int(i)] for t, i in at]
    assert max(abs(e) for e in errs) < 0.06, max(errs)  # each lands at its own fire_at
    assert [int(i) for _, i in at] == sorted(int(i) for _, i in at)


def test_skips_only_when_behind():
    f, q, stop = Faces(), queue.Queue(), threading.Event()
    st = sidecar.Telemetry()
    now = time.monotonic()
    for i in range(50):                                  # 50 updates, all already overdue
        q.put((now - 1 + i * 0.001, i))
    threading.Thread(target=sidecar.face_worker, args=(f, An(), q, stop, st), daemon=True).start()
    time.sleep(0.3); stop.set()
    assert len(f.at) <= 3 and int(f.at[-1][1]) == 49 and st.window()["skip"] >= 47


def test_bursty_arrivals_still_play_every_frame_evenly():
    """frames pushed in 0.5 s bursts (like ICY blocks) must still fire ~every 20 ms, not once per burst."""
    f, q, stop = Faces(), queue.Queue(), threading.Event()
    st = sidecar.Telemetry()
    threading.Thread(target=sidecar.face_worker, args=(f, An(), q, stop, st), daemon=True).start()
    clock = sidecar.MediaClock(0.02)
    j = 0
    for burst in range(6):                     # 3 s of audio in 6 bursts of 25 frames
        now = time.monotonic()
        for _ in range(25):
            q.put((clock.at(j, now) + 0.6, j)); j += 1
        time.sleep(0.5)
    time.sleep(1.2); stop.set()
    assert len(f.at) >= 120, (len(f.at), st)   # ~150 frames (a few skipped at thread start), not ~6
    gaps = [b[0] - a[0] for a, b in zip(f.at, f.at[1:])]
    assert sorted(gaps)[len(gaps) // 2] < 0.03


def test_media_clock_relocks_after_a_stall():
    c = sidecar.MediaClock(0.02)
    assert abs(c.at(0, 100.0) - 100.0) < 1e-9
    assert abs(c.at(50, 101.3) - 101.0) < 2e-3          # late burst: keeps the earliest envelope (+ slow leak)
    assert abs(c.at(100, 105.0) - 105.0) < 1e-9 and c.relocks == 1   # 3 s stall: relock


def test_a_relock_is_logged_with_its_size():
    seen = []
    c = sidecar.MediaClock(0.02, log=lambda m, **k: seen.append(m))
    c.at(0, 100.0)
    c.at(50, 101.3)                                    # within relock_s: no line
    assert seen == []
    c.at(100, 105.0)                                   # 3 s late
    c.at(200, 104.0)                                   # 3 s early
    assert seen == ["[clock] relock 1: audio 3.0 s late (the stream stalled); the faces follow the new timing",
                    "[clock] relock 2: audio 3.0 s early (the stream caught up); the faces follow the new timing"]
