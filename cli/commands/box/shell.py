"""agent-containers box shell: a login shell as box-user in a running box,
over SSH through the jump host.

SSH, not podman exec: podman exec runs as root (the sandbox's sshd needs
User=0), and the egress proxy's CA and variables reach SSH sessions only
(pam_env, written by the entrypoint). A box shell is the same session a
client such as Orca gets.
"""

import os

from ...common import BOX_USER, PROG, Fail
from ...ssh import jump_options
from ..jump import _jump as jump_host
from ._box import Box, sandbox_state


def reachable(box: Box) -> str:
    """The jump host's published port, once the box runs and box up stored
    its host keys."""
    state = sandbox_state(box.name)
    if state != "running":
        raise Fail(f"box {box.name} is {state}; start it: {PROG} box up {box.dir}")
    published = jump_host.published_port()
    if not published:
        raise Fail(f"jump host not running ({PROG} jump up)")
    if not (box.run / "known_hosts").is_file():
        raise Fail(
            f"no host keys in {box.run}/known_hosts; {PROG} box up {box.dir} stores them"
        )
    return published


def ssh_command(box: Box, published: str, command: str = "") -> list:
    """ssh -t for a terminal also with a command; the box user's login
    shell runs the command. Takes only the host keys that box up stored in
    run/known_hosts."""
    return [
        "ssh",
        "-t",
        *jump_options(box.run / "known_hosts", published, strict=True),
        f"{BOX_USER}@{box.hostname}",
        *([command] if command else []),
    ]


def shell(args) -> None:
    box = Box(args.box_dir)
    cmd = ssh_command(box, reachable(box), args.command)
    # exec: ssh owns the terminal, its signals and the exit code.
    os.execvp(cmd[0], cmd)
