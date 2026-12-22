"""agent-containers box login NAME [BOX_DIR]: log in to a login the box's
egress proxy keeps itself (box.toml logins: one by an MCP server's url).

The proxy's keeper registers a client and gives the URL for the browser;
the browser comes back to a port this command opens on 127.0.0.1; the
keeper exchanges the code (PKCE) and keeps the tokens, which never leave
the proxy (platform/sidecars/egress-proxy/keeper.py). This command reaches
no server itself: it runs the keeper with podman exec and takes the
browser's answer. Then the host keeps the refresh token in its Secret
Service (platform/host/login-sync.sh), as the timer would within a minute.
"""

import html
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

from ...common import PROG, Fail, host_env, info, ok, run
from . import _egress
from ._box import Box

# How long the browser may take.
TIMEOUT = 600
KEEPER = ["python3", "/usr/local/bin/keeper.py", _egress.KEEPER_CONFIG]


def find(box: Box, name: str) -> _egress.Login:
    egress = box.egress
    logins = egress.all_logins if egress else []
    login = next((g for g in logins if g.name == name), None)
    if login is None:
        known = ", ".join(g.name for g in logins) or "none"
        raise Fail(
            f"box {box.name}: box.toml names no login {name} (logins: {known})", 2
        )
    if not login.proxy:
        raise Fail(
            f"box {box.name}: the agent logs in to {name} itself, in the box "
            "(for claude: /login); box login is for a login by url",
            2,
        )
    if not login.ready:
        raise Fail(f"box {box.name}: {name} not found yet; {PROG} box up {box.dir}")
    return login


def answer_from_browser(server: HTTPServer) -> dict:
    """The query of the first request to /callback, after a page that
    tells the user to go back to the terminal."""
    got = {}

    class Callback(BaseHTTPRequestHandler):
        def do_GET(self):
            parts = urlsplit(self.path)
            if parts.path != "/callback":
                self.send_error(404)
                return
            got.update({k: v[0] for k, v in parse_qs(parts.query).items()})
            text = "Login received: go back to the terminal. You can close this tab."
            if "error" in got:
                text = f"The server refused the login: {got['error']}."
            body = f"<!doctype html><p>{html.escape(text)}</p>".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server.RequestHandlerClass = Callback
    timer = threading.Timer(TIMEOUT, lambda: got.setdefault("error", "timeout"))
    timer.start()
    try:
        while not got:
            server.timeout = 1
            server.handle_request()
    finally:
        timer.cancel()
        server.server_close()
    return got


def check_answer(target, got: dict) -> None:
    """The browser's answer, before its code goes anywhere (RFC 9207, as
    the MCP spec requires): one from another server (a mix-up) is
    refused, and what its error says is not shown."""
    if "iss" in got and got["iss"] != target.issuer:
        raise Fail(f"{target.name}: the browser's answer comes from another server")
    if "iss" not in got and target.iss_required:
        raise Fail(f"{target.name}: the server's answer names no issuer (iss)")
    if "code" not in got:
        raise Fail(f"{target.name}: no login: {got.get('error', 'no code')}")


def login(args) -> None:
    box = Box(args.box_dir)
    target = find(box, args.name)
    running = run(
        ["podman", "container", "inspect", "--format", "{{.State.Running}}",
         target.container],
        env=host_env(), capture=True, check=False,
    )  # fmt: skip
    if (running or "").strip() != "true":
        raise Fail(
            f"box {box.name}: its egress proxy is not running; {PROG} box up {box.dir}"
        )
    # A free port of the host's loopback, for the browser's way back.
    server = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    redirect = f"http://127.0.0.1:{server.server_address[1]}/callback"
    exec_ = ["podman", "exec", target.container, *KEEPER]
    url = run([*exec_, "start", target.name, redirect], env=host_env(), capture=True)
    info(f"Open this URL in a browser on this machine and log in to {target.name}:")
    print(url.strip(), flush=True)
    got = answer_from_browser(server)
    check_answer(target, got)
    run(
        [*exec_, "finish", target.name, got["code"], got.get("state", "")],
        env=host_env(),
    )
    # Now, not within the timer's minute: a restart then keeps the login.
    run([str(_egress.SYNC), target.container, target.refresh_file, target.label,
         *target.attributes], env=host_env(), check=False)  # fmt: skip
    ok(f"box {box.name}: logged in to {target.name}; the egress proxy keeps the login")
