"""agent-containers box status: the state of one box, read-only."""

import time

from ... import quadlet
from ...common import BOX_USER, PROG, image_age_days, image_inspect, info
from ..jump import _jump as jump_host
from . import _gvisor
from ._box import UPDATE_AFTER_DAYS, Box, health, init_result, sandbox_state


def _since(service: str, prop: str) -> str:
    """A systemd timestamp without the weekday, or empty."""
    value = quadlet.show(service, prop).get(prop, "")
    return value.split(" ", 1)[1] if " " in value else value


def _image_built(image: str) -> str:
    """When the image was built, in local time like systemd's timestamps."""
    created = image_inspect(image, ".Created.Unix")
    if not created.isdigit():
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(int(created)))


def box_status(args) -> None:
    box = Box(args.box_dir)
    sandbox = quadlet.service(box.sandbox_unit)
    state = sandbox_state(box.name)
    hints = []

    info(f"box {box.name}  {box.dir}")
    if state == "running":
        info(f"  sandbox    running since {_since(sandbox, 'ActiveEnterTimestamp')}")
        status, reason = health(box.container)
        if status:
            info(f"  health     {status}" + (f": {reason}" if reason else ""))
        if status == "unhealthy":
            hints.append(
                "systemd restarts it after three failed checks; "
                f"check now: podman healthcheck run {box.container}"
            )
    elif state == "restarting":
        info("  sandbox    restarting after a failure (systemd tries again)")
        hints.append(f"why: journalctl --user -u {sandbox} -n 50")
    elif state == "down":
        info("  sandbox    down: no units (never up, or after box down)")
        hints.append(f"start it: {PROG} box up {box.dir}")
    else:
        info(f"  sandbox    {state}")
        hints.append(
            f"start it: {PROG} box up {box.dir}  (or: systemctl --user start {sandbox})"
        )
        if state == "failed":
            hints.append(f"why: journalctl --user -u {sandbox} -n 50")

    for label, unit in box.inits():
        result, when = init_result(box.name, label)
        if result == "-":
            info(f"  {label:<10} has not run yet")
        else:
            verdict = "succeeded" if result == "success" else "failed"
            info(f"  {label:<10} {verdict}, last run {when}")
            if result != "success":
                service = quadlet.service(unit)
                hints.append(f"{label} log: journalctl --user -u {service} -n 50")

    for name, (unit, _) in box.sidecars.items():
        service = quadlet.service(unit)
        active = quadlet.show(service, "ActiveState").get("ActiveState", "?")
        status, _ = health(f"{quadlet.PREFIX}{box.name}-{name}")
        info(f"  sidecar    {name}: {active}" + (f", {status}" if status else ""))
        if active == "failed":
            hints.append(f"sidecar log: journalctl --user -u {service} -n 50")

    built = _image_built(box.image)
    info(f"  image      {box.image}, " + (f"built {built}" if built else "not built"))
    age = image_age_days(box.image)
    if age is not None and age >= UPDATE_AFTER_DAYS:
        hints.append(f"image {age} days old; current packages: {PROG} update")
    have = _gvisor.release_of(_gvisor.wrapper_runsc(box.runtime))
    want = _gvisor.channel(box.gvisor)[0]
    info(f"  gvisor     {have or '- (no box up yet)'} ({box.gvisor})")
    if have and have != want:
        hints.append(f"box up switches it to gVisor {want} ({box.gvisor})")
    unit_file = box.unit_dir / box.sandbox_unit
    if unit_file.is_file():
        autostart = "on" if quadlet.has_autostart(unit_file) else "off"
    else:
        autostart = "- (no units)"
    info(f"  autostart  {autostart}")
    info(
        f"  ssh        HostName {box.hostname}, User {BOX_USER}, "
        f"ProxyJump to the jump host ({jump_host.summary()})"
    )
    for hint in hints:
        info(f"  -> {hint}")
