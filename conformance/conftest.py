"""What agent-containers needs from gVisor and rootless Podman, tested with
real containers: the acceptance test for a gVisor release.

    mise run conformance                          # the pinned release
    mise run conformance -- --release candidate   # the candidate
    mise run conformance -- --release 20261207.4  # any release
    mise run conformance -- --runsc ~/src/gvisor/bin/runsc  # an own build

A channel's release (platform/gvisor.toml) is installed into
bin/gvisor/<release>/ like box up does, against the sums there, and the
whole-box test (test_box.py) runs a throwaway box on that channel. Any
other release is downloaded into bin/conformance/<release>/ and checked
against the SHA-512 gVisor's server publishes; the whole-box test needs it
as the candidate first. Running boxes are not touched.

Everything this suite creates is named agent-containers-conformance-… and
removed by name at the end; it never prunes.
"""

import dataclasses
import os
import platform
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cli.commands.box import _gvisor

PREFIX = "agent-containers-conformance"
IMAGE = "localhost/agent-containers-base:ubuntu-26.04"
OTHER_RELEASES = _gvisor.BIN / "conformance"


@dataclasses.dataclass
class Target:
    """What is under test: a runsc, its release (None for an own build)
    and the channel that names it (None if none does)."""

    runsc: Path
    release: str | None
    channel: str | None


TARGET_KEY = pytest.StashKey[Target]()


def pytest_addoption(parser):
    group = parser.getgroup("conformance")
    group.addoption(
        "--release",
        help="a channel of platform/gvisor.toml (pinned, candidate) or a "
        "release, e.g. 20261207.4 (default: pinned)",
    )
    group.addoption(
        "--runsc",
        help="a runsc binary to test instead of a release (gvisor-bin/ next to it)",
    )


def pytest_report_header(config):
    target = config.stash.get(TARGET_KEY, None)
    if target is None:
        return []
    where = f"channel {target.channel}" if target.channel else "no channel"
    return [f"runsc: {target.runsc} ({version(target.runsc)}; {where})"]


def version(runsc: Path) -> str:
    out = subprocess.run(
        [str(runsc), "--version"], capture_output=True, text=True, check=False
    ).stdout
    return out.splitlines()[0] if out else "unknown version"


def server_sha512(release: str) -> str:
    url = _gvisor.URL.format(release=release, arch=platform.machine()) + ".sha512"
    with urllib.request.urlopen(url) as response:
        return response.read().decode().split()[0]


def resolve(config) -> Target:
    if config.getoption("runsc"):
        runsc = Path(config.getoption("runsc")).expanduser().resolve()
        if not os.access(runsc, os.X_OK):
            raise pytest.UsageError(f"--runsc: {runsc} is not an executable")
        return Target(runsc, None, None)
    wanted = config.getoption("release") or "pinned"
    channels = _gvisor.channels()
    if wanted in _gvisor.CHANNELS:
        channel = wanted
    else:
        # A release a channel names is that channel's, with its sums.
        named = [c for c, r in channels.items() if r == wanted]
        channel = named[0] if named else None
    if channel is not None:
        release, sha512 = _gvisor.channel(channel)
        return Target(_gvisor.install(release, sha512), release, channel)
    target = OTHER_RELEASES / wanted
    if not (target / "runsc").exists():
        OTHER_RELEASES.mkdir(parents=True, exist_ok=True)
        _gvisor.fetch(wanted, server_sha512(wanted), target, source="gVisor's server")
    return Target(target / "runsc", wanted, None)


def pytest_configure(config):
    # Only when this suite runs, not for --help or collection elsewhere.
    if config.option.help or config.option.collectonly:
        return
    config.stash[TARGET_KEY] = resolve(config)


@pytest.fixture(scope="session")
def target(pytestconfig) -> Target:
    return pytestconfig.stash[TARGET_KEY]


@pytest.fixture(scope="session")
def runsc(target) -> Path:
    return target.runsc


@pytest.fixture(scope="session")
def runtimes(runsc, tmp_path_factory) -> dict[str, Path]:
    """The wrappers Podman calls: "box" exactly as a box's run/runsc-rootless
    (the platform's flags), "plain" without them, for what upstream still
    has to fix."""
    directory = tmp_path_factory.mktemp("runtimes")
    wrappers = {}
    for name, flags in (("box", _gvisor.FLAGS), ("plain", ())):
        path = directory / f"runsc-{name}"
        path.write_text(_gvisor.wrapper(runsc, flags))
        path.chmod(0o755)
        wrappers[name] = path
    return wrappers


