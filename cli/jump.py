"""agent-containers jump: the jump host, one per host, before any box.

  jump up     build and start, then test the login
  jump down   stop and remove its units (the host key volume stays)
  jump autostart on|off
              start the jump host at login or not

Settings live in platform/jump/.env (gitignored). If it is missing, the
first run asks for them, or uses the defaults without a terminal. To
change them, edit .env or delete it and run again.

Runs as the Quadlet unit agent-containers-jump.service with the normal
runtime (crun); it owns the ssh-access network that the dev containers
join.
"""

import subprocess
import time

from . import autostart, legacy, quadlet
from .common import (
    PROG,
    REPO_DIR,
    Fail,
    ask,
    host_env,
    info,
    interactive,
    ok,
    read_env_file,
    run,
)
from .ssh import client_options, local_endpoint, write_authorized_keys

DIR = REPO_DIR / "platform" / "jump"
RUN = DIR / "run"
ENV_FILE = DIR / ".env"
IMAGE = "localhost/agent-containers-jump"
CONTAINER = "agent-containers-jump"
UNIT_DIR = quadlet.ROOT / "jump"
UNIT = f"{quadlet.PREFIX}jump.container"
NETWORK_UNIT = f"{quadlet.PREFIX}jump-ssh-access.network"
SERVICE = quadlet.service(UNIT)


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
    actions.add_parser("down", help="stop and remove its units").set_defaults(func=down)
    p = actions.add_parser("autostart", help="start the jump host at login or not")
    p.add_argument("state", choices=("on", "off"))
    p.set_defaults(func=set_autostart)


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

# Start at login (systemd): yes or no.
# Set with `agent-containers jump autostart on|off`.
AUTOSTART=no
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


def install_units(on: bool) -> None:
    settings = read_env_file(ENV_FILE)
    values = {
        "JUMP_DIR": str(DIR),
        "JUMP_BIND": settings.get("JUMP_BIND", "127.0.0.1"),
        "JUMP_PORT": settings.get("JUMP_PORT", "2222"),
        "SSH_ACCESS_NETWORK": NETWORK_UNIT,
    }
    quadlet.install(
        UNIT_DIR,
        {
            UNIT: quadlet.render(DIR / "jump.container", values, on),
            NETWORK_UNIT: quadlet.render(DIR / "ssh-access.network", values),
        },
    )


def has_autostart() -> bool:
    return quadlet.has_autostart(UNIT_DIR / UNIT)


def published_port() -> str:
    """`podman port` output of the jump host, e.g. 127.0.0.1:2222; empty
    if it does not run."""
    result = subprocess.run(
        ["podman", "port", CONTAINER, "22"],
        env=host_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def test_login() -> None:
    """A session must be refused (nologin); the key login itself must work."""
    published = published_port()
    if not published:
        raise Fail(f"{CONTAINER} publishes no port 22")
    bind, port, host = local_endpoint(published)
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


def remove_legacy() -> None:
    legacy.remove_compose_leftovers(
        projects=["jump"],
        networks=["ssh-access"],
        volumes=["jump_hostkeys"],
        known_hosts=RUN / "known_hosts",
    )


def report_autostart(on: bool) -> None:
    if on:
        ok("jump host starts at login")
    else:
        info(f"Autostart of the jump host: off ({PROG} jump autostart on)")


def up(_args) -> None:
    quadlet.check_systemd()
    RUN.mkdir(exist_ok=True)
    configure()
    write_authorized_keys(RUN / "authorized_keys")
    run(["podman", "build", "-q", "-t", IMAGE, str(DIR)], env=host_env(), quiet=True)
    remove_legacy()
    on = autostart.enabled_in(ENV_FILE)
    install_units(on)
    quadlet.restart([SERVICE])
    test_login()
    report_autostart(on)


def down(_args) -> None:
    quadlet.stop([SERVICE, quadlet.service(NETWORK_UNIT)])
    quadlet.uninstall(UNIT_DIR)
    remove_legacy()
    info("Jump host stopped; its units are removed (host key volume and network stay).")


def set_autostart(args) -> None:
    quadlet.check_systemd()
    if not (UNIT_DIR / UNIT).is_file():
        raise Fail(f"the jump host has no units yet; run: {PROG} jump up")
    on = args.state == "on"
    install_units(on)
    autostart.record(ENV_FILE, on, f"{PROG} jump autostart")
    report_autostart(on)
