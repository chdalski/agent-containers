#!/usr/bin/env bash
# Can a box run as Quadlet units (systemd) instead of two Compose projects?
# Builds a throwaway box from units in ~/.config/containers/systemd/ (prefix
# acq-): an internal network, a Postgres sidecar with a healthcheck and
# Notify=healthy, and a dev container under gVisor with --runtime as a path,
# keep-id and the agent-containers-ssh-access network. Removes everything at the end.
#
# Needs: the jump host running (agent-containers jump up), the image
# agent-containers-base:ubuntu-26.04, bin/runsc, a key in the ssh-agent.
#
# Reports per question:
#   runtime    dev runs under gVisor, started by systemd through plain podman
#   order      dev started only after the sidecar was healthy
#   keep-id    the bind-mounted workspace belongs to uid 1000 inside
#   sidecar    dev reaches the sidecar by name over the internal network
#   login      SSH login into dev through the jump host
#   autostart  the generator wires the units into default.target
#   isolation  a unit that fails to start leaves the others running
#   coupling   restarting the sidecar restarts dev too, with DEV_DEPENDENCY
#              Requires (default) or Wants (DEV_DEPENDENCY=Wants)
#   init-order an init container (oneshot, same image, gVisor, uid 1000,
#              the home volume) finishes before dev starts
#   init-run   it ran under gVisor as uid 1000 and dev sees what it wrote
#              into the shared home
#   init-rerun it runs again when dev restarts
#   init-fail  dev starts although the init container failed (Wants=)

set -uo pipefail

REPO="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
UNITS="$HOME/.config/containers/systemd"
WORK="$(mktemp -d -t acq.XXXXXX)"
DEPENDENCY="${DEV_DEPENDENCY:-Requires}"
NAMES=(acq-services.network acq-db.container acq-dev.container acq-broken.container acq-init.container)

result() { printf '%-10s %s\n' "$1" "$2"; }

cleanup() {
  systemctl --user stop acq-dev.service acq-db.service acq-broken.service \
    acq-init.service acq-services-network.service >/dev/null 2>&1
  for n in "${NAMES[@]}"; do rm -f "$UNITS/$n"; done
  systemctl --user daemon-reload
  # Failed units stay listed after their files are gone.
  systemctl --user reset-failed 'acq-*' >/dev/null 2>&1
  podman rm -f -t 0 acq-dev acq-db acq-init >/dev/null 2>&1
  podman volume rm acq-dev-hostkeys acq-home >/dev/null 2>&1
  podman network rm acq-services >/dev/null 2>&1
  rm -rf "$WORK"
}
trap cleanup EXIT

[ -x "$REPO/bin/runsc" ] || { echo "bin/runsc missing: run agent-containers box up once" >&2; exit 1; }
podman port agent-containers-jump 22 >/dev/null 2>&1 || { echo "jump host not running: agent-containers jump up" >&2; exit 1; }
ssh-add -L > "$WORK/authorized_keys" 2>/dev/null || { echo "no key in the ssh-agent" >&2; exit 1; }
chmod 644 "$WORK/authorized_keys"
mkdir -p "$UNITS" "$WORK/workspace"
printf '#!/bin/sh\nexec "%s/bin/runsc" --ignore-cgroups "$@"\n' "$REPO" > "$WORK/runsc-rootless"
chmod +x "$WORK/runsc-rootless"

cat > "$UNITS/acq-services.network" <<EOF
[Network]
NetworkName=acq-services
Internal=true
EOF

cat > "$UNITS/acq-db.container" <<EOF
[Container]
Image=docker.io/library/postgres:17-alpine
ContainerName=acq-db
Environment=POSTGRES_PASSWORD=test
Network=acq-services.network
NetworkAlias=postgres
HealthCmd=pg_isready -U postgres
HealthInterval=2s
HealthTimeout=2s
HealthRetries=5
HealthStartPeriod=60s
# The service counts as started only once the container is healthy.
Notify=healthy
PodmanArgs=--oom-score-adj=200
EOF

