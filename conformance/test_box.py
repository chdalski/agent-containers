"""A whole box on the release under test: a throwaway box from the minimal
template with gvisor = "<channel>", brought up by this checkout's CLI.
box up itself checks the init containers, gVisor, the gateway, keep-id and
the SSH login through the jump host; this test adds what a coding agent
does next: git over HTTPS through the gateway, and the release in status.

It needs the jump host (./agent-containers jump up) and runs only for a
release a channel names: box up installs nothing else. The box is removed
with its volumes and image at the end."""

import shutil
import uuid

import pytest
from conftest import ROOT, sh

from cli.commands.box import _settings

CLI = ROOT / "agent-containers"
# A public repository: git ls-remote needs no token and clones nothing.
PUBLIC_REPO = "https://github.com/google/gvisor.git"


def cli(*args, check=True, timeout=900):
    return sh(CLI, *args, check=check, timeout=timeout)


@pytest.fixture(scope="module")
def box(target, tmp_path_factory):
    if target.channel is None:
        pytest.skip(
            "a whole box runs only a channel's release: put this release into "
            "platform/gvisor.toml as [candidate], then --release candidate"
        )
    if not sh("podman", "port", "agent-containers-jump", "22", check=False).stdout:
        pytest.fail("the jump host does not run: ./agent-containers jump up")
    name = f"conformance-{uuid.uuid4().hex[:6]}"
    directory = tmp_path_factory.mktemp("box") / name
    cli("box", "new", directory)
    toml = directory / _settings.FILE
    toml.write_text(_settings.set_key(toml.read_text(), "gvisor", target.channel))
    try:
        up = cli("box", "up", directory, check=False)
        yield directory, name, up
    finally:
        cli("box", "remove", "--yes", "--hostkey", "--repos", directory, check=False)
        shutil.rmtree(directory, ignore_errors=True)


def test_box_up_passes_its_own_checks(box, target):
    _, _, up = box
    output = up.stdout + up.stderr
    assert up.returncode == 0, output
    assert f"release {target.release} ({target.channel})" in output
    assert "SSH login through the jump host works" in output


def test_git_over_https_through_the_gateway(box):
    _, name, _ = box
    result = sh(
        "podman", "exec", "--user", "box-user", f"agent-containers-{name}-sandbox",
        "git", "ls-remote", "--heads", PUBLIC_REPO, "master",
        timeout=60,
    )  # fmt: skip
    assert "refs/heads/master" in result.stdout


def test_status_shows_the_release(box, target):
    directory, _, _ = box
    status = cli("box", "status", directory).stdout
    assert f"gvisor     {target.release} ({target.channel})" in status
