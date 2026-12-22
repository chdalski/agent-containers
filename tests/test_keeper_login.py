"""keeper.py logs in itself (a login by url): against a server made up
here it registers a client, gives the browser's URL, exchanges the code
with PKCE, keeps the tokens out of everything it prints, and refreshes
before the access token expires."""

import base64
import hashlib
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar
from urllib.parse import parse_qs, parse_qsl, urlsplit

import pytest

from cli.common import REPO_DIR

KEEPER = REPO_DIR / "platform" / "sidecars" / "egress-proxy" / "keeper.py"
REDIRECT = "http://127.0.0.1:40000/callback"


class Server(BaseHTTPRequestHandler):
    """Registers public clients, takes a code once with its verifier, and
    a refresh token only as the last one it gave."""

    challenge = ""
    issued = 0
    seen: ClassVar[list] = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/register":
            data = json.loads(body)
            Server.seen.append(("register", data))
            return self.answer(201, {"client_id": "client-1", **data})
        fields = dict(parse_qsl(body.decode()))
        Server.seen.append(("token", fields))
        if fields["grant_type"] == "authorization_code":
            digest = hashlib.sha256(fields["code_verifier"].encode()).digest()
            if (
                base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
                != Server.challenge
            ):
                return self.answer(400, {"error": "invalid_grant"})
        elif fields["refresh_token"] != f"refresh-{Server.issued}":
            return self.answer(400, {"error": "invalid_grant"})
        Server.issued += 1
        n = Server.issued
        self.answer(200, {"access_token": f"access-{n}", "refresh_token": f"refresh-{n}",
                          "expires_in": 3600})  # fmt: skip

    def answer(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def keeper(tmp_path):
    Server.challenge, Server.issued, Server.seen = "", 0, []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    spec = importlib.util.spec_from_file_location("keeper", KEEPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    login = {
        "name": "demo", "host": "auth.example.com", "path": "/token",
        "hosts": ["mcp.example.com"], "proxy": True,
        "upstreams": {"auth.example.com": port, "mcp.example.com": port},
        "token_endpoint": "https://auth.example.com/token",
        "authorization_endpoint": "https://auth.example.com/authorize",
        "registration_endpoint": "https://auth.example.com/register",
        "scope": "read write", "resource": "https://mcp.example.com/",
        "access_file": str(tmp_path / "access"), "refresh_file": str(tmp_path / "refresh"),
        "pending_file": str(tmp_path / "pending"),
        "step_up_file": str(tmp_path / "step-up"),
    }  # fmt: skip
    config = tmp_path / "logins.json"
    config.write_text(json.dumps({"port": 0, "logins": [login]}))
    module.load(str(config))
    yield module, login, tmp_path
    server.shutdown()


def log_in(module, capsys):
    module.start("demo", REDIRECT)
    url = capsys.readouterr().out.strip()
    query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    Server.challenge = query["code_challenge"]
    module.finish("demo", "code-1", query["state"])
    return url, query


def test_login_registers_a_client_and_gives_the_browsers_url(keeper, capsys):
    module, _, _ = keeper
    url, query = log_in(module, capsys)
    assert url.startswith("https://auth.example.com/authorize?")
    assert query["client_id"] == "client-1"
    assert query["redirect_uri"] == REDIRECT
    assert query["code_challenge_method"] == "S256"
    assert (query["scope"], query["resource"]) == (
        "read write",
        "https://mcp.example.com/",
    )
    kind, registration = Server.seen[0]
    assert kind == "register"
    assert registration["redirect_uris"] == [REDIRECT]
    assert registration["token_endpoint_auth_method"] == "none"


def test_login_keeps_the_tokens_and_prints_none(keeper, capsys):
    module, _, files = keeper
    log_in(module, capsys)
    assert (files / "access").read_text() == "Bearer access-1"
    kept = json.loads((files / "refresh").read_text())
    assert kept["refresh_token"] == "refresh-1"
    assert kept["client"] == {"client_id": "client-1"}
    assert not (files / "pending").exists()
    out = capsys.readouterr().out
    assert "access-1" not in out and "refresh-1" not in out
    assert "authorization_code: provider 200, tokens kept: True" in out


def test_an_answer_of_another_login_is_refused(keeper, capsys):
    module, _, files = keeper
    module.start("demo", REDIRECT)
    capsys.readouterr()
    with pytest.raises(SystemExit, match="another login"):
        module.finish("demo", "code-1", "forged-state")
    assert not (files / "access").exists()


def test_refresh_waits_until_the_token_expires_soon(keeper, capsys):
    module, login, files = keeper
    log_in(module, capsys)
    expires = json.loads((files / "refresh").read_text())["expires_at"]
    assert module.refresh(login, now=expires - module.EARLY - 1) is None
    assert "provider 200" in module.refresh(login, now=expires - module.EARLY + 1)
    assert (files / "access").read_text() == "Bearer access-2"
    assert json.loads((files / "refresh").read_text())["refresh_token"] == "refresh-2"
    assert Server.seen[-1][1]["client_id"] == "client-1"


def test_after_a_restart_the_refresh_token_from_the_host_is_used(keeper, capsys):
    # login-sync.sh put the Secret Service's copy in; no access token yet.
    module, login, files = keeper
    log_in(module, capsys)
    (files / "access").unlink()
    assert "provider 200" in module.refresh(login)
    assert (files / "access").read_text() == "Bearer access-2"


def test_a_refused_refresh_token_asks_for_a_new_login(keeper, capsys):
    module, login, files = keeper
    log_in(module, capsys)
    Server.issued = 9
    (files / "access").unlink()
    done = module.refresh(login)
    assert "log in again: agent-containers box login <box> demo" in done
    assert (files / "refresh").read_text() == "-"
    assert module.refresh(login) is None


CHALLENGE = (
    'Bearer error="insufficient_scope", scope="read admin", '
    'resource_metadata="https://mcp.example.com/.well-known/oauth-protected-resource"'
)


def test_step_up_keeps_the_scope_for_the_next_login(keeper, capsys):
    module, login, files = keeper
    log_in(module, capsys)
    status, text = module.step_up(login, CHALLENGE)
    assert status == 403
    assert "needs more rights (read admin)" in text
    assert "box login <box> demo" in text
    assert (files / "step-up").read_text() == "admin"
    assert "asks for scope admin" in capsys.readouterr().out
    # The next login asks for the union (MCP spec), then forgets the step-up.
    _, query = log_in(module, capsys)
    assert query["scope"] == "read write admin"
    assert not (files / "step-up").exists()
    # It stays with the refresh token (synced to the Secret Service): the
    # login after a restart asks for it again, refreshes keep it.
    assert json.loads((files / "refresh").read_text())["scope"] == "read write admin"
    (files / "access").unlink()
    module.refresh(login)
    assert json.loads((files / "refresh").read_text())["scope"] == "read write admin"
    _, query = log_in(module, capsys)
    assert query["scope"] == "read write admin"


def test_step_up_for_a_scope_it_has_asks_nothing_new(keeper, capsys):
    module, login, files = keeper
    log_in(module, capsys)
    capsys.readouterr()
    status, _ = module.step_up(login, CHALLENGE.replace("read admin", "read"))
    assert status == 403
    assert not (files / "step-up").exists()
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "challenge",
    [
        None,
        'Bearer error="insufficient_scope"',
        'Bearer error="insufficient_scope", scope="a\\b"',
        'Bearer error="insufficient_scope", scope="' + "x " * 60 + '"',
    ],
)
def test_step_up_takes_only_a_usable_scope(keeper, capsys, challenge):
    module, login, files = keeper
    status, text = module.step_up(login, challenge)
    assert status == 403
    assert "lacks rights" in text
    assert not (files / "step-up").exists()
