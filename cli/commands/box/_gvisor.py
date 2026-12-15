"""gVisor (runsc): the releases in platform/gvisor.toml, installed into
bin/gvisor/<release>/.

Two channels: "pinned", the release every box runs, and "candidate", an
optional next release under test, which a box takes with gvisor =
"candidate" in its box.toml. Both are checked against sums in this
repository: a download checked only against sums from the same server
catches a broken download, not a forged one.

Each release has its own directory and is never replaced in place: a box
switches at its next box up, which writes its run/runsc-rootless to the
release of its channel; the sandbox takes it at its next start. box up
then removes the releases that neither a channel nor a box's units use.
"""

import hashlib
import platform
import re
import shutil
import subprocess
import tempfile
import tomllib
import urllib.request
from pathlib import Path

from ... import quadlet
from ...common import REPO_DIR, Fail, info, run

BIN = REPO_DIR / "bin"
STORE = BIN / "gvisor"
PIN = REPO_DIR / "platform" / "gvisor.toml"
URL = "https://storage.googleapis.com/gvisor/releases/release/{release}/{arch}/gvisor.tar.zstd"
# What the archive holds; runsc looks for gvisor-bin/ next to itself. Boxes
# from before the channels have these directly in bin/.
PARTS = ("runsc", "containerd-shim-runsc-v1", "gvisor-bin")
CHANNELS = ("pinned", "candidate")
# The runsc a runtime wrapper calls, and the wrapper a unit names.
WRAPPER_RUNSC = re.compile(r'^exec "([^"]+)"', re.MULTILINE)
UNIT_RUNTIME = re.compile(r"^GlobalArgs=--runtime=(\S+)", re.MULTILINE)


def _sha512(table: dict, arch: str, where: str) -> str:
    if arch not in table:
        raise Fail(
            f"gVisor: no {where} release for {arch} in {PIN} "
            f"(there are: {', '.join(table) or 'none'})"
        )
    return table[arch]


def channels() -> dict[str, str]:
    """Channel -> release: always "pinned", "candidate" while there is one."""
    pin = tomllib.loads(PIN.read_text())
    found = {"pinned": pin["release"]}
    if "candidate" in pin:
        found["candidate"] = pin["candidate"]["release"]
    return found


def channel(name: str = "pinned", arch: str | None = None) -> tuple[str, str]:
    """(release, sha512) of a channel for this host's architecture. Without
    a candidate in gvisor.toml, "candidate" is the pinned release."""
    if name not in CHANNELS:
        raise Fail(f"gVisor: no channel '{name}' (there are: {', '.join(CHANNELS)})")
    arch = arch or platform.machine()
    pin = tomllib.loads(PIN.read_text())
    if name == "candidate" and "candidate" in pin:
        candidate = pin["candidate"]
        return candidate["release"], _sha512(
            candidate.get("sha512", {}), arch, "candidate"
        )
    return pin["release"], _sha512(pin["sha512"], arch, "pinned")


def pinned(arch: str | None = None) -> tuple[str, str]:
    """(release, sha512) of the pinned release."""
    return channel("pinned", arch)


def runsc(release: str) -> Path:
    return STORE / release / "runsc"


def installed() -> list[str]:
    """The releases in bin/gvisor/, oldest first."""
    if not STORE.is_dir():
        return []
    return sorted(
        d.name
        for d in STORE.iterdir()
        if not d.name.startswith(".") and (d / "runsc").exists()
    )


def version(path: Path) -> str | None:
    """The release a runsc reports, e.g. 20261123.1, or None."""
    if not path.exists():
        return None
    result = subprocess.run(
        [str(path), "--version"], capture_output=True, text=True, check=False
    )
    first = result.stdout.splitlines()[0] if result.stdout else ""
    return first.rsplit("release-", 1)[1] if "release-" in first else None


def wrapper_runsc(wrapper: Path) -> Path | None:
    """The runsc a runtime wrapper calls; None without the wrapper."""
    try:
        match = WRAPPER_RUNSC.search(wrapper.read_text())
    except OSError:
        return None
    return Path(match.group(1)) if match else None


def release_of(path: Path | None) -> str | None:
    """The release of a runsc in bin/gvisor/<release>/; for one from before
    the channels (bin/runsc) the release it reports."""
    if path is None:
        return None
    if path.parent.parent == STORE:
        return path.parent.name
    return version(path)


def in_use() -> set[Path]:
    """The runsc binaries the installed units start, through the runtime
    wrappers they name (sandboxes and init containers of every box)."""
    used = set()
    if not quadlet.ROOT.is_dir():
        return used
    for unit in quadlet.ROOT.rglob("*.container"):
        for wrapper in UNIT_RUNTIME.findall(unit.read_text()):
            path = wrapper_runsc(Path(wrapper))
            if path is not None:
                used.add(path)
    return used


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


def install(release: str, sha512: str) -> Path:
    """Installs release into bin/gvisor/<release>/ unless it is there;
    returns its runsc. The directory appears in one rename, so a box never
    sees half a release."""
    target = runsc(release)
    if target.exists():
        return target
    STORE.mkdir(parents=True, exist_ok=True)
    info(f"Installing gVisor release {release} into {target.parent}")
    with tempfile.TemporaryDirectory(dir=STORE, prefix=f".{release}-") as tmp:
        unpacked = Path(tmp) / "unpacked"
        fetch(release, sha512, unpacked)
        unpacked.rename(target.parent)
    return target


def remove_unused() -> list[str]:
    """Removes the releases that no channel names and no installed unit
    uses, and bin/runsc from before the channels once no unit uses it;
    returns what it removed. A running sandbox keeps the files it opened."""
    keep = {runsc(release) for release in channels().values()} | in_use()
    removed = []
    for release in installed():
        if runsc(release) not in keep:
            shutil.rmtree(STORE / release)
            removed.append(release)
    legacy = BIN / "runsc"
    if legacy.exists() and legacy not in keep:
        for part in PARTS:
            path = BIN / part
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
        removed.append(str(legacy))
    return removed
