"""egress.toml: what it accepts, and what box up renders from it."""

import pytest

from cli import quadlet
from cli.commands.box import _egress
from cli.commands.box._box import Box
from cli.common import Fail

GITHUB = '[github]\nrepos = ["owner/repo"]\n'
BOTH = GITHUB + 'api = true\n[gitlab]\nrepos = ["group/sub/project"]\napi = true\n'


def load(make_box, text, name="demo"):
    box = make_box(name, egress=text)
    return _egress.Egress.load(box, box.name)


def leftovers(text):
    return quadlet.PLACEHOLDER.findall(text)


# Reading egress.toml


def test_no_file_no_proxy(make_box):
    box = make_box()
    assert _egress.Egress.load(box, box.name) is None


def test_github_alone(make_box):
    egress = load(make_box, GITHUB)
    [github] = egress.hosters
    assert (github.key, github.host, github.repos, github.api) == (
        "github",
        "github.com",
        ["owner/repo"],
        False,
    )


def test_gitlab_host_defaults_and_can_be_set(make_box):
    [gitlab] = load(make_box, '[gitlab]\nrepos = ["g/p"]\n').hosters
    assert gitlab.host == "gitlab.com"
    [gitlab] = load(
        make_box, '[gitlab]\nhost = "git.example.test"\nrepos = ["g/p"]\n', "other"
    ).hosters
    assert gitlab.host == "git.example.test"


def test_tokens_are_found_by_the_box_name_by_default(make_box):
    [github] = load(make_box, GITHUB).hosters
    assert github.attributes == [
        "service", "agent-containers", "box", "demo", "key", "github",
    ]  # fmt: skip


def test_tokens_can_be_named_for_boxes_on_several_hosts(make_box):
    egress = load(make_box, 'tokens = "project"\n' + BOTH, "project-laptop")
    for h in egress.hosters:
        assert h.attributes[3] == "project"
        # The Podman secret stays the box's own.
        assert h.secret == f"agent-containers-project-laptop-{h.key}"


@pytest.mark.parametrize(
    "text",
    [
        "",  # no hoster
        "[bitbucket]\nrepos = ['a/b']\n",  # unknown table
        "[github]\n",  # no repos
        "[github]\nrepos = []\n",
        "[github]\nrepos = ['no-slash']\n",
        "[github]\nrepos = ['a/b/c']\n",  # GitHub has no subgroups
        "[github]\nrepos = ['a/b']\napi = 'yes'\n",
        "[gitlab]\nhost = 'not a host'\nrepos = ['g/p']\n",
        "[github\n",  # no TOML
        "tokens = 'two words'\n[github]\nrepos = ['a/b']\n",
        "tokens = 1\n[github]\nrepos = ['a/b']\n",
    ],
)
def test_invalid_files_fail(make_box, text):
    with pytest.raises(Fail):
        load(make_box, text)


# The Caddyfile


def test_git_paths_get_the_token_and_nothing_is_left_unfilled(make_box):
    caddyfile = load(make_box, BOTH).caddyfile()
    assert leftovers(caddyfile) == []
    assert (
        "@repo path /owner/repo.git /owner/repo.git/* /owner/repo /owner/repo/*"
        in caddyfile
    )
    assert "/group/sub/project.git/*" in caddyfile
    assert 'request_header Authorization "Basic {env.GITHUB_AUTH}"' in caddyfile
    assert 'request_header Authorization "Basic {env.GITLAB_AUTH}"' in caddyfile


def test_without_api_no_token_reaches_the_api(make_box):
    caddyfile = load(make_box, GITHUB).caddyfile()
    assert "Bearer" not in caddyfile
    api_site = caddyfile[caddyfile.index("api.github.com {") :]
    assert "request_header -Authorization" in api_site


def test_with_api_the_api_gets_the_token(make_box):
    caddyfile = load(make_box, BOTH).caddyfile()
    assert 'request_header Authorization "Bearer {env.GITHUB_TOKEN}"' in caddyfile
    assert 'request_header Authorization "Bearer {env.GITLAB_TOKEN}"' in caddyfile


def test_only_the_configured_hosters_get_a_site(make_box):
    caddyfile = load(make_box, GITHUB).caddyfile()
    assert "github.com {" in caddyfile
    assert "gitlab.com {" not in caddyfile


def test_upstreams_resolve_ipv4_only(make_box):
    # gitlab.com has IPv6 too, the box's networks do not.
    assert "versions ipv4" in load(make_box, GITHUB).caddyfile()


# The sandbox's variables


