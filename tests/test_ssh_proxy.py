"""The SSH proxy: its keys, routes and units, the sandbox's ssh settings,
the git hosts' keys, and git-route, the proxy's ForceCommand."""

import os
import subprocess

import pytest
from conftest import ID

from cli import config, quadlet
from cli.commands.box import _ssh_proxy
from cli.commands.box._box import Box
from cli.common import Fail

REPOS = (
    '[[repos]]\nurl = "git@github.com:o/r.git"\n'
    '[[repos]]\nurl = "ssh://git@github.com/o/own.git"\ndeploy_key = true\n'
    '[[repos]]\nurl = "git@gitlab.com:g/sub/p.git"\n'
    '[[repos]]\nurl = "https://github.com/o/web.git"\n'
)
PROXY = "agent-containers-demo-ssh-proxy.container"
SANDBOX = "agent-containers-demo-sandbox.container"
INIT = "agent-containers-demo-init-workspace.container"
NETWORK = "agent-containers-demo-git-ssh.network"


def proxy(make_box, repos=REPOS) -> _ssh_proxy.SshProxy:
    return Box(str(make_box(repos=repos))).ssh_proxy


def test_no_ssh_repository_no_proxy(make_box):
    box = Box(str(make_box(repos='[[repos]]\nurl = "https://github.com/o/r.git"\n')))
    assert box.ssh_proxy is None
    units = box.units(False)
    assert PROXY not in units and NETWORK not in units
    assert "ssh-proxy" not in units[SANDBOX].split("[Container]")[1]


def test_a_key_per_host_and_a_deploy_key_per_repository(make_box):
    keys = proxy(make_box).keys
    assert [(k.host, k.paths, k.env, k.what) for k in keys] == [
        ("github.com", ["o/r"], "KEY_0", "SSH key for github.com"),
        ("github.com", ["o/own"], "KEY_1", "deploy key for o/own on github.com"),
        ("gitlab.com", ["g/sub/p"], "KEY_2", "SSH key for gitlab.com"),
    ]
    # The kinds differ (ssh, deploy_key): the host's lookup does not find a
    # deploy key, though a lookup takes any entry with at least its
    # attributes.
    assert keys[0].attributes == [
        "service", "agent-containers", "id", ID, "key", "ssh", "host", "github.com",
    ]  # fmt: skip
    assert keys[1].attributes == [
        "service", "agent-containers", "id", ID,
        "key", "deploy_key", "host", "github.com", "repo", "o/own",
    ]  # fmt: skip
    assert [k.podman for k in keys] == [
        "agent-containers-demo-ssh-github.com",
        "agent-containers-demo-ssh-github.com-own",
        "agent-containers-demo-ssh-gitlab.com",
    ]


def test_deploy_keys_of_one_host_stay_apart(make_box):
    keys = proxy(
        make_box,
        '[[repos]]\nurl = "git@github.com:o/a.git"\ndeploy_key = true\n'
        '[[repos]]\nurl = "git@github.com:o/b.git"\ndeploy_key = true\n',
    ).keys
    assert [(k.paths, k.attributes[-1]) for k in keys] == [
        (["o/a"], "o/a"),
        (["o/b"], "o/b"),
    ]


def test_the_routes_name_a_port_per_host_and_a_key_per_path(make_box):
    routes = proxy(make_box).routes()
    assert routes["hosts"] == "2200 github.com 22\n2201 gitlab.com 22\n"
    assert routes["repos"] == (
        "github.com o/r 0\ngithub.com o/own 1\ngitlab.com g/sub/p 2\n"
    )


PORTED = (
    '[[repos]]\nurl = "ssh://git@git.example.org:2201/g/p.git"\n'
    '[[repos]]\nurl = "git@github.com:o/r.git"\n'
    '[[repos]]\nurl = "git@gitlab.com:g/q.git"\n'
)


def test_a_host_with_a_port_gets_that_port_at_the_proxy(make_box):
    # git connects to the port the URL names (ssh -p), past the sandbox's
    # ssh_config: so the proxy listens there for that host, and the other
    # hosts' ports leave it free.
    box = proxy(make_box, PORTED)
    assert box.routes()["hosts"] == (
        "2201 git.example.org 2201\n2200 github.com 22\n2202 gitlab.com 22\n"
    )
    assert "  Port 2201\n" in box.ssh_config().split("Host git.example.org\n")[1]
    assert [box.known_name(h) for h in box.hosts] == [
        "[git.example.org]:2201", "github.com", "gitlab.com",
    ]  # fmt: skip
    assert box.unit_values()["SSH_PROXY_PORT"] == "2201"


