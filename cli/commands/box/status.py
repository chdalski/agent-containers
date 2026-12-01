"""agent-containers box status: the state of one box, read-only."""

import subprocess
import time

from ... import quadlet
from ...common import BOX_USER, PROG, host_env, info
from ..jump import _jump as jump_host
from ._box import Box, health, init_result, sandbox_state


def _since(service: str, prop: str) -> str:
    """A systemd timestamp without the weekday, or empty."""
    value = quadlet.show(service, prop).get(prop, "")
    return value.split(" ", 1)[1] if " " in value else value


def _image_built(image: str) -> str:
    """When the image was built, in local time like systemd's timestamps."""
    created = subprocess.run(
        ["podman", "image", "inspect", image, "--format", "{{.Created.Unix}}"],
        env=host_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    ).stdout.strip()
    if not created.isdigit():
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(int(created)))


def box_status(args) -> None:
    box = Box(args.box_dir)
    sandbox = quadlet.service(box.sandbox_unit)
    init = quadlet.service(box.init_unit)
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

    result, when = init_result(box.name)
    if result == "-":
        info("  init       has not run yet")
    else:
        verdict = "succeeded" if result == "success" else "failed"
        info(f"  init       {verdict}, last run {when}")
        if result != "success":
            hints.append(f"init log: journalctl --user -u {init} -n 50")

    for name, (unit, _) in box.sidecars.items():
        service = quadlet.service(unit)
        active = quadlet.show(service, "ActiveState").get("ActiveState", "?")
        status, _ = health(f"{quadlet.PREFIX}{box.name}-{name}")
        info(f"  sidecar    {name}: {active}" + (f", {status}" if status else ""))
        if active == "failed":
            hints.append(f"sidecar log: journalctl --user -u {service} -n 50")

    built = _image_built(box.image)
    info(f"  image      {box.image}, " + (f"built {built}" if built else "not built"))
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
