"""Autostart at login through podman-restart.service, shared by box and jump.

podman-restart.service (shipped with Podman, a user unit) starts every
container whose restart policy is `always` or `unless-stopped` when the
user's systemd starts, i.e. at login. agent-containers uses only `no` (the
default) and `unless-stopped`, set per container with `podman update`, so a
change needs no recreate. AUTOSTART in the .env of a box or of the jump host
records the choice; `up` applies it again to new containers.

The service starts containers with plain `podman start`, without the private
Podman services: a gVisor container must have stored its runtime as a path
(see write_runtime_config in box.py), not as the name runsc.
"""

import json
import subprocess
from pathlib import Path

from .common import Fail, host_env, ok, read_env_file, succeeds, warn

SERVICE = "podman-restart.service"
POLICY = {True: "unless-stopped", False: "no"}
KEY = "AUTOSTART"


def enabled_in(env_file: Path) -> bool:
    """AUTOSTART from an .env file: yes or no; missing means no."""
    value = read_env_file(env_file).get(KEY, "no").strip().lower()
    if value not in ("yes", "no"):
        raise Fail(f"{env_file}: {KEY}={value}; use yes or no", 2)
    return value == "yes"


def record(env_file: Path, on: bool, command: str) -> None:
    """Writes AUTOSTART into the .env file, replacing an existing line."""
    line = f"{KEY}={'yes' if on else 'no'}\n"
    lines = env_file.read_text().splitlines(keepends=True)
    for i in reversed(range(len(lines))):
        if lines[i].startswith(f"{KEY}="):
            lines[i] = line
            break
    else:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines += [
            "\n",
            "# Start at login through podman-restart.service: yes or no.\n",
            f"# Set with `{command} on|off`.\n",
            line,
        ]
    env_file.write_text("".join(lines))


def inspect(container: str) -> dict:
    """podman inspect of one container; {} if it does not exist."""
    result = subprocess.run(
        ["podman", "inspect", container],
        env=host_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return {}
    return json.loads(result.stdout)[0]


def policy_of(container: str) -> str:
    return (
        inspect(container)
        .get("HostConfig", {})
        .get("RestartPolicy", {})
        .get("Name", "")
        or "no"
    )


def project_containers(project: str) -> list:
    """All containers of a Compose project, running or not."""
    result = subprocess.run(
        [
            "podman",
            "ps",
            "-a",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--format",
            "{{.Names}}",
        ],
        env=host_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    return result.stdout.split()


def set_policy(containers: list, on: bool) -> None:
    """Sets the restart policy without restarting the containers.

    For a gVisor container `podman update` stores the policy and then fails
    on `runsc update --resources` (rootless runsc has no cgroups: "cgroup
    cannot be nil"). So the stored policy decides, not the exit code.
    """
    policy = POLICY[on]
    for name in containers:
        result = subprocess.run(
            ["podman", "update", f"--restart={policy}", name],
            env=host_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        if policy_of(name) != policy:
            raise Fail(
                f"could not set restart policy {policy} on {name}: "
                f"{result.stderr.strip()}"
            )


def check_systemd() -> None:
    if not succeeds(["systemctl", "--user", "show-environment"]):
        raise Fail("no systemd user manager (systemctl --user does not answer)")
    if not succeeds(["systemctl", "--user", "cat", SERVICE]):
        raise Fail(f"{SERVICE} not found; it comes with Podman")


def enable_service() -> None:
    """Enables the service for the next login; does not start it now, the
    containers run already."""
    if succeeds(["systemctl", "--user", "is-enabled", "--quiet", SERVICE]):
        return
    result = subprocess.run(
        ["systemctl", "--user", "enable", SERVICE],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise Fail(f"systemctl --user enable {SERVICE} failed: {result.stderr.strip()}")
    ok(f"{SERVICE} enabled: containers with autostart start at login")


def warn_without_jump(jump_container: str, command: str) -> None:
    """A box on autostart is reachable over SSH only if the jump host starts
    too; other access (e.g. attaching through Podman) works without it."""
    if policy_of(jump_container) != POLICY[True]:
        warn(
            "the jump host does not start at login, so SSH clients cannot reach "
            f"this box until it runs. To start it too: {command}"
        )
