"""AUTOSTART in the jump host's .env (a box keeps autostart in its
box.toml, cli/commands/box/_settings.py).

With autostart on, the unit of the jump host, or the sandbox unit of a box,
gets an [Install] section (WantedBy=default.target): systemd starts it when
the user logs in, and with it what it wants (a box's sidecars and
networks). When the user logs out, systemd stops it again.
"""

from pathlib import Path

from .common import Fail, read_env_file

KEY = "AUTOSTART"


def enabled_in(env_file: Path) -> bool:
    """AUTOSTART from an .env file: yes or no; missing means no."""
    value = read_env_file(env_file).get(KEY, "no").strip().lower()
    if value not in ("yes", "no"):
        raise Fail(f"{env_file}: {KEY}={value}; use yes or no", 2)
    return value == "yes"


def record(env_file: Path, on: bool, command: str) -> None:
    """Writes AUTOSTART into the .env file, replacing an existing line."""
    line = f"{KEY}={'yes' if on else 'no'}\n"
    lines = env_file.read_text().splitlines(keepends=True)
    for i in reversed(range(len(lines))):
        if lines[i].startswith(f"{KEY}="):
            lines[i] = line
            break
    else:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines += [
            "\n",
            "# Start at login (systemd): yes or no.\n",
            f"# Set with `{command} on|off`.\n",
            line,
        ]
    env_file.write_text("".join(lines))
