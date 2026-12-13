"""SSH helpers: the authorized key from the ssh-agent, client options."""

import shlex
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


def client_options(known_hosts: Path, strict: bool = False) -> list:
    """Options without prompts and with a private known_hosts file. Test
    logins accept a new host key once; strict ones take only the keys
    already there."""
    return [
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=3",
        "-o",
        f"StrictHostKeyChecking={'yes' if strict else 'accept-new'}",
        "-o",
        f"UserKnownHostsFile={known_hosts}",
    ]


def jump_options(known_hosts: Path, published: str, strict: bool = False) -> list:
    """client_options plus the way through the jump host at `published`
    (podman port output), as ProxyJump does it."""
    _, port, host = local_endpoint(published)
    opts = client_options(known_hosts, strict)
    proxy = shlex.join(["ssh", *opts, "-W", "%h:%p", "-p", port, f"jump@{host}"])
    return [*opts, "-o", f"ProxyCommand={proxy}"]


def local_endpoint(published: str) -> tuple[str, str, str]:
    """Splits `podman port` output (e.g. 0.0.0.0:2222) into bind, port and
    the host a local test connects to: 0.0.0.0 includes 127.0.0.1."""
    bind, _, port = published.strip().splitlines()[0].rpartition(":")
    host = "127.0.0.1" if bind == "0.0.0.0" else bind
    return bind, port, host
