"""Shared helpers: box directories in a temporary folder. The tests run no
container and touch nothing outside tmp_path."""

import sys
from pathlib import Path

import pytest

# The CLI is a package next to the agent-containers script, not installed.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture
def make_box(tmp_path):
    """make_box(name, egress=None, sidecars="", directory=None, repos=None,
    gvisor=None) -> the box directory (tmp_path/<directory or name>).
    egress: a former box's egress.toml; repos: repos.toml; gvisor: the
    channel in box.toml (default: none, so "pinned")."""

    def make(
        name="demo", egress=None, sidecars="", directory=None, repos=None, gvisor=None
    ):
        box = tmp_path / (directory or name)
        (box / "sandbox").mkdir(parents=True)
        listed = ", ".join(f'"{s}"' for s in sidecars.split())
        (box / "box.toml").write_text(
            f'name = "{name}"\nhostname = "{name}"\nsidecars = [{listed}]\n'
            + (f'gvisor = "{gvisor}"\n' if gvisor else "")
        )
        (box / "gitconfig").write_text("")
        (box / "sandbox" / "Dockerfile").write_text(
            "FROM localhost/agent-containers-base:ubuntu-26.04\n"
        )
        if egress is not None:
            (box / "egress.toml").write_text(egress)
        if repos is not None:
            (box / "repos.toml").write_text(repos)
        return box

    return make


@pytest.fixture(autouse=True)
def no_podman_networks(monkeypatch):
    """The gateway picks its subnet from the host's networks; the tests see
    none, so they never ask Podman or read the host's routes."""
    from cli.commands.box import _gateway

    monkeypatch.setattr(_gateway, "existing_subnet", lambda name: None)
    monkeypatch.setattr(_gateway, "used_subnets", list)


@pytest.fixture(autouse=True)
def host_identity(monkeypatch, tmp_path):
    """No user's config.toml, and the machine is called testhost."""
    from cli import config

    monkeypatch.setattr(config, "PATH", tmp_path / "no-config.toml")
    monkeypatch.setattr(config.socket, "gethostname", lambda: "TestHost.example.org")
