#!/usr/bin/env bash
# Tokens through Caddy's admin API instead of the environment or a file:
# the proxy listens for its admin API on a Unix socket, and a writer
# replaces the Authorization header's value in the running configuration
# (PATCH). A Caddy container as the proxy (JSON configuration), a second
# one as the upstream: an echo site and a large file.
#
#   patch       the next request carries the new value
#   keepalive   whether a client connection outlives a change
#   download    a slow download through the proxy while the value changes
#   many        200 changes while a client asks: on one kept connection, on
#               a new connection per request, with curl; wrong values and
#               failed requests
#   cost        time of one change
#   readback    whether GET /config shows the token
#   autosave    whether Caddy writes the token to disk (autosave.json),
#               by default and with "persist": false
#   github      optional, with a real token: a wrong token, then the right
#               one, against api.github.com
#
# The github check needs TAR_REPO (owner/name, a private repository the
# token reaches) and TAR_SECRET (the attributes for secret-tool lookup, e.g.
# "service agent-containers id <box ID> key github host github.com"). The
# token goes from secret-tool straight to the admin socket; nothing prints
# it. It runs only with "persist": false, so the token stays off the disk.
#
# Needs: podman, python3, curl, docker.io/library/caddy:2-alpine. Starts the
# containers tar-proxy and tar-up and the network tar-net, and removes them.

# shellcheck disable=SC2015 # result never fails
set -uo pipefail

IMAGE=docker.io/library/caddy:2-alpine
WORK=$(mktemp -d)
SOCK=$WORK/admin/caddy.sock
cleanup() {
	podman rm -f -t 0 tar-proxy tar-up >/dev/null 2>&1
	podman network rm tar-net >/dev/null 2>&1
	rm -rf "$WORK"
}
trap cleanup EXIT

result() { printf '%-10s %-4s %s\n' "$1" "$2" "$3"; }
mkdir -p "$WORK/admin"

config() { # $1: "persist" true or false
	cat <<EOF
{
  "admin": {"listen": "unix//run/admin/caddy.sock", "config": {"persist": $1}},
  "apps": {"http": {"servers": {
    "echo": {"listen": [":8080"], "automatic_https": {"disable": true},
      "routes": [{"handle": [
        {"handler": "headers", "request": {"set": {"Authorization": ["Bearer one"]}}},
        {"handler": "reverse_proxy", "upstreams": [{"dial": "tar-up:9090"}]}]}]},
    "big": {"listen": [":8081"], "automatic_https": {"disable": true},
      "routes": [{"handle": [
        {"handler": "headers", "request": {"set": {"Authorization": ["Bearer one"]}}},
        {"handler": "reverse_proxy", "upstreams": [{"dial": "tar-up:9091"}]}]}]},
    "github": {"listen": [":8082"], "automatic_https": {"disable": true},
      "routes": [{"handle": [
        {"handler": "headers", "request": {"set": {
          "Authorization": ["Bearer wrong"], "Host": ["api.github.com"]}}},
        {"handler": "reverse_proxy", "transport": {"protocol": "http", "tls": {}},
         "upstreams": [{"dial": "api.github.com:443"}]}]}]}
  }}}
}
EOF
}

start() { # $1: persist
	podman rm -f -t 0 tar-proxy >/dev/null 2>&1
	rm -f "$SOCK"
	config "$1" >"$WORK/caddy.json"
	podman run -d --name tar-proxy --network tar-net \
		-p 127.0.0.1::8080 -p 127.0.0.1::8081 -p 127.0.0.1::8082 \
		-v "$WORK/caddy.json:/etc/caddy/caddy.json:ro,z" -v "$WORK/admin:/run/admin:z" \
		$IMAGE caddy run --config /etc/caddy/caddy.json >/dev/null || exit 1
	P_ECHO=$(podman port tar-proxy 8080 | cut -d: -f2)
	P_BIG=$(podman port tar-proxy 8081 | cut -d: -f2)
	P_GH=$(podman port tar-proxy 8082 | cut -d: -f2)
	for _ in $(seq 50); do curl -sf "http://127.0.0.1:$P_ECHO/" >/dev/null && break; sleep 0.2; done
}

