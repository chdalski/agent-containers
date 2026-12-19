"""The sandbox's cleanup of the last Orca server's lock
(platform/base/common/sshd/orca-stale-lock), run against a home in tmp_path."""

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).parent.parent / "platform/base/common/sshd/orca-stale-lock"

STALE = [
    ".orca/orcad.lock",
    ".orca/orca-runtime.json",
    ".orca-remote/orcad-0.1.0+585f4d07383d/.orcad-readiness",
    ".orca-remote/orcad-0.1.0+585f4d07383d/.orcad-pid",
    ".orca-remote/orcad-0.1.0+585f4d07383d/.orcad-pid-boot",
    ".orca-remote/orcad-0.1.0+585f4d07383d/.orcad-pid-machine",
]
# What a new server needs again: the pairing, the keys, the data, the
# installed server.
KEPT = [
    ".orca/orca-e2ee-keypair.json",
    ".orca/orca-devices.json",
    ".orca/orchestration.db",
    ".orca/.orcad-launch-boot-89a9e19c9b378827",
    ".orca-remote/orcad-active.json",
    ".orca-remote/orcad-machine.json",
    ".orca-remote/orcad-0.1.0+585f4d07383d/.install-complete",
    ".orca-remote/orcad-0.1.0+585f4d07383d/orcad.log",
]


def run(home):
    return subprocess.run(
        ["sh", str(SCRIPT)],
        env={**os.environ, "HOME_DIR": str(home)},
        capture_output=True,
        text=True,
        check=False,
    )


def write(home, names):
    for name in names:
        path = home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")


def test_removes_the_last_servers_lock_and_marks_and_keeps_the_rest(tmp_path):
    write(tmp_path, STALE + KEPT)
    result = run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert [name for name in STALE if (tmp_path / name).exists()] == []
    assert [name for name in KEPT if not (tmp_path / name).exists()] == []
    assert result.stdout.count("removed the last Orca server's ") == len(STALE)


def test_cleans_every_installed_server_version(tmp_path):
    names = [
        ".orca-remote/orcad-0.1.0+aaa/.orcad-pid",
        ".orca-remote/orcad-0.1.0+bbb/.orcad-readiness",
    ]
    write(tmp_path, names)
    assert run(tmp_path).returncode == 0
    assert not any((tmp_path / name).exists() for name in names)


def test_a_home_without_orca_is_left_alone(tmp_path):
    result = run(tmp_path)
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert list(tmp_path.iterdir()) == []


def test_leaves_links_and_directories_under_those_names(tmp_path):
    # A link would make the root entrypoint delete where it points.
    target = tmp_path / "elsewhere"
    target.write_text("x")
    (tmp_path / ".orca").mkdir()
    (tmp_path / ".orca/orcad.lock").symlink_to(target)
    (tmp_path / ".orca/orca-runtime.json").mkdir()
    assert run(tmp_path).returncode == 0
    assert (tmp_path / ".orca/orcad.lock").is_symlink()
    assert target.exists()
    assert (tmp_path / ".orca/orca-runtime.json").is_dir()