def test_environment_without_api(make_box):
    lines = load(make_box, GITHUB).environment().splitlines()
    assert lines[0] == f"NODE_EXTRA_CA_CERTS={_egress.SANDBOX_CA}"
    assert not any(line.startswith(("GH_TOKEN", "GITLAB_TOKEN")) for line in lines)
    assert "GIT_CONFIG_COUNT=1" in lines
    assert "GIT_CONFIG_KEY_0=url.https://github.com/.insteadOf" in lines
    assert "GIT_CONFIG_VALUE_0=git@github.com:" in lines


def test_environment_with_api_and_two_hosters(make_box):
    lines = load(make_box, BOTH).environment().splitlines()
    assert "GH_TOKEN=replaced-by-the-egress-proxy" in lines
    assert "GITLAB_TOKEN=replaced-by-the-egress-proxy" in lines
    assert "GIT_CONFIG_COUNT=2" in lines
    assert "GIT_CONFIG_KEY_1=url.https://gitlab.com/.insteadOf" in lines
    assert not any(line.startswith("GITLAB_HOST=") for line in lines)


def test_a_self_managed_gitlab_is_named(make_box):
    text = '[gitlab]\nhost = "git.example.test"\nrepos = ["g/p"]\napi = true\n'
    lines = load(make_box, text).environment().splitlines()
    assert "GITLAB_HOST=git.example.test" in lines
    assert "GIT_CONFIG_VALUE_0=git@git.example.test:" in lines


# The units


def test_a_box_without_egress_gets_nothing_of_it(make_box):
    box = Box(str(make_box()))
    units = box.units(False)
    assert not any("egress-proxy" in name for name in units)
    for text in units.values():
        assert leftovers(text) == []
        assert "egress-proxy" not in text


def test_a_box_with_egress_gets_the_proxy_and_the_mounts(make_box):
    box = Box(str(make_box(egress=BOTH)))
    units = box.units(False)
    proxy = units["agent-containers-demo-egress-proxy.container"]
    sandbox = units["agent-containers-demo-sandbox.container"]
    for text in units.values():
        assert leftovers(text) == []
    assert "alias=github.com" in proxy and "alias=gitlab.com" in proxy
    assert "Secret=agent-containers-demo-github,type=env,target=GITHUB_TOKEN" in proxy
    assert "Secret=agent-containers-demo-gitlab,type=env,target=GITLAB_TOKEN" in proxy
    # Aliases per network: NetworkAlias= would replace them.
    assert "\nNetworkAlias=" not in proxy
    assert f"run/egress-proxy/ca/root.crt:{_egress.SANDBOX_CA}:ro" in sandbox
    assert "agent-containers-demo-egress-proxy.service" in sandbox  # Wants=


def test_a_hand_made_egress_sidecar_collides(make_box):
    box = make_box(egress=GITHUB, sidecars="egress-proxy")
    (box / "sidecars" / "egress-proxy").mkdir(parents=True)
    (box / "sidecars" / "egress-proxy" / "egress-proxy.container").write_text("")
    with pytest.raises(Fail, match="SIDECARS names egress-proxy"):
        Box(str(box))


# The CA


def openssl_available():
    import shutil

    return shutil.which("openssl") is not None


@pytest.mark.skipif(not openssl_available(), reason="needs openssl")
def test_the_ca_is_made_once_and_again_when_the_names_change(make_box):
    import subprocess

    egress = load(make_box, GITHUB)
    egress.dir.mkdir(parents=True, exist_ok=True)
    egress.write_ca()
    key = egress.ca / "root.key"
    first = key.read_bytes()
    assert oct(key.stat().st_mode & 0o777) == "0o600"
    assert oct((egress.ca / "root.crt").stat().st_mode & 0o777) == "0o644"
    egress.write_ca()
    assert key.read_bytes() == first  # unchanged names: same CA

    (egress.dir.parent.parent / "egress.toml").write_text(BOTH)
    egress = _egress.Egress.load(egress.dir.parent.parent, "demo")
    egress.write_ca()
    assert key.read_bytes() != first
    shown = subprocess.run(
        ["openssl", "x509", "-in", str(egress.ca / "root.crt"), "-noout",
         "-ext", "nameConstraints"],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    for name in ("github.com", "api.githubcopilot.com", "gitlab.com"):
        assert f"DNS:{name}" in shown


def test_box_up_removes_the_secrets_of_hosters_no_longer_named(make_box, monkeypatch):
    existing = {"agent-containers-demo-github", "agent-containers-demo-gitlab"}
    removed = []

    def succeeds(cmd, env=None):
        name = cmd[-1]
        if cmd[2] == "rm":
            removed.append(name)
        return name in existing

    monkeypatch.setattr(_egress, "succeeds", succeeds)
    _egress.remove_unused_secrets("demo", load(make_box, GITHUB))
    assert removed == ["agent-containers-demo-gitlab"]
    removed.clear()
    _egress.remove_unused_secrets("demo", None)
    assert removed == ["agent-containers-demo-github", "agent-containers-demo-gitlab"]
