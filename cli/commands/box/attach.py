"""agent-containers box attach: a tmux session in a running box, over SSH
through the jump host, like box shell.

Attaches to the session, or creates it. A process in it, such as a coding
agent, keeps running when the terminal closes or the connection drops
(docs/findings.md, "SSH"); the next attach finds it again.
"""

import os
import shlex

from ._box import Box
from .shell import reachable, ssh_command

SESSION = "main"


def tmux_command(session: str) -> str:
    """The remote command: attach to the session, or create it (-A). The
    box user's login shell parses it, so the name is quoted."""
    return f"tmux new-session -A -s {shlex.quote(session)}"


def attach(args) -> None:
    box = Box(args.box_dir)
    cmd = ssh_command(box, reachable(box), tmux_command(args.session))
    # exec: ssh owns the terminal, its signals and the exit code.
    os.execvp(cmd[0], cmd)
