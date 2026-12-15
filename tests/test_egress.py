"""The egress proxy: what repos.toml gives it, and what box up renders."""

import pytest
from conftest import ID

from cli import quadlet
from cli.commands.box import _egress, _repos
from cli.commands.box._box import Box
from cli.common import Fail

GITHUB = '[[repos]]\nurl = "https://github.com/owner/repo.git"\n'
BOTH = (
    GITHUB
    + '[[repos]]\nurl = "https://gitlab.com/group/sub/project.git"\n'
    + '[hosts."github.com"]\napi = true\n[hosts."gitlab.com"]\napi = true\n'
)


def load(make_box, text, name="demo"):
    box = make_box(name, repos=text)
    return _egress.Egress.load(box, name, ID, _repos.Repos.load(box, name))


def leftovers(text):
    return quadlet.PLACEHOLDER.findall(text)


# Which hosts get the proxy, with which tokens


def test_no_repositories_no_proxy(make_box):
    assert load(make_box, "") is None


def test_ssh_and_untyped_hosts_need_no_proxy(make_box):
    text = (
        '[[repos]]\nurl = "git@github.com:o/r.git"\n'
        '[[repos]]\nurl = "https://codeberg.org/o/r2.git"\n'
    )
    assert load(make_box, text) is None


def test_github_alone(make_box):
    egress = load(make_box, GITHUB)
    [github] = egress.hosters
    assert (github.key, github.host, github.repos, github.api) == (
        "github",
        "github.com",
        ["owner/repo"],
        False,
    )
    [token] = github.tokens
    # Found by the box ID, not the name: a renamed box keeps its tokens.
    assert token.attributes == [
        "service", "agent-containers", "id", ID, "secret", "default",
        "key", "github", "host", "github.com",
    ]  # fmt: skip
    assert (token.podman, token.env, token.auth) == (
        "agent-containers-demo-github",
        "TOKEN_0",
        "AUTH_0",
    )


def test_a_repository_with_its_own_token(make_box):
    text = GITHUB + (
        '[[repos]]\nurl = "https://github.com/org/tool.git"\nsecret = "org"\n'
    )
    [github] = load(make_box, text).hosters
    own, default = github.tokens
    assert (own.secret, own.paths, own.podman) == (
        "org",
        ["org/tool"],
        "agent-containers-demo-github-org",
    )
    assert own.attributes == [
        "service", "agent-containers", "id", ID, "secret", "org",
        "key", "github", "host", "github.com",
    ]  # fmt: skip
    assert (default.secret, default.paths) == ("", ["owner/repo"])


def test_api_alone_needs_the_default_token(make_box):
    text = (
        '[[repos]]\nurl = "https://github.com/org/tool.git"\nsecret = "org"\n'
        '[hosts."github.com"]\napi = true\n'
    )
    [github] = load(make_box, text).hosters
    assert [(t.secret, t.paths) for t in github.tokens] == [
        ("org", ["org/tool"]),
        ("", []),
    ]
    [github] = load(make_box, '[hosts."github.com"]\napi = true\n', "api").hosters
    assert [t.secret for t in github.tokens] == [""]


def test_the_host_default_can_be_named_within_the_box(make_box):
    text = GITHUB + '[hosts."github.com"]\nsecret = "project"\n'
    [github] = load(make_box, text, "project-laptop").hosters
    [token] = github.tokens
    # Still the box's own entry: the box ID first, the secret apart.
    assert token.attributes[2:6] == ["id", ID, "secret", "project"]
    assert token.podman == "agent-containers-project-laptop-github"


def test_a_self_managed_gitlab_names_its_host(make_box):
    text = (
        '[[repos]]\nurl = "https://git.example.test/g/p.git"\n'
        '[hosts."git.example.test"]\ntype = "gitlab"\napi = true\n'
    )
    egress = load(make_box, text)
    [gitlab] = egress.hosters
    [token] = gitlab.tokens
    assert token.attributes[-2:] == ["host", "git.example.test"]
    assert token.podman == "agent-containers-demo-gitlab-git.example.test"
    lines = egress.environment().splitlines()
    assert "GITLAB_HOST=git.example.test" in lines


# The Caddyfile


def test_git_paths_get_the_token_and_nothing_is_left_unfilled(make_box):
    caddyfile = load(make_box, BOTH).caddyfile()
    assert leftovers(caddyfile) == []
    assert (
        "@repo_0 path /owner/repo.git /owner/repo.git/* /owner/repo /owner/repo/*"
        in caddyfile
    )
    assert "@repo_1 path /group/sub/project.git " in caddyfile
    assert 'request_header Authorization "Basic {env.AUTH_0}"' in caddyfile
    assert 'request_header Authorization "Basic {env.AUTH_1}"' in caddyfile


def test_each_token_gets_its_own_paths(make_box):
    text = GITHUB + (
        '[[repos]]\nurl = "https://github.com/org/tool.git"\nsecret = "org"\n'
    )
    caddyfile = load(make_box, text).caddyfile()
    own = caddyfile.index("@repo_0 path /org/tool.git")
    default = caddyfile.index("@repo_1 path /owner/repo.git")
    assert own < default
    assert "/owner/repo" not in caddyfile[own:default]


