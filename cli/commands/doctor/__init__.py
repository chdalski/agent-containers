"""agent-containers doctor: checks whether this host can run boxes and
whether its jump host and boxes work, and names the next step for each
problem.

Read-only: it builds, starts and deletes nothing, and never asks for root
(no sudo, nothing that triggers a polkit prompt). It checks from the bottom
up, host before jump host before boxes, so the first problem shown is
usually the cause of the ones after it.

A command without subcommands: this package holds the command itself, its
parts are the _<part>.py modules.
"""

from ...common import Fail
from ..box import _box
from ._boxes import check_autostart, check_box
from ._host import check_host
from ._jump import check_jump
from ._leftovers import check_leftovers
from ._network import check_lan
from ._report import NOTE, Report


def doctor(args) -> None:
    report = Report()
    check_host(report)
    published = check_jump(report, args.quick)
    if args.box_dir:
        report.section("Box")
        box = _box.Box(args.box_dir)
        check_box(report, box.name, box.dir, published, args.quick)
        check_autostart(report, [box])
    else:
        check_lan(report, published)
        report.section("Boxes")
        boxes, others = [], []
        found = _box.discover()
        if not found:
            report.line(NOTE, "none found (boxes appear after their first box up)")
        for name, directory in found.items():
            box = check_box(report, name, directory, published, args.quick)
            if box is None:
                others.append(name)
            else:
                boxes.append(box)
        check_autostart(report, boxes)
        check_leftovers(report, boxes, others)
    if report.failed:
        raise Fail("doctor found problems (✗ above)")


def register(commands) -> None:
    p = commands.add_parser(
        "doctor",
        help="check the host, the jump host and the boxes (read-only)",
        description=__doc__.split("\n\nA command without")[0],
    )
    p.add_argument(
        "box_dir",
        metavar="BOX_DIR",
        nargs="?",
        help="check only this box (with the host and the jump host)",
    )
    p.add_argument("--quick", action="store_true", help="skip the SSH login tests")
    p.set_defaults(func=doctor)
