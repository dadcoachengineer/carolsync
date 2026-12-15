"""install.sh with fake docker, sudo and nvidia-smi: .env passwords, GPU or CPU, the config folder, the link."""
import os
import re
import shutil
import stat
import subprocess

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
SETUP_LOG = ("[setup] no /config/config.yaml yet: open the setup wizard in a browser on this network\n"
             "[setup]   http://192.0.2.5:8020/\n"
             "[setup] the first browser to open it chooses the web password\n")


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
  "info"*) if [ -n "${{FAKE_INFO_ERR:-}}" ]; then echo "$FAKE_INFO_ERR" >&2; exit 1; fi
           echo "${{FAKE_RUNTIMES:-{{}}}}" ;;
esac
""")
    fake(bindir, "sudo", f'echo "sudo $*" >> {calls}\n')
    fake(bindir, "ss", 'case "$*" in *":${FAKE_TAKEN:-none} "*|*":${FAKE_TAKEN:-none}") echo "LISTEN 0 0 *:$FAKE_TAKEN *:*" ;; esac\n')
    fake(bindir, "sleep", "")

    def run(gpu=False, runtime=True, info_err=None, taken=None, extra_env=None):
        env = {"PATH": f"{bindir}:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(tmp_path)}
        if taken:
            env["FAKE_TAKEN"] = str(taken)
        if gpu:
            fake(bindir, "nvidia-smi", 'echo "GPU 0: Fake"\n')
            if runtime:
                env["FAKE_RUNTIMES"] = '{"nvidia":{}}'
        if info_err:
            env["FAKE_INFO_ERR"] = info_err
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
    assert "  http://192.0.2.5:8020/" in r.stdout
    assert "chooses the password" in r.stdout and "code" not in r.stdout.split("finish setting up")[1]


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


@pytest.mark.parametrize("err, words", [
    ("permission denied while trying to connect to the Docker daemon socket", "Add yourself to the docker group"),
    ("Cannot connect to the Docker daemon. Is the docker daemon running?", "Docker isn't running"),
])
def test_docker_it_cannot_use_stops_before_choosing_a_build(box, err, words):
    """field report on v0.4.0-rc.2: without access to Docker, the GPU check failed quietly and wrote
    the CPU-only build"""
    work, run = box
    r, calls = run(gpu=True, info_err=err)
    assert r.returncode == 1 and words in r.stderr
    assert not (work / "compose.override.yaml").exists() and not (work / ".env").exists()
    assert not any(c.startswith("docker compose up") for c in calls)


def test_gpu_docker_cannot_use_says_so(box):
    work, run = box
    r, _ = run(gpu=True, runtime=False)
    assert r.returncode == 0 and "NVIDIA Container Toolkit" in r.stdout
    assert (work / "compose.override.yaml").exists()                    # CPU build until then


def test_a_gpu_added_later_replaces_the_cpu_build(box):
    work, run = box
    run()
    assert (work / "compose.override.yaml").exists()
    r, _ = run(gpu=True)
    assert r.returncode == 0 and "Removed the CPU-only settings" in r.stdout
    assert not (work / "compose.override.yaml").exists() and not env_of(work).get("TORCH_INDEX")


def test_a_hand_written_override_is_kept(box):
    work, run = box
    (work / "compose.override.yaml").write_text("services: {}\n")
    run(gpu=True)
    assert (work / "compose.override.yaml").read_text() == "services: {}\n"


def test_a_taken_port_stops_before_starting(box):
    work, run = box
    r, calls = run(taken=8010)
    assert r.returncode == 1
    assert "Port 8010 (the stream) is already in use" in r.stdout and "CAROLSYNC_STREAM_PORT" in r.stdout
    assert "docker compose up -d --build" not in calls


def test_ports_from_env(box):
    work, run = box
    run()                                                   # makes .env
    with open(work / ".env", "a") as fh:
        fh.write("CAROLSYNC_PORT=8030\n")
    r, calls = run(taken=8020)                              # 8020 is someone else's: fine now
    assert r.returncode == 0, r.stdout + r.stderr
    (work / "config").mkdir(exist_ok=True)
    (work / "config" / "config.yaml").write_text("# set up\n")
    r, _ = run()
    assert "http://<this computer>:8030/" in r.stdout
    (work / "config" / "config.yaml").write_text("server:\n  host: 0.0.0.0\n  port: 8045   # mine\nfpp:\n  port: 9\n")
    r, _ = run()
    assert "http://<this computer>:8045/" in r.stdout                   # config.yaml's server.port wins


def test_quoted_port_in_env_is_still_checked(box):
    work, run = box
    run()
    with open(work / ".env", "a") as fh:
        fh.write('CAROLSYNC_STREAM_PORT="8011" \n')
    r, calls = run(taken=8011)
    assert r.returncode == 1 and "Port 8011 (the stream) is already in use" in r.stdout
