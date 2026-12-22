"""agent-containers box: a sandbox (gVisor) and its sidecars (crun),
with rootless Podman and systemd (Quadlet).

  box new BOX_DIR [--template NAME]
                       create a box from templates/box/ (default: minimal), asking
                       for its settings
  box copy SOURCE_DIR BOX_DIR
                       a new box from another box's files: its own ID, name,
                       hostname, volumes and Secret Service entries
  box templates        list the templates
  box up [BOX_DIR]     build, start (init-workspace clones), test the SSH login
  box down [BOX_DIR]   stop and remove its units (volumes stay)
  box remove [BOX_DIR] [--yes] [--hostkey] [--repos]
                       down, then delete its home, volumes, image and run/;
                       asks about the host key and the repositories (default:
                       keep) and the directory
  box autostart on|off [BOX_DIR]
                       start the box at login or not
  box status [BOX_DIR] the state of one box: units, init-home, image, autostart
  box file get PATH_IN_BOX LOCAL [BOX_DIR]
  box file put LOCAL PATH_IN_BOX [BOX_DIR]
                       copy files or folders from or to a running box (scp
                       through the jump host; PATH_IN_BOX relative to the home)
  box shell [BOX_DIR] [-c COMMAND]
                       a login shell as box-user in a running box (ssh through
                       the jump host, like a client), or COMMAND in it
  box attach [BOX_DIR] [-s SESSION]
                       a tmux session in a running box (default: main),
                       created if missing; it keeps running when the terminal
                       closes
  box repo add URL [BOX_DIR] [--name NAME] [--deploy-key]
                       add a repository to repos.toml (box up clones it)
  box repo list [BOX_DIR]
                       the repositories of repos.toml and of the repos
                       volume: cloned, not cloned yet, not in repos.toml
  box login NAME [BOX_DIR]
                       log in to a login the egress proxy keeps itself (a
                       remote MCP server's, box.toml logins); the browser
                       comes back to 127.0.0.1
  box token set HOST [BOX_DIR]
                       store the box's token for a git host, or its key for
                       an API, in the Secret Service (asks, or reads stdin)
  box list             the boxes of this host, one line each

BOX_DIR defaults to the current directory. A box is a directory outside
this repository:
  sandbox/     the sandbox image: Dockerfile (FROM agent-containers-base:
               <distro>-<version> + project tools), home-defaults/,
               home-setup.d/
  box.toml     name, hostname, sidecars, autostart
               (see templates/box/common/box.toml.example)
  repos.toml   the repositories, cloned into the volume at /workspace/repos
  gitconfig    the coding agent's Git identity, mounted as /etc/gitconfig
  sidecars/    one folder per sidecar with <name>.container, chosen by sidecars
  run/         generated files (created here)
  .box-id      the box ID (written once; do not edit or copy it)
The box name is name in box.toml (default: the directory's name), unique
per host. Units, containers, images and networks are named
agent-containers-<box>-...; volumes agent-containers-<box ID>-..., so a
renamed box keeps them. The host records which directory holds which ID
(~/.local/state/agent-containers/boxes/), so a copied directory is
refused: use box copy.

Each box is a set of Quadlet units in
~/.config/containers/systemd/agent-containers/<box>/, rendered from
platform/box/: the sandbox (sandbox.container), its init containers
(init-home.container, init-workspace.container), its networks, and its
sidecars. The sandbox and the init containers get gVisor through
--runtime; the sidecars run with the normal runtime (crun).
"""

from . import (
    attach,
    autostart,
    copy,
    down,
    file,
    login,
    new,
    remove,
    repo,
    shell,
    status,
    templates,
    token,
    up,
)
from . import list as list_