def test_the_sandbox_sends_each_host_to_its_port_without_a_key(make_box):
    config = proxy(make_box).ssh_config()
    github = config.split("Host github.com\n")[1].split("Host ")[0]
    for line in (
        "HostName github.com", "Port 2200", "ProxyCommand nc ssh-proxy %p",
        "User git", "HostKeyAlias ssh-proxy",
        f"GlobalKnownHostsFile {_ssh_proxy.SANDBOX_KNOWN_HOSTS}",
        "StrictHostKeyChecking yes", "IdentityFile none", "IdentityAgent none",
    ):  # fmt: skip
        assert f"  {line}\n" in github
    assert "  Port 2201\n" in config.split("Host gitlab.com\n")[1]


def test_units_carry_the_proxy_to_sandbox_and_init_workspace(make_box):
    units = Box(str(make_box(repos=REPOS))).units(False)
    for text in units.values():
        assert quadlet.PLACEHOLDER.findall(text) == []
    unit = units[PROXY]
    assert "Network=agent-containers-demo-git-ssh.network:alias=ssh-proxy\n" in unit
    assert (
        "Secret=agent-containers-demo-ssh-github.com-own,type=env,target=KEY_1\n"
        in unit
    )
    assert "HealthCmd=nc -z 127.0.0.1 2200\n" in unit
    assert "Internal=true" in units[NETWORK]
    for name in (SANDBOX, INIT):
        assert "Network=agent-containers-demo-git-ssh.network\n" in units[name]
        assert f"ssh_config:{_ssh_proxy.SANDBOX_CONFIG}:ro\n" in units[name]
        assert f"known_hosts:{_ssh_proxy.SANDBOX_KNOWN_HOSTS}:ro\n" in units[name]
    wants = next(x for x in units[INIT].splitlines() if x.startswith("Wants="))
    assert "agent-containers-demo-ssh-proxy.service" in wants.split()
    wants = next(x for x in units[SANDBOX].splitlines() if x.startswith("Wants="))
    assert "agent-containers-demo-ssh-proxy.service" in wants.split()


def test_the_box_lists_its_keys_with_its_tokens(make_box):
    box = Box(str(make_box(repos=REPOS)))
    assert box.secrets() == {
        "agent-containers-demo-github",
        "agent-containers-demo-ssh-github.com",
        "agent-containers-demo-ssh-github.com-own",
        "agent-containers-demo-ssh-gitlab.com",
    }


@pytest.fixture
def box_dir(tmp_path):
    box = tmp_path / "box"
    box.mkdir()
    return box


def test_a_known_host_is_kept_and_a_new_one_confirmed(box_dir, monkeypatch):
    machine = config.known_hosts_path()
    machine.write_text("# confirmed\ngitlab.com ssh-ed25519 AAAAold\n")
    asked = []
    monkeypatch.setattr(
        _ssh_proxy, "github_keys", lambda: ["github.com ssh-ed25519 AAAAgh"]
    )
    monkeypatch.setattr(
        _ssh_proxy, "scanned_keys", lambda host, path: asked.append(host) or []
    )
    lines = _ssh_proxy.confirm_known_hosts(box_dir, ["gitlab.com", "github.com"])
    assert lines == "gitlab.com ssh-ed25519 AAAAold\ngithub.com ssh-ed25519 AAAAgh\n"
    assert asked == []
    stored = machine.read_text()
    assert stored.startswith("# confirmed\ngitlab.com ssh-ed25519 AAAAold\n")
    assert stored.endswith("github.com ssh-ed25519 AAAAgh\n")


def test_a_boxs_own_keys_move_to_the_machine(box_dir, monkeypatch):
    # From before the keys were kept per machine: confirmed already, so
    # nothing is asked, and every box has them from then on.
    (box_dir / _ssh_proxy.KNOWN_HOSTS).write_text(
        "# old\ngit.example.org ssh-ed25519 AAAAx\n"
    )
    monkeypatch.setattr(_ssh_proxy, "scanned_keys", lambda host, path: 1 / 0)
    lines = _ssh_proxy.confirm_known_hosts(box_dir, ["git.example.org"])
    assert lines == "git.example.org ssh-ed25519 AAAAx\n"
    assert not (box_dir / _ssh_proxy.KNOWN_HOSTS).exists()
    assert config.known_hosts_path().read_text().startswith("# The SSH host keys")


def test_two_different_keys_for_one_host_stop_box_up(box_dir):
    config.known_hosts_path().write_text("git.example.org ssh-ed25519 AAAAa\n")
    (box_dir / _ssh_proxy.KNOWN_HOSTS).write_text("git.example.org ssh-ed25519 AAAAb\n")
    with pytest.raises(Fail, match="different SSH host keys for git.example.org"):
        _ssh_proxy.confirm_known_hosts(box_dir, ["git.example.org"])
    assert (box_dir / _ssh_proxy.KNOWN_HOSTS).exists()


