"""What several `jump` subcommands share."""

import subprocess
import time

from ... import quadlet
from ...common import (
    PROG,
    REPO_DIR,
    Fail,
    ask,
    host_env,
    info,
    interactive,
    ok,
    read_env_file,
)
from ...ssh import client_options, local_endpoint

DIR = REPO_DIR / "platform" / "jump"
RUN = DIR / "run"
ENV_FILE = DIR / ".env"
IMAGE = "localhost/agent-containers-jump"
CONTAINER = "agent-containers-jump"
HOSTKEYS = "agent-containers-jump-hostkeys"
UNIT_DIR = quadlet.ROOT / "jump"
UNIT = f"{quadlet.PREFIX}jump.container"
NETWORK_UNIT = f"{quadlet.PREFIX}jump-ssh-access.network"
SERVICE = quadlet.service(UNIT)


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
            f"For the LAN (mDNS), open port {port}/tcp only in the firewall zone of your"
            " trusted networks (NetBird needs nothing here), e.g.:"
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


def login_result(published: str) -> tuple[str, str]:
    """One login attempt: ("ok", "") when the key login works and the
    session is refused (nologin), ("shell", "") when a command ran, else
    ("failed", ssh's output)."""
    _, port, host = local_endpoint(published)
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
    if result.returncode == 0:
        return ("shell", "")
    if "account is not available" in result.stdout:
        return ("ok", "")
    return ("failed", result.stdout.strip())


def test_login() -> None:
    """A session must be refused (nologin); the key login itself must work."""
    published = published_port()
    if not published:
        raise Fail(f"{CONTAINER} publishes no port 22")
    bind, port, host = local_endpoint(published)
    where = f"{bind}:{port}" + (f" (login tested via {host})" if host != bind else "")
    out = ""
    for _ in range(20):
        result, out = login_result(published)
        if result == "shell":
            raise Fail("jump host ran a command; it must refuse sessions")
        if result == "ok":
            ok(f"jump host listening on {where}, key login works, no shell")
            return
        time.sleep(1)
    raise Fail(f"jump host login failed: {out}")


def report_autostart(on: bool) -> None:
    if on:
        ok("jump host starts at login")
    else:
        info(f"Autostart of the jump host: off ({PROG} jump autostart on)")


def stop() -> None:
    quadlet.stop([SERVICE, quadlet.service(NETWORK_UNIT)])
    quadlet.uninstall(UNIT_DIR)


def summary() -> str:
    """One line for box list and box status: state, port, autostart."""
    if not (UNIT_DIR / UNIT).is_file():
        return f"not set up ({PROG} jump up)"
    active = quadlet.show(SERVICE, "ActiveState").get("ActiveState", "")
    state = "running" if active == "active" else (active or "stopped")
    port = published_port()
    autostart = "autostart on" if has_autostart() else "autostart off"
    return ", ".join(part for part in (state, port, autostart) if part)