def register(commands) -> None:
    parser = commands.add_parser(
        "box",
        help="create, start and stop boxes",
        description=__doc__.split("\n\n", 1)[0],
    )
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    new_parser = actions.add_parser("new", help="create a box from a template (asks)")
    new_parser.add_argument("box_dir", metavar="BOX_DIR")
    new_parser.add_argument(
        "--template",
        default="minimal",
        metavar="NAME",
        help="a folder in templates/box/ (default: minimal; see: box templates)",
    )
    new_parser.set_defaults(func=new.new)
    p = actions.add_parser(
        "copy", help="a new box from another box's files (its own ID, empty volumes)"
    )
    p.add_argument("source", metavar="SOURCE_DIR")
    p.add_argument("box_dir", metavar="BOX_DIR")
    p.set_defaults(func=copy.copy)
    actions.add_parser("templates", help="list the templates").set_defaults(
        func=templates.list_templates
    )
    for name, func, text in (
        ("up", up.up, "clone, build, start, test the SSH login"),
        ("down", down.down, "stop and remove its units (volumes stay)"),
    ):
        p = actions.add_parser(name, help=text)
        p.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
        p.set_defaults(func=func)
    p = actions.add_parser(
        "remove", help="down, then delete its volumes, image and run/ (asks)"
    )
    p.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
    p.add_argument(
        "--yes",
        action="store_true",
        help="do not ask (the host key, the repositories and the directory stay)",
    )
    p.add_argument(
        "--hostkey",
        action="store_true",
        help="also delete the SSH host key (clients see a new fingerprint)",
    )
    p.add_argument(
        "--repos",
        action="store_true",
        help="also delete the repositories (work never pushed is lost)",
    )
    p.set_defaults(func=remove.remove)
    p = actions.add_parser("status", help="the state of one box (read-only)")
    p.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
    p.set_defaults(func=status.box_status)
    actions.add_parser("list", help="the boxes of this host").set_defaults(
        func=list_.list_boxes
    )
    p = actions.add_parser("autostart", help="start the box at login or not")
    p.add_argument("state", choices=("on", "off"))
    p.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
    p.set_defaults(func=autostart.set_autostart)
    p = actions.add_parser(
        "file", help="copy files or folders from or to a running box (scp)"
    )
    directions = p.add_subparsers(dest="direction", required=True, metavar="get|put")
    d = directions.add_parser("get", help="from the box to the host")
    d.add_argument("path", metavar="PATH_IN_BOX", help="relative to the home")
    d.add_argument("local", metavar="LOCAL", help="a path on this host")
    d.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
    d.set_defaults(func=file.get)
    d = directions.add_parser("put", help="from the host to the box")
    d.add_argument("local", metavar="LOCAL", help="a path on this host")
    d.add_argument("path", metavar="PATH_IN_BOX", help="relative to the home")
    d.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
    d.set_defaults(func=file.put)
    p = actions.add_parser(
        "shell", help="a login shell as box-user in a running box (ssh)"
    )
    p.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
    p.add_argument(
        "-c",
        "--command",
        default="",
        metavar="COMMAND",
        help="run COMMAND in the box user's login shell instead, e.g. fish",
    )
    p.set_defaults(func=shell.shell)
    p = actions.add_parser(
        "attach", help="a tmux session in a running box, created if missing (ssh)"
    )
    p.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
    p.add_argument(
        "-s",
        "--session",
        default=attach.SESSION,
        metavar="SESSION",
        help=f"the tmux session's name (default: {attach.SESSION})",
    )
    p.set_defaults(func=attach.attach)
    p = actions.add_parser(
        "login", help="log in to a login the egress proxy keeps (a browser login)"
    )
    p.add_argument("name", metavar="NAME", help="a login of box.toml's logins")
    p.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
    p.set_defaults(func=login.login)
    p = actions.add_parser("repo", help="add or list the box's repositories")
    verbs = p.add_subparsers(dest="verb", required=True, metavar="add|list")
    v = verbs.add_parser("add", help="add a repository to repos.toml")
    v.add_argument(
        "url", metavar="URL", help="https://host/path, git@host:path or ssh://…"
    )
    v.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
    v.add_argument(
        "--name",
        default="",
        help="its directory in /workspace/repos (default: from the URL)",
    )
    v.add_argument(
        "--deploy-key",
        action="store_true",
        help="SSH only: its own key (a deploy key) instead of the host's",
    )
    v.set_defaults(func=repo.add)
    v = verbs.add_parser("list", help="the repositories and their state (read-only)")
    v.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
    v.set_defaults(func=repo.list_repos)
    p = actions.add_parser("token", help="store a token or API key of the box")
    verbs = p.add_subparsers(dest="verb", required=True, metavar="set")
    v = verbs.add_parser(
        "set", help="store the box's token for a host (asks, or reads stdin)"
    )
    v.add_argument("host", metavar="HOST")
    v.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
    v.set_defaults(func=token.set_token)
