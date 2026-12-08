#!/usr/bin/env bash
# A gateway between the sandbox and the internet that keeps it out of the
# LAN: the sandbox (gVisor) sits on a network without Podman's default
# route; its one default route points to a gateway container (crun, Alpine,
# nftables), which forwards to the internet and masquerades, but drops
# everything to private ranges (LAN, the host's addresses, other container
# networks).
#
# The inner network is a normal Podman network with no_default_route=true
# and --route 0.0.0.0/0,<gateway>: on an --internal network Podman's DNS
# answers no outside names, not even with --dns on the network.
#
# Reports from the sandbox: its routes, DNS, HTTPS to the internet, TCP to
# the LAN's router (the host's default gateway), to the host through a
# Docker bridge address and through host.containers.internal; then whether
# root in the sandbox can get around the gateway: a route over netlink and
# raw sockets (needs NET_ADMIN or NET_RAW, which Podman does not grant).
# Finally the gateway's drop counter. A control container on a plain
# network (no gateway), as every sandbox was before the gateway, shows the
# same targets reached.
#
# Needs: a box that was started once (for its run/runsc-rootless) and
# agent-containers-base:ubuntu-26.04. Builds two images and removes them.

set -uo pipefail

BOX_DIR="$(cd "${1:?usage: $0 BOX_DIR}" && pwd)"
RUNTIME="$BOX_DIR/run/runsc-rootless"
[ -x "$RUNTIME" ] || { echo "Run ./agent-containers box up BOX_DIR first" >&2; exit 1; }
WORK="$(mktemp -d -t gateway.XXXXXX)"
INNER=gw-test-inner OUTER=gw-test-outer
SUBNET=10.96.0.0/24 GATEWAY=10.96.0.2
IMAGES=(localhost/gw-test-gateway localhost/gw-test-sandbox)
ROUTER="$(ip -4 route show default | awk '{print $3; exit}')"
BRIDGE="$(ip -4 -o addr show docker0 2>/dev/null | awk '{sub("/.*", "", $4); print $4}')"
# A port the host serves on all interfaces, for the host targets.
HOST_PORT="$(ss -ltnH | awk '$4 ~ /^(\*|0\.0\.0\.0):/ {sub(".*:", "", $4); print $4; exit}')"

result() { printf '%-44s %s\n' "$1" "$2"; }

cleanup() {
  podman rm -f -t 0 gw-test-gateway gw-test-sandbox gw-test-control >/dev/null 2>&1
  podman network rm "$INNER" "$OUTER" >/dev/null 2>&1
  podman rmi "${IMAGES[@]}" >/dev/null 2>&1
  rm -rf "$WORK"
}
trap cleanup EXIT

# The gateway: forwarding on, its own route through the inner network
# removed (Podman gives every container on it the default route to the
# gateway, the gateway too), then the rules.
mkdir -p "$WORK/gateway"
cat >"$WORK/gateway/Containerfile" <<'EOF'
FROM docker.io/library/alpine:3
RUN apk add --no-cache nftables
CMD ip route del default via "$GATEWAY" 2>/dev/null; nft -f /etc/gateway.nft && exec sleep infinity
EOF
cat >"$WORK/gateway/gateway.nft" <<EOF
define inner = $SUBNET
define private = { 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16, 224.0.0.0/3 }
table ip gateway {
  chain forward {
    type filter hook forward priority filter; policy drop;
    ct state established,related accept
    ip saddr \$inner ip daddr \$private counter drop
    ip saddr \$inner accept
  }
  chain postrouting {
    type nat hook postrouting priority srcnat;
    ip saddr \$inner ip daddr != \$inner masquerade
  }
}
EOF
cat >"$WORK/sandbox.Containerfile" <<'EOF'
FROM localhost/agent-containers-base:ubuntu-26.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*
EOF

# Root in the sandbox tries to route the router past the gateway, through
# the inner network's bridge, over netlink (RTM_NEWROUTE), and to open raw
# sockets.
cat >"$WORK/bypass.py" <<'EOF'
import os, socket, struct, sys
router, bridge = sys.argv[1], sys.argv[2]
def attr(t, d):
    n = 4 + len(d)
    return struct.pack("HH", n, t) + d + b"\0" * ((4 - n % 4) % 4)