def test_without_a_terminal_a_scanned_key_is_not_trusted(box_dir, monkeypatch):
    monkeypatch.setattr(
        _ssh_proxy.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, stdout="git.example.org ssh-ed25519 AAAAx\n"
        ),
    )
    monkeypatch.setattr(_ssh_proxy.sys.stdin, "isatty", lambda: False)
    with pytest.raises(Fail, match="not confirmed"):
        _ssh_proxy.confirm_known_hosts(box_dir, ["git.example.org"])
    assert not config.known_hosts_path().exists()


def test_a_host_on_another_port_is_scanned_there(box_dir, monkeypatch):
    calls = []

    def scan(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(
            cmd, 0, stdout="[git.example.org]:2224 ssh-ed25519 AAAAx\n"
        )

    monkeypatch.setattr(_ssh_proxy.subprocess, "run", scan)
    monkeypatch.setattr(_ssh_proxy.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    lines = _ssh_proxy.confirm_known_hosts(box_dir, ["[git.example.org]:2224"])
    assert calls[0][-3:] == ["-p", "2224", "git.example.org"]
    assert lines == "[git.example.org]:2224 ssh-ed25519 AAAAx\n"


# git-route, run with sh: the routes in a folder of the test, ssh a stub
# that prints what it would run.
ROUTE = _ssh_proxy.PLATFORM / "git-route"


@pytest.fixture
def route(tmp_path):
    routes = tmp_path / "routes"
    routes.mkdir()
    (routes / "hosts").write_text("2200 github.com 22\n2201 gitlab.com 2224\n")
    (routes / "repos").write_text("github.com o/r 0\ngitlab.com g/sub/p 1\n")
    script = tmp_path / "git-route"
    script.write_text(ROUTE.read_text().replace("/etc/ssh-proxy", str(routes)))
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "ssh").write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    (stub / "ssh").chmod(0o755)

    def call(command, port=2200, protocol=None):
        env = {
            "PATH": f"{stub}:{os.environ['PATH']}",
            "SSH_ORIGINAL_COMMAND": command,
            "SSH_CONNECTION": f"10.0.0.5 41000 10.0.0.2 {port}",
        }
        if protocol is not None:
            env["GIT_PROTOCOL"] = protocol
        done = subprocess.run(
            ["sh", str(script)], env=env, capture_output=True, text=True, check=False
        )
        return done.returncode, done.stdout.splitlines(), done.stderr

    return call


def test_route_runs_the_command_with_the_repositorys_key(route):
    code, args, _ = route("git-upload-pack '/o/r.git'")
    assert code == 0
    assert args[:4] == ["-p", "22", "-i", "/keys/0"]
    assert args[-2:] == ["git@github.com", "git-upload-pack 'o/r.git'"]


def test_route_takes_the_host_from_the_port(route):
    code, args, _ = route("git-receive-pack 'g/sub/p.git'", port=2201)
    assert code == 0
    assert args[:4] == ["-p", "2224", "-i", "/keys/1"]
    assert args[-2:] == ["git@gitlab.com", "git-receive-pack 'g/sub/p.git'"]


def test_route_passes_the_protocol_only_as_git_sends_it(route):
    _, args, _ = route("git-upload-pack 'o/r'", protocol="version=2")
    assert "SetEnv=GIT_PROTOCOL=version=2" in args
    _, args, _ = route("git-upload-pack 'o/r'", protocol="version=2 x;id")
    assert not any("GIT_PROTOCOL" in a for a in args)


@pytest.mark.parametrize(
    ("command", "port", "message"),
    [
        ("git-upload-pack 'o/other.git'", 2200, "is not in the box's repos.toml"),
        ("git-upload-pack 'o/r.git'", 2201, "is not in the box's repos.toml"),
        ("git-upload-pack 'o/r-other.git'", 2200, "is not in the box's repos.toml"),
        ("git-upload-pack 'o/../r.git'", 2200, "bad path"),
        ("git-upload-pack 'o/r;id'", 2200, "bad path"),
        ("git-upload-pack 'r.git'", 2200, "bad path"),
        ("git-upload-pack 'o/r.git'", 2299, "no git host on port"),
        ("id", 2200, "only git commands"),
        ("", 2200, "only git commands"),
        ("git-lfs-authenticate o/r.git download", 2200, "only git commands"),
    ],
)
def test_route_refuses(route, command, port, message):
    code, args, err = route(command, port=port)
    assert code == 1 and args == []
    assert message in err