def sh(*args, check=True, timeout=120, input=None) -> subprocess.CompletedProcess:
    result = subprocess.run(
        [str(a) for a in args],
        capture_output=True,
        text=True,
        timeout=timeout,
        input=input,
        check=False,
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"{' '.join(map(str, args))} exited {result.returncode}:\n"
            f"{result.stdout}{result.stderr}"
        )
    return result


class Podman:
    """podman with every created resource named PREFIX-… and remembered, so
    the session removes exactly those."""

    def __init__(self, runtimes: dict[str, Path]):
        self.runtimes = runtimes
        self.containers: list[str] = []
        self.volumes: list[str] = []
        self.networks: list[str] = []

    def name(self, what: str) -> str:
        return f"{PREFIX}-{what}-{uuid.uuid4().hex[:6]}"

    def volume(self) -> str:
        name = self.name("vol")
        self.volumes.append(name)
        return name

    def network(self, *options: str) -> str:
        name = self.name("net")
        sh("podman", "network", "create", *options, name)
        self.networks.append(name)
        return name

    def sandbox(
        self, *options: str, runtime="box", command=(), detach=True, check=True
    ):
        """A container like the sandbox: gVisor, no SELinux label, keep-id
        to uid 1000, started as root, the base image's entrypoint (sshd)
        unless command is given. Returns its name, or the run result with
        detach=False."""
        name = self.name("sandbox")
        self.containers.append(name)
        args = [
            "podman", "run", "--name", name,
            "--runtime", self.runtimes[runtime],
            "--security-opt", "label=disable",
            "--userns", "keep-id:uid=1000,gid=1000", "--user", "0",
            *options,
        ]  # fmt: skip
        if command:
            args += ["--entrypoint", command[0]]
        args += ["-d"] if detach else ["--rm"]
        args += [IMAGE, *command[1:]]
        result = sh(*args, check=check)
        return name if detach else result

    def sidecar(self, *options: str) -> str:
        """A crun container with sshd, like a sidecar or the jump host."""
        name = self.name("sidecar")
        self.containers.append(name)
        sh(
            "podman", "run", "-d", "--name", name, "--runtime", "crun",
            "--security-opt", "label=disable", "-v", f"{self.volume()}:/etc/ssh/hostkeys",
            *options, IMAGE,
        )  # fmt: skip
        return name

    def exec(self, container: str, *command: str, user="0", check=True, input=None):
        args = ["podman", "exec", "--user", user]
        if input is not None:
            args.append("-i")
        return sh(*args, container, *command, check=check, input=input)

    def cleanup(self):
        if self.containers:
            sh("podman", "rm", "-f", "-t", "0", *self.containers, check=False)
        if self.volumes:
            sh("podman", "volume", "rm", "-f", *self.volumes, check=False)
        if self.networks:
            sh("podman", "network", "rm", "-f", *self.networks, check=False)


@pytest.fixture(scope="session")
def podman(runtimes):
    if sh("podman", "image", "exists", IMAGE, check=False).returncode != 0:
        pytest.exit(
            f"{IMAGE} is missing: build it with ./agent-containers box up <box>",
            returncode=2,
        )
    p = Podman(runtimes)
    yield p
    p.cleanup()


@pytest.fixture(scope="module")
def sandbox(podman):
    """One running sandbox for the tests that only look into it."""
    name = podman.sandbox("-v", f"{podman.volume()}:/etc/ssh/hostkeys")
    wait_for(lambda: sshd_listens(podman, name), "sshd in the sandbox")
    return name


def wait_for(condition, what: str, timeout: float = 60, interval: float = 0.5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(interval)
    raise AssertionError(f"{what}: not within {timeout:.0f} s")


def sshd_listens(podman: Podman, container: str) -> bool:
    return (
        podman.exec(
            container,
            "bash",
            "-c",
            "grep -q ':0016 .* 0A ' /proc/net/tcp*",
            check=False,
        ).returncode
        == 0
    )


def banner(podman: Podman, container: str, host: str, port: int = 22) -> str:
    """The first bytes host:port sends, read from inside container."""
    script = f"timeout 5 bash -c 'exec 3<>/dev/tcp/{host}/{port}; head -c 7 <&3'"
    return podman.exec(container, "bash", "-c", script, check=False).stdout