def test_without_api_no_token_reaches_the_api(make_box):
    caddyfile = load(make_box, GITHUB).caddyfile()
    assert "Bearer" not in caddyfile
    api_site = caddyfile[caddyfile.index("api.github.com {") :]
    assert "request_header -Authorization" in api_site


def test_with_api_the_api_gets_the_token(make_box):
    caddyfile = load(make_box, BOTH).caddyfile()
    assert 'request_header Authorization "Bearer {env.TOKEN_0}"' in caddyfile
    assert 'request_header Authorization "Bearer {env.TOKEN_1}"' in caddyfile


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


def test_ssh_remotes_are_not_rewritten_to_https(make_box):
    # Each remote takes the way of its scheme: SSH goes to the SSH proxy.
    text = load(make_box, BOTH).environment()
    assert "GIT_CONFIG" not in text and "insteadOf" not in text


def test_environment_with_api_and_two_hosters(make_box):
    lines = load(make_box, BOTH).environment().splitlines()
    assert "GH_TOKEN=replaced-by-the-egress-proxy" in lines
    assert "GITLAB_TOKEN=replaced-by-the-egress-proxy" in lines
    assert not any(line.startswith("GITLAB_HOST=") for line in lines)


# The units


def test_a_box_without_egress_gets_nothing_of_it(make_box):
    box = Box(str(make_box()))
    units = box.units(False)
    assert not any("egress-proxy" in name for name in units)
    for text in units.values():
        assert leftovers(text) == []
        assert "egress-proxy" not in text


def test_a_box_with_egress_gets_the_proxy_and_the_mounts(make_box):
    box = Box(str(make_box(repos=BOTH)))
    units = box.units(False)
    proxy = units["agent-containers-demo-egress-proxy.container"]
    sandbox = units["agent-containers-demo-sandbox.container"]
    for text in units.values():
        assert leftovers(text) == []
    assert "alias=github.com" in proxy and "alias=gitlab.com" in proxy
    assert "Secret=agent-containers-demo-github,type=env,target=TOKEN_0" in proxy
    assert "Secret=agent-containers-demo-gitlab,type=env,target=TOKEN_1" in proxy
    assert (
        'export AUTH_0="$(printf "x-access-token:%%s" "$TOKEN_0" | base64 -w0)"; '
        'export AUTH_1="$(printf "oauth2:%%s" "$TOKEN_1" | base64 -w0)"; '
        "exec caddy run" in proxy
    )
    # Aliases per network: NetworkAlias= would replace them.
    assert "\nNetworkAlias=" not in proxy
    assert f"run/egress-proxy/ca/root.crt:{_egress.SANDBOX_CA}:ro" in sandbox
    assert "agent-containers-demo-egress-proxy.service" in sandbox  # Wants=


def test_a_hand_made_egress_sidecar_collides(make_box):
    box = make_box(repos=GITHUB, sidecars="egress-proxy")
    (box / "sidecars" / "egress-proxy").mkdir(parents=True)
    (box / "sidecars" / "egress-proxy" / "egress-proxy.container").write_text("")
    with pytest.raises(Fail, match="sidecars names egress-proxy"):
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

    box = egress.dir.parent.parent
    (box / "repos.toml").write_text(BOTH)
    egress = _egress.Egress.load(box, "demo", ID, _repos.Repos.load(box, "demo"))
    egress.write_ca()
    assert key.read_bytes() != first
    shown = subprocess.run(
        ["openssl", "x509", "-in", str(egress.ca / "root.crt"), "-noout",
         "-ext", "nameConstraints"],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    for name in ("github.com", "api.githubcopilot.com", "gitlab.com"):
        assert f"DNS:{name}" in shown


def test_box_up_removes_the_secrets_no_repository_needs(make_box, monkeypatch):
    labels = {
        "agent-containers-demo-github": "",  # from before the label
        "agent-containers-demo-gitlab": "",
        "agent-containers-demo-github-org": "demo",
        "agent-containers-demo-x-github": "demo-x",  # another box
        "agent-containers-demo-notes": "",  # not ours
    }
    removed = []

    def run(cmd, env=None, capture=False, check=True):
        if cmd[2] == "ls":
            return "\n".join(labels)
        return labels[cmd[3]]

    def succeeds(cmd, env=None):
        removed.append(cmd[-1])
        return True

    monkeypatch.setattr(_egress, "run", run)
    monkeypatch.setattr(_egress, "succeeds", succeeds)
    used = {t.podman for t in load(make_box, GITHUB).tokens()}
    _egress.remove_unused_secrets("demo", used)
    assert removed == [
        "agent-containers-demo-gitlab",
        "agent-containers-demo-github-org",
    ]
    removed.clear()
    _egress.remove_unused_secrets("demo", set())
    assert removed == [
        "agent-containers-demo-github",
        "agent-containers-demo-gitlab",
        "agent-containers-demo-github-org",
    ]
