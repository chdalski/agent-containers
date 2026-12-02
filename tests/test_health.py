"""Health checks: the units declare them, and box status reads them."""

import json
import subprocess

from cli.commands.box import _box
from cli.commands.box._box import Box

EGRESS = '[github]\nrepos = ["owner/repo"]\n'


def test_sandbox_and_proxy_have_a_check_and_start_once_healthy(make_box):
    units = Box(str(make_box(egress=EGRESS))).units(False)
    sandbox = units["agent-containers-demo-sandbox.container"]
    proxy = units["agent-containers-demo-egress-proxy.container"]
    assert "\nHealthCmd=/usr/local/bin/agent-containers-healthcheck\n" in sandbox
    for unit in (sandbox, proxy):
        # Without a startup check the first check, and the start, waits a
        # whole HealthInterval (30 s).
        assert "\nHealthStartupInterval=2s\n" in unit
        assert "\nHealthOnFailure=kill\n" in unit
        assert "\nNotify=healthy\n" in unit
        # Restart= is what brings a killed container back.
        assert "\nRestart=on-failure\n" in unit


def fake_inspect(monkeypatch, output):
    def run(*args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout=output)

    monkeypatch.setattr(_box.subprocess, "run", run)


def test_health_reads_the_status_and_the_last_output(monkeypatch):
    state = {"Health": {"Status": "unhealthy", "Log": [
        {"Output": "old"}, {"Output": "2 pre-auth sshd sessions older than 300s\n"},
    ]}}  # fmt: skip
    fake_inspect(monkeypatch, json.dumps([{"State": state}]))
    assert _box.health("c") == (
        "unhealthy",
        "2 pre-auth sshd sessions older than 300s",
    )


def test_health_without_a_check_or_a_container(monkeypatch):
    fake_inspect(monkeypatch, json.dumps([{"State": {"Health": None}}]))
    assert _box.health("c") == ("", "")
    fake_inspect(monkeypatch, "")
    assert _box.health("c") == ("", "")
