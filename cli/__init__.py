"""The agent-containers command line: one module per command group."""

import argparse
import sys

from . import box, jump
from .common import PROG, Fail


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Sandboxed dev boxes for coding agents: gVisor dev "
                    "containers behind a per-host jump host.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    jump.register(commands)
    box.register(commands)
    args = parser.parse_args(argv)
    try:
        args.func(args)
    except Fail as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return e.code
    except KeyboardInterrupt:
        return 130
    return 0
