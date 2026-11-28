"""agent-containers jump: the jump host, one per host, before any box.

  jump up     build and start, then test the login
  jump down   stop and remove (the host key volume stays)

Settings live in platform/jump/.env (gitignored). If it is missing, the
first run asks for them, or uses the defaults without a terminal. To
change them, edit .env or delete it and run again.

Runs through a private Podman service with the normal runtime (crun);
nothing outside platform/jump/ changes, apart from the image, the volume
and the ssh-access network in Podman's user storage.
"""

import subprocess
import time

from .common import REPO_DIR, Fail, ask, info, interactive, ok
from .podman import compose, podman_service
from .ssh import client_options, local_endpoint, write_authorized_keys

DIR = REPO_DIR / "platform" / "jump"
RUN = DIR / "run"
SOCK = RUN / "podman.sock"
ENV_FILE = DIR / ".env"
PROJECT = "jump"


def register(commands) -> None:
    parser = commands.add_parser(
        "jump",
        help="the jump host, once per host",
        description=__doc__.split("\n", 1)[0],
    )
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    actions.add_parser("up", help="build and start, then test the login").set_defaults(
        func=up
    )
    actions.add_parser("down", help="stop and remove").set_defaults(func=down)


def configure() -> None:
    """Asks for the settings once and writes .env. Without a terminal the
    defaults apply, which keep the port local."""
    if ENV_FILE.exists():
        return
    bind, port = "127.0.0.1", "2222"
    if interactive():
        info(f"No {ENV_FILE} yet. Settings for the jump host on this host:")
        if (
            ask(
                "Reachable from: [1] this host only (127.0.0.1)  [2] the network (0.0.0.0) [1]"
            )
            == "2"
        ):
            bind = "0.0.0.0"
        port = ask("Port [2222]", port)
        if not port.isdigit():
            raise Fail("port must be a number", 2)
    ENV_FILE.write_text(f"""\
# Settings of the jump host on this host, written by `agent-containers jump
# up`. Edit, or delete this file and run it again to be asked.

# The host's only SSH port into the boxes. 127.0.0.1 keeps it local;
# 0.0.0.0 opens it to the network, where the firewall decides per zone.
JUMP_BIND={bind}
JUMP_PORT={port}
""")
    info(f"Wrote {ENV_FILE}.")
    if bind == "0.0.0.0":
        info(
            f"Open port {port}/tcp only in the firewall zone of your trusted networks, e.g.:"
        )
        info(
            f"  sudo firewall-cmd --zone=<trusted zone> --add-port={port}/tcp --permanent"
            " && sudo firewall-cmd --reload"
        )


def jump_compose(args: list, **kwargs):
    return compose(SOCK, PROJECT, DIR / "compose.yaml", ENV_FILE, args, **kwargs)


def test_login() -> None:
    """A session must be refused (nologin); the key login itself must work."""
    bind, port, host = local_endpoint(
        jump_compose(["port", "jump", "22"], capture=True)
    )
    where = f"{bind}:{port}" + (f" (login tested via {host})" if host != bind else "")
    out = ""
    for _ in range(20):
        result = subprocess.run(
            [
                "ssh",
                "-n",
                *client_options(RUN / "known_hosts"),
                "-p",
                port,
                f"jump@{host}",
                "true",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        out = result.stdout.strip()
        if result.returncode == 0:
            raise Fail("jump host ran a command; it must refuse sessions")
        if "account is not available" in out:
            ok(f"jump host listening on {where}, key login works, no shell")
            return
        time.sleep(1)
    raise Fail(f"jump host login failed: {out}")


def up(_args) -> None:
    RUN.mkdir(exist_ok=True)
    configure()
    write_authorized_keys(RUN / "authorized_keys")
    with podman_service(SOCK):
        jump_compose(["up", "-d", "--build"])
        test_login()


def down(_args) -> None:
    RUN.mkdir(exist_ok=True)
    configure()
    with podman_service(SOCK):
        jump_compose(["down"])
