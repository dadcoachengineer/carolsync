"""The pull decoder (issue #81): fed on a pipe with no Content-Type, it must start decoding after a
second of input instead of probing ~8 s first, and still decode MP3 and AAC joined mid-frame."""
import os, select, shutil, subprocess, sys
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sidecar"))
import sidecar

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
CFG = {"upstream": {"metadata": True, "sample_rate": 44100, "url": "http://192.0.2.1:8000/radio.mp3"}}
SECOND = 176400                                     # bytes of s16le stereo 44.1 kHz


def encode(secs, *codec):
    return subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"sine=440:d={secs}", "-ac", "2",
                           *codec, "-"], capture_output=True, check=True).stdout


def test_url_mode_is_unchanged():
    args = sidecar.ffmpeg_pull({"upstream": {**CFG["upstream"], "metadata": False}}).args
    assert "-formatprobesize" not in args and "-probesize" not in args


@needs_ffmpeg
def test_decodes_after_a_second_of_a_stream_joined_mid_frame():
    mp3 = encode(1, "-b:a", "128k", "-f", "mp3")
    p = sidecar.ffmpeg_pull(CFG)
    try:
        p.stdin.write(mp3[777:])                    # about a second, cut mid-frame; stdin stays open
        ready, _, _ = select.select([p.stdout], [], [], 5)
        assert ready and os.read(p.stdout.fileno(), 4)
    finally:
        p.kill(); p.wait()


@needs_ffmpeg
@pytest.mark.parametrize("codec", [("-b:a", "128k", "-f", "mp3"), ("-c:a", "aac", "-b:a", "128k", "-f", "adts")])
def test_mp3_and_aac_decode_whole_from_mid_frame(codec):
    data = encode(6, *codec)
    for cut in (0, 1001, len(data) // 3):
        p = sidecar.ffmpeg_pull(CFG)
        out, _ = p.communicate(data[cut:], timeout=30)
        want = 6 * (1 - cut / len(data))
        assert abs(len(out) / SECOND - want) < 0.5, (cut, len(out) / SECOND, want)
