"""host add|list|remove and box token set: the self-managed git hosts of a
machine, and a box's token for one."""

import subprocess
from types import SimpleNamespace

import pytest
from conftest import ID

from cli import config
from cli.commands.box import token
from cli.commands.host import _hosts, add, remove
from cli.commands.host import list as list_
from cli.common import Fail


@pytest.fixture
def ca(tmp_path, monkeypatch):
    path = tmp_path / "ca.pem"
    path.write_text("-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n")
    monkeypatch.setattr(_hosts, "ca_facts", lambda p: "CN=test, valid until 2036")
    monkeypatch.setattr(add, "ca_facts", lambda p: "CN=test, valid until 2036")
    return path


def args(**kw):
    return SimpleNamespace(**{"type": "gitlab", "ca": "", "port": 443, **kw})


def test_add_describes_the_host_once_for_every_box(ca):
    add.add(args(host="git.example.org", ca=str(ca), port=8443))
    host = config.git_hosts()["git.example.org"]
    assert (host.type, host.ca, host.port) == ("gitlab", ca, 8443)
    add.add(args(host="git.example.org"))  # again: replaced, not doubled
    host = config.git_hosts()["git.example.org"]
    assert (host.ca, host.port) == (None, 443)


@pytest.mark.parametrize(
    "kw, message",
    [
        ({"host": "github.com"}, "built in"),
        ({"host": "localhost"}, "not a host name"),
        ({"host": "git.example.org", "port": 70000}, "port"),
        ({"host": "git.example.org", "ca": "/nonexistent.pem"}, "missing"),
    ],
)
def test_add_refuses(kw, message):
    with pytest.raises(Fail, match=message):
        add.add(args(**kw))
    assert not config.PATH.exists()


def test_list_shows_built_in_and_described_hosts(ca, capsys):
    add.add(args(host="git.example.org", ca=str(ca), port=8443))
    config.known_hosts_path().write_text(
        "[git.example.org]:2224 ssh-ed25519 AAAAx\ngithub.com ssh-ed25519 AAAAy\n"
    )
    capsys.readouterr()
    list_.list_hosts(None)
    shown = capsys.readouterr().out.splitlines()
    assert shown[1].split()[:4] == ["github.com", "github", "443", "1"]
    assert shown[3].split()[:4] == ["git.example.org", "gitlab", "8443", "1"]


def test_remove_takes_the_description_and_the_keys(ca):
    add.add(args(host="git.example.org"))
    config.known_hosts_path().write_text(
        "[git.example.org]:2224 ssh-ed25519 AAAAx\ngithub.com ssh-ed25519 AAAAy\n"
    )
    remove.remove(SimpleNamespace(host="git.example.org"))
    assert config.git_hosts() == {}
    assert config.known_hosts_path().read_text() == "github.com ssh-ed25519 AAAAy\n"
    with pytest.raises(Fail, match="no description"):
        remove.remove(SimpleNamespace(host="git.example.org"))


# box token set


@pytest.fixture
def stored(monkeypatch):
    calls = []

    def run(cmd, **kw):
        calls.append((cmd, kw.get("input")))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(token.subprocess, "run", run)
    monkeypatch.setattr(token.sys, "stdin", SimpleNamespace(
        isatty=lambda: False, read=lambda: "glpat-secret\n"))  # fmt: skip
    return calls


def test_a_token_for_a_described_host_goes_under_the_box_id(make_box, stored):
    add.add(args(host="git.example.org"))
    box = make_box(repos='[[repos]]\nurl = "https://git.example.org/g/p.git"\n')
    token.set_token(SimpleNamespace(host="git.example.org", box_dir=str(box)))
    [(cmd, value)] = stored
    assert cmd[:2] == ["secret-tool", "store"]
    assert cmd[3:] == [
        "service", "agent-containers", "id", ID,
        "key", "gitlab", "host", "git.example.org",
    ]  # fmt: skip
    assert value == "glpat-secret"
    assert "glpat-secret" not in " ".join(cmd)


def test_a_token_for_an_unknown_host_is_refused(make_box, stored):
    box = make_box()
    with pytest.raises(Fail, match="host add git.example.org"):
        token.set_token(SimpleNamespace(host="git.example.org", box_dir=str(box)))
    assert stored == []
