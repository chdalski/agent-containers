#!/usr/bin/env python3
"""The egress proxy's keeper of logins (box.toml: logins).

Two kinds of login:

- The agent's (claude, a login with token_endpoint): the agent logs in
  itself. Caddy sends the login's token endpoint here; the keeper passes
  the request on to the provider and keeps the tokens of the answer: the
  access token in <tokens>/login-<name>-access as "Bearer <token>", which
  Caddy sets on the login's hosts in place of the placeholder; the
  refresh token in <tokens>/login-<name>-refresh. The sandbox gets the
  answer with placeholders. A refresh with the refresh placeholder gets
  the real refresh token from its file. The keeper also checks the OAuth
  metadata on the login's hosts: none may send the agent to a token
  endpoint past the proxy.
- The proxy's (a login by an MCP server's url): the agent never logs in.
  `agent-containers box login` runs `keeper.py <config> start <name>
  <redirect>` and `… finish <name> <code> <state>` in the proxy: the
  keeper registers a client (dynamic client registration), gives the URL
  for the browser and exchanges the code (PKCE). Caddy sets the access
  token on every request to the server and hides the login from the
  sandbox; the keeper refreshes the token before it expires. Its refresh
  file holds JSON: the refresh token, the client and the expiry.

The host copies each refresh file into its Secret Service and back after
a restart (platform/host/login-sync.sh). The keeper reaches a provider
through Caddy's plain listener for the host (in the proxy the provider's
names point to the proxy itself), other hosts directly. Files are
replaced by rename: Caddy and the host read them while the keeper
writes. Logs name grant types and status, never values.
"""

import base64
import hashlib
import http.client
import json
import os
import re
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlencode, urlsplit

SETTINGS = {"port": 0, "logins": []}
# Every host of a login: its token endpoint's and those of its hosts.
LOGINS = {}
LOCK = threading.Lock()
# A proxy's login: refreshed this long before its access token expires.
EARLY = 300
# Often: after a restart the proxy answers 503 until the first refresh.
CHECK_EVERY = 2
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


def load(path):
    with open(path) as f:
        SETTINGS.update(json.load(f))
    LOGINS.clear()
    LOGINS.update(
        {host: entry for entry in SETTINGS["logins"] for host in entry["upstreams"]}
    )


def request(login, url, body, headers):
    """POST to the provider; (status, parsed JSON or None). Through
    Caddy's plain listener for a host of the login, otherwise directly."""
    parts = urlsplit(url)
    host = parts.hostname
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    if host in login["upstreams"]:
        connection = http.client.HTTPConnection(
            "127.0.0.1", login["upstreams"][host], timeout=60
        )
    else:
        connection = http.client.HTTPSConnection(host, parts.port or 443, timeout=60)
    try:
        connection.request(
            "POST",
            path,
            body,
            {"Host": host, "Accept": "application/json", **headers},
        )
        response = connection.getresponse()
        status, answer = response.status, response.read()
    finally:
        connection.close()
    try:
        data = json.loads(answer)
    except ValueError:
        data = None
    return status, data if isinstance(data, dict) else None


def form(login, url, fields):
    return request(
        login,
        url,
        urlencode({k: v for k, v in fields.items() if v}).encode(),
        {"Content-Type": "application/x-www-form-urlencoded"},
    )


# A proxy's login


def state(login):
    """The kept refresh token, client and expiry, or None."""
    try:
        data = json.loads(read(login["refresh_file"]) or "null")
    except ValueError:
        return None
    return data if isinstance(data, dict) and data.get("refresh_token") else None


def keep(login, tokens, client, now=None, scope=None):
    """Keeps the tokens of a token endpoint's answer; the old refresh token
    if the answer has none. scope: what the login asked for (the next
    login asks for it again); None keeps the old."""
    now = time.time() if now is None else now
    old = state(login) or {}
    write(login["access_file"], "Bearer " + tokens["access_token"])
    write(
        login["refresh_file"],
        json.dumps(
            {
                "refresh_token": tokens.get("refresh_token")
                or old.get("refresh_token"),
                "client": client,
                "expires_at": int(now + int(tokens.get("expires_in") or 3600)),
                "scope": old.get("scope", "") if scope is None else scope,
            }
        ),
    )


# A scope token (RFC 6749 3.3), and how many the server may ask for.
SCOPE_TOKEN = re.compile(r"[\x21\x23-\x5b\x5d-\x7e]{1,200}")
STEP_UP_MOST = 50


def wanted_scope(login):
    """What the next login asks for: the server's published scopes, what
    the last login asked for, and what the server asked for since (its 403
    insufficient_scope; MCP spec: the union of them)."""
    kept = (state(login) or {}).get("scope", "")
    asked = read(login.get("step_up_file", "")) if login.get("step_up_file") else ""
    tokens = " ".join([login.get("scope", ""), kept, asked or ""]).split()
    return list(dict.fromkeys(tokens))


