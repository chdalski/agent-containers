"""agent-containers jump autostart."""

from ... import autostart, quadlet
from ...common import (
    PROG,
    Fail,
)
from ._jump import (
    ENV_FILE,
    UNIT,
    UNIT_DIR,
    install_units,
    report_autostart,
)


def set_autostart(args) -> None:
    quadlet.check_systemd()
    if not (UNIT_DIR / UNIT).is_file():
        raise Fail(f"the jump host has no units yet; run: {PROG} jump up")
    on = args.state == "on"
    install_units(on)
    autostart.record(ENV_FILE, on, f"{PROG} jump autostart")
    report_autostart(on)
