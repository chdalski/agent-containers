"""The host's configuration: ~/.config/agent-containers/config.toml.

Optional; without the file every default applies. Today it holds build
arguments:

  [build.base.ubuntu]          # every Ubuntu base on this host
  APT_MIRROR = "http://mirror.example/ubuntu"

  [build.base."ubuntu-24.04"]  # one base tag; overrides the table above

  [build.sandbox]              # every sandbox image on this host

where this host's boxes live, for `box list`:

  [boxes]
  dir = "~/boxes"

the host's short name, the second part of the hostname `box new`
proposes (<box>-<host>):

  [host]
  name = "tuxedo"              # default: the machine's short hostname

and the self-managed git hosts every box of this host may use
(github.com and gitlab.com are built in):

  [hosts."git.example.org"]
  type = "gitlab"
  ca = "~/.config/agent-containers/ca/example.pem"  # optional
  port = 8443                  # optional: its https port (default 443)

A host's description belongs to the host, as every box reaches the same
server; whether a box uses it, and with api, stays in its repos.toml.

The bases are shared by all boxes on a host, so their arguments belong to
the host, never to a box. VERSION is not settable: the tag in a box's FROM
line is its only source. A Dockerfile uses an argument only if it declares
it with ARG.
"""

import json
import os
import re
import socket
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .common import Fail

PATH = (
    Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    / "agent-containers"
    / "config.toml"
)


def load() -> dict:
    if not PATH.is_file():
        return {}
    try:
        return tomllib.loads(PATH.read_text())
    except tomllib.TOMLDecodeError as e:
        raise Fail(f"{PATH}: {e}", 2) from e


def _arguments(table, where: str) -> dict:
    """A table of build arguments as strings; nested tables are not
    arguments."""
    if not isinstance(table, dict):
        raise Fail(f"{PATH}: [{where}] must be a table", 2)
    arguments = {}
    for key, value in table.items():
        if isinstance(value, dict):
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise Fail(f"{PATH}: [{where}] {key}: use a string or a number", 2)
        if key == "VERSION":
            raise Fail(
                f"{PATH}: [{where}] VERSION: the tag in the box's FROM line sets it", 2
            )
        arguments[key] = str(value)
    return arguments


def base_build_args(distro: str, version: str) -> dict:
    """Arguments for agent-containers-base:<distro>-<version>: the table of
    the distribution, then the one of the exact tag."""
    bases = load().get("build", {}).get("base", {})
    arguments = _arguments(bases.get(distro, {}), f"build.base.{distro}")
    tag = f"{distro}-{version}"
    arguments.update(_arguments(bases.get(tag, {}), f'build.base."{tag}"'))
    return arguments


def sandbox_build_args() -> dict:
    """Arguments for every sandbox image on this host."""
    return _arguments(load().get("build", {}).get("sandbox", {}), "build.sandbox")


def boxes_dir() -> Path | None:
    """[boxes] dir: the directory whose subdirectories are boxes."""
    value = load().get("boxes", {}).get("dir")
    if value is None:
        return None
    if not isinstance(value, str):
        raise Fail(f"{PATH}: [boxes] dir: use a string", 2)
    return Path(value).expanduser()


def host_name() -> str:
    """[host] name, or the machine's hostname without its domain, in the
    characters a hostname allows (lowercase letters, digits, hyphens)."""
    value = load().get("host", {}).get("name")
    if value is not None:
        if not isinstance(value, str) or not re.fullmatch(
            r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", value
        ):
            raise Fail(
                f"{PATH}: [host] name: lowercase letters, digits and inner hyphens",
                2,
            )
        return value
    return re.sub(r"[^a-z0-9]+", "-", socket.gethostname().split(".")[0].lower()).strip(
        "-"
    )


# A host name as repos.toml and config.toml take it: lowercase, with a dot.
HOST_NAME = re.compile(
    r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+"
)
# The hosts whose description is built in.
BUILT_IN = {"github.com": "github", "gitlab.com": "gitlab"}
# The types a self-managed host can have (GitHub Enterprise: not supported).
HOST_TYPES = ("gitlab",)
HOST_KEYS = ("type", "ca", "port")


