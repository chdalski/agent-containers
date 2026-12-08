"""agent-containers box autostart."""

from ... import autostart, quadlet
from ...common import (
    PROG,
    info,
)
from ._box import (
    Box,
    check_dir,
    check_hostname,
    report_autostart,
)


def set_autostart(args) -> None:
    quadlet.check_systemd()
    box = Box(args.box_dir)
    on = args.state == "on"
    if not (box.unit_dir / box.sandbox_unit).is_file():
        # No units yet (before the first box up): the .env alone; box up
        # writes the units with it.
        autostart.record(box.env_file, on, f"{PROG} box autostart")
        info(
            f"Autostart of box {box.name}: {args.state}, from its next "
            f"{PROG} box up {box.dir}"
        )
        return
    # A unit change takes effect without a restart: daemon-reload only
    # rewires what starts at login.
    check_dir(box.dir)
    check_hostname(box.name, box.hostname)
    quadlet.install(box.unit_dir, box.units(on))
    autostart.record(box.env_file, on, f"{PROG} box autostart")
    report_autostart(box, on)
