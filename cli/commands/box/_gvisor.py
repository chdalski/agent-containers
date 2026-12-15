"""gVisor (runsc): the release in platform/gvisor.toml, installed into bin/.

A fixed release, checked against sums in this repository: a download
checked only against sums from the same server catches a broken download,
not a forged one. A different installed release is replaced at the next
box up; running sandboxes keep theirs until their next start.
"""

import hashlib
import platform
import shutil
import subprocess
import tempfile
import tomllib
import urllib.request
from pathlib import Path

from ...common import REPO_DIR, Fail, info, run

BIN = REPO_DIR / "bin"
PIN = REPO_DIR / "platform" / "gvisor.toml"
URL = "https://storage.googleapis.com/gvisor/releases/release/{release}/{arch}/gvisor.tar.zstd"
# What the archive holds; runsc looks for gvisor-bin/ next to itself.
PARTS = ("runsc", "containerd-shim-runsc-v1", "gvisor-bin")


def pinned(arch: str | None = None) -> tuple[str, str]:
    """(release, sha512) for this host's architecture."""
    arch = arch or platform.machine()
    pin = tomllib.loads(PIN.read_text())
    release, sums = pin["release"], pin["sha512"]
    if arch not in sums:
        raise Fail(
            f"gVisor: no release for {arch} in {PIN} (there are: {', '.join(sums)})"
        )
    return release, sums[arch]


def installed() -> str | None:
    """The release in bin/, e.g. 20261123.1, or None."""
    runsc = BIN / "runsc"
    if not runsc.exists():
        return None
    result = subprocess.run(
        [str(runsc), "--version"], capture_output=True, text=True, check=False
    )
    first = result.stdout.splitlines()[0] if result.stdout else ""
    return first.rsplit("release-", 1)[1] if "release-" in first else None


def download(url: str, target: Path) -> None:
    with urllib.request.urlopen(url) as response, target.open("wb") as f:
        shutil.copyfileobj(response, f)


# Rootless, runsc cannot create cgroups: without --ignore-cgroups the start
# fails ("systemd error: Access denied"). Limits for the sandbox would have
# to come from systemd outside gVisor; see docs/findings.md, "Resource
# limits".
FLAGS = ("--ignore-cgroups",)


def wrapper(runsc: Path, flags: tuple[str, ...] = FLAGS) -> str:
    """The runtime wrapper Podman calls: runsc with the platform's flags.
    The conformance suite builds its wrappers with this too."""
    command = " ".join([f'"{runsc}"', *flags, '"$@"'])
    return f"#!/bin/sh\nexec {command}\n"


def fetch(release: str, sha512: str, target: Path, source: str = "") -> None:
    """Download release for this host's architecture, check it against
    sha512 and unpack it into target, a new directory. source names where
    the sum came from, for the error."""
    target.mkdir(parents=True)
    archive = target.parent / f".{target.name}.tar.zstd"
    try:
        download(URL.format(release=release, arch=platform.machine()), archive)
        digest = hashlib.sha512(archive.read_bytes()).hexdigest()
        if digest != sha512:
            raise Fail(
                f"gVisor {release}: the download's SHA-512 is not the one in "
                f"{source or PIN}; nothing was installed"
            )
        run(["tar", "--zstd", "-xf", str(archive)], cwd=target)
    finally:
        archive.unlink(missing_ok=True)


def install() -> None:
    release, sha512 = pinned()
    if installed() == release:
        return
    BIN.mkdir(exist_ok=True)
    info(f"Installing gVisor release {release} into {BIN}")
    with tempfile.TemporaryDirectory(dir=BIN, prefix=".gvisor-") as tmp:
        work = Path(tmp)
        unpacked = work / "unpacked"
        fetch(release, sha512, unpacked)
        # rename() replaces a file in one step; a running sandbox keeps the
        # file it opened. A directory cannot be replaced that way: move the
        # old one aside first.
        for part in PARTS:
            old = BIN / part
            if old.is_dir():
                old.rename(work / f"old-{part}")
            (unpacked / part).rename(old)
