"""The egress proxy: what repos.toml gives it, and what box up renders."""

from types import SimpleNamespace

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
        "service", "agent-containers", "id", ID, "key", "github", "host", "github.com",
    ]  # fmt: skip
    assert (token.podman, token.env, token.basic, token.bearer) == (
        "agent-containers-demo-github",
        "TOKEN_0",
        "/run/egress-tokens/basic-0",
        "/run/egress-tokens/bearer-0",
    )


def test_one_token_for_all_repositories_of_a_host(make_box):
    text = GITHUB + '[[repos]]\nurl = "https://github.com/org/tool.git"\n'
    [github] = load(make_box, text).hosters
    [token] = github.tokens
    assert token.paths == ["owner/repo", "org/tool"]
    assert token.podman == "agent-containers-demo-github"


def test_api_alone_needs_the_token(make_box):
    [github] = load(make_box, '[hosts."github.com"]\napi = true\n', "api").hosters
    [token] = github.tokens
    assert token.paths == []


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
    # Read from a file at each request, so a token can be replaced.
    assert (
        'request_header Authorization "{file./run/egress-tokens/basic-0}"' in caddyfile
    )
    assert (
        'request_header Authorization "{file./run/egress-tokens/basic-1}"' in caddyfile
    )
    assert "{env." not in caddyfile


def test_all_repositories_of_a_host_share_its_token(make_box):
    text = GITHUB + '[[repos]]\nurl = "https://github.com/org/tool.git"\n'
    caddyfile = load(make_box, text).caddyfile()
    assert "@repo_0 path /owner/repo.git " in caddyfile
    assert "/org/tool.git /org/tool.git/*" in caddyfile
    assert "@repo_1" not in caddyfile


def test_without_api_no_token_reaches_the_api(make_box):
    caddyfile = load(make_box, GITHUB).caddyfile()
    assert "bearer-" not in caddyfile
    for site in ("api.github.com {", "uploads.github.com {"):
        api_site = caddyfile[caddyfile.index(site) :]
        assert "request_header -Authorization" in api_site.split("\n}")[0]


def test_with_api_the_api_gets_the_token(make_box):
    caddyfile = load(make_box, BOTH).caddyfile()
    assert (
        'request_header Authorization "{file./run/egress-tokens/bearer-0}"' in caddyfile
    )
    assert (
        'request_header Authorization "{file./run/egress-tokens/bearer-1}"' in caddyfile
    )


def test_release_uploads_go_through_the_proxy_with_the_api_token(make_box):
    egress = load(make_box, BOTH)
    assert "alias=uploads.github.com" in egress.unit_values()["EGRESS_ALIASES"]
    site = egress.caddyfile()
    site = site[site.index("uploads.github.com {") :].split("\n}")[0]
    assert 'request_header Authorization "{file./run/egress-tokens/bearer-' in site
    assert "import upstream uploads.github.com" in site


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


def test_without_api_the_proxy_writes_no_bearer_file(make_box):
    proxy = Box(str(make_box(repos=GITHUB))).units(False)[
        "agent-containers-demo-egress-proxy.container"
    ]
    assert ">/run/egress-tokens/basic-0; " in proxy
    assert "bearer-0" not in proxy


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
    assert "Tmpfs=/run/egress-tokens:mode=0700" in proxy
    assert (
        "umask 077; "
        'printf "Basic %%s" "$(printf "x-access-token:%%s" "$TOKEN_0" | base64 -w0)" '
        ">/run/egress-tokens/basic-0; "
        'printf "Bearer %%s" "$TOKEN_0" >/run/egress-tokens/bearer-0; '
        'printf "Basic %%s" "$(printf "oauth2:%%s" "$TOKEN_1" | base64 -w0)" '
        ">/run/egress-tokens/basic-1; "
        'printf "Bearer %%s" "$TOKEN_1" >/run/egress-tokens/bearer-1; '
        # Caddy starts without the tokens in its environment.
        "unset TOKEN_0 TOKEN_1; exec caddy run" in proxy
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


# The Secret Service entries: exactly one per token or key

SEARCH = """[/org/freedesktop/secrets/collection/login/1]
label = agent-containers demo ssh github.com
secret = VALUE-NEVER-SHOWN
attribute.Uuid = 8a9fd0e2
attribute.service = agent-containers
attribute.id = {id}
attribute.key = ssh
attribute.host = github.com
[/org/freedesktop/secrets/collection/login/2]
label = agent-containers demo own ssh github.com
secret = OTHER-VALUE
attribute.service = agent-containers
attribute.id = {id}
attribute.secret = own
attribute.key = ssh
attribute.host = github.com
"""


def secret_tool(monkeypatch, search):
    """secret-tool: lookup finds a value, search prints these entries."""

    def fake(cmd, **kwargs):
        shown = "VALUE\n" if cmd[1] == "lookup" else search
        return SimpleNamespace(stdout=shown, returncode=0)

    monkeypatch.setattr(_egress.subprocess, "run", fake)


def test_the_entries_of_a_search_are_read_without_their_values(monkeypatch):
    secret_tool(monkeypatch, SEARCH.format(id=ID))
    entries = _egress.matching_entries(["key", "ssh"])
    assert entries[1] == (
        "agent-containers demo own ssh github.com",
        {
            "service": "agent-containers", "id": ID, "secret": "own",
            "key": "ssh", "host": "github.com",
        },
    )  # fmt: skip
    # KeePassXC's own fields are no attributes of ours.
    assert "Uuid" not in entries[0][1]
    assert "VALUE" not in repr(entries)


def test_one_matching_entry_passes(monkeypatch):
    one = SEARCH.format(id=ID).split("[/org/freedesktop/secrets/collection/login/2]")[0]
    secret_tool(monkeypatch, one)
    attributes = _egress.secret_attributes(ID, "ssh", "github.com")
    _egress.check_secret("demo", attributes, "SSH key", "o/r")


def test_a_former_entry_that_matches_too_is_refused(monkeypatch):
    # An entry of an earlier version with its own secret has the host key's
    # attributes and more: a lookup could take either.
    secret_tool(monkeypatch, SEARCH.format(id=ID))
    attributes = _egress.secret_attributes(ID, "ssh", "github.com")
    with pytest.raises(Fail, match="2 Secret Service entries match") as e:
        _egress.check_secret("demo", attributes, "SSH key", "o/r")
    message = str(e.value)
    assert "agent-containers demo own ssh github.com (secret own)" in message
    # The command deletes that entry alone: every attribute, its own too.
    assert "secret-tool clear " + " ".join(attributes) + " secret own" in message
    assert "VALUE" not in message
