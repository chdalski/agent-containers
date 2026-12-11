#!/usr/bin/env bash
# Can the init container clone a box's repository through the egress proxy?
# Runs throwaway containers like the init container (the box's sandbox
# image, gVisor, keep-id, uid 1000) and clones REPO_URL with git, never on
# the host:
#
#   outbound      only the outbound network, as the init container today
#   no-ca         outbound + services (the hosters resolve to the proxy),
#                 without the proxy's CA
#   https         outbound + services, CA by GIT_SSL_CAINFO, https URL
#   insteadof     the same with the git@ URL and the proxy's GIT_CONFIG_*
#                 variables (run/egress-proxy/environment)
#   home-volume   as insteadof, into a throwaway home volume instead of a
#                 bind mount
#
# Reports per case whether the clone worked, its remote, and the owner of
# the clone (on the host for a bind mount, inside for the volume). The
# proxy adds the box's token only for repositories in egress.toml.
#
# Needs: a running box with egress.toml (its proxy, networks, image and
# run/runsc-rootless). Leaves the box alone; removes what it created.

set -uo pipefail

BOX_DIR="$(cd "${1:?usage: $0 BOX_DIR REPO_URL}" && pwd)"
REPO_URL="${2:?usage: $0 BOX_DIR REPO_URL (git@host:owner/repo.git)}"
NAME="$(sed -n 's/^name *= *"\(.*\)"/\1/p' "$BOX_DIR/box.toml")"
NAME="${NAME:-$(basename "$BOX_DIR")}"
RUNTIME="$BOX_DIR/run/runsc-rootless"
CA="$BOX_DIR/run/egress-proxy/ca/root.crt"
ENV_FILE="$BOX_DIR/run/egress-proxy/environment"
IMAGE="localhost/agent-containers-$NAME-sandbox"
OUTBOUND="agent-containers-$NAME-outbound"
SERVICES="agent-containers-$NAME-services"
for f in "$RUNTIME" "$CA" "$ENV_FILE"; do
  [ -e "$f" ] || { echo "Missing $f: run ./agent-containers box up BOX_DIR (with egress.toml) first" >&2; exit 1; }
done
systemctl --user is-active --quiet "agent-containers-$NAME-egress-proxy" \
  || { echo "The egress proxy of $NAME is not running" >&2; exit 1; }

# git@host:owner/repo(.git) -> https://host/owner/repo(.git)
HTTPS_URL="$(sed -E 's#^git@([^:]+):#https://\1/#' <<<"$REPO_URL")"
REPO="$(basename "$REPO_URL" .git)"
WORK="$(mktemp -d -t init-clone.XXXXXX)"

cleanup() {
  podman rm -f -t 0 ic-test >/dev/null 2>&1
  podman volume rm ic-home >/dev/null 2>&1
  podman unshare rm -rf "$WORK" 2>/dev/null || rm -rf "$WORK"
}
trap cleanup EXIT

result() { printf '%-12s %-6s %s\n' "$1" "$2" "$3"; }

# label, url, target (bind|volume), extra run options…
run_case() {
  local label="$1" url="$2" target="$3"; shift 3
  local ws="$WORK/$label" mount
  mkdir -p "$ws"
  if [ "$target" = volume ]; then
    podman volume rm ic-home >/dev/null 2>&1
    mount=(-v ic-home:/home/box-user)
  else
    mount=(-v ic-home:/home/box-user -v "$ws":/home/box-user/workspace)
  fi
  # Expanded inside, hence single quotes.
  # shellcheck disable=SC2016
  out="$(timeout 120 podman run --name ic-test --rm \
    --runtime "$RUNTIME" --security-opt label=disable \
    --userns keep-id:uid=1000,gid=1000 --user 1000 \
    -e HOME=/home/box-user -e GIT_TERMINAL_PROMPT=0 \
    "${mount[@]}" "$@" --entrypoint sh "$IMAGE" -c '
      cd ~/workspace && git clone -q "$0" "$1" 2>&1 | tail -2
      if [ -d "$1/.git" ]; then
        echo "remote: $(git -C "$1" config remote.origin.url)"
        echo "owner inside: $(stat -c %u:%g "$1/.git")"
      fi' "$url" "$REPO" 2>&1)"
  if grep -q '^remote:' <<<"$out"; then
    local owner=""
    [ "$target" = bind ] && owner="owner on host: $(stat -c %U "$ws/$REPO/.git")"
    result "$label" ok "$(grep -E '^(remote|owner)' <<<"$out" | tr '\n' ' ')$owner"
  else
    result "$label" FAIL "$(tr '\n' ' ' <<<"$out" | cut -c1-160)"
  fi
  podman volume rm ic-home >/dev/null 2>&1
}

CA_MOUNT=(-v "$CA":/etc/agent-containers/egress-ca.crt:ro -e GIT_SSL_CAINFO=/etc/agent-containers/egress-ca.crt)

echo "Box $NAME, $REPO_URL"
run_case outbound "$HTTPS_URL" bind --network "$OUTBOUND"
run_case no-ca "$HTTPS_URL" bind --network "$OUTBOUND" --network "$SERVICES"
run_case https "$HTTPS_URL" bind --network "$OUTBOUND" --network "$SERVICES" "${CA_MOUNT[@]}"
run_case insteadof "$REPO_URL" bind --network "$OUTBOUND" --network "$SERVICES" "${CA_MOUNT[@]}" --env-file "$ENV_FILE"
run_case home-volume "$REPO_URL" volume --network "$OUTBOUND" --network "$SERVICES" "${CA_MOUNT[@]}" --env-file "$ENV_FILE"
