"""one version, everywhere it is shown."""
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "sidecar"))
from version import __version__                           # noqa: E402


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
        return fh.read()


def test_changelog_top_release_is_this_version():
    """a release candidate (0.4.0-rc.3) builds toward its release's section (0.4.0)."""
    top = re.search(r"^## (\S+) \(", read("CHANGELOG.md"), re.M)
    assert top and top.group(1) == re.sub(r"-rc\.\d+$", "", __version__)


def test_readme_status_line():
    assert f"> Status: {__version__}." in read("README.md")


def test_version_reaches_user_agent_status_and_metrics():
    from icy import IcyReader
    from telemetry import Telemetry
    from server import metrics
    assert IcyReader("http://x", None, None).ua == f"CarolSync/{__version__}"
    snap = Telemetry().snapshot()
    assert snap["version"] == __version__
    assert f'carolsync_build_info{{version="{__version__}"}} 1' in metrics(snap)
