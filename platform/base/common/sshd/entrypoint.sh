#!/bin/sh
set -eu

# Create the host key once; the volume keeps it across rebuilds.
if [ ! -f /etc/ssh/hostkeys/ssh_host_ed25519_key ]; then
  ssh-keygen -q -t ed25519 -N '' -f /etc/ssh/hostkeys/ssh_host_ed25519_key
fi

mkdir -p /run/sshd
exec /usr/sbin/sshd -D -e
