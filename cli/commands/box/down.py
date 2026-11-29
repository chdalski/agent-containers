"""agent-containers box down."""

from ...common import info
from ._box import (
    Box,
    stop,
)


def down(args) -> None:
    box = Box(args.box_dir)
    stop(box)
    info(f"Box {box.name} stopped; its units are removed (volumes and workspace stay).")
