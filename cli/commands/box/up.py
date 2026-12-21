"""agent-containers box up."""

from ... import quadlet
from ...common import info, warn
from ...ssh import write_authorized_keys
from . import _gvisor
from ._box import (
    Box,
    build_images,
    check_dir,
    check_gateway,
    check_hostname,
    check_init,
    check_keep_id,
    check_runtime,
    check_ssh_access,
    prepare_workspace,
    pull_sidecar_images,
    report_autostart,
    take_identity,
    test_login,
    write_runtime_wrapper,
)
from ._egress import check_forward_agent, remove_unused_secrets


def install_gvisor(box: Box):
    """The release of the box's channel, installed; returns its runsc."""
    release, sha512 = _gvisor.channel(box.gvisor)
    if box.gvisor == "candidate":
        if "candidate" in _gvisor.channels():
            info(f"box {box.name}: gVisor candidate {release} (gvisor in box.toml)")
        else:
            warn(
                f'box {box.name}: gvisor = "candidate", but {_gvisor.PIN} names '
                f"no candidate; the box runs the pinned release {release}"
            )
    return _gvisor.install(release, sha512)


def up(args) -> None:
    quadlet.check_systemd()
    box = Box(args.box_dir)
    check_dir(box.dir)
    box = take_identity(box)
    check_hostname(box.name, box.hostname)
    box.migrate()
    runsc = install_gvisor(box)
    box.run.mkdir(exist_ok=True)
    write_runtime_wrapper(box, runsc)
    write_authorized_keys(box.run / "authorized_keys")
    prepare_workspace(box)
    box.gateway.prepare()
    if box.egress:
        box.egress.prepare()
        check_forward_agent(box.hostname)
    if box.ssh_proxy:
        box.ssh_proxy.prepare()
    build_images(box)
    if box.ssh_proxy:
        box.ssh_proxy.write_host_key()
    pull_sidecar_images(box)
    check_ssh_access()
    on = box.autostart
    quadlet.install_plain(f"{quadlet.PREFIX}{box.name}-", box.plain_units())
    quadlet.install(box.unit_dir, box.units(on))
    quadlet.restart(box.services())
    # After the units: they name the wrappers that keep a release.
    for removed in _gvisor.remove_unused():
        info(f"Removed gVisor {removed}: no channel and no box uses it")
    remove_unused_secrets(box.name, box.secrets())
    check_init(box)
    check_runtime(box)
    check_gateway(box)
    check_keep_id(box)
    test_login(box)
    report_autostart(box, on)
