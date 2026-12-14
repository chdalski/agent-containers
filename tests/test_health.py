"""Health checks: the units declare them, and box status reads them."""

import json
import os
import subprocess
from pathlib import Path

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
    # The kill ends every session in the sandbox: a slow check under load
    # (an exec into gVisor) must not count as a hanging sshd.
    assert "\nHealthTimeout=20s\n" in sandbox
    assert "\nHealthRetries=5\n" in sandbox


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


HEALTHCHECK = Path(__file__).parent.parent / "platform/base/common/sshd/healthcheck"
TICKS = os.sysconf("SC_CLK_TCK")
LISTENS = "   0: 00000000:0016 00000000:0000 0A 00000000:00000000 00:00000000\n"


def fake_proc(tmp_path, tcp=LISTENS, uptime=1000, processes=()):
    """A /proc for the check: processes are (title, start in seconds after
    boot)."""
    proc = tmp_path / "proc"
    (proc / "net").mkdir(parents=True)
    (proc / "net/tcp").write_text("  sl  local_address rem_address   st\n" + tcp)
    (proc / "uptime").write_text(f"{uptime}.50 900.00\n")
    for pid, (title, start) in enumerate(processes, start=100):
        (proc / str(pid)).mkdir()
        (proc / str(pid) / "cmdline").write_bytes(title.encode() + b"\0\0")
        # A command with spaces and a parenthesis: the fields count from
        # the last ")".
        fields = " ".join(["S", *["0"] * 18, str(start * TICKS), "0"])
        (proc / str(pid) / "stat").write_text(f"{pid} (sshd (x) y) {fields}\n")
    return proc


def healthcheck(proc):
    return subprocess.run(
        ["bash", str(HEALTHCHECK)],
        env={**os.environ, "PROC": str(proc)},
        stdout=subprocess.PIPE,
        text=True,
        check=False,
    )


def test_healthcheck_passes_with_a_listener_and_young_logins(tmp_path):
    processes = [
        ("sshd: /usr/sbin/sshd -D [listener] 0 of 10-100 startups", 5),
        ("sshd-session: [accepted]", 990),
        ("sshd-auth: box-user [net]", 800),
        ("sshd-session: box-user@pts/0", 10),
        ("", 10),
    ]
    result = healthcheck(fake_proc(tmp_path, processes=processes))
    assert (result.returncode, result.stdout) == (0, "")


def test_healthcheck_fails_without_a_listener_on_port_22(tmp_path):
    # Port 22 as the remote port or in another state is not a listener.
    tcp = (
        "   0: 00000000:1F90 00000000:0000 0A 00000000:00000000 00:00000000\n"
        "   1: 0A590002:C001 0A590003:0016 01 00000000:00000000 00:00000000\n"
        "   2: 0A590003:0016 0A590002:C001 01 00000000:00000000 00:00000000\n"
    )
    result = healthcheck(fake_proc(tmp_path, tcp=tcp))
    assert (result.returncode, result.stdout) == (
        1,
        "sshd does not listen on port 22\n",
    )


def test_healthcheck_counts_old_logins_and_those_from_the_future(tmp_path):
    processes = [
        ("sshd-auth: box-user [net]", 100),
        ("sshd-session: [accepted]", 50),
        ("sshd-auth: box-user [net]", 5000),
        ("sshd-auth: box-user [net]", 900),
        ("sshd-session: box-user@pts/0", 10),
    ]
    result = healthcheck(fake_proc(tmp_path, processes=processes))
    assert (result.returncode, result.stdout) == (
        1,
        "3 pre-auth sshd sessions older than 300s\n",
    )


def test_healthcheck_starts_nothing_per_process():
    # Under gVisor a fork per process made the check slower than its
    # timeout; only bash builtins may read /proc in the loop.
    loop = HEALTHCHECK.read_text().split("for dir in", 1)[1].split("\ndone\n", 1)[0]
    code = [line.split("#", 1)[0] for line in loop.splitlines()]
    assert not any("$(" in line and "$((" not in line for line in code)
    assert not any(
        "|" in line and "||" not in line and "case" not in line for line in code
    )
