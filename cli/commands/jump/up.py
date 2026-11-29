"""agent-containers jump up."""

from ... import autostart, quadlet
from ...common import build_image
from ...ssh import write_authorized_keys
from ._jump import (
    DIR,
    ENV_FILE,
    IMAGE,
    RUN,
    SERVICE,
    configure,
    install_units,
    report_autostart,
    test_login,
)


def up(_args) -> None:
    quadlet.check_systemd()
    RUN.mkdir(exist_ok=True)
    configure()
    write_authorized_keys(RUN / "authorized_keys")
    build_image(IMAGE, DIR)
    on = autostart.enabled_in(ENV_FILE)
    install_units(on)
    quadlet.restart([SERVICE])
    test_login()
    report_autostart(on)
