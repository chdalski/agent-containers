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
    """Points the module at a temporary bin/, pin and unit root; returns
    pin(release, sha512=None, candidate=None) to write gvisor.toml (with a
    candidate release if given) and the list of downloaded URLs."""
    monkeypatch.setattr(_gvisor, "BIN", tmp_path / "bin")
    monkeypatch.setattr(_gvisor, "STORE", tmp_path / "bin" / "gvisor")
    monkeypatch.setattr(_gvisor, "PIN", tmp_path / "gvisor.toml")
    monkeypatch.setattr(_gvisor.quadlet, "ROOT", tmp_path / "units")
    archives = {}
    downloads = []

    def download(url, target):
        downloads.append(url)
        release = url.split("/release/")[1].split("/")[0]
        target.write_bytes(archives[release].read_bytes())

    monkeypatch.setattr(_gvisor, "download", download)

    def entry(version):
        archives[version] = fake_release(tmp_path, version)
        return hashlib.sha512(archives[version].read_bytes()).hexdigest()

    def pin(version, sha512=None, candidate=None):
        digest = entry(version)
        text = (
            f'release = "{version}"\n[sha512]\n'
            f'{platform.machine()} = "{sha512 or digest}"\n'
        )
        if candidate:
            text += (
                f'[candidate]\nrelease = "{candidate}"\n[candidate.sha512]\n'
                f'{platform.machine()} = "{entry(candidate)}"\n'
            )
        (tmp_path / "gvisor.toml").write_text(text)

    return pin, downloads


def use(tmp_path, box, runsc_path):
    """A box's sandbox unit and runtime wrapper that call runsc_path."""
    wrapper = tmp_path / box / "run" / "runsc-rootless"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text(_gvisor.wrapper(runsc_path))
    unit = tmp_path / "units" / box / f"agent-containers-{box}-sandbox.container"
    unit.parent.mkdir(parents=True)
    unit.write_text(f"[Container]\nGlobalArgs=--runtime={wrapper}\n")
    return wrapper


def test_the_repository_pins_a_release_for_both_architectures():
    for arch in ("x86_64", "aarch64"):
        release, sha512 = _gvisor.pinned(arch)
        assert release and len(sha512) == 128


def test_an_unknown_architecture_fails():
    with pytest.raises(Fail, match="no pinned release for riscv64"):
        _gvisor.pinned("riscv64")


def test_an_unknown_channel_fails():
    with pytest.raises(Fail, match="no channel 'beta'"):
        _gvisor.channel("beta")


def test_the_candidate_channel_names_the_candidate(setup):
    pin, _ = setup
    pin("20260101.0", candidate="20260201.0")
    assert _gvisor.channels() == {"pinned": "20260101.0", "candidate": "20260201.0"}
    assert _gvisor.channel("candidate")[0] == "20260201.0"
    assert _gvisor.channel("pinned")[0] == "20260101.0"


def test_without_a_candidate_the_candidate_channel_is_the_pinned_release(setup):
    pin, _ = setup
    pin("20260101.0")
    assert _gvisor.channels() == {"pinned": "20260101.0"}
    assert _gvisor.channel("candidate") == _gvisor.channel("pinned")


def test_installs_a_release_into_its_own_directory(setup):
    pin, downloads = setup
    pin("20260101.0")
    runsc = _gvisor.install(*_gvisor.pinned())
    assert runsc == _gvisor.STORE / "20260101.0" / "runsc"
    assert _gvisor.version(runsc) == "20260101.0"
    assert _gvisor.installed() == ["20260101.0"]
    assert "release/20260101.0/" in downloads[0]
    assert [p.name for p in _gvisor.STORE.iterdir()] == ["20260101.0"]


def test_a_wrong_sum_installs_nothing(setup):
    pin, _ = setup
    pin("20260101.0", sha512="0" * 128)
    with pytest.raises(Fail, match="SHA-512"):
        _gvisor.install(*_gvisor.pinned())
    assert _gvisor.installed() == []
    assert list(_gvisor.STORE.iterdir()) == []


def test_an_installed_release_is_not_downloaded_again(setup):
    pin, downloads = setup
    pin("20260101.0")
    _gvisor.install(*_gvisor.pinned())
    _gvisor.install(*_gvisor.pinned())
    assert len(downloads) == 1


def test_releases_live_side_by_side(setup):
    pin, _ = setup
    pin("20260101.0", candidate="20260201.0")
    old = _gvisor.install(*_gvisor.channel("pinned"))
    new = _gvisor.install(*_gvisor.channel("candidate"))
    assert _gvisor.installed() == ["20260101.0", "20260201.0"]
    sentry = old.parent / "gvisor-bin" / "gvisor_sentry"
    assert sentry.read_text() == "20260101.0"
    assert _gvisor.version(new) == "20260201.0"


def test_the_release_of_a_wrapper(setup, tmp_path):
    pin, _ = setup
    pin("20260101.0")
    wrapper = use(tmp_path, "demo", _gvisor.install(*_gvisor.pinned()))
    assert _gvisor.release_of(_gvisor.wrapper_runsc(wrapper)) == "20260101.0"
    assert _gvisor.wrapper_runsc(tmp_path / "missing") is None
    assert _gvisor.release_of(None) is None


def test_unused_releases_are_removed(setup, tmp_path):
    pin, _ = setup
    pin("20260101.0")
    _gvisor.install(*_gvisor.pinned())
    pin("20260201.0")
    _gvisor.install(*_gvisor.pinned())
    assert _gvisor.remove_unused() == ["20260101.0"]
    assert _gvisor.installed() == ["20260201.0"]


def test_a_release_a_box_still_uses_is_kept(setup, tmp_path):
    pin, _ = setup
    pin("20260101.0")
    use(tmp_path, "demo", _gvisor.install(*_gvisor.pinned()))
    pin("20260201.0")
    _gvisor.install(*_gvisor.pinned())
    assert _gvisor.remove_unused() == []
    assert _gvisor.installed() == ["20260101.0", "20260201.0"]


def test_the_candidate_is_kept_without_a_box(setup):
    pin, _ = setup
    pin("20260101.0", candidate="20260201.0")
    _gvisor.install(*_gvisor.channel("candidate"))
    assert _gvisor.remove_unused() == []


def legacy_install(tmp_path, version):
    """bin/ as boxes from before the channels have it."""
    bin_dir = tmp_path / "bin"
    subprocess.run(
        ["tar", "--zstd", "-xf", str(fake_release(tmp_path, version))],
        cwd=bin_dir, check=True,
    )  # fmt: skip
    return bin_dir / "runsc"


def test_bin_runsc_from_before_the_channels_stays_while_a_box_uses_it(setup, tmp_path):
    pin, _ = setup
    pin("20260101.0")
    _gvisor.install(*_gvisor.pinned())
    use(tmp_path, "old", legacy_install(tmp_path, "20251201.0"))
    assert _gvisor.remove_unused() == []
    assert _gvisor.release_of(_gvisor.BIN / "runsc") == "20251201.0"


def test_bin_runsc_from_before_the_channels_goes_once_unused(setup, tmp_path):
    pin, _ = setup
    pin("20260101.0")
    _gvisor.install(*_gvisor.pinned())
    legacy = legacy_install(tmp_path, "20251201.0")
    assert _gvisor.remove_unused() == [str(legacy)]
    assert sorted(p.name for p in _gvisor.BIN.iterdir()) == ["gvisor"]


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
