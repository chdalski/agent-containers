"""agent-containers host list: the git hosts of this machine (read-only)."""

from ... import config
from ...common import info
from ._hosts import ca_facts, confirmed_keys


def list_hosts(_args) -> None:
    described = config.git_hosts()
    names = [*config.BUILT_IN, *described]
    width = max(len(n) for n in names) + 2
    info(f"{'HOST':<{width}}{'TYPE':<8}{'HTTPS':<7}{'SSH KEYS':<10}CA")
    for name in names:
        keys = len(confirmed_keys(name))
        if name in config.BUILT_IN:
            kind, port, ca = config.BUILT_IN[name], 443, "public (built in)"
        else:
            d = described[name]
            kind, port = d.type, d.port
            ca = ca_facts(d.ca) if d.ca else "public"
        info(f"{name:<{width}}{kind:<8}{port:<7}{keys or '-':<10}{ca}")
    info(f"Descriptions: {config.PATH}; SSH host keys: {config.known_hosts_path()}")
