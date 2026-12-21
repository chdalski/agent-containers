#!/bin/sh
# The SSH proxy's start: its host key, made once on its volume; the keys
# from the secrets (KEY_<n>) as files only user git reads; then sshd, on one
# port per git host. With the argument hostkey it prints the public host key
# and exits (box up reads it for the sandbox's known_hosts).
set -eu
ROUTES=/etc/ssh-proxy
HOSTKEY=/var/lib/sshd/ssh_host_ed25519_key

[ -f "$HOSTKEY" ] || ssh-keygen -q -t ed25519 -N "" -C ssh-proxy -f "$HOSTKEY"
if [ "${1:-}" = hostkey ]; then
  cat "$HOSTKEY.pub"
  exit 0
fi

rm -rf /keys
mkdir -m 700 /keys
# Not a pipe into the loop: unset must reach this shell.
awk '{ print $3 }' "$ROUTES/repos" | sort -u >/tmp/key-numbers
while read -r n; do
  case "$n" in *[!0-9]*) echo "entrypoint: bad key number $n" >&2; exit 1 ;; esac
  value="$(printenv "KEY_$n" || true)"
  if [ -z "$value" ]; then
    echo "entrypoint: KEY_$n is missing" >&2
    exit 1
  fi
  printf '%s\n' "$value" >"/keys/$n"
  unset "KEY_$n"
done </tmp/key-numbers
rm -f /tmp/key-numbers
unset value
chown -R git:git /keys
chmod 600 /keys/* 2>/dev/null || true

set --
while read -r port _ _; do
  set -- "$@" -p "$port"
done <"$ROUTES/hosts"
exec /usr/sbin/sshd -D -e "$@"
