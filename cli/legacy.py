"""Removes what agent-containers created before it used Quadlet.

Until then the jump host and every box were Compose projects, with names
without the agent-containers- prefix. This module removes their containers
and networks and names their volumes, which hold data, for the user to
delete. Delete the module once no host has such leftovers.
"""

import subprocess
from pathlib import Path

from .common import host_env, info, succeeds


def remove_compose_leftovers(
    projects: list,
    networks: list,
    volumes: list,
    known_hosts: Path,
    runtime: Path | None = None,
) -> None:
    """Removes the containers of these Compose projects and the networks.

    Containers created before the runtime was named by path stored the name
    runsc; a plain podman cannot remove them without that name defined, so
    a one-off containers.conf defines it. The login test's known_hosts is
    removed with them: the new containers have new host keys.
    """
    env = host_env()
    conf = None
    if runtime is not None:
        conf = runtime.parent / "legacy-containers.conf"
        conf.write_text(f'[engine.runtimes]\nrunsc = ["{runtime}"]\n')
        env["CONTAINERS_CONF_OVERRIDE"] = str(conf)
    try:
        for project in projects:
            names = subprocess.run(
                [
                    "podman",
                    "ps",
                    "-a",
                    "--filter",
                    f"label=com.docker.compose.project={project}",
                    "--format",
                    "{{.Names}}",
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                check=False,
            ).stdout.split()
            if names:
                info(f"Removing the old Compose containers: {' '.join(names)}")
                subprocess.run(
                    ["podman", "rm", "-f", "-t", "10", *names],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    check=False,
                )
                known_hosts.unlink(missing_ok=True)
    finally:
        if conf is not None:
            conf.unlink(missing_ok=True)
    # A network still in use (e.g. by a box not moved yet) stays.
    for network in networks:
        succeeds(["podman", "network", "rm", network], env=host_env())
    left = [v for v in volumes if succeeds(["podman", "volume", "exists", v])]
    if left:
        info(
            "Old volumes from before Quadlet, no longer used; delete them when "
            f"you no longer need their data: podman volume rm {' '.join(left)}"
        )