# The init script: what an init container would do to prepare the home
# (copy defaults, run installers). It records who ran it, where and when;
# INIT_EXIT in the script's file decides its exit status.
cat > "$WORK/init.sh" <<'EOF'
#!/bin/sh
sleep 2
{
  echo "uid=$(id -u)"
  echo "kernel=$(uname -r)"
  echo "at=$(date +%s%N)"
} > "$HOME/init-marker"
exit 0
EOF
chmod +x "$WORK/init.sh"

# The init container: dev's image, gVisor, uid 1000, the home volume; it
# runs the script and exits. A oneshot without RemainAfterExit goes inactive
# when done, so dev's Wants= starts it again at every start of dev.
cat > "$UNITS/acq-init.container" <<EOF
[Container]
Image=localhost/agent-containers-base:ubuntu-26.04
ContainerName=acq-init
GlobalArgs=--runtime=$WORK/runsc-rootless
SecurityLabelDisable=true
UserNS=keep-id:uid=1000,gid=1000
User=1000
Environment=HOME=/home/box-user
Volume=acq-home:/home/box-user
Volume=$WORK/init.sh:/init.sh:ro
Entrypoint=/init.sh

[Service]
Type=oneshot
EOF

cat > "$UNITS/acq-dev.container" <<EOF
[Unit]
$DEPENDENCY=acq-db.service
After=acq-db.service
Wants=acq-init.service
After=acq-init.service

[Container]
Image=localhost/agent-containers-base:ubuntu-26.04
ContainerName=acq-dev
HostName=acq-dev
# Plain podman honours --runtime per container; only the Compose API ignores it.
GlobalArgs=--runtime=$WORK/runsc-rootless
SecurityLabelDisable=true
UserNS=keep-id:uid=1000,gid=1000
User=0
Volume=acq-dev-hostkeys:/etc/ssh/hostkeys
Volume=acq-home:/home/box-user
Volume=$WORK/workspace:/workspace
Volume=$WORK/authorized_keys:/etc/ssh/authorized_keys/box-user:ro
Network=acq-services.network
Network=agent-containers-ssh-access
NetworkAlias=acq-dev

[Install]
WantedBy=default.target
EOF

# An image that does not exist and is never pulled: its start must fail.
cat > "$UNITS/acq-broken.container" <<EOF
[Container]
Image=localhost/acq-does-not-exist
Pull=never

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
if ! systemctl --user start acq-dev.service; then
  result start "FAIL: acq-dev.service did not start"
  journalctl --user -u acq-dev.service -u acq-db.service -n 30 --no-pager
  exit 1
fi

runtime="$(podman inspect acq-dev --format '{{.OCIRuntime}}' 2>/dev/null)"
gvisor="$(podman exec acq-dev sh -c 'dmesg | head -1' 2>/dev/null)"
case "$gvisor" in
  *gVisor*) result runtime "OK: $runtime ($gvisor)" ;;
  *) result runtime "FAIL: $runtime, dmesg: $gvisor" ;;
esac

db_ready="$(systemctl --user show acq-db.service -p ActiveEnterTimestampMonotonic --value)"
dev_start="$(systemctl --user show acq-dev.service -p ExecMainStartTimestampMonotonic --value)"
if [ "$dev_start" -ge "$db_ready" ] && [ "$db_ready" -gt 0 ]; then
  result order "OK: dev started $(( (dev_start - db_ready) / 1000 )) ms after the sidecar became healthy"
else
  result order "FAIL: sidecar ready at $db_ready, dev started at $dev_start"
fi

owner="$(podman exec acq-dev stat -c %u /workspace 2>/dev/null)"
if [ "$owner" = 1000 ]; then
  result keep-id "OK: /workspace belongs to uid 1000"
else
  result keep-id "FAIL: /workspace belongs to uid '$owner'"
fi

if podman exec acq-dev bash -c 'exec 3<>/dev/tcp/postgres/5432' 2>/dev/null; then
  result sidecar "OK: dev reaches postgres:5432"
else
  result sidecar "FAIL: dev does not reach postgres:5432"
fi

endpoint="$(podman port agent-containers-jump 22)"
jport="${endpoint##*:}"
opts=(-o BatchMode=yes -o ConnectTimeout=3 -o StrictHostKeyChecking=accept-new
  -o UserKnownHostsFile="$WORK/known_hosts")
