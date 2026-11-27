#!/usr/bin/env bash
# Starts the jump host: one per host, before any box.
#
#   ./run-jump.sh [up]   build and start, then test the login
#   ./run-jump.sh down   stop and remove (host key volume stays)
#
# Settings live in .env next to this script (gitignored). If it is missing,
# the first run asks for them, or uses the defaults without a terminal. To
# change them, edit .env or delete it and run again.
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

# Asks for the settings once and writes .env. Without a terminal (e.g. from
# another script) it takes the defaults, which keep the port local.
configure() {
  [ -f "$DIR/.env" ] && return 0
  local bind=127.0.0.1 port=2222 answer
  if [ -t 0 ]; then
    echo "No $DIR/.env yet. Settings for the jump host on this host:"
    read -r -p "  Reachable from: [1] this host only (127.0.0.1)  [2] the network (0.0.0.0) [1] > " answer
    [ "$answer" = 2 ] && bind=0.0.0.0
    read -r -p "  Port [2222] > " answer
    [ -n "$answer" ] && port="$answer"
    case "$port" in
      ''|*[!0-9]*) echo "ERROR: port must be a number" >&2; exit 2 ;;
    esac
  fi
  cat > "$DIR/.env" <<EOF
# Settings of the jump host on this host, written by run-jump.sh. Edit, or
# delete this file and run ./run-jump.sh again to be asked.

# The host's only SSH port into the boxes. 127.0.0.1 keeps it local;
# 0.0.0.0 opens it to the network, where the firewall decides per zone.
JUMP_BIND=$bind
JUMP_PORT=$port
EOF
  echo "Wrote $DIR/.env."
  if [ "$bind" = 0.0.0.0 ]; then
    echo "Open port $port/tcp only in the firewall zone of your trusted networks, e.g.:"
    echo "  sudo firewall-cmd --zone=<trusted zone> --add-port=$port/tcp --permanent && sudo firewall-cmd --reload"
  fi
}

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
    docker compose -p "$PROJECT" --env-file "$DIR/.env" -f "$DIR/compose.yaml" "$@"
}

test_login() {
  local endpoint bind host port where
  endpoint="$(compose port jump 22)"
  bind="${endpoint%:*}"; port="${endpoint##*:}"
  # The test always connects locally; 0.0.0.0 includes 127.0.0.1.
  host="$bind"; [ "$bind" = "0.0.0.0" ] && host=127.0.0.1
  where="$bind:$port"; [ "$host" != "$bind" ] && where="$where (login tested via $host)"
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
        echo "OK: jump host listening on $where, key login works, no shell"
        return 0 ;;
    esac
    sleep 1
  done
  echo "ERROR: jump host login failed: $out" >&2
  exit 1
}

case "${1:-up}" in
  up)
    configure
    write_authorized_keys
    start_service
    compose up -d --build
    test_login
    ;;
  down)
    configure
    start_service
    compose down
    ;;
  *)
    echo "usage: $0 [up|down]" >&2
    exit 2
    ;;
esac
