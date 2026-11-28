"""Private Podman services and Compose calls through them.

Each Compose project talks to its own `podman system service` on a socket
under the box's (or the jump host's) run/ directory. The runtime of every
container a service starts is that service's default runtime: Podman
ignores a per-container `runtime:`. Containers keep running without the
service (conmon owns them), so a service lives only as long as the command.
"""

import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from .common import Fail, host_env, run


@contextmanager
def podman_service(sock: Path, containers_conf: Path | None = None):
    """Starts a Podman API service on sock for the duration of the block.

    containers_conf: a containers.conf override (e.g. runsc as default
    runtime); None starts the service with the normal runtime (crun).
    """
    # Linux limits a socket path to 107 bytes; podman's own error for a
    # longer one ("bind: invalid argument") does not say why.
    length = len(bytes(sock))
    if length > 107:
        raise Fail(
            f"socket path too long ({length} bytes, at most 107): {sock}; "
            "move the box to a shorter path"
        )
    sock.unlink(missing_ok=True)
    env = host_env()
    if containers_conf is not None:
        env["CONTAINERS_CONF_OVERRIDE"] = str(containers_conf)
    proc = subprocess.Popen(
        ["podman", "system", "service", "--time=0", f"unix://{sock}"], env=env
    )
    try:
        for _ in range(50):
            if sock.is_socket():
                break
            time.sleep(0.1)
        else:
            raise Fail(f"Podman service did not open {sock}")
        yield sock
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        sock.unlink(missing_ok=True)


def compose(
    sock: Path,
    project: str,
    compose_file: Path,
    env_file: Path,
    args: list,
    *,
    env: dict | None = None,
    capture: bool = False,
):
    """docker compose against the Podman service on sock."""
    return run(
        [
            "docker",
            "compose",
            "-p",
            project,
            "--env-file",
            str(env_file),
            "-f",
            str(compose_file),
            *args,
        ],
        env=host_env(DOCKER_HOST=f"unix://{sock}", **(env or {})),
        capture=capture,
    )
