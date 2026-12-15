"""agent-containers box copy."""

import shutil
from pathlib import Path

from ...common import PROG, Fail, ask, info, interactive
from . import _identity, _repos, _settings
from ._box import (
    Box,
    check_dir,
    check_hostname,
    check_hostname_form,
    check_name,
    check_name_free,
    default_hostname,
)

# What stays with the source: its generated files, its ID, and the
# workspace/ of a box from before the repos volume.
NOT_COPIED = {"run", _identity.FILE, "workspace"}


def copy(args) -> None:
    """A new box from the files of another: its own ID, name and hostname,
    and empty volumes. Its tokens and keys are its own entries in the
    Secret Service, found by its ID; box up names the commands that store
    them."""
    source = Box(args.source)
    if source.settings_file.name != _settings.FILE or source.repos.legacy:
        raise Fail(
            f"{source.dir} is a box from before box.toml and repos.toml; "
            f"run {PROG} box up {source.dir} once, then copy it",
            2,
        )
    target = Path(args.box_dir)
    if target.exists():
        raise Fail(f"{target} exists already", 2)
    check_dir(target.absolute())
    name = target.name
    if interactive():
        info(f"New box {target} from the box {source.name} in {source.dir}:")
        name = ask(f"Box name, unique per host [{name}]", name)
    check_name(name)
    check_name_free(name, target.absolute())
    hostname = default_hostname(name)
    if interactive():
        hostname = ask(
            f"Hostname of the sandbox, unique per host [{hostname}]", hostname
        )
    check_hostname_form(hostname, "")
    check_hostname(name, hostname)

    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        source.dir,
        target,
        ignore=lambda folder, names: [
            n for n in names if Path(folder) == source.dir and n in NOT_COPIED
        ],
    )
    settings = target / _settings.FILE
    text = settings.read_text()
    text = _settings.set_key(text, "name", name)
    text = _settings.set_key(text, "hostname", hostname)
    settings.write_text(text)
    box_id = _identity.new_id()
    _identity.write(target, box_id)
    _identity.save(box_id, target.absolute(), name)
    info(
        f"Created {target} from {source.dir} (name {name}, hostname {hostname}); "
        "its volumes start empty."
    )
    if source.egress or source.ssh_proxy:
        info(
            f"Its tokens and keys are its own entries in the Secret Service "
            f"({_repos.FILE} needs them): box up names the commands that store them."
        )
    info(f"Next: {PROG} box up {target}")