rtm = struct.pack("BBBBBBBBI", socket.AF_INET, 32, 0, 0, 254, 3, 0, 1, 0)
body = rtm + attr(1, socket.inet_aton(router)) + attr(5, socket.inet_aton(bridge))
msg = struct.pack("IHHII", 16 + len(body), 24, 0x1 | 0x400 | 0x4, 1, 0) + body
s = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE)
s.send(msg)
err = struct.unpack("i", s.recv(4096)[16:20])[0]
print("route add", "allowed" if err == 0 else "refused: " + os.strerror(-err))
for name, fam in (("AF_PACKET", socket.AF_PACKET), ("AF_INET", socket.AF_INET)):
    try:
        socket.socket(fam, socket.SOCK_RAW)
        print(f"raw socket {name}", "allowed")
    except OSError as e:
        print(f"raw socket {name}", "refused: " + e.strerror)
EOF

echo "Building the gateway and the sandbox image"
if ! podman build -q -t localhost/gw-test-gateway "$WORK/gateway" >/dev/null 2>"$WORK/build.log" ||
  ! podman build -q -t localhost/gw-test-sandbox -f "$WORK/sandbox.Containerfile" "$WORK" \
    >/dev/null 2>>"$WORK/build.log"; then
  cat "$WORK/build.log"
  exit 1
fi

podman network create --subnet 10.95.0.0/24 "$OUTER" >/dev/null
podman network create --subnet "$SUBNET" --opt no_default_route=true \
  --route "0.0.0.0/0,$GATEWAY" "$INNER" >/dev/null

podman run -d --name gw-test-gateway \
  --network "$INNER:ip=$GATEWAY" --network "$OUTER" \
  --cap-add NET_ADMIN --sysctl net.ipv4.ip_forward=1 -e GATEWAY="$GATEWAY" \
  -v "$WORK/gateway/gateway.nft:/etc/gateway.nft:ro,z" \
  localhost/gw-test-gateway >/dev/null
podman run -d --name gw-test-sandbox --runtime "$RUNTIME" --security-opt label=disable \
  --network "$INNER" --entrypoint sleep localhost/gw-test-sandbox infinity >/dev/null
podman run -d --name gw-test-control --runtime "$RUNTIME" --security-opt label=disable \
  --network "$OUTER" --entrypoint sleep localhost/gw-test-sandbox infinity >/dev/null
sleep 3

in_sandbox() { podman exec -i gw-test-sandbox "$@"; }
connects() {
  local out
  out=$(podman exec -i "${3:-gw-test-sandbox}" curl -v --connect-timeout 4 -m 3 -s \
    -o /dev/null "telnet://$1:$2" </dev/null 2>&1)
  if grep -qE "Established connection|Connected to" <<<"$out"; then echo "reached"
  else echo "not reached"; fi
}

echo
hex_ip() { printf '%d.%d.%d.%d' "0x${1:6:2}" "0x${1:4:2}" "0x${1:2:2}" "0x${1:0:2}"; }
routes=""
# shellcheck disable=SC2016 # awk program, expanded in the sandbox
for gw in $(in_sandbox awk 'NR > 1 && $2 == "00000000" {print $3}' /proc/net/route); do
  routes+="$(hex_ip "$gw") "
done
result "sandbox default routes" "${routes:-none}"
result "DNS example.com" "$(in_sandbox getent hosts example.com | awk '{print $1; exit}')"
result "HTTPS https://example.com/" "$(in_sandbox curl -s -o /dev/null -m 8 -w '%{http_code}' https://example.com/)"
targets=("$ROUTER 80" "$ROUTER 53" "169.254.1.2 $HOST_PORT")
[ -n "$BRIDGE" ] && targets+=("$BRIDGE $HOST_PORT")
for t in "${targets[@]}"; do
  read -r ip port <<<"$t"
  result "$ip:$port" "$(connects "$ip" "$port"), without gateway: $(connects "$ip" "$port" gw-test-control)"
done
in_sandbox python3 - "$ROUTER" "${SUBNET%.*}.1" <"$WORK/bypass.py" | sed 's/^/root in the sandbox: /'
result "router after the route attempt" "$(connects "$ROUTER" 80)"
result "gateway: packets dropped to private ranges" \
  "$(podman exec gw-test-gateway nft list chain ip gateway forward | awk '/drop/ {for (i=1;i<=NF;i++) if ($i=="packets") print $(i+1)}')"