podman network create tar-net >/dev/null
cat >"$WORK/Caddyfile.up" <<'EOF'
{
	admin off
	auto_https off
}
:9090 {
	respond "[{http.request.header.Authorization}]"
}
:9091 {
	root * /srv
	file_server
}
EOF
podman run -d --name tar-up --network tar-net --tmpfs /srv \
	-v "$WORK/Caddyfile.up:/etc/caddy/Caddyfile:ro,z" $IMAGE >/dev/null || exit 1
podman exec tar-up sh -c 'head -c 52428800 /dev/urandom >/srv/big && sha256sum /srv/big' | cut -d' ' -f1 >"$WORK/big.sha"
start true

# The client and the admin calls. Prints result lines.
python3 -I - "$P_ECHO" "$P_BIG" "$WORK/big.sha" "$SOCK" <<'EOF' | while read -r n s r; do result "$n" "$s" "$r"; done
import hashlib, http.client, json, socket, subprocess, sys, threading, time
p_echo, p_big = map(int, sys.argv[1:3])
want_sha, sock_path = open(sys.argv[3]).read().strip(), sys.argv[4]
PATH = "/config/apps/http/servers/{}/routes/0/handle/0/request/set/Authorization"

class Unix(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX); self.sock.connect(sock_path)

def admin(method, path, body=None):
    c = Unix("localhost")
    c.request(method, path, body=body, headers={"Content-Type": "application/json"})
    r = c.getresponse(); data = r.read(); c.close(); return r.status, data

def set_value(server, value):
    status, data = admin("PATCH", PATH.format(server), json.dumps([value]).encode())
    assert status == 200, (status, data)

def out(name, ok, text):
    print(name, ("ok" if ok else "FAIL") if ok is not None else "info", text, flush=True)

c = http.client.HTTPConnection("127.0.0.1", p_echo)
def ask():
    c.request("GET", "/"); return c.getresponse().read().decode()

first = ask(); sock = c.sock
set_value("echo", "Bearer two")
try:
    second = ask(); kept = c.sock is sock
except (http.client.HTTPException, OSError) as e:
    second, kept = f"error {type(e).__name__}", False
    c.close(); second = ask() + " after reconnect"
out("patch", second.startswith("[Bearer two]"), f"before {first}, after {second}")
out("keepalive", None, "connection kept" if kept else "connection closed by the change")

# A download at 10 MB/s (5 s); the value changes after 1 s.
got = {}
def download():
    d = http.client.HTTPConnection("127.0.0.1", p_big); d.request("GET", "/big")
    r = d.getresponse(); h = hashlib.sha256(); n = 0
    try:
        while chunk := r.read(65536):
            h.update(chunk); n += len(chunk); time.sleep(65536 / 10e6)
        got["r"] = (n, h.hexdigest() == want_sha, None)
    except Exception as e:
        got["r"] = (n, False, type(e).__name__)
t = threading.Thread(target=download); t.start(); time.sleep(1)
set_value("big", "Bearer two")
t.join()
n, same, err = got["r"]
out("download", same, f"{n} bytes, checksum {'same' if same else 'differs'}" + (f", {err}" if err else ""))

# 200 changes, 20 ms apart, while a client asks: on one kept connection
# (reconnecting after an error), on a new connection per request, and with
# curl (libcurl, as git uses it), which reuses its connection.
import collections, subprocess
values = {"[Bearer a]", "[Bearer b]"}
set_value("echo", "Bearer a")
def run(client):
    global stop
    stop = False; stats = {"n": 0, "wrong": 0, "errors": collections.Counter()}
    t = threading.Thread(target=client, args=(stats,)); t.start()
    took = 0
    for i in range(200):
        s = time.perf_counter(); set_value("echo", "Bearer " + "ab"[i % 2])
        took += time.perf_counter() - s; time.sleep(0.02)
    stop = True; t.join()
    return stats, took / 200
