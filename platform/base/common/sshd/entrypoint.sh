#!/bin/sh
set -eu

# Create the host key once; the volume keeps it across rebuilds.
if [ ! -f /etc/ssh/hostkeys/ssh_host_ed25519_key ]; then
  ssh-keygen -q -t ed25519 -N '' -f /etc/ssh/hostkeys/ssh_host_ed25519_key
fi

# What the box's unit mounts for the platform (the egress proxy's CA and
# settings): trust the CA, and pass the variables to SSH sessions through
# pam_env. The container is new at every start, so /etc/environment is too.
if ls /usr/local/share/ca-certificates/agent-containers-*.crt >/dev/null 2>&1; then
  update-ca-certificates >/dev/null
fi
for f in /etc/agent-containers/environment.d/*; do
  if [ -f "$f" ]; then cat "$f" >> /etc/environment; fi
done
mkdir -p /run/sshd
exec /usr/sbin/sshd -D -e
