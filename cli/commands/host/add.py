"""agent-containers host add: a self-managed git host for every box."""

from ... import config
from ...common import PROG, Fail, info
from ._hosts import boxes_using, ca_facts


def add(args) -> None:
    table = {"type": args.type, "port": args.port}
    if args.ca:
        table["ca"] = args.ca
    where = f"host add {args.host}"
    host = config.check_git_host(args.host, table, where)
    if host.ca:
        facts = ca_facts(host.ca)
        if facts.startswith(("missing", "no PEM")):
            raise Fail(f"{where}: --ca: {facts}", 2)
    replaced = config.set_git_host(host, args.ca)
    info(
        f"{'Replaced' if replaced else 'Added'} {host.name} in {config.PATH}: "
        f"{host.type}, https port {host.port}"
    )
    if host.ca:
        info(f"  CA       {facts}")
    else:
        info("  CA       the public ones")
    users = boxes_using(host.name)
    if users:
        info(f"Boxes that name it take it at their next box up: {', '.join(users)}")
    info(
        f"A box uses it through its repositories there (repos.toml), and the "
        f"API and MCP with api = true; its token: {PROG} box token set "
        f"{host.name} BOX_DIR"
    )
