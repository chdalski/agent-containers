#!/bin/sh
set -eu

# Create the host key once; the volume keeps it across rebuilds.
if [ ! -f /etc/ssh/hostkeys/ssh_host_ed25519_key ]; then
  ssh-keygen -q -t ed25519 -N '' -f /etc/ssh/hostkeys/ssh_host_ed25519_key
fi

# The machine id, kept on the same volume: like the host key it identifies
# the sandbox and must not change (machine-id(5)); programs that key their
# state on it would take a new id for another machine. The image's id
# changes with every build (a package writes it), so the first start keeps
# the one it finds, or makes one if there is none. The container is new at
# every start, so /etc/machine-id is written each time.
valid_id() { printf '%s' "$1" | grep -Eq '^[0-9a-f]{32}$' && [ "$1" != 00000000000000000000000000000000 ]; }
id=$(cat /etc/ssh/hostkeys/machine-id 2>/dev/null || true)
if ! valid_id "$id"; then
  id=$(cat /etc/machine-id 2>/dev/null || true)
  if ! valid_id "$id"; then
    id=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
  fi
  printf '%s\n' "$id" > /etc/ssh/hostkeys/machine-id
fi
printf '%s\n' "$id" > /etc/machine-id

# What the box's unit mounts for the platform (the egress proxy's CA and
# settings): trust the CA, and pass the variables to SSH sessions through
# pam_env. The container is new at every start, so /etc/environment is too.
if ls /usr/local/share/ca-certificates/agent-containers-*.crt >/dev/null 2>&1; then
  update-ca-certificates >/dev/null
fi
for f in /etc/agent-containers/environment.d/*; do
  if [ -f "$f" ]; then cat "$f" >> /etc/environment; fi
done
# The lock of the last Orca server would block every new one (see the
# script for why).
/usr/local/bin/agent-containers-orca-stale-lock
mkdir -p /run/sshd
exec /usr/sbin/sshd -D -e
