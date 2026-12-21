"""Host: what box up and jump up need on this machine."""

import getpass
import shutil
from pathlib import Path

from ... import config
from ...common import PROG, Fail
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
    check_gvisor(report)
    try:
        config.load()
        boxes = config.boxes_dir()
        hosts = config.git_hosts()
    except Fail as e:
        report.line(ERROR, str(e), f"fix {config.PATH}")
    else:
        where = str(config.PATH) if config.PATH.is_file() else "none (defaults)"
        report.line(OK, f"host configuration: {where}")
        if boxes is not None and not boxes.is_dir():
            report.line(
                WARN, f"[boxes] dir {boxes} does not exist", f"fix {config.PATH}"
            )
        for host in hosts.values():
            check_host_ca(report, host)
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


def check_host_ca(report: Report, host: config.GitHost) -> None:
    """A self-managed host's CA (config.toml: ca): there, a certificate, and
    not expiring within 30 days; box up stops without it."""
    if host.ca is None:
        report.line(OK, f"git host {host.name}: {host.type}, public CAs")
        return
    fix = f"fix ca of {host.name} in {config.PATH} (or: {PROG} host add)"
    if not host.ca.is_file():
        report.line(ERROR, f"git host {host.name}: CA {host.ca} is missing", fix)
        return
    code, _ = output(["openssl", "x509", "-noout", "-in", str(host.ca)])
    if code != 0:
        report.line(
            ERROR, f"git host {host.name}: {host.ca} is no PEM certificate", fix
        )
        return
    code, _ = output(
        ["openssl", "x509", "-noout", "-checkend", str(30 * 86400), "-in", str(host.ca)]
    )
    if code != 0:
        report.line(
            WARN, f"git host {host.name}: its CA {host.ca} expires within 30 days", fix
        )
        return
    report.line(OK, f"git host {host.name}: {host.type}, CA {host.ca}")


def check_gvisor(report) -> None:
    """The channels of platform/gvisor.toml and the releases in bin/gvisor/.
    Which release each box runs: the box lines."""
    try:
        channels = _gvisor.channels()
        for name in channels:
            _gvisor.channel(name)  # a sum for this architecture
    except Fail as e:
        report.line(ERROR, str(e))
        return
    installed = _gvisor.installed()
    listed = ", ".join(installed) or "none"
    pinned = channels["pinned"]
    text = f"gVisor pinned {pinned}"
    if "candidate" in channels:
        text += f", candidate {channels['candidate']}"
    if pinned in installed:
        report.line(OK, f"{text}; installed: {listed}")
    else:
        report.line(
            NOTE,
            f"{text}; installed: {listed}",
            f"box up installs a box's release into {_gvisor.STORE}",
        )
    if (_gvisor.BIN / "runsc").exists():
        report.line(
            NOTE,
            f"gVisor in {_gvisor.BIN}/runsc, from before the channels",
            f"box up moves each box to {_gvisor.STORE}/ and removes it once "
            "no box uses it",
        )
