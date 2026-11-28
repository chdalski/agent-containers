#!/bin/sh
set -eu

# Create the host key once; the volume keeps it across rebuilds.
if [ ! -f /etc/ssh/hostkeys/ssh_host_ed25519_key ]; then
  ssh-keygen -q -t ed25519 -N '' -f /etc/ssh/hostkeys/ssh_host_ed25519_key
fi

# keep-id changed the uid mapping: volumes written before belong to other
# ids now. sshd refuses a host key root does not own, and the user cannot
# write a home it does not own. Fix both; the home only when needed, since
# a recursive chown of a full home takes a while.
chown root:root /etc/ssh/hostkeys/ssh_host_ed25519_key*
chmod 600 /etc/ssh/hostkeys/ssh_host_ed25519_key
if [ "$(stat -c %u /home/box-user)" != 1000 ]; then
  chown -R box-user:box-user /home/box-user
fi

mkdir -p /run/sshd
exec /usr/sbin/sshd -D -e