login=""
for _ in $(seq 20); do
  login="$(ssh -n "${opts[@]}" \
    -o ProxyCommand="ssh ${opts[*]} -W %h:%p -p $jport jump@127.0.0.1" \
    box-user@acq-dev hostname 2>/dev/null)" && break
  sleep 1
done
if [ "$login" = acq-dev ]; then
  result login "OK: ssh -J jump@127.0.0.1:$jport box-user@acq-dev"
else
  result login "FAIL: no SSH login through the jump host"
fi

wants="$XDG_RUNTIME_DIR/systemd/generator/default.target.wants"
if [ -e "$wants/acq-dev.service" ]; then
  result autostart "OK: acq-dev.service is wanted by default.target"
else
  result autostart "FAIL: acq-dev.service not in $wants"
fi

systemctl --user start acq-broken.service >/dev/null 2>&1
broken="$(systemctl --user is-active acq-broken.service)"
dev_state="$(systemctl --user is-active acq-dev.service)"
db_state="$(systemctl --user is-active acq-db.service)"
if [ "$broken" != active ] && [ "$dev_state" = active ] && [ "$db_state" = active ]; then
  result isolation "OK: acq-broken is $broken, acq-dev and acq-db stay active"
else
  result isolation "FAIL: acq-broken $broken, acq-dev $dev_state, acq-db $db_state"
fi

started="$(podman inspect acq-dev --format '{{.State.StartedAt}}' 2>/dev/null)"
systemctl --user restart acq-db.service
if [ "$(podman inspect acq-dev --format '{{.State.StartedAt}}' 2>/dev/null)" = "$started" ]; then
  result coupling "$DEPENDENCY: dev kept running while the sidecar restarted"
else
  result coupling "$DEPENDENCY: dev was restarted with the sidecar"
fi

# --- init container ---------------------------------------------------------

init_state="$(systemctl --user show acq-init.service -p Result -p ActiveState --value | tr '\n' ' ')"
init_done="$(systemctl --user show acq-init.service -p InactiveEnterTimestampMonotonic --value)"
dev_start="$(systemctl --user show acq-dev.service -p ExecMainStartTimestampMonotonic --value)"
if [ "$init_done" -gt 0 ] && [ "$dev_start" -ge "$init_done" ]; then
  result init-order "OK: init finished ($init_state), dev started $(( (dev_start - init_done) / 1000 )) ms later"
else
  result init-order "FAIL: init done at $init_done ($init_state), dev started at $dev_start"
fi

marker="$(podman exec acq-dev cat /home/box-user/init-marker 2>/dev/null)"
marker_owner="$(podman exec acq-dev stat -c %u /home/box-user/init-marker 2>/dev/null)"
dev_kernel="$(podman exec acq-dev uname -r 2>/dev/null)"
case "$marker" in
  *uid=1000*"kernel=$dev_kernel"*)
    result init-run "OK: ran as uid 1000 under gVisor's kernel ($dev_kernel); dev reads its file, owned by uid $marker_owner" ;;
  *) result init-run "FAIL: marker '$(echo "$marker" | tr '\n' ' ')', dev kernel $dev_kernel" ;;
esac

first_at="$(echo "$marker" | sed -n 's/^at=//p')"
systemctl --user restart acq-dev.service
second_at="$(podman exec acq-dev sed -n 's/^at=//p' /home/box-user/init-marker 2>/dev/null)"
if [ -n "$second_at" ] && [ "$second_at" != "$first_at" ]; then
  result init-rerun "OK: init ran again when dev restarted"
else
  result init-rerun "FAIL: init did not run again (marker at $first_at, now $second_at)"
fi

sed -i 's/^exit 0$/exit 1/' "$WORK/init.sh"
systemctl --user restart acq-dev.service >/dev/null 2>&1
init_result="$(systemctl --user show acq-init.service -p Result --value)"
dev_state="$(systemctl --user is-active acq-dev.service)"
if [ "$init_result" != success ] && [ "$dev_state" = active ]; then
  result init-fail "OK: init failed ($init_result), dev is $dev_state"
else
  result init-fail "FAIL: init $init_result, dev $dev_state"
fi

