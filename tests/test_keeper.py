"""platform/sidecars/egress-proxy/keeper.py against a provider made up
here: it keeps the tokens, gives placeholders, refreshes with the kept
refresh token, and marks one the provider refused."""

import json
import socket
import subprocess
import sys
import threading
import time
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

import pytest

from cli.common import REPO_DIR

KEEPER = REPO_DIR / "platform" / "sidecars" / "egress-proxy" / "keeper.py"
ACCESS, REFRESH = "access-placeholder", "refresh-placeholder"


class Provider(BaseHTTPRequestHandler):
    """Hands out access-<n>/refresh-<n>; takes only the last refresh."""

    issued = 0
    requests: ClassVar[list] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Provider.requests.append((self.headers["Host"], body))
        Provider.authorization = self.headers.get("Authorization")
        if body["grant_type"] == "refresh_token" and body["refresh_token"] != (
            f"refresh-{Provider.issued}"
        ):
            return self.answer(400, {"error": "invalid_grant"})
        Provider.issued += 1
        n = Provider.issued
        self.answer(200, {"access_token": f"access-{n}", "refresh_token": f"refresh-{n}",
                          "expires_in": 28800})  # fmt: skip

    metadata: ClassVar[dict] = {}

    def do_GET(self):
        Provider.requests.append((self.headers["Host"], self.path))
        self.answer(200, Provider.metadata)

    def answer(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def keeper(tmp_path):
    Provider.issued, Provider.requests = 0, []
    provider = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=provider.serve_forever, daemon=True).start()
    port = free_port()
    login = {
        "name": "demo", "host": "auth.example.com", "path": "/token",
        "hosts": ["mcp.example.com"], "access": ACCESS, "refresh": REFRESH,
        "upstreams": {"auth.example.com": provider.server_address[1],
                      "mcp.example.com": provider.server_address[1]},
        "access_file": str(tmp_path / "access"), "refresh_file": str(tmp_path / "refresh"),
    }  # fmt: skip
    config = tmp_path / "logins.json"
    config.write_text(json.dumps({"port": port, "logins": [login]}))
    process = subprocess.Popen([sys.executable, str(KEEPER), str(config)])
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), 0.1).close()
            break
        except OSError:
            time.sleep(0.05)

    def post(body, headers=()):
        c = HTTPConnection("127.0.0.1", port)
        c.request("POST", "/token", json.dumps(body),
                  {"Host": "auth.example.com", "Content-Type": "application/json",
                   **dict(headers)})  # fmt: skip
        r = c.getresponse()
        return r.status, json.loads(r.read())

    def get(host, path):
        c = HTTPConnection("127.0.0.1", port)
        c.request("GET", path, headers={"Host": host})
        r = c.getresponse()
        return r.status, json.loads(r.read())

    post.get = get
    yield post, tmp_path
    process.terminate()
    process.wait()
    provider.shutdown()


def test_login_keeps_the_tokens_and_gives_placeholders(keeper):
    post, files = keeper
    status, answer = post({"grant_type": "authorization_code", "code": "c"})
    assert status == 200
    assert (answer["access_token"], answer["refresh_token"]) == (ACCESS, REFRESH)
    assert answer["expires_in"] == 28800
    assert (files / "access").read_text() == "Bearer access-1"
    assert (files / "refresh").read_text() == "refresh-1"
    assert (files / "refresh").stat().st_mode & 0o777 == 0o600


def test_a_refresh_with_the_placeholder_uses_the_kept_token(keeper):
    post, files = keeper
    post({"grant_type": "authorization_code", "code": "c"})
    status, answer = post({"grant_type": "refresh_token", "refresh_token": REFRESH})
    assert status == 200 and answer["refresh_token"] == REFRESH
    assert Provider.requests[-1][1]["refresh_token"] == "refresh-1"
    assert Provider.requests[-1][0] == "auth.example.com"
    assert (files / "access").read_text() == "Bearer access-2"
    assert (files / "refresh").read_text() == "refresh-2"


def test_a_refresh_token_from_the_host_is_used(keeper):
    # After a restart: login-sync.sh put the Secret Service's copy in.
    post, files = keeper
    Provider.issued = 7
    (files / "refresh").write_text("refresh-7")
    status, _ = post({"grant_type": "refresh_token", "refresh_token": REFRESH})
    assert status == 200
    assert (files / "access").read_text() == "Bearer access-8"


def test_without_a_kept_token_a_refresh_is_refused_here(keeper):
    post, _ = keeper
    status, answer = post({"grant_type": "refresh_token", "refresh_token": REFRESH})
    assert (status, answer) == (400, {"error": "invalid_grant"})
    assert Provider.requests == []


def test_a_refused_refresh_token_is_marked(keeper):
    post, files = keeper
    (files / "refresh").write_text("refresh-old")
    status, _ = post({"grant_type": "refresh_token", "refresh_token": REFRESH})
    assert status == 400
    assert (files / "refresh").read_text() == "-"
    # Marked as none: the next refresh is refused without asking.
    count = len(Provider.requests)
    assert post({"grant_type": "refresh_token", "refresh_token": REFRESH})[0] == 400
    assert len(Provider.requests) == count


def test_the_clients_own_credentials_pass(keeper):
    # client_secret_basic: the client's credentials from its registration.
    post, _ = keeper
    post(
        {"grant_type": "authorization_code", "code": "c"},
        {"Authorization": "Basic Y2xpZW50"},
    )
    assert Provider.authorization == "Basic Y2xpZW50"


GOOD = {
    "resource": "https://mcp.example.com/",
    "authorization_servers": ["https://auth.example.com/"],
    "token_endpoint": "https://auth.example.com/token",
}


@pytest.mark.parametrize("path", ["/.well-known/oauth-protected-resource",
                                  "/.well-known/oauth-authorization-server"])  # fmt: skip
def test_metadata_within_the_login_passes(keeper, path):
    post, _ = keeper
    Provider.metadata = GOOD
    assert post.get("mcp.example.com", path) == (200, GOOD)
    assert Provider.requests[-1] == ("mcp.example.com", path)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            {"authorization_servers": ["https://elsewhere.example/"]},
            "elsewhere.example",
        ),
        ({"token_endpoint": "https://elsewhere.example/token"}, "elsewhere.example"),
        ({"token_endpoint": "https://auth.example.com/v2/token"}, "/v2/token"),
    ],
)
def test_metadata_past_the_proxy_is_blocked(keeper, change, message):
    post, _ = keeper
    Provider.metadata = {**GOOD, **change}
    status, answer = post.get(
        "mcp.example.com", "/.well-known/oauth-authorization-server"
    )
    assert status == 502
    assert answer["error"] == "login_not_kept_by_the_proxy"
    assert message in answer["error_description"]
