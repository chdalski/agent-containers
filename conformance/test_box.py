"""A whole box on the release under test: a throwaway box from the minimal
template with gvisor = "<channel>", brought up by this checkout's CLI.
box up itself checks the init containers, gVisor, the gateway, keep-id and
the SSH login through the jump host; this test adds what a coding agent
does next: git over HTTPS through the gateway, the release in status, and
processes that outlive the SSH connection (tmux for plain ssh, nohup as
Orca starts its server; docs/findings.md, "SSH" and "Orca").

It needs the jump host (./agent-containers jump up) and runs only for a
release a channel names: box up installs nothing else. The box is removed
with its volumes and image at the end."""

import shutil
import subprocess
import time
import uuid

import pytest
from conftest import ROOT, sh

from cli.commands.box import _settings
from cli.commands.box._box import Box
from cli.common import BOX_USER
from cli.ssh import jump_options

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


def ssh_command(directory, *remote, tty=False):
    """ssh into the box through the jump host, as box up's login check
    does (its options and the box's run/known_hosts)."""
    box = Box(str(directory))
    published = sh("podman", "port", "agent-containers-jump", "22").stdout
    return [
        "ssh", "-tt" if tty else "-n",
        *jump_options(box.run / "known_hosts", published),
        f"{BOX_USER}@{box.hostname}", *remote,
    ]  # fmt: skip


def ticks(directory, *files):
    """The line count of each tick file in the sandbox."""
    counts = sh(*ssh_command(directory, "wc -l " + " ".join(files)), timeout=30)
    return [int(line.split()[0]) for line in counts.stdout.splitlines()[: len(files)]]


def test_processes_outlive_the_ssh_connection(box):
    """A coding agent goes on when the client disconnects: in tmux (plain
    ssh, VS Code) or under a server started with nohup (Orca's orcad). One
    login starts both, its client is killed hard, a new login finds both
    still counting."""
    directory, _, _ = box
    loop = "while :; do date +%s >> {}; sleep 1; done"
    files = ("/tmp/conformance-tmux", "/tmp/conformance-nohup")
    start = (
        f"nohup sh -c '{loop.format(files[1])}' >/dev/null 2>&1 & "
        f"exec tmux new-session -s conformance '{loop.format(files[0])}'"
    )
    client = subprocess.Popen(
        ssh_command(directory, start, tty=True),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        ready = " && ".join(f"test -s {f}" for f in files)
        for _ in range(30):
            if (
                sh(*ssh_command(directory, ready), check=False, timeout=30).returncode
                == 0
            ):
                break
            time.sleep(1)
        else:
            pytest.fail("the login did not start tmux and the nohup loop")
    finally:
        client.kill()
        client.wait()
    time.sleep(2)
    session = sh(
        *ssh_command(directory, "tmux has-session -t conformance"), check=False
    )
    assert session.returncode == 0, "the tmux session ended with the SSH connection"
    before = ticks(directory, *files)
    time.sleep(3)
    after = ticks(directory, *files)
    for name, a, b in zip(("tmux", "nohup"), before, after, strict=True):
        assert b > a, f"the {name} loop stopped with the SSH connection ({a} -> {b})"
