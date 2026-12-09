"""agent-containers box autostart."""

from ... import quadlet
from ...common import (
    PROG,
    info,
)
from . import _settings
from ._box import (
    Box,
    check_dir,
    check_hostname,
    check_name_free,
    report_autostart,
)


def set_autostart(args) -> None:
    quadlet.check_systemd()
    box = Box(args.box_dir)
    on = args.state == "on"
    box.migrate()
    if not (box.unit_dir / box.sandbox_unit).is_file():
        # No units yet (before the first box up): box.toml alone; box up
        # writes the units with it.
        _settings.set_autostart(box.dir, on)
        info(
            f"Autostart of box {box.name}: {args.state}, from its next "
            f"{PROG} box up {box.dir}"
        )
        return
    # A unit change takes effect without a restart: daemon-reload only
    # rewires what starts at login.
    check_dir(box.dir)
    check_name_free(box.name, box.dir)
    check_hostname(box.name, box.hostname)
    quadlet.install(box.unit_dir, box.units(on))
    _settings.set_autostart(box.dir, on)
    report_autostart(box, on)
