"""What the host commands share: a CA file's facts, the confirmed SSH host
keys, and the boxes that use a host."""

import re
import subprocess
from pathlib import Path

from ... import config
from ..box import _identity


def ca_facts(path: Path) -> str:
    """'subject, valid until …' of a PEM certificate, or why not."""
    if not path.is_file():
        return f"missing: {path}"
    shown = subprocess.run(
        ["openssl", "x509", "-noout", "-subject", "-enddate", "-in", str(path)],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if shown.returncode != 0:
        return f"no PEM certificate: {path}"
    facts = dict(
        line.split("=", 1) for line in shown.stdout.splitlines() if "=" in line
    )
    subject = facts.get("subject", "").strip()
    return f"{subject}, valid until {facts.get('notAfter', '?').strip()}"


def key_names(host: str) -> re.Pattern:
    """The names a host's lines in known_hosts start with: its name, or
    [name]:port."""
    return re.compile(rf"(?:{re.escape(host)}|\[{re.escape(host)}\]:\d+)\s")


def confirmed_keys(host: str) -> list:
    path = config.known_hosts_path()
    if not path.is_file():
        return []
    pattern = key_names(host)
    return [line for line in path.read_text().splitlines() if pattern.match(line)]


def boxes_using(host: str) -> list:
    """The recorded boxes whose repos.toml names the host."""
    found = []
    for r in _identity.records():
        repos = r.dir / "repos.toml"
        if repos.is_file() and host in repos.read_text():
            found.append(r.name)
    return found
