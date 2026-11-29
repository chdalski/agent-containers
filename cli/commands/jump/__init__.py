"""agent-containers jump: the jump host, one per host, before any box.

  jump up     build and start, then test the login
  jump down   stop and remove its units (the host key volume stays)
  jump remove [--yes] [--hostkey]
              down, then delete its image and run/; asks about the host key
              (default: keep)
  jump autostart on|off
              start the jump host at login or not

Settings live in platform/jump/.env (gitignored). If it is missing, the
first run asks for them, or uses the defaults without a terminal. To
change them, edit .env or delete it and run again.

Runs as the Quadlet unit agent-containers-jump.service with the normal
runtime (crun); it owns the ssh-access network that the sandboxes
join.
"""

from . import autostart, down, remove, up


def register(commands) -> None:
    parser = commands.add_parser(
        "jump",
        help="the jump host, once per host",
        description=__doc__.split("\n", 1)[0],
    )
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    actions.add_parser("up", help="build and start, then test the login").set_defaults(
        func=up.up
    )
    actions.add_parser("down", help="stop and remove its units").set_defaults(
        func=down.down
    )
    p = actions.add_parser("remove", help="down, then delete its image and run/ (asks)")
    p.add_argument("--yes", action="store_true", help="do not ask (the host key stays)")
    p.add_argument(
        "--hostkey",
        action="store_true",
        help="also delete the SSH host key (clients see a new fingerprint)",
    )
    p.set_defaults(func=remove.remove)
    p = actions.add_parser("autostart", help="start the jump host at login or not")
    p.add_argument("state", choices=("on", "off"))
    p.set_defaults(func=autostart.set_autostart)
