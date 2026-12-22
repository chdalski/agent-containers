#!/usr/bin/env python3
"""The egress proxy's keeper of subscription logins (box.toml: logins).

Caddy sends each login's token endpoint here (login and refresh). The
keeper passes the request on to the provider, through Caddy's plain
listener for that login (Caddy resolves the real address; in the proxy the
provider's names point to the proxy itself), and keeps the tokens of the
answer: the access token in <tokens>/login-<name>-access as "Bearer
<token>", which Caddy sets on the login's hosts in place of the
placeholder; the refresh token in <tokens>/login-<name>-refresh, which
the host copies into its Secret Service and back after a restart
(platform/host/login-sync.sh). The sandbox gets the answer with
placeholders instead of both tokens.

A refresh with the refresh placeholder gets the real refresh token from
its file. Files are replaced by rename: Caddy and the host read them while
the keeper writes. Logs name grant types and status, never values.
"""

import http.client
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlencode

CONFIG = sys.argv[1] if len(sys.argv) > 1 else "/etc/caddy/logins.json"
with open(CONFIG) as f:
    SETTINGS = json.load(f)
LOGINS = {entry["host"]: entry for entry in SETTINGS["logins"]}
LOCK = threading.Lock()
# A refresh token the provider refused: kept as such, so that the host's
# copy follows and none goes back in after a restart.
NONE = "-"


def write(path, value):
    new = path + ".new"
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value)
    os.rename(new, path)


def read(path):
    try:
        with open(path) as f:
            value = f.read().strip()
    except FileNotFoundError:
        return ""
    return "" if value == NONE else value


def log(login, text):
    print(f"keeper: {login['name']}: {text}", flush=True)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        host = self.headers.get("Host", "").split(":")[0]
        login = LOGINS.get(host)
        if login is None:
            return self.answer(404, b'{"error":"not_found"}', "application/json")
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        as_json = "json" in self.headers.get("Content-Type", "")
        # Serialised: a refresh replaces the refresh token the next one uses.
        with LOCK:
            self.exchange(login, body, as_json)

    def exchange(self, login, body, json_body):
        if json_body:
            try:
                data = json.loads(body)
            except ValueError:
                data = None
        else:
            data = dict(parse_qsl(body.decode(errors="replace")))
        grant = data.get("grant_type", "?") if isinstance(data, dict) else "?"
        if isinstance(data, dict) and data.get("refresh_token") == login["refresh"]:
            real = read(login["refresh_file"])
            if not real:
                log(login, f"{grant}: no refresh token kept; log in again")
                return self.answer(
                    400, b'{"error":"invalid_grant"}', "application/json"
                )
            data["refresh_token"] = real
        if isinstance(data, dict):
            if json_body:
                body = json.dumps(data).encode()
            else:
                body = urlencode(data).encode()
        headers = {
            k: v
            for k, v in self.headers.items()
            # authorization: a client's own credentials at the token
            # endpoint (client_secret_basic), never a token the keeper keeps.
            if k.lower()
            in (
                "content-type",
                "user-agent",
                "accept",
                "anthropic-beta",
                "authorization",
            )
        }
        headers["Host"] = login["host"]
        upstream = http.client.HTTPConnection("127.0.0.1", login["port"], timeout=60)
        try:
            upstream.request("POST", login["path"], body, headers)
            response = upstream.getresponse()
            status, answer = response.status, response.read()
            kind = response.headers.get("Content-Type", "application/json")
        except OSError as e:
            log(login, f"{grant}: provider unreachable: {e}")
            return self.answer(502, b'{"error":"bad_gateway"}', "application/json")
        finally:
            upstream.close()
        kept = False
        try:
            tokens = json.loads(answer)
        except ValueError:
            tokens = None
        if isinstance(tokens, dict) and tokens.get("access_token"):
            write(login["access_file"], "Bearer " + tokens["access_token"])
            tokens["access_token"] = login["access"]
            # Some providers (Google) answer a refresh without a new one:
            # the kept one stays valid.
            if tokens.get("refresh_token"):
                write(login["refresh_file"], tokens["refresh_token"])
                tokens["refresh_token"] = login["refresh"]
            answer = json.dumps(tokens).encode()
            kept = True
        elif status in (400, 401) and grant == "refresh_token":
            # A refresh token the provider no longer takes.
            write(login["refresh_file"], NONE)
        log(login, f"{grant}: provider {status}, tokens kept: {kept}")
        self.answer(status, answer, kind)

    def answer(self, status, body, kind):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


ThreadingHTTPServer(("127.0.0.1", SETTINGS["port"]), Handler).serve_forever()
