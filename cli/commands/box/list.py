"""agent-containers box list: the boxes of this host, one line each."""

from ... import quadlet
from ...common import Fail, info
from ..jump import _jump as jump_host
from . import _settings
from ._box import discover, init_result, sandbox_state, sandbox_unit_file, short_path


def list_boxes(_args) -> None:
    info(f"jump host: {jump_host.summary()}")
    rows = [("BOX", "STATE", "AUTOSTART", "INIT", "HOSTNAME", "DIRECTORY")]
    for name, directory in discover().items():
        try:
            settings = (
                _settings.read(directory)
                if directory and _settings.exists(directory)
                else None
            )
        except Fail:
            settings = None
        hostname = (settings or {}).get("hostname") or "?"
        unit = sandbox_unit_file(name)
        if unit.is_file():
            autostart = "on" if quadlet.has_autostart(unit) else "off"
        else:
            # No units: what box.toml says the next up will set.
            autostart = (
                ("on" if settings["autostart"] else "off") + " (at up)"
                if settings
                else "-"
            )
        rows.append(
            (
                name,
                sandbox_state(name),
                autostart,
                init_result(name)[0],
                hostname,
                short_path(directory),
            )
        )
    if len(rows) == 1:
        info("No boxes found. Boxes appear after their first box up, or set")
        info("[boxes] dir in ~/.config/agent-containers/config.toml.")
        return
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]) - 1)]
    for row in rows:
        info(
            "  ".join(cell.ljust(width) for cell, width in zip(row, widths))
            + "  "
            + row[-1]
        )
