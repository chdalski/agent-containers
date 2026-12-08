"""Shared helpers: box directories in a temporary folder. The tests run no
container and touch nothing outside tmp_path."""

import sys
from pathlib import Path

import pytest

# The CLI is a package next to the agent-containers script, not installed.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture
def make_box(tmp_path):
    """make_box(name, egress=None, sidecars="") -> the box directory."""

    def make(name="demo", egress=None, sidecars=""):
        box = tmp_path / name
        (box / "sandbox").mkdir(parents=True)
        (box / ".env").write_text(f"SANDBOX_HOSTNAME={name}\nSIDECARS={sidecars}\n")
        (box / "gitconfig").write_text("")
        (box / "sandbox" / "Dockerfile").write_text(
            "FROM localhost/agent-containers-base:ubuntu-26.04\n"
        )
        if egress is not None:
            (box / "egress.toml").write_text(egress)
        return box

    return make


@pytest.fixture(autouse=True)
def no_podman_networks(monkeypatch):
    """The gateway picks its subnet from the host's networks; the tests see
    none, so they never ask Podman or read the host's routes."""
    from cli.commands.box import _gateway

    monkeypatch.setattr(_gateway, "existing_subnet", lambda name: None)
    monkeypatch.setattr(_gateway, "used_subnets", list)
