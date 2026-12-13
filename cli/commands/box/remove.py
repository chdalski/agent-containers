"""agent-containers box remove."""

import shutil

from ...common import (
    PROG,
    Fail,
    confirm,
    host_env,
    info,
    interactive,
    ok,
    succeeds,
)
from ._box import (
    REPOS,
    Box,
    hostkey_volume,
    repos_volume,
    stop,
    volumes,
)
from ._egress import remove_unused_secrets


def remove(args) -> None:
    box = Box(args.box_dir)
    # All questions first, so nothing is half done when one is declined.
    delete_key = args.hostkey
    delete_repos = args.repos
    repos = repos_volume(box)
    if not args.yes:
        if not interactive():
            raise Fail("box remove deletes data; run it in a terminal or pass --yes", 2)
        if not confirm(
            f"Remove box {box.name}: containers, home (Orca's worktrees, "
            "dotfiles, logins), sidecar volumes and image?"
        ):
            info("Nothing removed.")
            return
        # The host key is the box's identity for SSH clients; keeping it lets
        # the box come back with a fresh home and the same fingerprint.
        if not delete_key:
            delete_key = confirm(
                "Also delete its SSH host key? Clients will see a new fingerprint."
            )
        # The repositories may hold work that was never pushed; the host
        # does not run git there to find out.
        if not delete_repos:
            delete_repos = confirm(
                f"Also delete its repositories (the volume {repos} at {REPOS})? "
                "Work that was never pushed is lost."
            )
    stop(box)
    for volume in volumes(box):
        succeeds(["podman", "volume", "rm", volume], env=host_env())
    if delete_key:
        succeeds(["podman", "volume", "rm", hostkey_volume(box)], env=host_env())
    if delete_repos:
        succeeds(["podman", "volume", "rm", repos], env=host_env())
    succeeds(["podman", "rmi", box.image], env=host_env())
    # The egress proxy's Podman secrets are only references; the tokens stay
    # in the Secret Service, and run/ with the proxy's CA goes below.
    remove_unused_secrets(box.name, set())
    shutil.rmtree(box.run, ignore_errors=True)
    ok(
        f"box {box.name} removed: units, containers, home and sidecar volumes, "
        "image, run/"
        + ("; host key deleted" if delete_key else "; host key kept")
        + ("; repositories deleted" if delete_repos else "; repositories kept")
    )
    if not delete_repos:
        info(
            f"The repositories stay in the volume {repos}: a new box named "
            f"{box.name} takes them over; to delete them: podman volume rm {repos}"
        )
    if interactive() and confirm(
        f"Also delete {box.dir} (box.toml, repos.toml, gitconfig, sandbox/, sidecars/)?"
    ):
        try:
            shutil.rmtree(box.dir)
        except OSError as e:
            # Files root created in the container belong to a subuid.
            raise Fail(
                f"could not delete everything in {box.dir} ({e}); "
                f"the rest: podman unshare rm -rf {box.dir}"
            ) from e
        ok(f"deleted {box.dir}")
        if not delete_key:
            info(
                f"The host key stays in the volume {hostkey_volume(box)}: a new box "
                f"named {box.name} takes it over; to delete it: "
                f"podman volume rm {hostkey_volume(box)}"
            )
    else:
        info(f"{box.dir} stays; {PROG} box up {box.dir} starts the box again.")
