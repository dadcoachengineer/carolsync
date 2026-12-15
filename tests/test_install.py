"""install.sh with fake docker, sudo and nvidia-smi: .env passwords, GPU or CPU, the config folder, the link."""
import os
import re
import shutil
import stat
import subprocess

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
SETUP_LOG = ("[setup] no /config/config.yaml yet: open the setup wizard in a browser on this network\n"
             "[setup]   http://192.0.2.5:8020/login#code=ABCD-EFGH-JKMN-PQRS-TUVW\n"
             "[setup] setup code: ABCD-EFGH-JKMN-PQRS-TUVW\n")


def fake(bindir, name, body):
    path = bindir / name
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def box(tmp_path):
    if shutil.which("bash") is None:
        pytest.skip("needs bash")
    work, bindir = tmp_path / "carolsync", tmp_path / "bin"
    work.mkdir()
    bindir.mkdir()
    shutil.copy(os.path.join(ROOT, "install.sh"), work)
    shutil.copy(os.path.join(ROOT, ".env.example"), work)
    calls = tmp_path / "calls"
    log = tmp_path / "setup.log"
    log.write_text(SETUP_LOG)
    fake(bindir, "docker", f"""echo "docker $*" >> {calls}
case "$*" in
  "compose logs"*) cat {log} ;;
  "info"*) echo "${{FAKE_RUNTIMES:-{{}}}}" ;;
esac
""")
    fake(bindir, "sudo", f'echo "sudo $*" >> {calls}\n')
    fake(bindir, "sleep", "")

    def run(gpu=False):
        env = {"PATH": f"{bindir}:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(tmp_path)}
        if gpu:
            fake(bindir, "nvidia-smi", 'echo "GPU 0: Fake"\n')
            env["FAKE_RUNTIMES"] = '{"nvidia":{}}'
        r = subprocess.run(["bash", str(work / "install.sh")], env=env, capture_output=True, text=True, timeout=60)
        lines = calls.read_text().splitlines() if calls.exists() else []
        return r, lines
    return work, run


def env_of(work):
    return dict(line.split("=", 1) for line in (work / ".env").read_text().splitlines()
                if line and not line.startswith("#"))


def test_cpu_host_first_run(box):
    work, run = box
    r, calls = run()
    assert r.returncode == 0, r.stderr
    env = env_of(work)
    for key in ("ICECAST_SOURCE_PASSWORD", "ICECAST_ADMIN_PASSWORD"):
        assert re.fullmatch(r"[0-9a-f]{32}", env[key])
    assert env["ICECAST_SOURCE_PASSWORD"] != env["ICECAST_ADMIN_PASSWORD"]
    assert env["TORCH_INDEX"] == "https://download.pytorch.org/whl/cpu"
    assert stat.S_IMODE(os.stat(work / ".env").st_mode) == 0o600
    assert "deploy: !reset {}" in (work / "compose.override.yaml").read_text()
    assert "sudo chown 10001 config" in calls or os.getuid() == 0
    assert "docker compose up -d --build" in calls
    assert "http://192.0.2.5:8020/login#code=ABCD-EFGH-JKMN-PQRS-TUVW" in r.stdout
    assert "setup code: ABCD-EFGH-JKMN-PQRS-TUVW" in r.stdout


def test_second_run_keeps_everything(box):
    work, run = box
    run()
    before = (work / ".env").read_text()
    (work / "config" / "config.yaml").write_text("# set up\n")
    r, calls = run()
    assert r.returncode == 0 and (work / ".env").read_text() == before
    assert "set up and running" in r.stdout
    assert sum(c.startswith("sudo") for c in calls) <= 1                      # only the first run's chown


def test_gpu_host_keeps_the_gpu_block(box):
    work, run = box
    r, _ = run(gpu=True)
    assert r.returncode == 0 and "Found an NVIDIA GPU" in r.stdout
    assert not (work / "compose.override.yaml").exists() and "TORCH_INDEX" not in env_of(work)


def test_existing_passwords_are_kept(box):
    work, run = box
    text = (work / ".env.example").read_text().replace("ICECAST_SOURCE_PASSWORD=change-me\n",
                                                        "ICECAST_SOURCE_PASSWORD=mine-already\n")
    (work / ".env").write_text(text)
    run()
    env = env_of(work)
    assert env["ICECAST_SOURCE_PASSWORD"] == "mine-already"
    assert re.fullmatch(r"[0-9a-f]{32}", env["ICECAST_ADMIN_PASSWORD"])
    assert (work / ".env").read_text().count("ICECAST_SOURCE_PASSWORD=") == 1


def test_without_docker_it_says_what_to_install(box, tmp_path):
    work, _ = box
    os.remove(tmp_path / "bin" / "docker")
    r = subprocess.run(["bash", str(work / "install.sh")], capture_output=True, text=True,
                       env={"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "HOME": str(tmp_path)})
    if shutil.which("docker", path="/usr/bin:/bin"):
        pytest.skip("a real docker is on the system path")
    assert r.returncode == 1 and "Docker isn't installed" in r.stderr
