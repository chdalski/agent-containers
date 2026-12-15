"""The sandbox as a Quadlet unit, the way a box runs it: GlobalArgs= picks
the runtime, Notify=healthy waits for the health check (docs/findings.md,
"A box as Quadlet units"). The unit carries the gVisor-related lines of
platform/box/sandbox.container; the whole box is `box up`'s test.

It writes one unit into ~/.config/containers/systemd/ and removes it."""

import shutil
from pathlib import Path

import pytest
from conftest import IMAGE, PREFIX, sh

UNIT_DIR = Path.home() / ".config/containers/systemd" / PREFIX
SERVICE = f"{PREFIX}-sandbox.service"

UNIT = """\
[Unit]
Description=agent-containers conformance: a sandbox under test

[Container]
Image={image}
Pull=never
ContainerName={prefix}-unit-sandbox
GlobalArgs=--runtime={runtime}
SecurityLabelDisable=true
UserNS=keep-id:uid=1000,gid=1000
User=0
Volume={prefix}-unit-hostkeys:/etc/ssh/hostkeys
HealthCmd=/usr/local/bin/agent-containers-healthcheck
HealthInterval=30s
HealthStartupCmd=/usr/local/bin/agent-containers-healthcheck
HealthStartupInterval=2s
HealthStartupTimeout=10s
HealthStartupSuccess=1
HealthTimeout=20s
HealthRetries=5
HealthOnFailure=kill
Notify=healthy

[Service]
Restart=no
TimeoutStartSec=120
"""


def systemctl(*args, check=True):
    return sh("systemctl", "--user", *args, check=check, timeout=180)


@pytest.fixture
def unit(podman, runtimes):
    if systemctl("is-system-running", check=False).stdout.strip() == "offline":
        pytest.skip("no systemd user instance")
    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    (UNIT_DIR / f"{PREFIX}-sandbox.container").write_text(
        UNIT.format(image=IMAGE, prefix=PREFIX, runtime=runtimes["box"])
    )
    systemctl("daemon-reload")
    yield SERVICE
    systemctl("stop", SERVICE, check=False)
    shutil.rmtree(UNIT_DIR)
    systemctl("daemon-reload")
    sh("podman", "volume", "rm", "-f", f"{PREFIX}-unit-hostkeys", check=False)


def test_the_unit_starts_healthy_under_gvisor(podman, unit):
    # start returns once Notify=healthy saw the first passing check.
    systemctl("start", unit)
    assert systemctl("is-active", unit).stdout.strip() == "active"
    container = f"{PREFIX}-unit-sandbox"
    assert "gVisor" in podman.exec(container, "dmesg").stdout
