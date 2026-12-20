#!/usr/bin/env bash
# Tokens from a file instead of the environment: Caddy's {file.<path>}
# placeholder in request_header, read at each request, so a token can be
# replaced while the egress proxy runs. One Caddy container (the proxy's
# image) with the tokens in a tmpfs, and an echo site behind it that answers
# with the Authorization header it got.
#
#   read        the header carries the file's content
#   newline     a trailing newline is dropped
#   keepalive   a replaced file reaches the next request on the same
#               client connection
#   atomic      requests while a writer replaces the file 2000 times: with
#               rename (mv) and with an overwrite in place (cat >)
#   missing     the file is gone: status and header
#   empty       the file is empty: status and header
#   cost        requests per second, {file.*} against {env.*}
#   logs        whether a token shows in the container's log
#   github      optional, with a real token: a wrong token, then the right
#               one on the same connection to api.github.com
#
# The github check needs TFR_REPO (owner/name, a private repository the
# token reaches) and TFR_SECRET (the attributes for secret-tool lookup, e.g.
# "service agent-containers id <box ID> key github host github.com"). The
# token goes from secret-tool straight into the container's tmpfs; nothing
# prints it.
#
# Needs: podman, python3, docker.io/library/caddy:2-alpine. Starts the
# container tfr-caddy and removes it.

# shellcheck disable=SC2015,SC2016 # result never fails; box commands expand in the container
set -uo pipefail

NAME=tfr-caddy
IMAGE=docker.io/library/caddy:2-alpine
WORK=$(mktemp -d)
trap 'podman rm -f -t 0 $NAME >/dev/null 2>&1; rm -rf "$WORK"' EXIT

result() { printf '%-10s %-4s %s\n' "$1" "$2" "$3"; }
check() { [ "$2" = "$3" ] && result "$1" ok "$4" || result "$1" FAIL "$4: got [$2], want [$3]"; }

cat >"$WORK/Caddyfile" <<'EOF'
{
	admin off
	auto_https off
}
:8080 {
	request_header Authorization "{file./run/tokens/auth}"
	reverse_proxy 127.0.0.1:9090
}
:8081 {
	request_header Authorization "{env.AUTH}"
	reverse_proxy 127.0.0.1:9090
}
:8082 {
	request_header Authorization "{file./run/tokens/github}"
	reverse_proxy https://api.github.com {
		header_up Host api.github.com
	}
}
:9090 {
	respond "[{http.request.header.Authorization}]"
}
EOF

podman run -d --name $NAME --tmpfs /run/tokens:mode=0700 -e AUTH="Bearer env" \
	-p 127.0.0.1::8080 -p 127.0.0.1::8081 -p 127.0.0.1::8082 \
	-v "$WORK/Caddyfile:/etc/caddy/Caddyfile:ro,z" $IMAGE >/dev/null || exit 1
port() { podman port $NAME "$1" | cut -d: -f2; }
P_FILE=$(port 8080) P_ENV=$(port 8081) P_GH=$(port 8082)
# Replaces the file as a writer would: a new file next to it, renamed.
put() { podman exec -i $NAME sh -c "umask 077; cat >/run/tokens/.$1 && mv /run/tokens/.$1 /run/tokens/$1"; }
get() { curl -s "http://127.0.0.1:$1/"; }
for _ in $(seq 50); do get "$P_FILE" >/dev/null && break; sleep 0.2; done

printf 'Bearer one' | put auth
check read "$(get "$P_FILE")" "[Bearer one]" "header from the file"

printf 'Bearer two\n' | put auth
check newline "$(get "$P_FILE")" "[Bearer two]" "trailing newline dropped"

# One client connection: request, replace the file, request again.
python3 -I - "$P_FILE" "$NAME" <<'EOF' | while read -r s r; do result keepalive "$s" "$r"; done
import http.client, subprocess, sys
port, name = int(sys.argv[1]), sys.argv[2]
c = http.client.HTTPConnection("127.0.0.1", port)
def ask():
    c.request("GET", "/"); return c.getresponse().read().decode()
first, sock = ask(), c.sock
subprocess.run(["podman", "exec", "-i", name, "sh", "-c",
    "cat >/run/tokens/.auth && mv /run/tokens/.auth /run/tokens/auth"],
    input=b"Bearer three", check=True)
