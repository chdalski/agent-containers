"""agent-containers jump remove."""

import shutil

from ...common import (
    Fail,
    confirm,
    host_env,
    info,
    interactive,
    ok,
    succeeds,
)
from ._jump import (
    ENV_FILE,
    HOSTKEYS,
    IMAGE,
    RUN,
    stop,
)


def remove(args) -> None:
    delete_key = args.hostkey
    if not args.yes:
        if not interactive():
            raise Fail(
                "jump remove deletes data; run it in a terminal or pass --yes", 2
            )
        if not confirm("Remove the jump host: container, image and run/?"):
            info("Nothing removed.")
            return
        # A new jump host key means a new fingerprint for every client of
        # every box on this host.
        if not delete_key:
            delete_key = confirm(
                "Also delete its SSH host key? Every client will see a new fingerprint."
            )
    stop()
    if delete_key:
        succeeds(["podman", "volume", "rm", HOSTKEYS], env=host_env())
    succeeds(["podman", "rmi", IMAGE], env=host_env())
    shutil.rmtree(RUN, ignore_errors=True)
    ok(
        "jump host removed: units, container, image, run/"
        + (f"; host key deleted ({HOSTKEYS})" if delete_key else "; host key kept")
    )
    # Boxes still attached keep the network; it goes with the last of them.
    if succeeds(
        ["podman", "network", "rm", "agent-containers-ssh-access"], env=host_env()
    ):
        ok("network agent-containers-ssh-access removed")
    else:
        info("network agent-containers-ssh-access stays: boxes still use it.")
    info(f"{ENV_FILE} stays with your settings.")
