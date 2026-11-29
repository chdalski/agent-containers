"""The doctor's output: one line per check, marked, with the next step."""

import subprocess

from ...common import host_env

ERROR, WARN, OK, NOTE = "✗", "!", "✓", "·"


class Report:
    """The lines of the check, and whether any of them is an error."""

    def __init__(self):
        self.failed = False

    def section(self, title: str) -> None:
        print(title, flush=True)

    def line(self, mark: str, text: str, hint: str = "") -> None:
        if mark == ERROR:
            self.failed = True
        print(f"  {mark} {text}", flush=True)
        if hint:
            print(f"      → {hint}", flush=True)


def output(cmd: list) -> tuple[int, str]:
    """Exit code and output (stdout and stderr) of a host command."""
    result = subprocess.run(
        cmd,
        env=host_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    return result.returncode, result.stdout.strip()


def names(cmd: list) -> list:
    """The output lines of a listing command; none if it fails."""
    code, out = output(cmd)
    return out.splitlines() if code == 0 and out else []
