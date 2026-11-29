"""The host's configuration: ~/.config/agent-containers/config.toml.

Optional; without the file every default applies. Today it holds build
arguments:

  [build.base.ubuntu]          # every Ubuntu base on this host
  APT_MIRROR = "http://ftp.fau.de/ubuntu"

  [build.base."ubuntu-24.04"]  # one base tag; overrides the table above

  [build.sandbox]              # every sandbox image on this host

and where this host's boxes live, for `box list`:

  [boxes]
  dir = "~/dev/boxes"

The bases are shared by all boxes on a host, so their arguments belong to
the host, never to a box. VERSION is not settable: the tag in a box's FROM
line is its only source. A Dockerfile uses an argument only if it declares
it with ARG.
"""

import os
import tomllib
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
