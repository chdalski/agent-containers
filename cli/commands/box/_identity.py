"""The identity of a box: its ID, and the host's record of where each box
lives.

The ID is random, written once by `box new` (or `box copy`) into .box-id
in the box directory. It names the box's volumes and finds its tokens and
keys in the Secret Service, so a renamed box keeps them. The name stays in
box.toml and names what the CLI makes again at every up: units,
containers, networks, image, Podman secrets.

The ID travels with the directory: `cp -r` would give two boxes one ID,
and so one home. The record on the host (one file per ID under
~/.local/state/agent-containers/boxes/) says which directory holds an ID
and under which name it ran last. It is only a cache: every use checks it
against the directories, so a moved box (its former directory is gone)
takes its record over, and a copy (the former directory still holds the
ID) is refused.
"""

import json
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from ...common import PROG, Fail
from . import _settings

FILE = ".box-id"
# 48 random bits: no two boxes of one host meet, and a volume name stays
# short enough to read (agent-containers-<id>-home).
ID = re.compile(r"[0-9a-f]{12}")
HEADER = (
    "# The identity of this box on this host, written by agent-containers.\n"
    "# Its volumes (home, repositories, host key) and its Secret Service\n"
    "# entries are found by it, not by the box name. Do not edit it, and do\n"
    "# not copy it into another box: use `agent-containers box copy`.\n"
)
RECORDS = (
    Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    / "agent-containers"
    / "boxes"
)


def new_id() -> str:
    return secrets.token_hex(6)


def read(box_dir: Path) -> str | None:
    """The box's ID; None without .box-id (before its first up)."""
    path = box_dir / FILE
    if not path.is_file():
        return None
    lines = [
        line.strip()
        for line in path.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if len(lines) != 1 or not ID.fullmatch(lines[0]):
        raise Fail(
            f"{path}: no box ID (12 hexadecimal digits) in it; it was changed by "
            f"hand. Restore it, or delete it: the next {PROG} box up then makes "
            "this a new box with empty volumes",
            2,
        )
    return lines[0]


def read_quietly(box_dir: Path) -> str | None:
    """read(), with None for an unreadable file: for looking at other
    boxes, whose broken file is not this command's to report."""
    try:
        return read(box_dir)
    except (Fail, OSError):
        return None


def write(box_dir: Path, box_id: str) -> None:
    (box_dir / FILE).write_text(HEADER + box_id + "\n")


@dataclass
class Record:
    id: str
    dir: Path
    name: str

    def holds_id(self) -> bool:
        """Its directory still holds its ID: the box is there."""
        return read_quietly(self.dir) == self.id


def records() -> list:
    """Every record on this host; unreadable ones are skipped."""
    if not RECORDS.is_dir():
        return []
    found = []
    for path in sorted(RECORDS.iterdir()):
        if not ID.fullmatch(path.name):
            continue
        try:
            data = json.loads(path.read_text())
            found.append(Record(path.name, Path(data["dir"]), data["name"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


def record(box_id: str) -> Record | None:
    return next((r for r in records() if r.id == box_id), None)


def save(box_id: str, directory: Path, name: str) -> None:
    RECORDS.mkdir(parents=True, exist_ok=True)
    path = RECORDS / box_id
    path.write_text(json.dumps({"dir": str(directory), "name": name}) + "\n")


def forget(box_id: str) -> None:
    (RECORDS / box_id).unlink(missing_ok=True)


def check_not_a_copy(box_id: str, directory: Path) -> None:
    """Refuses an ID whose recorded directory is another one that still
    holds it: this directory is a copy, and would share the volumes."""
    found = record(box_id)
    if found is None or found.dir == directory or not found.holds_id():
        return
    raise Fail(
        f"{directory} holds the box ID of the box in {found.dir}: it is a copy, "
        "and would share that box's home, repositories and host key. Make a "
        f"box from it with: {PROG} box copy {found.dir} NEW_DIR; or, to keep "
        f"this directory, delete {directory / FILE} (box up then makes it a new "
        "box with empty volumes)",
        2,
    )


def claimant(name: str, box_id: str | None) -> Record | None:
    """The record of another box that still has this name: its directory
    holds its ID and its box.toml names it so."""
    for r in records():
        if r.id == box_id or r.name != name or not r.holds_id():
            continue
        try:
            if _settings.read(r.dir)["name"] == name:
                return r
        except Fail:
            return r  # unreadable: count it as the other box's
    return None
