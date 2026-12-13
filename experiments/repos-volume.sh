#!/usr/bin/env bash
# The repositories in a named volume at /workspace/repos instead of a bind
# mount: who owns a new volume there, can the box user write it, and does
# a write elsewhere under /workspace fail? A throwaway image on the base
# has /workspace owned by root (755) and /workspace/repos by the box user
# (1000), as the base would; the volume is mounted as the box's units
# would mount it (gVisor, keep-id):
#
#   init-first     first mount by a container like init-workspace
#                  (User=1000), then one like the sandbox (User=0)
#   sandbox-first  first mount by a container like the sandbox (User=0)
#   no-dir         as sandbox-first, the image without /workspace/repos
#   crun           as init-first, both containers on crun
#
# Per case: the volume's owner inside, whether box-user writes into it,
# whether a file written first is still there for the second container,
# whether git works in it as box-user (no "dubious ownership"), whether
# box-user can write to /workspace itself, and the owner on the host.
#
# Usage: experiments/repos-volume.sh BOX_DIR
# Needs: a box that was started once (its run/runsc-rootless) and
# agent-containers-base:ubuntu-26.04. Builds two images and removes them,
# with their volumes.

set -uo pipefail

BOX_DIR="$(cd "${1:?usage: $0 BOX_DIR}" && pwd)"
RUNTIME="$BOX_DIR/run/runsc-rootless"
[ -x "$RUNTIME" ] || { echo "Run ./agent-containers box up BOX_DIR first" >&2; exit 1; }
BASE=localhost/agent-containers-base:ubuntu-26.04
WORK="$(mktemp -d -t repos-volume.XXXXXX)"
IMAGES=(localhost/rv-test-dir localhost/rv-test-nodir)
VOLUMES=(rv-init-first rv-sandbox-first rv-no-dir rv-crun)

cleanup() {
  podman rm -f -t 0 rv-test >/dev/null 2>&1
  podman volume rm "${VOLUMES[@]}" >/dev/null 2>&1
  podman rmi "${IMAGES[@]}" >/dev/null 2>&1
  rm -rf "$WORK"
}
trap cleanup EXIT

result() { printf '%-14s %-10s %s\n' "$1" "$2" "$3"; }

cat >"$WORK/Containerfile.dir" <<EOF
FROM $BASE
RUN install -d -o root -g root -m 755 /workspace \\
 && install -d -o 1000 -g 1000 /workspace/repos
EOF
cat >"$WORK/Containerfile.nodir" <<EOF
FROM $BASE
RUN install -d -o root -g root -m 755 /workspace
EOF
podman build -q -t localhost/rv-test-dir -f "$WORK/Containerfile.dir" "$WORK" >/dev/null || exit 1
podman build -q -t localhost/rv-test-nodir -f "$WORK/Containerfile.nodir" "$WORK" >/dev/null || exit 1

# One container on the volume: runtime, image, user, then a script.
on_volume() { # runtime image volume user script
  local rt=(--runtime "$1")
  [ "$1" = crun ] && rt=(--runtime crun)
  podman run --name rv-test --rm "${rt[@]}" --security-opt label=disable \
    --userns keep-id:uid=1000,gid=1000 --user "$4" \
    -v "$3:/workspace/repos" --entrypoint bash "$2" -c "$5" 2>&1
}

# As box-user: from a root container through runuser, else directly.
# Single quotes: expanded inside.
# shellcheck disable=SC2016
AS_USER='as() { if [ "$(id -u)" = 0 ]; then runuser -u box-user -- "$@"; else "$@"; fi; }'
# shellcheck disable=SC2016
FIRST="$AS_USER"'
echo "owner $(stat -c %U:%G /workspace/repos)"
as touch /workspace/repos/first && echo "write ok" || echo "write FAILED"
as touch /workspace/elsewhere 2>/dev/null && echo "workspace writable" || echo "workspace refused"
as mkdir /workspace/other 2>/dev/null && echo "mkdir allowed" || echo "mkdir refused"'
# shellcheck disable=SC2016
SECOND="$AS_USER"'
[ -e /workspace/repos/first ] && echo "kept yes" || echo "kept no"
cd /workspace/repos && as git init -q r && cd r \
  && as git -c user.email=t@t -c user.name=t commit -q --allow-empty -m t 2>/tmp/e \
  && as git status --short >/dev/null 2>>/tmp/e && echo "git ok" || echo "git FAILED $(head -1 /tmp/e)"'

run_case() { # label runtime image first-user second-user
  local label="$1" runtime="$2" image="$3" volume="rv-$1"
  local first second host
  first="$(on_volume "$runtime" "$image" "$volume" "$4" "$FIRST")"
  second="$(on_volume "$runtime" "$image" "$volume" "$5" "$SECOND")"
  host="$(podman unshare stat -c %u "$(podman volume inspect -f '{{.Mountpoint}}' "$volume")/first" 2>/dev/null)"
  result "$label" first "$(tr '\n' ',' <<<"$first" | sed 's/,$//')"
  result "$label" second "$(tr '\n' ',' <<<"$second" | sed 's/,$//')"
  result "$label" host "file 'first' owned by uid ${host:-?} in Podman's namespace (0 = you)"
}

run_case init-first "$RUNTIME" localhost/rv-test-dir 1000 0
run_case sandbox-first "$RUNTIME" localhost/rv-test-dir 0 1000
run_case no-dir "$RUNTIME" localhost/rv-test-nodir 0 1000
run_case crun crun localhost/rv-test-dir 1000 0
