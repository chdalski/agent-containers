#!/bin/sh
# Keeps a box's login (box.toml: logins) across restarts of its egress
# proxy: the proxy's keeper holds the refresh token in its tmpfs, the host
# keeps a copy in the Secret Service. Run by the proxy's unit when it has
# started (the proxy's file is still empty: the Secret Service's copy goes
# in) and by a timer while it runs (the keeper refreshed: the new one comes
# out). Values only pass through pipes; nothing prints them.
#
#   login-sync.sh <container> <file in the container> <label> <attributes...>
set -u
container=$1 file=$2 label=$3
shift 3

inside=$(podman exec "$container" cat "$file" 2>/dev/null) || inside=""
stored=$(secret-tool lookup "$@" 2>/dev/null) || stored=""
if [ -z "$inside" ]; then
	[ -n "$stored" ] || exit 0
	printf %s "$stored" | podman exec -i "$container" \
		sh -c 'umask 077; cat >"$1.new" && mv "$1.new" "$1"' sh "$file"
elif [ "$inside" != "$stored" ]; then
	printf %s "$inside" | secret-tool store --label="$label" "$@"
fi
