"""agent-containers host remove: a host's description and its SSH host
keys."""

from ... import config
from ...common import Fail, info, warn
from ._hosts import boxes_using, key_names


def remove(args) -> None:
    host = args.host
    if host in config.BUILT_IN:
        raise Fail(f"{host} is built in; there is no description to remove", 2)
    removed = config.remove_git_host(host)
    keys = 0
    path = config.known_hosts_path()
    if path.is_file():
        pattern = key_names(host)
        lines = path.read_text().splitlines(keepends=True)
        kept = [line for line in lines if not pattern.match(line)]
        keys = len(lines) - len(kept)
        if keys:
            path.write_text("".join(kept))
    if not (removed or keys):
        raise Fail(f"{host}: no description in {config.PATH} and no SSH host keys", 2)
    if removed:
        info(f"Removed the description of {host} from {config.PATH}")
    if keys:
        info(f"Removed {keys} SSH host keys of {host} from {path}")
    users = boxes_using(host)
    if users:
        warn(
            f"these boxes name {host}: {', '.join(users)}; at their next box up "
            "its https repositories get no token, and its SSH host keys are "
            "asked for again"
        )
