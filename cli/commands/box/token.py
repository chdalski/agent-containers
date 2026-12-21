"""agent-containers box token set: a box's token for a git host, or its key
for an API, into the Secret Service.

The value comes from a prompt that does not echo it, or from stdin; it
never appears in a command line or a file. The egress proxy reads it at
its next start (box up)."""

import getpass
import subprocess
import sys

from ... import config
from ...common import PROG, Fail, info
from ._box import Box
from ._egress import secret_attributes, secret_label


def kind_of(box: Box, host: str) -> str:
    """github or gitlab for a git host, api_key for a host of the box's
    api_keys."""
    if host in box.repos.hosts and box.repos.hosts[host].type:
        return box.repos.hosts[host].type
    if host in config.BUILT_IN:
        return config.BUILT_IN[host]
    described = config.git_hosts()
    if host in described:
        return described[host].type
    if box.egress and host in [k.host for k in box.egress.keys]:
        return "api_key"
    raise Fail(
        f"{host} is no git host this machine describes and no API key of box "
        f"{box.name}; describe it first: {PROG} host add {host} --type gitlab",
        2,
    )


def set_token(args) -> None:
    box = Box(args.box_dir)
    if box.id is None:
        raise Fail(f"box {box.name} has no box ID yet; run {PROG} box up {box.dir}", 2)
    kind = kind_of(box, args.host)
    attributes = secret_attributes(box.id, kind, args.host)
    what = "API key" if kind == "api_key" else "token"
    if sys.stdin.isatty():
        value = getpass.getpass(f"{what} for {args.host} (box {box.name}): ")
    else:
        value = sys.stdin.read()
    value = value.strip()
    if not value:
        raise Fail(f"no {what} given", 2)
    stored = subprocess.run(
        ["secret-tool", "store", f"--label={secret_label(box.name, attributes)}",
         *attributes],
        input=value, text=True, capture_output=True, check=False,
    )  # fmt: skip
    if stored.returncode != 0:
        raise Fail(f"secret-tool could not store it: {stored.stderr.strip()}")
    info(
        f"Stored the {what} for {args.host} of box {box.name} in the Secret Service; "
        f"the egress proxy takes it at its next start: {PROG} box up {box.dir}"
    )
