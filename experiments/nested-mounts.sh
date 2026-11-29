#!/usr/bin/env bash
# Can a mount sit inside the home volume? Two cases, each as uid 1000 (the
# box user) under rootless Podman with gVisor, rootless Podman with crun,
# and rootful Docker:
#
#   workspace  a host directory bind-mounted at ~/workspace, inside the
#              home volume
#   nested     a second named volume at ~/.orca, inside the home volume
#
# Reports per case whether uid 1000 can write there, who owns a new file on
# the host (workspace), and that the home volume keeps only an empty mount
# point while the inner mount holds the data.
#
# Needs: a box that was started once (for its run/runsc-rootless) and
# agent-containers-base:ubuntu-26.04; Docker is skipped if not usable.

set -uo pipefail

BOX_DIR="$(cd "${1:?usage: $0 BOX_DIR}" && pwd)"
RUNTIME="$BOX_DIR/run/runsc-rootless"
[ -x "$RUNTIME" ] || { echo "Run ./agent-containers box up BOX_DIR first" >&2; exit 1; }
WORK="$(mktemp -d -t nested.XXXXXX)"

result() { printf '%-22s %-10s %s\n' "$1" "$2" "$3"; }

cleanup() {
  podman rm -f -t 0 nm-test >/dev/null 2>&1
  podman volume rm nm-home nm-orca >/dev/null 2>&1
  if [ "$DOCKER" = yes ]; then
    env -u DOCKER_HOST docker rm -f nm-test >/dev/null 2>&1
    env -u DOCKER_HOST docker volume rm nm-home nm-orca >/dev/null 2>&1
  fi
  podman unshare rm -rf "$WORK" 2>/dev/null || rm -rf "$WORK"
}
DOCKER=no
env -u DOCKER_HOST docker info >/dev/null 2>&1 && DOCKER=yes
trap cleanup EXIT

# What uid 1000 does inside: write into the home, the workspace and .orca,
# then list the home's own content. Expanded inside, hence single quotes.
# shellcheck disable=SC2016
INSIDE='
for d in "$HOME" "$HOME/workspace" "$HOME/.orca"; do
  if echo x > "$d/probe" 2>/dev/null; then echo "write $d: ok"; else echo "write $d: denied (owner $(stat -c %u "$d"))"; fi
done'

# label, engine command, image, home, extra run options…
run_case() {
  local label="$1" engine="$2" image="$3" home="$4"; shift 4
  local ws="$WORK/$label-ws"
  mkdir -p "$ws"
  $engine rm -f nm-test >/dev/null 2>&1
  $engine volume rm nm-home nm-orca >/dev/null 2>&1
  out="$($engine run --name nm-test --rm --entrypoint sh "$@" \
    -e HOME="$home" \
    -v nm-home:"$home" \
    -v "$ws":"$home/workspace" \
    -v nm-orca:"$home/.orca" \
    "$image" -c "$INSIDE" 2>&1)"
  for what in workspace .orca; do
    line="$(echo "$out" | grep "write $home/$what:")"
    case "$line" in
      *": ok") result "$label" "$what" "uid 1000 writes" ;;
      *) result "$label" "$what" "${line#*: }" ;;
    esac
  done
  if [ -f "$ws/probe" ]; then
    result "$label" "host" "new file in the workspace belongs to $(stat -c %U "$ws/probe")"
  fi
  # The home volume itself: the mount points stay empty directories there.
  listing="$($engine run --rm --entrypoint sh "$@" -v nm-home:/h "$image" \
    -c 'ls -A /h/workspace /h/.orca 2>&1 | tr "\n" " "' 2>&1)"
  result "$label" "home vol" "mount points inside it: $listing"
}

run_case "podman gVisor" podman localhost/agent-containers-base:ubuntu-26.04 /home/box-user \
  --runtime "$RUNTIME" --security-opt label=disable \
  --userns keep-id:uid=1000,gid=1000 --user 1000:1000
run_case "podman crun" podman localhost/agent-containers-base:ubuntu-26.04 /home/box-user \
  --security-opt label=disable --userns keep-id:uid=1000,gid=1000 --user 1000:1000
if [ "$DOCKER" = yes ]; then
  run_case "docker (rootful)" "env -u DOCKER_HOST docker" docker.io/library/ubuntu:26.04 /home/ubuntu \
    --user 1000:1000
else
  result docker - "skipped: docker not usable"
fi
