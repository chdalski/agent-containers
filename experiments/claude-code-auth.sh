#!/usr/bin/env bash
# What Claude Code sends with placeholder credentials, and to which hosts:
# an internal network without a way out, a DNS server (dnsmasq) that
# points every name at a recorder (Caddy with a CA of its own, on-demand
# certificates), and the host's claude binary in a client container that
# trusts the recorder's CA through the system store. No real credential
# is used; the recorder answers every request with 401.
#
#   apikey       ANTHROPIC_API_KEY
#   authtoken    ANTHROPIC_AUTH_TOKEN
#   oauthtoken   CLAUDE_CODE_OAUTH_TOKEN (what claude setup-token makes)
#   login        a .credentials.json as /login writes it, still valid
#   expired      the same, expired: the refresh request and its body
#
# Prints, per case, each request (method, host, path, the auth headers)
# and the names the client looked up.
#
# Needs: podman, python3, claude on the host, the base image
# (agent-containers-base, from box up). Builds the image cca-dns, starts
# cca-rec, cca-dns and the network cca-net, and removes them.

set -uo pipefail

NET=cca-net
IMAGE=localhost/agent-containers-base:ubuntu-26.04
WORK=$(mktemp -d)
cleanup() {
	podman rm -f -t 0 cca-rec cca-dns >/dev/null 2>&1
	podman network rm $NET >/dev/null 2>&1
	rm -rf "$WORK"
}
trap cleanup EXIT
# Leftovers of an earlier run that was killed.
podman rm -f -t 0 cca-rec cca-dns >/dev/null 2>&1
podman network rm $NET >/dev/null 2>&1
mkdir -p "$WORK/data" "$WORK/logs"
# A copy: the host's binary keeps its SELinux label.
cp "$(readlink -f "$(command -v claude)")" "$WORK/claude"
"$WORK/claude" --version

printf 'FROM docker.io/library/alpine:3\nRUN apk add --no-cache dnsmasq\n' |
	podman build -q -t cca-dns -f - "$WORK" >/dev/null || exit 1
# No Podman DNS on the network: the client's --dns is the only resolver.
podman network create --internal --disable-dns --subnet 10.89.250.0/24 $NET >/dev/null

cat >"$WORK/Caddyfile" <<'EOF'
{
	admin off
	on_demand_tls {
		ask http://127.0.0.1:5555/
	}
	servers {
		log_credentials
	}
}
:5555 {
	respond 200
}
https:// {
	tls {
		issuer internal
		on_demand
	}
	log {
		output file /logs/access.json
		format json
	}
	header Content-Type application/json
	@token path /v1/oauth/token
	header @token X-Body "{http.request.body}"
	respond `{"type":"error","error":{"type":"authentication_error","message":"recorder"}}` 401
}
EOF
podman run -d --name cca-rec --network $NET --ip 10.89.250.10 \
	-v "$WORK/Caddyfile:/etc/caddy/Caddyfile:ro,z" -v "$WORK/data:/data:z" -v "$WORK/logs:/logs:z" \
	docker.io/library/caddy:2-alpine >/dev/null || exit 1
podman run -d --name cca-dns --network $NET --ip 10.89.250.11 localhost/cca-dns \
	dnsmasq -k --no-resolv --address=/#/10.89.250.10 --log-queries --log-facility=- >/dev/null || exit 1
CA=$WORK/data/caddy/pki/authorities/local/root.crt
for _ in $(seq 50); do [ -f "$CA" ] && break; sleep 0.2; done

credentials() { # $1: expiresAt in ms
	printf '{"claudeAiOauth":{"accessToken":"placeholder-access","refreshToken":"placeholder-refresh","expiresAt":%s,"scopes":["user:inference","user:profile"],"subscriptionType":"max"}}' "$1"
}

run() { # $1: case; $2: credentials file content or ""; the rest: variables
	local name=$1 file=$2
	shift 2
	: >"$WORK/logs/access.json"
	local seen
	seen=$(podman logs cca-dns 2>&1 | wc -l)
	local envs=()
	for e in "$@"; do envs+=(-e "$e"); done
	printf '%s' "$file" >"$WORK/credentials.json"
	podman run --rm --network $NET --dns 10.89.250.11 --entrypoint bash \
		-v "$WORK/claude:/usr/local/bin/claude:ro,z" \
		-v "$CA:/usr/local/share/ca-certificates/recorder.crt:ro,z" \
		-v "$WORK/credentials.json:/tmp/credentials.json:ro,z" \
		-e HOME=/tmp/home "${envs[@]}" "$IMAGE" -c '
			update-ca-certificates >/dev/null 2>&1; mkdir -p ~/.claude
			[ -s /tmp/credentials.json ] && cp /tmp/credentials.json ~/.claude/.credentials.json
			timeout 60 claude -p hi >/tmp/out 2>&1; echo "claude exit $?: $(head -c 200 /tmp/out)"' 2>&1
	echo "== $name: requests"
	python3 -I - "$WORK/logs/access.json" <<'PY'
import json, sys
for line in open(sys.argv[1]):
    entry = json.loads(line)
    r = entry["request"]
    auth = {k: v[0][:60] for k, v in r.get("headers", {}).items()
            if k.lower() in ("authorization", "x-api-key", "anthropic-beta")}
    print(f"  {r['method']} {r['host']}{r['uri'][:70]} {auth}")
    body = entry.get("resp_headers", {}).get("X-Body")
    if body:
        print(f"    body: {body[0][:300]}")
PY
	echo "== $name: names looked up"
	podman logs cca-dns 2>&1 | tail -n +"$((seen + 1))" | grep -o 'query\[A\] [^ ]*' | sort | uniq -c
}

cases=${*:-apikey authtoken oauthtoken login expired}
for c in $cases; do
	case $c in
	apikey) run apikey "" ANTHROPIC_API_KEY=placeholder-api-key ;;
	authtoken) run authtoken "" ANTHROPIC_AUTH_TOKEN=placeholder-auth-token ;;
	oauthtoken) run oauthtoken "" CLAUDE_CODE_OAUTH_TOKEN=placeholder-oauth-token ;;
	login) run login "$(credentials 4102444800000)" ;;
	expired) run expired "$(credentials 1000)" ;;
	*) echo "unknown case $c" >&2 ;;
	esac
done