@dataclass
class GitHost:
    """A self-managed git host of config.toml."""

    name: str
    type: str
    ca: Path | None  # the CA its https certificate comes from; None: public
    port: int  # its https port


def known_hosts_path() -> Path:
    """The git hosts' SSH host keys, confirmed once for every box of this
    host; next to config.toml."""
    return PATH.parent / "ssh_known_hosts"


def check_git_host(name: str, table, where: str) -> GitHost:
    if not HOST_NAME.fullmatch(name):
        raise Fail(f"{where}: '{name}' is not a host name", 2)
    if name in BUILT_IN:
        raise Fail(f"{where}: {name} is built in; remove its table", 2)
    if not isinstance(table, dict):
        raise Fail(f"{where}: use a table ({', '.join(HOST_KEYS)})", 2)
    unknown = sorted(set(table) - set(HOST_KEYS))
    if unknown:
        raise Fail(
            f"{where}: unknown key {', '.join(unknown)} (known: {', '.join(HOST_KEYS)})",
            2,
        )
    kind = table.get("type")
    if kind not in HOST_TYPES:
        hint = "; GitHub Enterprise is not supported" if kind == "github" else ""
        raise Fail(
            f"{where}: type = {kind!r}: use {' or '.join(map(repr, HOST_TYPES))}{hint}",
            2,
        )
    ca = table.get("ca")
    if ca is not None and (not isinstance(ca, str) or not ca):
        raise Fail(f"{where}: ca: the path of a PEM file", 2)
    port = table.get("port", 443)
    if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
        raise Fail(f"{where}: port = {port!r}: a number from 1 to 65535", 2)
    path = None
    if ca:
        path = Path(ca).expanduser()
        if not path.is_absolute():
            path = PATH.parent / path
    return GitHost(name, kind, path, port)


def git_hosts() -> dict:
    """[hosts."<host>"]: name -> GitHost."""
    table = load().get("hosts", {})
    if not isinstance(table, dict):
        raise Fail(f'{PATH}: hosts: use [hosts."<host>"] tables', 2)
    return {
        name: check_git_host(name, fields, f'{PATH} [hosts."{name}"]')
        for name, fields in table.items()
    }


def _host_header(name: str) -> str:
    return f'[hosts."{name}"]'


def _without_host(text: str, name: str) -> tuple:
    """(text without the table of this host, whether it had one): from its
    header to the next table, with the comment lines right above it."""
    lines = text.splitlines(keepends=True)
    header = _host_header(name)
    for i, line in enumerate(lines):
        if line.strip() == header:
            start = i
            while start > 0 and lines[start - 1].startswith("#"):
                start -= 1
            end = i + 1
            while end < len(lines) and not lines[end].lstrip().startswith("["):
                end += 1
            # The comments of the next table stay with it.
            while end > i + 1 and lines[end - 1].startswith("#"):
                end -= 1
            rest = "".join(lines[:start] + lines[end:])
            return re.sub(r"\n{3,}", "\n\n", rest), True
    return text, False


def set_git_host(host: GitHost, ca: str = "") -> bool:
    """Writes the host's table into config.toml, in place of one it has;
    True if it replaced one. ca as the user gave it (~ stays). Checks the
    result first."""
    text = PATH.read_text() if PATH.is_file() else ""
    text, replaced = _without_host(text, host.name)
    block = [_host_header(host.name), f'type = "{host.type}"']
    if ca:
        block.append(f"ca = {json.dumps(ca)}")
    if host.port != 443:
        block.append(f"port = {host.port}")
    new = (text.rstrip("\n") + "\n\n" if text.strip() else "") + "\n".join(block) + "\n"
    try:
        tomllib.loads(new)
    except tomllib.TOMLDecodeError as e:
        raise Fail(f"{PATH}: {e}", 2) from None
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(new)
    git_hosts()  # still valid
    return replaced


def remove_git_host(name: str) -> bool:
    """Removes the host's table from config.toml; False if it had none."""
    if not PATH.is_file():
        return False
    text, found = _without_host(PATH.read_text(), name)
    if found:
        PATH.write_text(text)
    return found
