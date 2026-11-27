#!/usr/bin/env bash
# Starts the jump host: one per host, before any box.
#
#   ./run-jump.sh [up]   build and start, then test the login
#   ./run-jump.sh down   stop and remove (host key volume stays)
#
# Runs through a private Podman service with the normal runtime (crun);
# nothing outside this directory changes, apart from the image, the volume
# and the ssh-access network in Podman's user storage.

set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
RUN="$DIR/run"
SOCK="$RUN/podman.sock"
PROJECT=jump
mkdir -p "$RUN"

ENV_ARGS=()
[ -f "$DIR/.env" ] && ENV_ARGS=(--env-file "$DIR/.env")

write_authorized_keys() {
  # The key comes from the ssh-agent; there is no .pub file on this host.
  if ! ssh-add -L > "$RUN/authorized_keys" 2>/dev/null; then
    echo "ERROR: no keys in the ssh-agent (ssh-add -L failed)" >&2
    exit 1
  fi
  chmod 644 "$RUN/authorized_keys"
}

SERVICE_PID=""
start_service() {
  rm -f "$SOCK"
  env -u CONTAINERS_CONF_OVERRIDE podman system service --time=0 "unix://$SOCK" &
  SERVICE_PID=$!
  for _ in $(seq 50); do
    [ -S "$SOCK" ] && return 0
    sleep 0.1
  done
  echo "ERROR: Podman service did not open $SOCK" >&2
  exit 1
}

stop_service() {
  [ -n "$SERVICE_PID" ] && kill "$SERVICE_PID" 2>/dev/null || true
  rm -f "$SOCK"
}
trap stop_service EXIT

compose() {
  DOCKER_HOST="unix://$SOCK" \
    docker compose -p "$PROJECT" "${ENV_ARGS[@]}" -f "$DIR/compose.yaml" "$@"
}

test_login() {
  local endpoint host port
  endpoint="$(compose port jump 22)"
  host="${endpoint%:*}"; port="${endpoint##*:}"
  [ "$host" = "0.0.0.0" ] && host=127.0.0.1
  # A session must be refused (nologin); the key login itself must work.
  for _ in $(seq 20); do
    if out="$(ssh -n -o BatchMode=yes -o ConnectTimeout=3 \
         -o StrictHostKeyChecking=accept-new \
         -o UserKnownHostsFile="$RUN/known_hosts" \
         -p "$port" "jump@$host" true 2>&1)"; then
      echo "ERROR: jump host ran a command; it must refuse sessions" >&2
      exit 1
    fi
    case "$out" in
      *"account is not available"*)
        echo "OK: jump host at $host:$port, key login works, no shell"
        return 0 ;;
    esac
    sleep 1
  done
  echo "ERROR: jump host login failed: $out" >&2
  exit 1
}

case "${1:-up}" in
  up)
    write_authorized_keys
    start_service
    compose up -d --build
    test_login
    ;;
  down)
    start_service
    compose down
    ;;
  *)
    echo "usage: $0 [up|down]" >&2
    exit 2
    ;;
esac
