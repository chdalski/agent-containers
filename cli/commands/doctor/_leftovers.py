"""Leftovers: volumes, images and build containers no known box uses."""

from ... import quadlet
from ..box import _box, _gateway, _identity, _ssh_proxy
from ..jump import _jump as jump_host
from ._report import NOTE, OK, WARN, Report, names

# The test GitLab's volumes (testenv/gitlab/): no box's, and kept on
# purpose between tests.
TESTENV = f"{quadlet.PREFIX}testenv-"


def check_leftovers(report: Report, boxes: list, others: list) -> None:
    """Volumes and images with the prefix that no known box uses. Boxes
    after down are known through the host's records (box up writes them)
    and [boxes] dir. `others` are boxes with units but no usable
    directory: their volumes are not reported, as their names cannot be
    read from their units; those of their recorded box ID neither."""
    report.section("Leftovers")
    known_volumes = {jump_host.HOSTKEYS}
    # The gateway's and the SSH proxy's images are shared by the boxes,
    # like the bases.
    known_images = {jump_host.IMAGE, _gateway.IMAGE, _ssh_proxy.IMAGE}
    for box in boxes:
        if box.id is not None:
            known_volumes.update(
                _box.volumes(box) + [_box.hostkey_volume(box), _box.repos_volume(box)]
            )
        known_images.add(box.image)
    prefixes = tuple(
        [f"{quadlet.PREFIX}{name}-" for name in others]
        + [f"{quadlet.PREFIX}{r.id}-" for r in _identity.records() if r.name in others]
    )
    volumes = [
        v
        for v in names(["podman", "volume", "ls", "--format", "{{.Name}}"])
        if v.startswith(quadlet.PREFIX)
        and v not in known_volumes
        and not v.startswith(TESTENV)
        and not (prefixes and v.startswith(prefixes))
    ]
    images = [
        i.removesuffix(":latest")
        for i in names(["podman", "images", "--format", "{{.Repository}}:{{.Tag}}"])
        if i.startswith(f"localhost/{quadlet.PREFIX}")
        and not i.startswith("localhost/agent-containers-base:")
        and i.removesuffix(":latest") not in known_images
    ]
    dangling = names(["podman", "images", "--filter", "dangling=true", "--quiet"])
    external = [
        line
        for line in names(
            ["podman", "ps", "--all", "--external", "--format", "{{.Status}}"]
        )
        if line.lower().startswith("storage")
    ]
    if volumes:
        report.line(
            WARN,
            f"volumes of no known box: {', '.join(volumes)}",
            "volumes are named by the box ID in .box-id of their box directory; "
            "if that box is gone: podman volume rm NAME (deletes its data)",
        )
    if images:
        report.line(
            WARN, f"images of no known box: {', '.join(images)}", "podman rmi NAME"
        )
    if dangling:
        report.line(
            NOTE,
            f"{len(dangling)} untagged images from earlier builds",
            "podman image prune (removes only untagged images)",
        )
    if external:
        report.line(
            NOTE,
            f"{len(external)} leftover build containers",
            "list: podman ps --all --external; remove one: podman rm -f ID",
        )
    if not (volumes or images or dangling or external):
        report.line(OK, "none")
