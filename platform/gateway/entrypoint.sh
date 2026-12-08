#!/bin/sh
# Starts the gateway: its own routes fixed, the box's rules loaded, then it
# waits. The kernel forwards (Sysctl= in the unit); nftables filters and
# masquerades.
set -eu

# Podman gives every container on the outbound network the network's
# default route, to this gateway; the gateway itself must leave through the
# egress network instead (seen in experiments/gateway.sh).
ip route del default via "$GATEWAY_IP" 2>/dev/null || true

# Rendered by agent-containers from gateway.nft next to this file and the
# box's gateway.toml.
nft -f /etc/agent-containers/gateway.nft

# PID 1 gets no default signal handling; stop at once on podman stop.
trap 'exit 0' TERM INT
while :; do
  sleep 3600 &
  wait $!
done
