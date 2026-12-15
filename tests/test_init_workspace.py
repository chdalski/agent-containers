"""init-workspace: its unit, the list box up writes for it, and its
script's keeping of the origin."""

import os
import subprocess
from pathlib import Path

import pytest

from cli import quadlet
from cli.commands.box import _box, _egress
from cli.commands.box._box import Box

UNIT = "agent-containers-demo-init-workspace.container"
SANDBOX = "agent-containers-demo-sandbox.container"
REPOS = (
    '[[repos]]\nurl = "https://github.com/o/r.git"\n'
    '[[repos]]\nurl = "https://codeberg.org/o/public.git"\n'
    '[[repos]]\nurl = "git@git.example.org:g/p.git"\nname = "p"\n'
)


def line(unit: str, key: str) -> list:
    return (
        next(x for x in unit.splitlines() if x.startswith(key)).split("=", 1)[1].split()
    )


def test_no_repositories_no_init_workspace(make_box):
    box = Box(str(make_box()))
    units = box.units(False)
    assert UNIT not in units
    assert "init-workspace.service" not in units[SANDBOX]
    assert [label for label, _ in box.inits()] == ["init-home"]
    assert box.repos_list() == ""


def test_the_sandbox_waits_for_it(make_box):
    box = Box(str(make_box(repos=REPOS)))
    units = box.units(False)
    for text in units.values():
        assert quadlet.PLACEHOLDER.findall(text) == []
    for key in ("Wants=", "After="):
        assert "agent-containers-demo-init-workspace.service" in line(
            units[SANDBOX], key
        )
    assert [label for label, _ in box.inits()] == ["init-home", "init-workspace"]


def test_it_runs_like_the_sandbox_and_trusts_the_ca_for_git_only(make_box):
    unit = Box(str(make_box(repos=REPOS))).units(False)[UNIT]
    assert "Image=localhost/agent-containers-demo-sandbox\n" in unit
    assert "User=1000\n" in unit
    assert "Network=agent-containers-demo-outbound.network\n" in unit
    assert "Network=agent-containers-demo-services.network\n" in unit
    assert "Volume=agent-containers-0123456789ab-repos:/workspace/repos\n" in unit
    assert "/run/repos:/etc/agent-containers/repos:ro\n" in unit
    assert f"root.crt:{_egress.INIT_CA}:ro\n" in unit
    assert f"Environment=GIT_SSL_CAINFO={_egress.INIT_CA}\n" in unit
    # Not the home: that stays the sandbox's and init-home's.
    assert "-home:" not in unit
    assert "TimeoutStartSec=infinity\n" in unit
    for key in ("Wants=", "After="):
        assert "agent-containers-demo-egress-proxy.service" in line(unit, key)


def test_without_a_proxy_no_ca_and_no_proxy_to_wait_for(make_box):
    text = '[[repos]]\nurl = "https://codeberg.org/o/public.git"\n'
    unit = Box(str(make_box(repos=text))).units(False)[UNIT]
    assert "Environment=GIT_SSL_CAINFO" not in unit
    assert line(unit, "Wants=") == ["agent-containers-demo-gateway.service"]


def test_the_list_names_the_way(make_box):
    box = Box(str(make_box(repos=REPOS)))
    assert box.repos_list() == (
        "r proxy https://github.com/o/r.git\n"
        "public direct https://codeberg.org/o/public.git\n"
        "p ssh git@git.example.org:g/p.git\n"
    )


# workspace-init, run with bash on a workspace of the test: only existing
# clones, so nothing is fetched.
SCRIPT = (
    Path(__file__).parent.parent / "platform" / "base" / "common" / "workspace-init"
)


def git(*args, cwd=None):
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def workspace(tmp_path):
    home = tmp_path / "home"
    (home / "workspace").mkdir(parents=True)
    listing = tmp_path / "repos"
    script = tmp_path / "workspace-init"
    script.write_text(
        SCRIPT.read_text()
        .replace("/etc/agent-containers/repos", str(listing))
        .replace("WORKSPACE=/workspace/repos", f"WORKSPACE={home / 'workspace'}")
    )

    def clone(name, origin):
        path = home / "workspace" / name
        git("init", "-q", str(path))
        if origin:
            git("remote", "add", "origin", origin, cwd=path)
        return path

    def run(lines):
        listing.write_text("".join(f"{line}\n" for line in lines))
        env = {
            "HOME": str(home),
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
        }
        done = subprocess.run(
            ["bash", str(script)], env=env, capture_output=True, text=True, check=False
        )
        return done.returncode, done.stdout + done.stderr

    return clone, run


def test_a_changed_origin_is_set_back_with_a_warning(workspace):
    clone, run = workspace
    path = clone("r", "https://github.com/o/r.git")
    code, out = run(["r ssh git@github.com:o/r.git"])
    assert code == 0
    assert (
        git("config", "--get", "remote.origin.url", cwd=path)
        == "git@github.com:o/r.git"
    )
    assert (
        f"workspace-init: warning: changed the origin of {path} from "
        "https://github.com/o/r.git to git@github.com:o/r.git (repos.toml)"
    ) in out


@pytest.mark.parametrize(
    ("origin", "listed"),
    [
        ("git@github.com:o/r", "git@github.com:o/r.git"),
        ("ssh://git@github.com/o/r.git", "git@github.com:o/r.git"),
        ("https://github.com/o/r", "https://github.com/o/r.git"),
        ("https://github.com/o/r.git/", "https://github.com/o/r.git"),
    ],
)
def test_another_form_of_the_same_url_stays(workspace, origin, listed):
    clone, run = workspace
    path = clone("r", origin)
    code, out = run([f"r direct {listed}"])
    assert (code, out) == (0, "")
    assert git("config", "--get", "remote.origin.url", cwd=path) == origin


@pytest.mark.parametrize(
    "origin", ["https://github.com/o/fork.git", "git@gitlab.com:o/r.git"]
)
def test_another_repository_or_host_is_changed(workspace, origin):
    clone, run = workspace
    path = clone("r", origin)
    _, out = run(["r proxy https://github.com/o/r.git"])
    assert "changed the origin" in out
    assert git("config", "--get", "remote.origin.url", cwd=path) == (
        "https://github.com/o/r.git"
    )


def test_no_origin_or_no_repository_is_left_alone(workspace, tmp_path):
    clone, run = workspace
    clone("bare", "")
    (tmp_path / "home" / "workspace" / "plain").mkdir()
    code, out = run(
        ["bare direct https://example.org/o/bare.git",
         "plain direct https://example.org/o/plain.git"]
    )  # fmt: skip
    assert code == 0
    workspace = tmp_path / "home" / "workspace"
    assert f"{workspace}/bare has no remote origin; left as it is" in out
    assert f"{workspace}/plain is no git repository; left as it is" in out
    assert not (tmp_path / "home" / "workspace" / "plain" / ".git").exists()


def test_the_repositories_are_a_volume_that_box_remove_keeps(make_box):
    box = Box(str(make_box(repos=REPOS)))
    units = box.units(False)
    for name in (SANDBOX, UNIT):
        assert (
            "Volume=agent-containers-0123456789ab-repos:/workspace/repos\n"
            in units[name]
        )
        assert "/workspace:" not in units[name].replace("-repos:/workspace", "")
    assert _box.repos_volume(box) == "agent-containers-0123456789ab-repos"
    # Deleted only on request (box remove --repos), like the host key.
    assert _box.volumes(box) == [
        "agent-containers-0123456789ab-home",
        "agent-containers-0123456789ab-ssh-proxy-hostkeys",  # REPOS has an SSH URL
    ]