def kept(stats):
    k = http.client.HTTPConnection("127.0.0.1", p_echo)
    while not stop:
        try:
            k.request("GET", "/"); body = k.getresponse().read().decode()
            stats["n"] += 1; stats["wrong"] += body not in values
        except (http.client.HTTPException, OSError) as e:
            stats["errors"][type(e).__name__] += 1; k.close()
def fresh(stats):
    while not stop:
        k = http.client.HTTPConnection("127.0.0.1", p_echo)
        try:
            k.request("GET", "/"); body = k.getresponse().read().decode()
            stats["n"] += 1; stats["wrong"] += body not in values
        except (http.client.HTTPException, OSError) as e:
            stats["errors"][type(e).__name__] += 1
        k.close()
def curl(stats):
    while not stop:
        r = subprocess.run(["curl", "-s", "-w", "%{http_code}\\n"]
            + ["-o", "/dev/null", f"http://127.0.0.1:{p_echo}/"] * 100,
            capture_output=True, text=True)
        codes = r.stdout.split()
        stats["n"] += len(codes)
        stats["errors"].update(f"HTTP {c}" for c in codes if c != "200")
        if r.returncode: stats["errors"][f"curl exit {r.returncode}"] += 1
for name, client in (("kept", kept), ("fresh", fresh), ("curl", curl)):
    stats, took = run(client)
    out("many", stats["wrong"] == 0 and not stats["errors"] if name != "kept" else None,
        f"{name}: {stats['n']} requests, {stats['wrong']} wrong, errors {dict(stats['errors'])}")
out("cost", None, f"{took * 1000:.1f} ms per change")

status, data = admin("GET", PATH.format("echo"))
out("readback", None, f"GET {PATH.format('echo')} -> {status} {data.decode().strip()}")

EOF

# Did a change reach the disk? Searched for the values, not printed.
autosave() {
	if ! podman exec tar-proxy test -f /config/caddy/autosave.json; then
		result autosave ok "$1: no autosave.json"
	elif podman exec tar-proxy grep -q "Bearer" /config/caddy/autosave.json; then
		result autosave FAIL "$1: autosave.json holds the Authorization values"
	else
		result autosave info "$1: autosave.json without them"
	fi
}
autosave "persist true (default)"
start false
python3 -I - "$SOCK" <<'EOF'
import http.client, socket, sys
class Unix(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX); self.sock.connect(sys.argv[1])
c = Unix("localhost")
c.request("PATCH", "/config/apps/http/servers/echo/routes/0/handle/0/request/set/Authorization",
    body=b'["Bearer three"]', headers={"Content-Type": "application/json"})
assert c.getresponse().status == 200
EOF
autosave "persist false"

if [ -z "${TAR_REPO:-}" ] || [ -z "${TAR_SECRET:-}" ]; then
	result github skip "TAR_REPO and TAR_SECRET unset"
	exit 0
fi
# shellcheck disable=SC2086 # TAR_SECRET is a list of attributes
python3 -I - "$P_GH" "$SOCK" "$TAR_REPO" $TAR_SECRET <<'EOF' | while read -r n s r; do result "$n" "$s" "$r"; done
import http.client, json, socket, subprocess, sys
p_gh, sock_path, repo, attributes = int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4:]
class Unix(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX); self.sock.connect(sock_path)
def set_value(value):
    c = Unix("localhost")
    c.request("PATCH", "/config/apps/http/servers/github/routes/0/handle/0/request/set/Authorization",
        body=json.dumps([value]).encode(), headers={"Content-Type": "application/json"})
    assert c.getresponse().status == 200
g = http.client.HTTPConnection("127.0.0.1", p_gh)
def status():
    g.request("GET", f"/repos/{repo}", headers={"User-Agent": "token-admin-reload"})
    r = g.getresponse(); r.read(); return r.status
wrong = status()
token = subprocess.run(["secret-tool", "lookup", *attributes],
    capture_output=True, check=True).stdout.strip().decode()
set_value("Bearer " + token)
del token
try:
    right = status()
except (http.client.HTTPException, OSError):
    g.close(); right = status()
print("github", "ok" if wrong == 401 and right == 200 else "FAIL",
    f"wrong token {wrong}, right token {right}", flush=True)
EOF
