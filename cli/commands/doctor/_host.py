"""Host: what box up and jump up need on this machine."""

import getpass
import shutil
from pathlib import Path

from ... import config
from ...common import Fail
from ..box import _gvisor
from ._report import ERROR, NOTE, OK, WARN, Report, output

TOOLS = ("podman", "git", "ssh", "ssh-add", "curl", "tar", "zstd", "ip")
QUADLET = ("/usr/libexec/podman/quadlet", "/usr/lib/podman/quadlet")


def _id_ranges(path: str, user: str) -> bool:
    try:
        with open(path) as f:
            return any(line.split(":", 1)[0] == user for line in f)
    except OSError:
        return False


def check_host(report: Report) -> None:
    report.section("Host")
    missing = [tool for tool in TOOLS if shutil.which(tool) is None]
    if missing:
        report.line(ERROR, f"missing tools: {', '.join(missing)}", "install them")
    if "podman" not in missing:
        code, version = output(["podman", "--version"])
        if code == 0:
            report.line(OK, version)
    if any(Path(path).exists() for path in QUADLET):
        report.line(OK, "Quadlet (podman's systemd generator)")
    else:
        report.line(ERROR, "Quadlet not found", "install podman 5 or newer")
    if output(["systemctl", "--user", "show-environment"])[0] == 0:
        report.line(OK, "systemd user manager answers")
    else:
        report.line(ERROR, "no systemd user manager (systemctl --user)")
    user = getpass.getuser()
    if _id_ranges("/etc/subuid", user) and _id_ranges("/etc/subgid", user):
        report.line(OK, f"subuid/subgid ranges for {user} (rootless Podman)")
    else:
        report.line(
            ERROR,
            f"no subuid/subgid range for {user}; rootless Podman cannot map users",
            f"sudo usermod --add-subuids 100000-165535 --add-subgids 100000-165535 {user}",
        )
    release, have = None, _gvisor.installed()
    try:
        release = _gvisor.pinned()[0]
    except Fail as e:
        report.line(ERROR, str(e))
    if have is None:
        report.line(
            NOTE, f"gVisor not installed yet; box up installs it into {_gvisor.BIN}"
        )
    elif release is None or have == release:
        report.line(OK, f"gVisor release {have}")
    else:
        report.line(
            WARN,
            f"gVisor release {have}; this repository pins {release}",
            "box up installs it (running sandboxes keep theirs until restarted)",
        )
    try:
        config.load()
        boxes = config.boxes_dir()
    except Fail as e:
        report.line(ERROR, str(e), f"fix {config.PATH}")
    else:
        where = str(config.PATH) if config.PATH.is_file() else "none (defaults)"
        report.line(OK, f"host configuration: {where}")
        if boxes is not None and not boxes.is_dir():
            report.line(
                WARN, f"[boxes] dir {boxes} does not exist", f"fix {config.PATH}"
            )
    code, keys = output(["ssh-add", "-L"])
    if code == 0 and keys:
        count = len(keys.splitlines())
        report.line(OK, f"ssh-agent: {count} key{'s' if count != 1 else ''}")
    else:
        report.line(
            ERROR,
            "no keys in the ssh-agent; jump up, box up and the logins need one",
            "unlock your key store or ssh-add a key",
        )
