#!/bin/sh
set -eu
# Create the host key once; the volume keeps it, so clients never see
# "host key changed" after a rebuild.
if [ ! -f /etc/ssh/hostkeys/ssh_host_ed25519_key ]; then
  ssh-keygen -q -t ed25519 -N '' -f /etc/ssh/hostkeys/ssh_host_ed25519_key
fi
exec /usr/sbin/sshd -D -e
