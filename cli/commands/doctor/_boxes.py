"""Boxes: each box's state and checks, and autostart without the jump host."""

from ... import quadlet
from ...common import PROG, Fail, image_age_days
from ..box import _box, _gvisor
from ..jump import _jump as jump_host
from ._report import ERROR, NOTE, OK, WARN, Report


def check_box(report: Report, name: str, directory, published: str, quick: bool):
    """One box; returns its Box, or None if its directory is unusable."""
    if directory is None:
        report.line(
            WARN,
            f"{name}: units without a known box directory",
            f"{PROG} box up BOX_DIR, or {PROG} box remove BOX_DIR",
        )
        return None
    if not directory.is_dir():
        # Box() would ask for a box.toml and point to box new; the units,
        # volumes and image are what is left, and box remove needs the
        # directory, so name the clean-up by hand.
        report.line(
            ERROR,
            f"{name}: units left, but the box directory {directory} is gone",
            'stop and remove them by hand: docs/usage.md, "Check and repair", '
            '"A box directory is gone but its units are left"',
        )
        return None
    try:
        box = _box.Box(str(directory))
    except Fail as e:
        report.line(ERROR, f"{name}: {e}")
        return None
    age = image_age_days(box.image)
    if age is not None and age >= _box.UPDATE_AFTER_DAYS:
        report.line(WARN, f"{name}: image {age} days old", f"{PROG} update")
    gvisor = _gvisor.release_of(_gvisor.wrapper_runsc(box.runtime))
    try:
        wanted = _gvisor.channel(box.gvisor)[0]
    except Fail as e:
        report.line(ERROR, f"{name}: {e}")
        wanted = gvisor
    if gvisor and gvisor != wanted:
        report.line(
            WARN,
            f"{name}: runs gVisor {gvisor}; its channel {box.gvisor} is {wanted}",
            f"{PROG} box up {box.dir}",
        )
    state = _box.sandbox_state(name)
    service = quadlet.service(box.sandbox_unit)
    if state == "down":
        report.line(NOTE, f"{name}: down (no units)", f"{PROG} box up {box.dir}")
        return box
    if state in ("stopped", "stopping", "starting"):
        report.line(NOTE, f"{name}: {state}", f"{PROG} box up {box.dir}")
        return box
    if state in ("failed", "restarting"):
        report.line(
            ERROR,
            f"{name}: {state}",
            f"why: journalctl --user -u {service} -n 50; then {PROG} box up {box.dir}",
        )
        return box
    problems = []
    if _box.sandbox_runtime(box) != str(box.runtime):
        problems.append("not on gVisor")
    if _box.keep_id_owner(box) != "1000":
        problems.append("keep-id not in effect")
    gateway = _box.gateway_problem(box)
    if gateway:
        problems.append(gateway)
    if problems:
        report.line(
            ERROR,
            f"{name}: running, but {', '.join(problems)}",
            f"{PROG} box up {box.dir}",
        )
        return box
    parts = ["running", f"gVisor {gvisor} ({box.gvisor})", "keep-id"]
    status, reason = _box.health(box.container)
    if status == "unhealthy":
        problems.append(f"unhealthy ({reason})" if reason else "unhealthy")
    elif status:
        parts.append(status)
    init_hint = ""
    for label, unit in box.inits():
        result, _ = _box.init_result(name, label)
        if result == "success":
            parts.append(f"{label} ok")
        elif result == "-":
            # A running box whose init never ran was started by units from
            # before it (init-home's former name, or no init-workspace yet).
            parts.append(f"{label} has not run")
            init_hint = init_hint or f"its units are older: {PROG} box up {box.dir}"
        else:
            parts.append(f"{label} failed")
            service = quadlet.service(unit)
            init_hint = (
                init_hint or f"{label} log: journalctl --user -u {service} -n 50"
            )
    for sidecar, (unit, _) in box.sidecars.items():
        active = quadlet.show(quadlet.service(unit), "ActiveState").get("ActiveState")
        if active != "active":
            problems.append(f"sidecar {sidecar} {active}")
        elif _box.health(f"{quadlet.PREFIX}{box.name}-{sidecar}")[0] == "unhealthy":
            problems.append(f"sidecar {sidecar} unhealthy")
    if not quick and published:
        if _box.login_works(box, published, quiet=True):
            parts.append("login ok")
        else:
            problems.append("SSH login through the jump host fails")
    elif not quick:
        parts.append("login not tested (jump host not running)")
    if problems:
        report.line(
            ERROR,
            f"{name}: {', '.join(parts)}; but {', '.join(problems)}",
            f"details: {PROG} box status {box.dir}",
        )
    elif init_hint:
        report.line(WARN, f"{name}: {', '.join(parts)}", init_hint)
    else:
        report.line(OK, f"{name}: {', '.join(parts)}")
    return box


def check_autostart(report: Report, boxes: list) -> None:
    starting = [
        box.name
        for box in boxes
        if quadlet.has_autostart(box.unit_dir / box.sandbox_unit)
    ]
    if starting and not jump_host.has_autostart():
        report.line(
            WARN,
            f"autostart is on for {', '.join(starting)}, but not for the jump host: "
            "SSH clients cannot reach them after login until it runs",
            f"{PROG} jump autostart on",
        )
