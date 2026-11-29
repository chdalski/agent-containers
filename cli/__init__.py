"""The agent-containers command line: the commands live in commands/, the
helpers they share (common, config, quadlet, ssh, autostart) here."""

import argparse
import sys

from .commands import COMMANDS
from .common import PROG, Fail


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Sandboxed dev boxes for coding agents: gVisor sandboxes "
        "behind a per-host jump host.",
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    for command in COMMANDS:
        command.register(commands)
    args = parser.parse_args(argv)
    try:
        args.func(args)
    except Fail as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return e.code
    except KeyboardInterrupt:
        return 130
    return 0
