"""SSH helpers: the authorized key from the ssh-agent, client options."""

import subprocess
from pathlib import Path

from .common import Fail


def write_authorized_keys(path: Path) -> None:
    """Writes the keys of the host's ssh-agent; there is no .pub file on
    the host."""
    result = subprocess.run(
        ["ssh-add", "-L"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise Fail("no keys in the ssh-agent (ssh-add -L failed)")
    path.write_text(result.stdout)
    path.chmod(0o644)


def client_options(known_hosts: Path) -> list:
    """Options for test logins: no prompts, a private known_hosts file
    that accepts a new host key once."""
    return [
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=3",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        f"UserKnownHostsFile={known_hosts}",
    ]


def local_endpoint(published: str) -> tuple[str, str, str]:
    """Splits `podman port` output (e.g. 0.0.0.0:2222) into bind, port and
    the host a local test connects to: 0.0.0.0 includes 127.0.0.1."""
    bind, _, port = published.strip().splitlines()[0].rpartition(":")
    host = "127.0.0.1" if bind == "0.0.0.0" else bind
    return bind, port, host
