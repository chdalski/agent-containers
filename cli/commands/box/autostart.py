"""agent-containers box autostart."""

from ... import autostart, quadlet
from ...common import (
    PROG,
    Fail,
)
from ._box import (
    Box,
    report_autostart,
)


def set_autostart(args) -> None:
    quadlet.check_systemd()
    box = Box(args.box_dir)
    if not (box.unit_dir / box.sandbox_unit).is_file():
        raise Fail(f"box {box.name} has no units yet; run: {PROG} box up {box.dir}")
    on = args.state == "on"
    # A unit change takes effect without a restart: daemon-reload only
    # rewires what starts at login.
    quadlet.install(box.unit_dir, box.units(on))
    autostart.record(box.env_file, on, f"{PROG} box autostart")
    report_autostart(box, on)
