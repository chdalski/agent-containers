"""agent-containers host: the self-managed git hosts of this machine.

  host add HOST --type gitlab [--ca FILE] [--port PORT]
              describe a host in config.toml, for every box (replaces
              its description if it has one)
  host list   the hosts: built in, described, and whose SSH host keys
              are confirmed
  host remove HOST
              remove its description and its confirmed SSH host keys

A host's description (its type, the CA of its https certificate, its https
port) is the same for every box; a box uses the host only through its
repositories there or api in its repos.toml. github.com and gitlab.com
are built in.
"""

from . import add, remove
from . import list as list_


def register(commands) -> None:
    parser = commands.add_parser(
        "host",
        help="the self-managed git hosts, for every box",
        description=__doc__.split("\n", 1)[0],
    )
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    p = actions.add_parser("add", help="describe a self-managed git host")
    p.add_argument("host", metavar="HOST")
    p.add_argument("--type", required=True, choices=("gitlab",))
    p.add_argument(
        "--ca",
        default="",
        metavar="FILE",
        help="the CA of its https certificate, a PEM file (default: the public CAs)",
    )
    p.add_argument(
        "--port", type=int, default=443, help="its https port (default: 443)"
    )
    p.set_defaults(func=add.add)
    actions.add_parser("list", help="the git hosts (read-only)").set_defaults(
        func=list_.list_hosts
    )
    p = actions.add_parser(
        "remove", help="remove a host's description and its SSH host keys"
    )
    p.add_argument("host", metavar="HOST")
    p.set_defaults(func=remove.remove)
