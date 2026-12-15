"""gVisor: the pinned release, checked against the sums in the repository."""

import hashlib
import platform
import subprocess

import pytest

from cli.commands.box import _gvisor
from cli.common import Fail


def fake_release(tmp_path, version):
    """An archive laid out like gVisor's, whose runsc reports version."""
    src = tmp_path / f"src-{version}"
    (src / "gvisor-bin").mkdir(parents=True)
    (src / "runsc").write_text(f"#!/bin/sh\necho 'runsc version release-{version}'\n")
    (src / "runsc").chmod(0o755)
    (src / "containerd-shim-runsc-v1").write_text("shim")
    (src / "gvisor-bin" / "gvisor_sentry").write_text(version)
    archive = tmp_path / f"gvisor-{version}.tar.zstd"
    subprocess.run(
        ["tar", "--zstd", "-cf", str(archive), "-C", str(src), "."], check=True
    )
    return archive


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """Points the module at a temporary bin/ and pin; returns pin(release,
    sha512) to write the pin and the list of downloaded URLs."""
    monkeypatch.setattr(_gvisor, "BIN", tmp_path / "bin")
    monkeypatch.setattr(_gvisor, "PIN", tmp_path / "gvisor.toml")
    archives = {}
    downloads = []

    def download(url, target):
        downloads.append(url)
        target.write_bytes(archives["current"].read_bytes())

    monkeypatch.setattr(_gvisor, "download", download)

    def pin(version, sha512=None):
        archives["current"] = fake_release(tmp_path, version)
        digest = sha512 or hashlib.sha512(archives["current"].read_bytes()).hexdigest()
        (tmp_path / "gvisor.toml").write_text(
            f'release = "{version}"\n[sha512]\n{platform.machine()} = "{digest}"\n'
        )

    return pin, downloads


def test_the_repository_pins_a_release_for_both_architectures():
    for arch in ("x86_64", "aarch64"):
        release, sha512 = _gvisor.pinned(arch)
        assert release and len(sha512) == 128


def test_an_unknown_architecture_fails():
    with pytest.raises(Fail, match="no release for riscv64"):
        _gvisor.pinned("riscv64")


def test_installs_the_pinned_release(setup):
    pin, downloads = setup
    pin("20260101.0")
    _gvisor.install()
    assert _gvisor.installed() == "20260101.0"
    assert "release/20260101.0/" in downloads[0]


def test_a_wrong_sum_installs_nothing(setup):
    pin, _ = setup
    pin("20260101.0", sha512="0" * 128)
    with pytest.raises(Fail, match="SHA-512"):
        _gvisor.install()
    assert _gvisor.installed() is None


def test_the_installed_release_is_not_downloaded_again(setup):
    pin, downloads = setup
    pin("20260101.0")
    _gvisor.install()
    _gvisor.install()
    assert len(downloads) == 1


def test_a_new_pin_replaces_the_old_release(setup):
    pin, _ = setup
    pin("20260101.0")
    _gvisor.install()
    pin("20260201.0")
    _gvisor.install()
    assert _gvisor.installed() == "20260201.0"
    sentry = _gvisor.BIN / "gvisor-bin" / "gvisor_sentry"
    assert sentry.read_text() == "20260201.0"
    assert [p.name for p in _gvisor.BIN.iterdir() if p.name.startswith(".")] == []


def test_the_wrapper_adds_the_platform_flags(tmp_path):
    script = _gvisor.wrapper(tmp_path / "runsc")
    assert script == f'#!/bin/sh\nexec "{tmp_path}/runsc" --ignore-cgroups "$@"\n'


def test_a_wrapper_without_flags(tmp_path):
    assert _gvisor.wrapper(tmp_path / "runsc", ()).endswith(
        f'exec "{tmp_path}/runsc" "$@"\n'
    )


def test_fetch_unpacks_into_a_new_directory(setup, tmp_path):
    pin, _ = setup
    pin("20260301.0")
    release, sha512 = _gvisor.pinned()
    target = tmp_path / "candidate"
    _gvisor.fetch(release, sha512, target)
    assert (target / "runsc").exists()
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".")) == []
