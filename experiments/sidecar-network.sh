#!/usr/bin/env bash
# Can a gVisor dev container reach a service container beside it, without a
# container API? The service (sidecar) runs with crun, the dev container with
# runsc. Needs the image from ./agent-containers box up (agent-containers-base:ubuntu-26.04).
#
# The sidecar is a second sshd on port 5432, so its banner proves the
# connection. Each case reports:
#   dev->side   dev container reaches the sidecar (by name or 127.0.0.1)
#   host->dev   the host reaches the dev container's published sshd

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
NET=sidecar-test
PORT=2240

[ -x "$RUNTIME" ] || { echo "Run ./agent-containers box up BOX_DIR first" >&2; exit 1; }

SIDECAR_CMD='mkdir -p /etc/ssh/hostkeys /run/sshd
ssh-keygen -q -t ed25519 -N "" -f /etc/ssh/hostkeys/ssh_host_ed25519_key
exec /usr/sbin/sshd -D -e -p 5432'

banner() {  # host port
  timeout 5 bash -c "exec 3<>/dev/tcp/$1/$2; head -c 7 <&3" 2>/dev/null
}

cleanup() {
  podman rm -f side dev >/dev/null 2>&1
  podman volume rm -f sidecar-test-keys >/dev/null 2>&1
}

run_case() {  # name, dev runtime flags, sidecar network, target host
  local name="$1" devflags="$2" sidenet="$3" target="$4"
  cleanup
  # shellcheck disable=SC2086
  podman run -d --name dev --network "$NET" --security-opt label=disable $devflags \
    -v sidecar-test-keys:/etc/ssh/hostkeys -p "127.0.0.1:$PORT:22" "$IMAGE" >/dev/null 2>&1 \
    || { printf '%-40s dev start failed\n' "$name"; return; }
  podman run -d --name side --runtime crun --network "$sidenet" \
    --entrypoint sh "$IMAGE" -c "$SIDECAR_CMD" >/dev/null 2>&1 \
    || { printf '%-40s sidecar start failed\n' "$name"; return; }
  sleep 3
  local d2s h2d
  [ "$(podman exec dev bash -c "timeout 5 bash -c 'exec 3<>/dev/tcp/$target/5432; head -c 7 <&3'" 2>/dev/null)" = "SSH-2.0" ] \
    && d2s=ok || d2s=FAIL
  [ "$(banner 127.0.0.1 "$PORT")" = "SSH-2.0" ] && h2d=ok || h2d=FAIL
  printf '%-40s dev->side (%s): %-4s  host->dev: %-4s  runtimes: %s/%s\n' \
    "$name" "$target" "$d2s" "$h2d" \
    "$(podman inspect dev --format '{{.OCIRuntime}}')" \
    "$(podman inspect side --format '{{.OCIRuntime}}')"
}

podman network exists "$NET" || podman network create "$NET" >/dev/null

run_case "bridge, dev netstack"          ""                            "$NET"          side
run_case "bridge, dev network=host"      "--runtime-flag network=host" "$NET"          side
run_case "shared netns, dev netstack"    ""                            "container:dev" 127.0.0.1
run_case "shared netns, dev network=host" "--runtime-flag network=host" "container:dev" 127.0.0.1

cleanup
podman network rm "$NET" >/dev/null