second = ask()
ok = first == "[Bearer two]" and second == "[Bearer three]" and c.sock is sock
print("ok" if ok else "FAIL", f"same connection, before {first}, after {second}")
EOF

# Two long values, swapped 2000 times inside the container; meanwhile a
# client asks on one connection. Anything but one of the two is a torn read.
atomic() {
	local how=$1 write=$2
	# The first value is in place before the client starts.
	printf 'Bearer %s' "$(head -c 3000 /dev/zero | tr '\0' a)" | put auth
	podman exec $NAME sh -c "a=\$(head -c 3000 /dev/zero | tr '\\0' a); b=\$(head -c 3000 /dev/zero | tr '\\0' b)
		i=0; while [ \$i -lt 2000 ]; do
			for v in \"\$a\" \"\$b\"; do $write; done; i=\$((i+1)); done" &
	local writer=$!
	python3 -I - "$P_FILE" "$writer" <<'EOF' | while read -r r; do result atomic info "$how: $r"; done
import collections, http.client, os, sys
port, writer = int(sys.argv[1]), int(sys.argv[2])
good = {"[Bearer " + "a" * 3000 + "]", "[Bearer " + "b" * 3000 + "]"}
c = http.client.HTTPConnection("127.0.0.1", port)
n = bad = 0
seen, odd = set(), collections.Counter()
while True:
    c.request("GET", "/"); body = c.getresponse().read().decode()
    n += 1
    if body in good: seen.add(body[8])
    else: bad += 1; odd[f"{len(body) - 2} bytes"] += 1
    try: os.kill(writer, 0)
    except OSError: break
print(f"{n} requests, {bad} torn or empty {dict(odd)}, saw {''.join(sorted(seen))}")
EOF
	wait "$writer"
}
atomic mv 'printf "Bearer %s" "$v" >/run/tokens/.auth && mv /run/tokens/.auth /run/tokens/auth'
atomic overwrite 'printf "Bearer %s" "$v" >/run/tokens/auth'

podman exec $NAME rm -f /run/tokens/auth
r=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$P_FILE/")
result missing info "status $r, body $(get "$P_FILE")"

podman exec $NAME sh -c ': >/run/tokens/auth'
result empty info "status $(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$P_FILE/"), body $(get "$P_FILE")"

printf 'Bearer one' | put auth
python3 -I - "$P_FILE" "$P_ENV" <<'EOF' | while read -r r; do result cost info "$r"; done
import http.client, sys, time
for label, port in (("file", int(sys.argv[1])), ("env", int(sys.argv[2]))):
    c = http.client.HTTPConnection("127.0.0.1", port)
    t = time.perf_counter()
    for _ in range(3000):
        c.request("GET", "/"); c.getresponse().read()
    print(f"{label}: {3000 / (time.perf_counter() - t):.0f} requests/s")
EOF

if podman logs $NAME 2>&1 | grep -q "Bearer one\|aaaaaaaa"; then
	result logs FAIL "a token value in the container's log"
else
	result logs ok "no token value in the container's log"
fi

if [ -z "${TFR_REPO:-}" ] || [ -z "${TFR_SECRET:-}" ]; then
	result github skip "TFR_REPO and TFR_SECRET unset"
	exit 0
fi
printf 'Bearer wrong' | put github
# shellcheck disable=SC2086 # TFR_SECRET is a list of attributes
python3 -I - "$P_GH" "$NAME" "$TFR_REPO" $TFR_SECRET <<'EOF' | while read -r s r; do result github "$s" "$r"; done
import http.client, subprocess, sys
port, name, repo, attributes = int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4:]
c = http.client.HTTPConnection("127.0.0.1", port)
def status():
    c.request("GET", f"/repos/{repo}", headers={"User-Agent": "token-file-reload"})
    r = c.getresponse(); r.read(); return r.status
wrong, sock = status(), c.sock
token = subprocess.run(["secret-tool", "lookup", *attributes],
    capture_output=True, check=True).stdout.strip()
subprocess.run(["podman", "exec", "-i", name, "sh", "-c",
    "umask 077; cat >/run/tokens/.github && mv /run/tokens/.github /run/tokens/github"],
    input=b"Bearer " + token, check=True)
right = status()
ok = wrong == 401 and right == 200 and c.sock is sock
print("ok" if ok else "FAIL", f"same connection: wrong token {wrong}, right token {right}")
EOF
