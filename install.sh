#!/usr/bin/env bash
# CarolSync installer: run it from the folder you cloned, on the computer that will run CarolSync.
#
#   ./install.sh
#
# It creates .env with random passwords (once), picks the GPU or CPU build, lets CarolSync write its
# config folder (asks for sudo if needed), starts CarolSync with Docker Compose, and prints the link
# to the setup wizard. Safe to run again: it keeps an existing .env, override and config.
set -euo pipefail

cd "$(dirname "$0")"
say() { printf '%s\n' "$*"; }
die() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }

command -v docker >/dev/null 2>&1 || die "Docker isn't installed. Install Docker Engine first: https://docs.docker.com/engine/install/"
docker compose version >/dev/null 2>&1 || die "Docker Compose isn't available. Install the Docker Compose plugin: https://docs.docker.com/compose/install/"
# before anything is decided from `docker info`: a user who can't reach Docker would otherwise get the CPU build
if ! err="$(docker info 2>&1 >/dev/null)"; then
  case "$err" in
    *ermission*) die "Docker is installed, but you can't use it yet. Add yourself to the docker group, then log out and in again: sudo usermod -aG docker \"\$USER\". Or run: sudo ./install.sh" ;;
    *) die "Docker isn't running, or doesn't answer. Start it (sudo systemctl start docker) and run ./install.sh again." ;;
  esac
fi

random_hex() {
  if command -v openssl >/dev/null 2>&1; then openssl rand -hex 16
  else head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n'; fi
}

set_env() {    # set_env KEY VALUE: replace KEY=... in .env, or add it
  local tmp
  tmp="$(mktemp .env.XXXXXX)"
  awk -v k="$1" -v v="$2" 'BEGIN { done = 0 }
    $0 ~ "^#?" k "=" { if (!done) { print k "=" v; done = 1 }; next }
    { print } END { if (!done) print k "=" v }' .env > "$tmp"
  chmod 600 "$tmp"
  mv "$tmp" .env
}

env_value() { sed -n "s/^$1=//p" .env | tail -n 1; }

# 1. passwords
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  say "Created .env"
fi
for key in ICECAST_SOURCE_PASSWORD ICECAST_ADMIN_PASSWORD; do
  case "$(env_value "$key")" in
    ""|change-me|change-me-too) set_env "$key" "$(random_hex)"; say "Set a random $key in .env" ;;
  esac
done

# 2. GPU or CPU
gpu=no
if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then
  if docker info --format '{{json .Runtimes}}' 2>/dev/null | grep -q nvidia; then
    gpu=yes
  else
    say "Found an NVIDIA GPU, but Docker can't use it yet: install the NVIDIA Container Toolkit"
    say "(https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html),"
    say "then run ./install.sh again. Until then CarolSync uses the CPU build."
  fi
fi
if [ "$gpu" = yes ]; then
  say "Found an NVIDIA GPU: CarolSync will use it."
  if [ -f compose.override.yaml ] && grep -q "^# Written by install.sh: no NVIDIA GPU" compose.override.yaml; then
    rm compose.override.yaml                        # the CPU-only override an earlier run wrote
    [ "$(env_value TORCH_INDEX)" != "https://download.pytorch.org/whl/cpu" ] || set_env TORCH_INDEX ""
    say "Removed the CPU-only settings an earlier run wrote."
  fi
elif [ -f compose.override.yaml ]; then
  say "No NVIDIA GPU found; keeping your compose.override.yaml."
else
  say "No NVIDIA GPU found: using the CPU build (smaller download; see docs/cpu-only.md)."
  cat > compose.override.yaml <<'EOF'
# Written by install.sh: no NVIDIA GPU on this computer, so no GPU reservation. Delete this file
# (and TORCH_INDEX in .env) if you add a GPU later, then: docker compose up -d --build
services:
  sidecar:
    deploy: !reset {}
EOF
  [ -n "$(env_value TORCH_INDEX)" ] || set_env TORCH_INDEX "https://download.pytorch.org/whl/cpu"
fi

# 3. the config folder: CarolSync runs as uid 10001 and the wizard saves there
mkdir -p config
if [ ! -f config/config.yaml ] && [ "$(stat -c %u config 2>/dev/null || stat -f %u config)" != 10001 ]; then
  say "Letting CarolSync save its settings in ./config (owner uid 10001)."
  if [ "$(id -u)" = 0 ]; then chown 10001 config
  else sudo chown 10001 config || die "couldn't change the owner of ./config; run: sudo chown 10001 config"; fi
fi

# 4. the ports: stop when another program already listens on one (not CarolSync itself, on a rerun)
port_of() {      # port_of KEY DEFAULT: KEY's port in .env (quotes and spaces dropped), or DEFAULT
  local v
  v="$(env_value "$1" | tr -d "\"' \t\r")"
  case "$v" in ''|*[!0-9]*) echo "$2" ;; *) if [ "$v" -ge 1 ] && [ "$v" -le 65535 ]; then echo "$v"; else echo "$2"; fi ;; esac
}
web_port="$(port_of CAROLSYNC_PORT 8020)"
stream_port="$(port_of CAROLSYNC_STREAM_PORT 8010)"
port_taken() {   # output captured first: grep -q closing the pipe early would read as "free" under pipefail
  local out
  if command -v ss >/dev/null 2>&1; then out="$(ss -ltnH "sport = :$1" 2>/dev/null || true)"
  elif command -v lsof >/dev/null 2>&1; then out="$(lsof -nP -iTCP:"$1" -sTCP:LISTEN 2>/dev/null || true)"
  else return 1; fi
  [ -n "$out" ]
}
if [ -z "$(docker compose ps -q 2>/dev/null)" ]; then
  for pair in "CAROLSYNC_PORT:$web_port:the web page" "CAROLSYNC_STREAM_PORT:$stream_port:the stream"; do
    name="${pair%%:*}"; rest="${pair#*:}"; port="${rest%%:*}"; what="${rest#*:}"
    if port_taken "$port"; then
      say "Port $port ($what) is already in use on this computer. Choose another with $name in .env,"
      say "then run ./install.sh again."
      exit 1
    fi
  done
fi

# 5. start
say "Building and starting CarolSync. The first build downloads a few GB and can take 10 minutes or more."
docker compose up -d --build

# 6. the setup link
if [ -f config/config.yaml ]; then
  set_port="$(sed -n '/^server:/,/^[^ #]/s/^[[:space:]]\{1,\}port:[[:space:]]*"\{0,1\}\([0-9]\{1,5\}\).*/\1/p' config/config.yaml | head -n 1)"
  web_port="${set_port:-$web_port}"                 # config.yaml's server.port wins, as in CarolSync
  say ""
  say "CarolSync is set up and running. Open the dashboard at http://<this computer>:$web_port/"
  say "Logs: docker compose logs -f sidecar"
  exit 0
fi
say ""
say "Waiting for the setup wizard..."
for _ in $(seq 1 60); do
  lines="$(docker compose logs --no-log-prefix sidecar 2>/dev/null | grep '\[setup\]' || true)"
  if printf '%s' "$lines" | grep -q 'chooses the web password\|sign in with the web password'; then
    say ""
    say "Open this address in a browser on your network to finish setting up CarolSync:"
    printf '%s\n' "$lines" | grep -o 'http://[^ "]*' | sed 's/^/  /'
    say ""
    say "Open it now: the first browser to open it chooses the password for the CarolSync web page."
    exit 0
  fi
  sleep 2
done
die "the setup wizard didn't start. See what happened: docker compose logs sidecar"