def step_up(login, challenge):
    """A server's 403 insufficient_scope (Caddy: step_up): keeps the scope
    it asks for, for the next box login; (status, text) for the agent."""
    found = re.search(r'scope="([^"]*)"', challenge or "")
    asked = found.group(1).split() if found else []
    if (
        not asked
        or len(asked) > STEP_UP_MOST
        or not all(SCOPE_TOKEN.fullmatch(t) for t in asked)
    ):
        log(login, "403 insufficient_scope without a usable scope")
        return 403, f"the server refused: the login {login['name']} lacks rights\n"
    have = wanted_scope(login)
    new = [t for t in asked if t not in have]
    if new:
        earlier = (read(login["step_up_file"]) or "").split()
        write(login["step_up_file"], " ".join(dict.fromkeys(earlier + new)))
        log(
            login,
            f"the server asks for scope {' '.join(new)}: log in again: "
            f"agent-containers box login <box> {login['name']}",
        )
    return 403, (
        f"the login {login['name']} needs more rights ({' '.join(asked)}): "
        f"log in again on the host: agent-containers box login <box> {login['name']}\n"
    )


def client_fields(client):
    return {
        "client_id": client["client_id"],
        "client_secret": client.get("client_secret", ""),
    }


def refresh(login, now=None):
    """Refreshes a proxy's login when its access token is missing (after a
    restart) or expires soon. Returns what it did, for the log."""
    now = time.time() if now is None else now
    kept = state(login)
    if kept is None:
        return None
    if os.path.exists(login["access_file"]) and now < kept["expires_at"] - EARLY:
        return None
    with LOCK:
        try:
            status, tokens = form(
                login,
                login["token_endpoint"],
                {
                    "grant_type": "refresh_token",
                    "refresh_token": kept["refresh_token"],
                    "resource": login.get("resource", ""),
                    **client_fields(kept["client"]),
                },
            )
        except OSError as e:
            return f"refresh_token: provider unreachable: {e}"
        if tokens and tokens.get("access_token"):
            keep(login, tokens, kept["client"], now)
            return f"refresh_token: provider {status}, tokens kept: True"
        if status in (400, 401):
            write(login["refresh_file"], NONE)
            try:
                os.unlink(login["access_file"])
            except FileNotFoundError:
                pass
            return (
                f"refresh_token: provider {status}; log in again: "
                f"agent-containers box login <box> {login['name']}"
            )
        return f"refresh_token: provider {status}, tokens kept: False"


def refresher():
    while True:
        for login in SETTINGS["logins"]:
            if login.get("proxy"):
                try:
                    done = refresh(login)
                except Exception as e:  # noqa: BLE001 - keep refreshing the others
                    done = f"refresh failed: {e!r}"
                if done:
                    log(login, done)
        time.sleep(CHECK_EVERY)


def by_name(name):
    for login in SETTINGS["logins"]:
        if login["name"] == name and login.get("proxy"):
            return login
    sys.exit(f"keeper: no login {name} kept by the proxy")


def start(name, redirect):
    """Registers a client and prints the URL for the browser; keeps what
    finish needs in <tokens>/login-<name>-pending."""
    login = by_name(name)
    registration = {
        "client_name": "agent-containers",
        "redirect_uris": [redirect],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
    }
    if not login.get("registration_endpoint"):
        sys.exit(f"keeper: {name}: the server offers no client registration")
    client = None
    # A public client first; a server that wants a secret gets asked again.
    for method in ("none", "client_secret_post"):
        status, client = request(
            login,
            login["registration_endpoint"],
            json.dumps({**registration, "token_endpoint_auth_method": method}).encode(),
            {"Content-Type": "application/json"},
        )
        if client and client.get("client_id"):
            break
    else:
        sys.exit(
            f"keeper: {name}: the server refused the client registration ({status})"
        )
    client = {k: client[k] for k in ("client_id", "client_secret") if client.get(k)}
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    nonce = secrets.token_urlsafe(16)
    scope = " ".join(wanted_scope(login))
    write(
        login["pending_file"],
        json.dumps(
            {
                "client": client,
                "verifier": verifier,
                "state": nonce,
                "redirect": redirect,
                "scope": scope,
            }
        ),
    )
    query = {
        "response_type": "code",
        "client_id": client["client_id"],
        "redirect_uri": redirect,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": nonce,
        "scope": scope,
        "resource": login.get("resource", ""),
    }
    print(
        login["authorization_endpoint"]
        + "?"
        + urlencode({k: v for k, v in query.items() if v})
    )


