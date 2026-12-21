"""agent-containers update: every image of this host built anew with the
current packages, without restarting anything.

Builds use the cache, so a box image keeps the packages of its first build
until a layer changes. This command builds without it: each base once
(pulling a newer upstream image, running its apt-get upgrade), then every
box's sandbox image, the gateway's and the jump host's, and pulls the
sidecars' images. Running containers keep their image; each switches at
its next start (box up, a login with autostart, a restart by its health
check). gVisor is not part of it: platform/gvisor.toml pins it.

A command without subcommands: this package holds the command itself.
"""

import subprocess

from ...common import (
    PROG,
    Fail,
    build_image,
    host_env,
    image_inspect,
    info,
    ok,
    run,
    warn,
)
from ..box import _box, _egress, _gateway, _ssh_proxy
from ..jump import _jump as jump_host


def _boxes() -> list:
    boxes = []
    for name, directory in _box.discover().items():
        if directory is None:
            warn(f"box {name}: units without a known box directory; skipped")
            continue
        try:
            boxes.append(_box.Box(str(directory)))
        except Fail as e:
            warn(f"box {name}: {e}; skipped")
    return boxes


def _running_images() -> dict:
    """Container name -> (image name, image ID) of every running container."""
    lines = subprocess.run(
        ["podman", "ps", "--format", "{{.Names}}\t{{.Image}}\t{{.ImageID}}"],
        env=host_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    ).stdout.splitlines()
    return {
        name: (image, image_id)
        for name, image, image_id in (line.split("\t") for line in lines if line)
    }


def outdated(names: list, running: dict) -> list:
    """The containers of names that run another image than their image name
    stands for now."""
    found = []
    for name in names:
        if name not in running:
            continue
        image, image_id = running[name]
        current = image_inspect(image, ".Id")
        if current and not (
            current.startswith(image_id) or image_id.startswith(current)
        ):
            found.append(name)
    return found


def update(_args) -> None:
    boxes = _boxes()
    failed = []

    def step(what: str, action, *args, **kwargs) -> None:
        try:
            action(*args, **kwargs)
        except Fail as e:
            failed.append(what)
            warn(f"{what}: {e}")

    bases = {}
    for box in boxes:
        try:
            for tag, arguments in _box.bases(box):
                bases.setdefault(tag, arguments)
        except Fail as e:
            failed.append(f"box {box.name}")
            warn(f"box {box.name}: {e}")
    sidecar_images = sorted({i for box in boxes for i in _box.sidecar_images(box)})
    jump_exists = bool(image_inspect(jump_host.IMAGE, ".Id"))
    # Removal order: images before the images they build on.
    names = [box.image for box in boxes] + [_gateway.IMAGE]
    # The SSH proxy's image: when a box has one, or it was built before.
    ssh_proxy = any(box.ssh_proxy for box in boxes) or bool(
        image_inspect(_ssh_proxy.IMAGE, ".Id")
    )
    names += [_ssh_proxy.IMAGE] if ssh_proxy else []
    # The egress proxy's likewise.
    egress_proxy = any(box.egress for box in boxes) or bool(
        image_inspect(_egress.IMAGE, ".Id")
    )
    names += [_egress.IMAGE] if egress_proxy else []
    names += [jump_host.IMAGE] if jump_exists else []
    names += sidecar_images + list(bases)
    before = {name: image_inspect(name, ".Id") for name in names}

    for tag, arguments in bases.items():
        step(tag, _box.build_base, tag, arguments, fresh=True)
    for box in boxes:
        step(f"box {box.name}", _box.build_sandbox, box, fresh=True)
    if boxes:
        step("gateway", _box.build_gateway, fresh=True)
    if ssh_proxy:
        step("SSH proxy", _box.build_ssh_proxy, fresh=True)
    if egress_proxy:
        step("egress proxy", _box.build_egress_proxy, fresh=True)
    if jump_exists:
        step(
            "jump host",
            build_image,
            jump_host.IMAGE,
            jump_host.DIR,
            fresh=True,
            pull=True,
        )
    for image in sidecar_images:
        info(f"Pulling {image}")
        step(image, run, ["podman", "pull", "-q", image], env=host_env(), quiet=True)

    # Old images that nothing uses any more; one a running container uses
    # stays (podman refuses), and `podman image prune` takes it later.
    for name, old in before.items():
        if old and old != image_inspect(name, ".Id"):
            subprocess.run(
                ["podman", "rmi", old],
                env=host_env(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )

    running = _running_images()
    for box in boxes:
        old = outdated(_box.containers(box), running)
        if old:
            parts = ", ".join(
                n.removeprefix(f"agent-containers-{box.name}-") for n in old
            )
            info(
                f"box {box.name}: {parts} run the previous images until their next "
                f"start; to switch now: {PROG} box up {box.dir}"
            )
    if outdated([jump_host.CONTAINER], running):
        info(f"jump host: runs the previous image; to switch now: {PROG} jump up")
    if failed:
        raise Fail(f"update incomplete: {', '.join(failed)}")
    boxes_text = "1 box" if len(boxes) == 1 else f"{len(boxes)} boxes"
    ok(f"images of {boxes_text}, the gateway and the jump host are current")


def register(commands) -> None:
    p = commands.add_parser(
        "update",
        help="build every image anew with current packages (restarts nothing)",
        description=__doc__.split("\n\n")[0],
    )
    p.set_defaults(func=update)
