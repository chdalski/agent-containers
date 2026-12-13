"""agent-containers box up."""

from ... import quadlet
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
    check_name_free,
    check_runtime,
    check_ssh_access,
    prepare_workspace,
    pull_sidecar_images,
    report_autostart,
    test_login,
    write_runtime_wrapper,
)
from ._egress import check_forward_agent, remove_unused_secrets


def up(args) -> None:
    quadlet.check_systemd()
    box = Box(args.box_dir)
    check_dir(box.dir)
    check_name_free(box.name, box.dir)
    check_hostname(box.name, box.hostname)
    box.migrate()
    _gvisor.install()
    box.run.mkdir(exist_ok=True)
    write_runtime_wrapper(box)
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
    quadlet.install(box.unit_dir, box.units(on))
    quadlet.restart(box.services())
    remove_unused_secrets(box.name, box.secrets())
    check_init(box)
    check_runtime(box)
    check_gateway(box)
    check_keep_id(box)
    test_login(box)
    report_autostart(box, on)
