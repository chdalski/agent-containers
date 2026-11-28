#!/usr/bin/env bash
# Tries every network option for rootless Podman + gVisor and reports
# whether sshd answers via 127.0.0.1 and via this host's LAN address.
# Needs the image from ./agent-containers box up (agent-containers-base:ubuntu-26.04).
#
# Each case runs a short-lived container with the port on all addresses;
# firewalld guards it as usual. A LAN test from this host only proves the
# forwarding, not the firewall: traffic to an own address never leaves it.

set -uo pipefail

# The runsc wrapper of any box that was started once, as default runtime
# of every podman call in this script (the sidecar asks for crun itself).
BOX_DIR="$(cd "${1:?usage: $0 BOX_DIR}" && pwd)"
RUNTIME="$BOX_DIR/run/runsc-rootless"
CONTAINERS_CONF_OVERRIDE="$(mktemp -t runsc-conf.XXXXXX)"
export CONTAINERS_CONF_OVERRIDE
printf '[engine]\nruntime = "%s"\n' "$RUNTIME" > "$CONTAINERS_CONF_OVERRIDE"
trap 'rm -f "$CONTAINERS_CONF_OVERRIDE"' EXIT
IMAGE=localhost/agent-containers-base:ubuntu-26.04
PORT=2230
LAN_IP="$(ip -4 route get 1.1.1.1 | awk '{for (i = 1; i <= NF; i++) if ($i == "src") print $(i + 1)}')"

[ -x "$RUNTIME" ] || { echo "Run ./agent-containers box up BOX_DIR first" >&2; exit 1; }

banner() {
  timeout 5 bash -c "exec 3<>/dev/tcp/$1/$PORT; head -c 7 <&3" 2>/dev/null
}

run_case() {
  local name="$1"; shift
  podman rm -f matrix-test >/dev/null 2>&1
  if ! podman run -d --name matrix-test --security-opt label=disable \
       -v matrix-hostkeys:/etc/ssh/hostkeys -p "$PORT:22" "$@" "$IMAGE" >/dev/null 2>&1; then
    printf '%-34s start failed\n' "$name"
    return
  fi
  sleep 3
  local lo lan
  [ "$(banner 127.0.0.1)" = "SSH-2.0" ] && lo=ok || lo=FAIL
  [ "$(banner "$LAN_IP")" = "SSH-2.0" ] && lan=ok || lan=FAIL
  printf '%-34s 127.0.0.1: %-4s  %s: %s  runtime: %s\n' "$name" "$lo" "$LAN_IP" "$lan" \
    "$(podman inspect matrix-test --format '{{.OCIRuntime}}')"
  podman rm -f matrix-test >/dev/null 2>&1
}

podman network exists matrix-bridge || podman network create matrix-bridge >/dev/null

run_case "bridge + gVisor netstack"        --network matrix-bridge
run_case "bridge + gVisor network=host"    --network matrix-bridge --runtime-flag network=host
run_case "pasta + gVisor netstack"         --network pasta
run_case "pasta --no-splice + netstack"    --network pasta:--no-splice
run_case "pasta + gVisor network=host"     --network pasta --runtime-flag network=host

podman network rm matrix-bridge >/dev/null
podman volume rm matrix-hostkeys >/dev/null 2>&1
