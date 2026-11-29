"""Jump host: set up, running, key login without a shell."""

from ...common import PROG
from ..jump import _jump as jump_host
from ._report import ERROR, OK, Report


def check_jump(report: Report, quick: bool) -> str:
    """Returns the jump host's published port (podman port), or empty."""
    report.section("Jump host")
    if not (jump_host.UNIT_DIR / jump_host.UNIT).is_file():
        report.line(ERROR, "not set up", f"{PROG} jump up")
        return ""
    published = jump_host.published_port()
    autostart = "autostart on" if jump_host.has_autostart() else "autostart off"
    if not published:
        report.line(
            ERROR,
            f"not running ({autostart})",
            f"{PROG} jump up; why: journalctl --user -u {jump_host.SERVICE} -n 50",
        )
        return ""
    if quick:
        report.line(OK, f"running, {published}, {autostart}")
        return published
    result, detail = jump_host.login_result(published)
    if result == "ok":
        report.line(OK, f"running, {published}, {autostart}, key login works, no shell")
    elif result == "shell":
        report.line(ERROR, "the jump host ran a command; it must refuse sessions")
    else:
        report.line(
            ERROR,
            f"running, {published}, but the key login fails: {detail}",
            "is the agent's key the one jump up installed? jump up writes it again",
        )
    return published
