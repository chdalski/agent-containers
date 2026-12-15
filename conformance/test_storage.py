"""Mounts and owners as the sandbox uses them (docs/findings.md, "User
namespaces and bind mounts", "Volumes")."""

import os

from conftest import sh

BOX_USER = "1000"


def test_keep_id_gives_a_bind_mount_to_the_box_user(podman, tmp_path):
    # The box directory's files (authorized_keys, gitconfig) are bind mounts.
    shared = tmp_path / "shared"
    shared.mkdir()
    name = podman.sandbox("-v", f"{shared}:/mnt/shared", command=("sleep", "infinity"))
    owner = podman.exec(name, "stat", "-c", "%u", "/mnt/shared").stdout.strip()
    assert owner == BOX_USER
    podman.exec(name, "sh", "-c", "echo x > /mnt/shared/new", user=BOX_USER)
    assert (shared / "new").stat().st_uid == os.getuid()


def test_a_new_volume_takes_the_owner_from_the_image(podman):
    # /workspace/repos belongs to the box user in the base image; a new
    # volume copies that owner, although the sandbox starts as root.
    repos = podman.volume()
    name = podman.sandbox(
        "-v", f"{repos}:/workspace/repos", command=("sleep", "infinity")
    )
    owner = podman.exec(name, "stat", "-c", "%u", "/workspace/repos").stdout.strip()
    assert owner == BOX_USER
    podman.exec(name, "sh", "-c", "echo x > /workspace/repos/new", user=BOX_USER)
    # A write outside the mounts fails instead of vanishing with the container.
    outside = podman.exec(
        name, "sh", "-c", "echo x > /workspace/new", user=BOX_USER, check=False
    )
    assert outside.returncode != 0


def test_a_volume_keeps_its_content_for_the_next_container(podman):
    # The home and the repositories outlive the container, which is new at
    # every start; init-workspace (uid 1000) writes, the sandbox reads.
    repos = podman.volume()
    podman.sandbox(
        "-v", f"{repos}:/workspace/repos", "--user", BOX_USER,
        command=("sh", "-c", "echo kept > /workspace/repos/file"), detach=False,
    )  # fmt: skip
    name = podman.sandbox(
        "-v", f"{repos}:/workspace/repos", command=("sleep", "infinity")
    )
    assert podman.exec(name, "cat", "/workspace/repos/file").stdout == "kept\n"


def test_a_mount_inside_the_home_volume(podman, tmp_path):
    # Nested mounts: a bind mount and a second volume inside the home volume.
    home, inner = podman.volume(), podman.volume()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    name = podman.sandbox(
        "-v", f"{home}:/home/box-user",
        "-v", f"{workspace}:/home/box-user/workspace",
        "-v", f"{inner}:/home/box-user/inner",
        command=("sleep", "infinity"),
    )  # fmt: skip
    for path in ("/home/box-user/workspace/probe", "/home/box-user/probe"):
        podman.exec(name, "sh", "-c", f"echo x > {path}", user=BOX_USER)
    assert (workspace / "probe").exists()
    # The home volume keeps only the empty mount point.
    listing = sh(
        "podman", "run", "--rm", "--runtime", "crun", "-v", f"{home}:/h",
        "--entrypoint", "ls", "localhost/agent-containers-base:ubuntu-26.04",
        "-A", "/h/workspace",
    ).stdout  # fmt: skip
    assert listing == ""
