"""Helpers shared by the commands: paths, messages, prompts, processes."""

import os
import subprocess
import sys
import time
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
PROG = "agent-containers"
# The user in every dev container, uid 1000 on every base (platform/README.md).
BOX_USER = "box-user"


class Fail(Exception):
    """Ends the command with an ERROR: line and an exit code.

    Code 2 means wrong input (as with argparse), 1 a failed step.
    """

    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


def ok(message: str) -> None:
    print(f"OK: {message}", flush=True)


def info(message: str) -> None:
    print(message, flush=True)


def warn(message: str) -> None:
    print(f"WARNING: {message}", file=sys.stderr, flush=True)


def interactive() -> bool:
    """Prompts only with a terminal; without one (e.g. from another
    script) the commands take their defaults."""
    return sys.stdin.isatty()


def ask(prompt: str, default: str = "") -> str:
    answer = input(f"  {prompt} > ").strip()
    return answer or default


def confirm(question: str) -> bool:
    """A yes/no question; anything but y or yes counts as no."""
    return input(f"{question} [y/N] > ").strip().lower() in ("y", "yes")


def host_env(**extra: str) -> dict:
    """The environment for host commands, without CONTAINERS_CONF_OVERRIDE:
    a runsc override in the caller's shell would otherwise make every
    container of the call start under gVisor."""
    env = {k: v for k, v in os.environ.items() if k != "CONTAINERS_CONF_OVERRIDE"}
    env.update(extra)
    return env


def run(
    cmd: list,
    *,
    env: dict | None = None,
    cwd: Path | None = None,
    quiet: bool = False,
    capture: bool = False,
    check: bool = True,
):
    """Runs a command. quiet drops its stdout; capture returns it.

    stderr always reaches the terminal, so a failing tool explains itself.
    """
    stdout = subprocess.PIPE if capture else (subprocess.DEVNULL if quiet else None)
    result = subprocess.run(
        cmd, env=env, cwd=cwd, stdout=stdout, text=True, check=False
    )
    if check and result.returncode != 0:
        raise Fail(f"{' '.join(map(str, cmd[:3]))} failed (exit {result.returncode})")
    return result.stdout if capture else result


def build_image(
    tag: str,
    context: Path,
    dockerfile: Path | None = None,
    build_args: dict | None = None,
) -> None:
    """podman build, quiet unless it fails: a build step's messages on
    stderr (e.g. chpasswd's "password … changed") say nothing when it
    works, and all of it is needed when it does not. A line before and
    after, because a first build or a changed Dockerfile can take minutes
    with no other sign of progress."""
    info(f"Building {tag} (a first build or a changed Dockerfile can take minutes)")
    started = time.monotonic()
    result = subprocess.run(
        [
            "podman",
            "build",
            "-t",
            tag,
            *(["-f", str(dockerfile)] if dockerfile else []),
            *[f"--build-arg={k}={v}" for k, v in (build_args or {}).items()],
            str(context),
        ],
        env=host_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print(result.stdout, file=sys.stderr, end="")
        raise Fail(f"podman build of {tag} failed (exit {result.returncode})")
    seconds = round(time.monotonic() - started)
    ok(f"{tag} built in {seconds // 60}m {seconds % 60:02d}s")


def succeeds(cmd: list, *, env: dict | None = None) -> bool:
    """True if the command exits 0; its output is dropped."""
    return (
        subprocess.run(
            cmd,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode
        == 0
    )


def read_env_file(path: Path) -> dict:
    """KEY=VALUE lines of an .env file; the last one wins. Values are taken
    as written."""
    values = {}
    for line in path.read_text().splitlines():
        if line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value
    return values
