"""agent-containers box file get|put: copy files between the host and a
running box with scp, through the jump host.

scp speaks SFTP to the sandbox's sshd, so no shell in the box reads the
paths, and the box resolves its own links: a link the coding agent
planted reaches only files of the box (docs/findings.md, "Files over SSH
through the jump host"). Paths in the box are relative to the home, as
with scp and sftp.
"""

import subprocess

from ...common import BOX_USER, PROG, Fail
from ...ssh import jump_options
from ..jump import _jump as jump_host
from ._box import Box, sandbox_state


def local_path(path: str) -> str:
    """scp reads a colon before the first slash as host:path; ./ keeps a
    local name such as a:b local."""
    head = path.split("/", 1)[0]
    return f"./{path}" if ":" in head else path


def scp_command(box: Box, published: str, source: str, target: str) -> list:
    """scp -r for files and folders alike; -- ends the options, so a path
    that starts with - stays a path. Takes only the host keys that box up
    stored in run/known_hosts."""
    return [
        "scp",
        "-r",
        *jump_options(box.run / "known_hosts", published, strict=True),
        "--",
        source,
        target,
    ]


def remote(box: Box, path: str) -> str:
    return f"{BOX_USER}@{box.hostname}:{path}"


def _run(box: Box, source: str, target: str) -> None:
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
    result = subprocess.run(scp_command(box, published, source, target), check=False)
    if result.returncode != 0:
        raise Fail("scp failed (see above)")


def get(args) -> None:
    box = Box(args.box_dir)
    _run(box, remote(box, args.path), local_path(args.local))


def put(args) -> None:
    box = Box(args.box_dir)
    _run(box, local_path(args.local), remote(box, args.path))
