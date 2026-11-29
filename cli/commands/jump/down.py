"""agent-containers jump down."""

from ...common import info
from ._jump import stop


def down(_args) -> None:
    stop()
    info("Jump host stopped; its units are removed (host key volume and network stay).")
