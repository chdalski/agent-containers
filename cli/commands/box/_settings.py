"""The settings of a box: box.toml in its directory.

Boxes created before box.toml have an .env (KEY=VALUE lines) instead. It
is read the same way; the commands that write (box up, box autostart)
replace it with a box.toml, so the read-only ones never change a box.
"""

import json
import re
import tomllib
from pathlib import Path

from ...common import REPO_DIR, Fail, read_env_file

FILE = "box.toml"
LEGACY = ".env"
EXAMPLE = REPO_DIR / "templates" / "box" / "common" / "box.toml.example"
# The settings and their types; anything else in box.toml is refused, so a
# misspelt key does not pass silently. repo is a former box's repository:
# box up moves it into repos.toml (_repos.migrate).
KEYS = {
    "name": str,
    "hostname": str,
    "repo": str,
    "sidecars": list,
    "autostart": bool,
    "gvisor": str,
    "api_keys": dict,
    "logins": list,
    "custom_logins": dict,
}
EXPECTED = {
    str: "a string",
    list: "a list of strings",
    bool: "true or false",
    dict: "a table",
}


def exists(box_dir: Path) -> bool:
    return (box_dir / FILE).is_file() or (box_dir / LEGACY).is_file()


def file(box_dir: Path) -> Path:
    """The file the settings come from: box.toml, or a former box's .env."""
    toml = box_dir / FILE
    return (
        toml if toml.is_file() or not (box_dir / LEGACY).is_file() else box_dir / LEGACY
    )


def read(box_dir: Path) -> dict:
    """Every setting, the missing ones with their defaults. The name
    defaults to the directory's name."""
    source = file(box_dir)
    if source.name == LEGACY:
        raw = _from_env(source)
    else:
        try:
            raw = tomllib.loads(source.read_text())
        except tomllib.TOMLDecodeError as e:
            raise Fail(f"{source}: {e}", 2) from None
    unknown = sorted(set(raw) - set(KEYS))
    if unknown:
        raise Fail(
            f"{source}: unknown setting {', '.join(unknown)} "
            f"(known: {', '.join(KEYS)})",
            2,
        )
    settings = {
        "name": box_dir.name,
        "hostname": "",
        "repo": "",
        "sidecars": [],
        "autostart": False,
        "gvisor": "pinned",
        "api_keys": {},
        "logins": [],
        "custom_logins": {},
    }
    for key, value in raw.items():
        kind = KEYS[key]
        if not isinstance(value, kind) or (
            kind is list and not all(isinstance(v, str) for v in value)
        ):
            raise Fail(f"{source}: {key} = {value!r}: use {EXPECTED[kind]}", 2)
        settings[key] = value
    return settings


def read_defaults(path: Path) -> dict:
    """A template's defaults.toml: some of box.toml's settings."""
    try:
        raw = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise Fail(f"{path}: {e}", 2) from None
    unknown = sorted(set(raw) - set(KEYS))
    if unknown:
        raise Fail(f"{path}: unknown setting {', '.join(unknown)}", 2)
    return raw


def _from_env(env_file: Path) -> dict:
    """The settings of a former box's .env, under box.toml's keys."""
    env = read_env_file(env_file)
    raw = {}
    # DEV_HOSTNAME is the former name of SANDBOX_HOSTNAME.
    hostname = env.get("SANDBOX_HOSTNAME", env.get("DEV_HOSTNAME"))
    if hostname is not None:
        raw["hostname"] = hostname
    if "REPO_URL" in env:
        raw["repo"] = env["REPO_URL"]
    if "SIDECARS" in env:
        raw["sidecars"] = env["SIDECARS"].split()
    value = env.get("AUTOSTART", "no").strip().lower()
    if value not in ("yes", "no"):
        raise Fail(f"{env_file}: AUTOSTART={value}; use yes or no", 2)
    raw["autostart"] = value == "yes"
    return raw


def toml_value(value) -> str:
    """A setting as TOML. JSON's string escapes are valid in TOML's basic
    strings."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "[" + ", ".join(json.dumps(v, ensure_ascii=False) for v in value) + "]"
    return json.dumps(value, ensure_ascii=False)


def set_key(text: str, key: str, value) -> str:
    """text with `key = value` replaced, or appended if it has no such line;
    the comments stay."""
    line = f"{key} = {toml_value(value)}"
    pattern = re.compile(rf"^{re.escape(key)}\s*=.*$", re.MULTILINE)
    if pattern.search(text):
        return pattern.sub(lambda _: line, text, count=1)
    # Before the first table (api_keys): after it, TOML puts every line
    # into that table.
    table = re.search(r"^\[", text, re.MULTILINE)
    if table:
        return text[: table.start()] + line + "\n\n" + text[table.start() :]
    return text + ("" if text.endswith("\n") or not text else "\n") + line + "\n"


def write(box_dir: Path, settings: dict) -> None:
    """A new box.toml from the commented example, with these values."""
    text = EXAMPLE.read_text()
    for key, value in settings.items():
        # A table (api_keys) is not a line: an empty one is the default,
        # and `api_keys = {}` would refuse the [api_keys."host"] tables a
        # user adds below.
        if isinstance(value, dict):
            if value:
                raise Fail(f"cannot write {key} into {FILE}: edit it by hand", 2)
            continue
        text = set_key(text, key, value)
    (box_dir / FILE).write_text(text)


def migrate(box_dir: Path) -> bool:
    """Replaces a former box's .env with a box.toml of the same settings;
    True if it did."""
    if (box_dir / FILE).is_file() or not (box_dir / LEGACY).is_file():
        return False
    write(box_dir, read(box_dir))
    (box_dir / LEGACY).unlink()
    return True


def remove_key(box_dir: Path, key: str) -> None:
    """Removes `key = …` from box.toml with the comment lines right above
    it."""
    toml = box_dir / FILE
    lines = toml.read_text().splitlines(keepends=True)
    pattern = re.compile(rf"{re.escape(key)}\s*=")
    for i, line in enumerate(lines):
        if pattern.match(line):
            start = i
            while start > 0 and lines[start - 1].startswith("#"):
                start -= 1
            end = i + 1
            # One blank line stays between the neighbours.
            blank_before = start > 0 and lines[start - 1].strip() == ""
            if blank_before and end < len(lines) and lines[end].strip() == "":
                end += 1
            del lines[start:end]
            toml.write_text("".join(lines))
            return


def set_autostart(box_dir: Path, on: bool) -> None:
    toml = box_dir / FILE
    toml.write_text(set_key(toml.read_text(), "autostart", on))