def finish(name, code, nonce):
    login = by_name(name)
    try:
        pending = json.loads(read(login["pending_file"]))
    except ValueError:
        sys.exit(f"keeper: {name}: no login started")
    if not secrets.compare_digest(pending["state"], nonce):
        sys.exit(f"keeper: {name}: the browser's answer belongs to another login")
    status, tokens = form(
        login,
        login["token_endpoint"],
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": pending["redirect"],
            "code_verifier": pending["verifier"],
            "resource": login.get("resource", ""),
            **client_fields(pending["client"]),
        },
    )
    os.unlink(login["pending_file"])
    if not (tokens and tokens.get("access_token")):
        error = (tokens or {}).get("error", "")
        sys.exit(f"keeper: {name}: the server refused the code ({status} {error})")
    keep(login, tokens, pending["client"], scope=pending.get("scope", ""))
    try:
        os.unlink(login["step_up_file"])
    except (FileNotFoundError, KeyError):
        pass
    log(login, f"authorization_code: provider {status}, tokens kept: True")


def check(login, metadata):
    """What in a server's metadata sends the agent past the proxy, or None."""
    for server in metadata.get("authorization_servers") or []:
        host = urlsplit(str(server)).hostname
        if host not in login["upstreams"]:
            return (
                f"it names the authorization server {server}, which is not a host "
                f"of the login {login['name']}; fix the login in box.toml"
            )
    endpoint = metadata.get("token_endpoint")
    if endpoint is not None:
        parts = urlsplit(str(endpoint))
        expected = (login["host"], login["path"].rstrip("/"))
        if (parts.hostname, parts.path.rstrip("/")) != expected:
            return (
                f"it names the token endpoint {endpoint}, not the login's "
                f"{login['host']}{login['path']}; fix the login in box.toml"
            )
    return None


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        """A server's OAuth metadata, checked: it must not send the agent
        to a token endpoint the proxy does not answer, where the agent
        would get the real tokens. Or, from Caddy's step_up, a server's 403
        insufficient_scope (the sandbox cannot reach /step-up/: Caddy sends
        only metadata and token endpoints here)."""
        if self.path.startswith("/step-up/"):
            name = self.path[len("/step-up/") :]
            login = next(
                (g for g in SETTINGS["logins"] if g["name"] == name and g.get("proxy")),
                None,
            )
            if login is None:
                return self.answer(404, b"no such login\n", "text/plain")
            with LOCK:
                status, text = step_up(login, self.headers.get("X-Challenge"))
            return self.answer(status, text.encode(), "text/plain; charset=utf-8")
        host = self.headers.get("Host", "").split(":")[0]
        login = LOGINS.get(host)
        if login is None:
            return self.answer(404, b'{"error":"not_found"}', "application/json")
        status, answer, kind = self.upstream(login, host, "GET", self.path, None, {})
        if status is None:
            return
        try:
            metadata = json.loads(answer)
        except ValueError:
            metadata = None
        problem = check(login, metadata) if isinstance(metadata, dict) else None
        if problem:
            log(login, f"{host}{self.path}: blocked: {problem}")
            body = json.dumps(
                {"error": "login_not_kept_by_the_proxy", "error_description": problem}
            ).encode()
            return self.answer(502, body, "application/json")
        self.answer(status, answer, kind)

    def upstream(self, login, host, method, path, body, headers):
        """The request to the provider through Caddy's plain listener for
        the host; (None, …) after answering 502 itself."""
        headers = {**headers, "Host": host}
        connection = http.client.HTTPConnection(
            "127.0.0.1", login["upstreams"][host], timeout=60
        )
        try:
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            return (
                response.status,
                response.read(),
                response.headers.get("Content-Type", "application/json"),
            )
        except OSError as e:
            log(login, f"{host}: provider unreachable: {e}")
            self.answer(502, b'{"error":"bad_gateway"}', "application/json")
            return None, None, None
        finally:
            connection.close()

    def do_POST(self):
        host = self.headers.get("Host", "").split(":")[0]
        login = LOGINS.get(host)
        if login is None or host != login["host"]:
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
        status, answer, kind = self.upstream(
            login, login["host"], "POST", login["path"], body, headers
        )
        if status is None:
            return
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


def main(argv):
    load(argv[1] if len(argv) > 1 else "/etc/caddy/logins.json")
    if len(argv) > 2:
        if argv[2] == "start" and len(argv) == 5:
            return start(argv[3], argv[4])
        if argv[2] == "finish" and len(argv) == 6:
            return finish(argv[3], argv[4], argv[5])
        sys.exit(
            "usage: keeper.py CONFIG [start NAME REDIRECT | finish NAME CODE STATE]"
        )
    threading.Thread(target=refresher, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", SETTINGS["port"]), Handler).serve_forever()


if __name__ == "__main__":
    main(sys.argv)
