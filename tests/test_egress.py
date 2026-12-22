"""The egress proxy: what repos.toml gives it, and what box up renders."""

import re
from types import SimpleNamespace

import pytest
from conftest import ID

from cli import config, quadlet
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


# A self-managed host, described in config.toml

SELF = (
    '[[repos]]\nurl = "https://git.example.test:8443/g/p.git"\n'
    '[hosts."git.example.test"]\napi = true\n'
)
CA = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"


def describe(ca=True, port=8443):
    config.PATH.write_text(
        '[hosts."git.example.test"]\ntype = "gitlab"\n'
        + ('ca = "ca.pem"\n' if ca else "")
        + f"port = {port}\n"
    )
    if ca:
        (config.PATH.parent / "ca.pem").write_text(CA)


def test_a_self_managed_host_is_reached_like_the_host_does(make_box):
    describe()
    caddyfile = load(make_box, SELF).caddyfile()
    assert leftovers(caddyfile) == []
    # Both ports: git and the API's links use the one the host names.
    assert "git.example.test, git.example.test:8443 {" in caddyfile
    upstream = "import upstream_host git.example.test 8443 /etc/caddy/upstream-ca/git.example.test.crt"
    assert caddyfile.count(upstream) == 3  # the repository, the API, the rest
    assert "import upstream git.example.test\n" not in caddyfile
    snippet = caddyfile.split("(upstream_host) {")[1]
    assert "resolvers 169.254.1.1" in snippet
    assert "tls_trust_pool file {args[2]}" in snippet


def test_without_a_ca_the_public_ones_check_it(make_box):
    describe(ca=False, port=443)
    caddyfile = load(make_box, SELF.replace(":8443", "")).caddyfile()
    assert "git.example.test {" in caddyfile
    assert f"git.example.test 443 {_egress.PUBLIC_CAS}" in caddyfile


def test_the_built_in_hosts_keep_the_public_resolvers(make_box):
    describe()
    caddyfile = load(make_box, BOTH).caddyfile()
    assert "import upstream gitlab.com" in caddyfile
    assert "upstream_host gitlab.com" not in caddyfile


def test_a_described_host_no_box_uses_changes_nothing(make_box):
    describe()
    caddyfile = load(make_box, GITHUB).caddyfile()
    assert "git.example.test" not in caddyfile


def test_the_hosts_ca_is_copied_for_the_proxy_and_a_stale_one_removed(make_box):
    describe()
    egress = load(make_box, SELF)
    stale = egress.dir / "upstream-ca" / "old.example.test.crt"
    stale.parent.mkdir(parents=True)
    stale.write_text(CA)
    egress.write_upstream_cas()
    assert (egress.dir / "upstream-ca" / "git.example.test.crt").read_text() == CA
    assert not stale.exists()


def test_a_missing_ca_stops_box_up(make_box):
    describe()
    (config.PATH.parent / "ca.pem").unlink()
    egress = load(make_box, SELF)
    egress.dir.mkdir(parents=True)
    with pytest.raises(Fail, match="is not a file"):
        egress.write_upstream_cas()


def test_glab_gets_the_hosts_port(make_box):
    describe()
    # Without the port: glab compares it with the remotes' hosts.
    assert "GITLAB_HOST=git.example.test" in load(make_box, SELF).environment()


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


# API keys (box.toml: api_keys)

REQUESTY = '\n[api_keys."router.eu.requesty.ai"]\nenv = "REQUESTY_API_KEY"\n'
ANTHROPIC = (
    '\n[api_keys."api.anthropic.com"]\nheader = "x-api-key"\nformat = "{}"\n'
    'env = "ANTHROPIC_API_KEY"\n'
)


def keyed_box(make_box, keys, repos=None):
    box = make_box(repos=repos)
    with (box / "box.toml").open("a") as f:
        f.write(keys)
    return Box(str(box))


def test_an_api_key_alone_gets_the_proxy(make_box):
    box = keyed_box(make_box, REQUESTY)
    [key] = box.egress.keys
    [token] = key.tokens
    assert token.attributes == [
        "service", "agent-containers", "id", ID,
        "key", "api_key", "host", "router.eu.requesty.ai",
    ]  # fmt: skip
    assert token.podman == "agent-containers-demo-key-router.eu.requesty.ai"
    caddyfile = box.egress.caddyfile()
    assert leftovers(caddyfile) == []
    site = caddyfile[caddyfile.index("router.eu.requesty.ai {") :]
    # Default: Authorization, Bearer; read from the tmpfs at each request.
    assert 'request_header Authorization "{file./run/egress-tokens/key-0}"' in site
    assert "import upstream router.eu.requesty.ai" in site
    proxy = box.units(False)["agent-containers-demo-egress-proxy.container"]
    assert "alias=router.eu.requesty.ai" in proxy
    assert (
        "Secret=agent-containers-demo-key-router.eu.requesty.ai,type=env,target=TOKEN_0"
        in proxy
    )
    assert 'printf "Bearer %%s" "$TOKEN_0" >/run/egress-tokens/key-0; ' in proxy
    assert "unset TOKEN_0; exec caddy" in proxy
    assert "REQUESTY_API_KEY=replaced-by-the-egress-proxy" in box.egress.environment()


def test_an_api_key_in_its_own_header_and_format(make_box):
    box = keyed_box(make_box, ANTHROPIC, repos=GITHUB)
    # The git token comes first; the key takes the next index.
    [token] = box.egress.keys[0].tokens
    assert token.index == 1
    assert 'request_header x-api-key "{file./run/egress-tokens/key-1}"' in (
        box.egress.caddyfile()
    )
    proxy = box.units(False)["agent-containers-demo-egress-proxy.container"]
    assert 'printf "%%s" "$TOKEN_1" >/run/egress-tokens/key-1; ' in proxy
    assert "unset TOKEN_0 TOKEN_1; " in proxy


def test_the_ca_covers_the_key_hosts(make_box):
    box = keyed_box(make_box, REQUESTY + ANTHROPIC)
    box.egress.dir.mkdir(parents=True)
    box.egress.write_ca()
    names = (box.egress.ca / "names").read_text().split()
    assert names == ["api.anthropic.com", "router.eu.requesty.ai"]


@pytest.mark.parametrize(
    ("keys", "message"),
    [
        ('[api_keys."x.example.com"]\nformat = "Bearer $KEY {}"\n', "format"),
        ('[api_keys."x.example.com"]\nformat = "Bearer"\n', "format"),
        ('[api_keys."x.example.com"]\nheader = "Bad Header"\n', "header"),
        ('[api_keys."x.example.com"]\nenv = "lower"\n', "env"),
        ('[api_keys."x.example.com"]\nheaders = "x"\n', "unknown key headers"),
        ('[api_keys."localhost"]\n', "not a host name"),
        ("api_keys = { x = 1 }\n", "not a host name"),
        ('[api_keys."api.github.com"]\n', "repos.toml"),
    ],
)
def test_wrong_api_keys_are_refused(make_box, keys, message):
    with pytest.raises(Fail, match=message):
        keyed_box(make_box, "\n" + keys, repos=GITHUB)


# Logins (box.toml: logins)


def login_box(make_box, logins='logins = ["claude"]\n', repos=None, extra=""):
    box = make_box(repos=repos)
    with (box / "box.toml").open("a") as f:
        f.write(logins + extra)
    return Box(str(box))


def test_a_login_alone_gets_the_proxy_and_its_hosts(make_box):
    box = login_box(make_box)
    [login] = box.egress.logins
    assert login.attributes == [
        "service", "agent-containers", "id", ID,
        "key", "login", "host", "platform.claude.com",
    ]  # fmt: skip
    proxy = box.units(False)["agent-containers-demo-egress-proxy.container"]
    for name in ("platform.claude.com", "api.anthropic.com", "mcp-proxy.anthropic.com"):
        assert f"alias={name}" in proxy
    caddyfile = box.egress.caddyfile()
    assert leftovers(caddyfile) == []
    endpoint = caddyfile[caddyfile.index("platform.claude.com {") :]
    assert "handle /v1/oauth/token {\n\t\treverse_proxy 127.0.0.1:8090" in endpoint
    assert (
        "http://:8091 {\n\tbind 127.0.0.1\n\timport upstream platform.claude.com"
        in (caddyfile)
    )
    api = caddyfile[caddyfile.index("api.anthropic.com {") :].split("\n}")[0]
    # Only the placeholder becomes the token; other credentials pass.
    assert '@login header Authorization "Bearer sk-ant-oat01-proxy-managed"' in api
    assert (
        'request_header @login Authorization "{file./run/egress-tokens/login-claude-access}"'
        in api
    )


def test_a_login_gets_the_keeper_and_the_sync(make_box):
    box = login_box(make_box)
    proxy = box.units(False)["agent-containers-demo-egress-proxy.container"]
    assert leftovers(proxy) == []
    assert "Image=localhost/agent-containers-egress-proxy" in proxy
    assert "Wants=agent-containers-demo-login-sync.timer" in proxy
    assert "run/egress-proxy/logins.json:/etc/caddy/logins.json:ro,z" in proxy
    assert (
        "python3 /usr/local/bin/keeper.py /etc/caddy/logins.json & exec caddy" in proxy
    )
    sync = (
        f"{_egress.SYNC} agent-containers-demo-egress-proxy "
        "/run/egress-tokens/login-claude-refresh "
        '"agent-containers demo login platform.claude.com" '
        f"service agent-containers id {ID} key login host platform.claude.com"
    )
    assert f"ExecStartPost=-{sync}" in proxy
    assert f"ExecStop=-{sync}" in proxy
    plain = box.plain_units()
    assert sorted(plain) == [
        "agent-containers-demo-login-sync.service",
        "agent-containers-demo-login-sync.timer",
    ]
    assert f"ExecStart={sync}" in plain["agent-containers-demo-login-sync.service"]
    timer = plain["agent-containers-demo-login-sync.timer"]
    assert "PartOf=agent-containers-demo-egress-proxy.service" in timer
    for text in plain.values():
        assert leftovers(text) == []
    [login] = box.egress.logins
    assert login.keeper() == {
        "name": "claude",
        "host": "platform.claude.com",
        "path": "/v1/oauth/token",
        "hosts": ["api.anthropic.com", "mcp-proxy.anthropic.com"],
        "upstreams": {
            "platform.claude.com": 8091,
            "api.anthropic.com": 8092,
            "mcp-proxy.anthropic.com": 8093,
        },
        "access": "sk-ant-oat01-proxy-managed",
        "refresh": "sk-ant-ort01-proxy-managed",
        "access_file": "/run/egress-tokens/login-claude-access",
        "refresh_file": "/run/egress-tokens/login-claude-refresh",
    }


def test_without_a_login_no_keeper_and_no_sync(make_box):
    box = Box(str(make_box(repos=GITHUB)))
    proxy = box.units(False)["agent-containers-demo-egress-proxy.container"]
    assert leftovers(proxy) == []
    assert "/usr/local/bin/keeper.py" not in proxy
    assert "login-sync.sh" not in proxy
    assert "Wants=agent-containers-demo-login-sync" not in proxy
    assert box.plain_units() == {}


@pytest.mark.parametrize(
    ("logins", "extra", "message"),
    [
        ('logins = ["nobody"]\n', "", "unknown login 'nobody'"),
        ('logins = ["claude", "claude"]\n', "", "twice"),
        (
            'logins = ["claude"]\n',
            '\n[api_keys."api.anthropic.com"]\nheader = "x-api-key"\n',
            "api.anthropic.com already",
        ),
    ],
)
def test_wrong_logins_are_refused(make_box, logins, extra, message):
    with pytest.raises(Fail, match=message):
        login_box(make_box, logins, extra=extra)


def test_every_preset_is_complete():
    agents = {"token_endpoint", "hosts", "access", "refresh", "tested"}
    for name, preset in _egress.login_presets().items():
        assert set(preset) in ({"url", "tested"}, agents), name
        assert "url" in preset or "/" in preset["token_endpoint"]


def test_a_login_on_its_own_token_host_is_one_site(make_box):
    # A server that is its own authorization server.
    own = (
        '\n[custom_logins.own]\ntoken_endpoint = "mcp.own.example/token"\n'
        'hosts = ["mcp.own.example"]\n'
    )
    box = login_box(make_box, 'logins = ["own"]\n', extra=own)
    caddyfile = box.egress.caddyfile()
    assert leftovers(caddyfile) == []
    assert caddyfile.count("mcp.own.example {") == 1
    site = caddyfile[caddyfile.index("mcp.own.example {") :].split("\n}\n")[0]
    assert "handle /token {\n\t\treverse_proxy 127.0.0.1:8090" in site
    assert '\t\t@login header Authorization "Bearer own-proxy-managed-access"' in site
    proxy = box.units(False)["agent-containers-demo-egress-proxy.container"]
    assert proxy.count("alias=mcp.own.example") == 1


CUSTOM = """
[custom_logins.notes]
token_endpoint = "auth.notes.example/oauth/token"
hosts = ["mcp.notes.example"]
"""


def test_a_custom_login_gets_placeholders_of_its_own(make_box):
    box = login_box(make_box, 'logins = ["claude", "notes"]\n', extra=CUSTOM)
    _, notes = box.egress.logins
    assert (notes.host, notes.path, notes.hosts) == (
        "auth.notes.example",
        "/oauth/token",
        ["mcp.notes.example"],
    )
    assert (notes.access, notes.refresh) == (
        "notes-proxy-managed-access",
        "notes-proxy-managed-refresh",
    )
    assert notes.ports == {"auth.notes.example": 8094, "mcp.notes.example": 8095}
    assert leftovers(box.egress.caddyfile()) == []


def test_a_custom_login_is_off_until_logins_names_it(make_box):
    box = login_box(make_box, 'logins = ["claude"]\n', extra=CUSTOM)
    assert [g.name for g in box.egress.logins] == ["claude"]


ENTRY = '[custom_logins.x]\ntoken_endpoint = "a.example/t"\nhosts = ["a.example"]\n'


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        (ENTRY.replace(".x]", ".claude]"), "has a login of this name"),
        (ENTRY.replace("a.example/t", "a.example"), "token_endpoint"),
        (ENTRY.replace('["a.example"]', "[]"), "hosts"),
        (ENTRY.replace('["a.example"]', '["a b"]'), "hosts"),
        (ENTRY + 'access = "a\\"b"\n', "access"),
        (ENTRY + 'scope = "all"\n', "unknown key scope"),
        (ENTRY.replace(".x]", ".X]"), "a name of"),
    ],
)
def test_wrong_custom_logins_are_refused(make_box, entry, message):
    with pytest.raises(Fail, match=message):
        login_box(make_box, 'logins = ["x"]\n', extra="\n" + entry)


# Logins by an MCP server's url: box up looks them up


MIRO_LIKE = {
    "https://mcp.example.com/.well-known/oauth-protected-resource": {
        "resource": "https://mcp.example.com/",
        "authorization_servers": ["https://auth.example.com/tenant"],
    },
    "https://auth.example.com/.well-known/oauth-authorization-server/tenant": {
        "issuer": "https://auth.example.com/tenant",
        "token_endpoint": "https://auth.example.com/tenant/token",
        "authorization_endpoint": "https://auth.example.com/tenant/authorize",
        "registration_endpoint": "https://auth.example.com/tenant/register",
        "scopes_supported": ["read", "write"],
        "code_challenge_methods_supported": ["S256"],
    },
}
BY_URL = '\n[custom_logins.example]\nurl = "https://mcp.example.com/mcp"\n'


@pytest.fixture
def published(monkeypatch):
    """The servers' published metadata; records what was asked."""
    documents, asked = dict(MIRO_LIKE), []

    def fetch(url, ca=None):
        asked.append(url)
        fetch.ca = ca
        return documents.get(url)

    def challenge(url, ca=None):
        """What the server's 401 names: documents["401 <url>"]."""
        asked.append(f"401 {url}")
        return documents.get(f"401 {url}")

    monkeypatch.setattr(_egress, "fetch_json", fetch)
    monkeypatch.setattr(_egress, "fetch_challenge", challenge)
    return documents, asked


def test_discover_follows_the_metadata(published):
    _, asked = published
    assert _egress.discover("https://mcp.example.com/mcp") == {
        "token_endpoint": "auth.example.com/tenant/token",
        "hosts": ["mcp.example.com"],
        "authorization_endpoint": "https://auth.example.com/tenant/authorize",
        "registration_endpoint": "https://auth.example.com/tenant/register",
        "scope": "read write",
        "resource": "https://mcp.example.com/",
        "issuer": "https://auth.example.com/tenant",
        "iss_required": False,
    }
    # The path's own document first (RFC 9728), then the host's.
    assert asked[:2] == [
        "https://mcp.example.com/.well-known/oauth-protected-resource/mcp",
        "https://mcp.example.com/.well-known/oauth-protected-resource",
    ]


def test_discover_takes_openid_configuration(published):
    documents, _ = published
    documents["https://auth.example.com/tenant/.well-known/openid-configuration"] = (
        documents.pop(
            "https://auth.example.com/.well-known/oauth-authorization-server/tenant"
        )
    )
    found = _egress.discover("https://mcp.example.com/mcp")
    assert found["token_endpoint"] == "auth.example.com/tenant/token"


def test_reading_a_box_asks_no_server(make_box, monkeypatch):
    def refuse(url):
        raise AssertionError(f"asked {url}")

    monkeypatch.setattr(_egress, "fetch_json", refuse)
    box = login_box(make_box, 'logins = ["example"]\n', extra=BY_URL)
    box.units(False)
    box.egress.caddyfile()


def test_box_up_looks_the_login_up_and_keeps_it(make_box, published):
    box = login_box(make_box, 'logins = ["example"]\n', extra=BY_URL)
    box.egress.discover_logins()
    [login] = box.egress.logins
    assert (login.host, login.path, login.hosts) == (
        "auth.example.com",
        "/tenant/token",
        ["mcp.example.com"],
    )
    assert login.attributes[-2:] == ["host", "auth.example.com"]
    caddyfile = box.egress.caddyfile()
    assert leftovers(caddyfile) == []
    assert "/tenant/token /tenant/authorize /tenant/register" in caddyfile
    # The next read takes what box up found, without asking.
    documents, asked = published
    documents.clear()
    count = len(asked)
    again = Box(str(box.dir))
    assert [g.host for g in again.egress.logins] == ["auth.example.com"]
    assert len(asked) == count


def test_a_login_never_found_blocks_its_host(make_box, published, capsys):
    published[0].clear()
    box = login_box(make_box, 'logins = ["example"]\n', extra=BY_URL)
    box.egress.discover_logins()
    assert box.egress.logins == []
    assert "blocks mcp.example.com" in capsys.readouterr().err
    caddyfile = box.egress.caddyfile()
    site = caddyfile[caddyfile.index("mcp.example.com {") :]
    assert 'respond "the egress proxy has not found the login example yet' in site
    proxy = box.units(False)["agent-containers-demo-egress-proxy.container"]
    assert "alias=mcp.example.com" in proxy
    assert "keeper.py" not in proxy.split("Exec=")[1]
    assert box.plain_units() == {}


def test_a_login_found_before_stays_when_the_server_is_away(
    make_box, published, capsys
):
    box = login_box(make_box, 'logins = ["example"]\n', extra=BY_URL)
    box.egress.discover_logins()
    published[0].clear()
    box = Box(str(box.dir))
    box.egress.discover_logins()
    assert [g.host for g in box.egress.logins] == ["auth.example.com"]
    assert "using what box up found last" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ('url = "http://mcp.example.com/"\n', "url"),
        ('url = "https://mcp.example.com/"\nhosts = ["a.example"]\n', "not both"),
        (
            'url = "https://mcp.example.com/"\naccess = "abcdefghij"\n',
            "no placeholders",
        ),
    ],
)
def test_wrong_urls_are_refused(make_box, entry, message):
    with pytest.raises(Fail, match=message):
        login_box(make_box, 'logins = ["x"]\n', extra="\n[custom_logins.x]\n" + entry)


def found_box(make_box, published):
    box = login_box(make_box, 'logins = ["example"]\n', extra=BY_URL)
    box.egress.discover_logins()
    return box


def test_the_proxys_login_hides_the_login_from_the_sandbox(make_box, published):
    box = found_box(make_box, published)
    caddyfile = box.egress.caddyfile()
    assert leftovers(caddyfile) == []
    server = caddyfile[caddyfile.index("mcp.example.com {") :].split("\n}\n")[0]
    # The server: always the access token, no WWW-Authenticate, no metadata.
    assert (
        '\t\trequest_header Authorization "{file./run/egress-tokens/login-example-access}"'
        in server
    )
    assert "\t\t\t\t-WWW-Authenticate\n\t\t\t\tdefer" in server
    # Without a token 503, never a request without one.
    assert "\t\t\ttry_files /run/egress-tokens/login-example-access" in server
    assert "has no token for example" in server
    assert "@login_example path /.well-known/oauth-protected-resource*" in server
    assert 'agent-containers box login example" 403' in server
    # The authorization server: its endpoints blocked, no token set.
    auth = caddyfile[caddyfile.index("auth.example.com {") :].split("\n}\n")[0]
    assert "/tenant/token /tenant/authorize /tenant/register" in auth
    assert "request_header" not in auth
    # The keeper reaches both through Caddy.
    [login] = box.egress.logins
    assert sorted(login.ports) == ["auth.example.com", "mcp.example.com"]
    for host, port in login.ports.items():
        assert (
            f"http://:{port} {{\n\tbind 127.0.0.1\n\timport upstream {host}"
            in caddyfile
        )


def test_the_proxys_login_tells_the_keeper_how_to_log_in(make_box, published):
    box = found_box(make_box, published)
    [login] = box.egress.logins
    keeper = login.keeper()
    assert keeper["proxy"] is True
    assert keeper["token_endpoint"] == "https://auth.example.com/tenant/token"
    assert (
        keeper["authorization_endpoint"] == "https://auth.example.com/tenant/authorize"
    )
    assert keeper["registration_endpoint"] == "https://auth.example.com/tenant/register"
    assert (keeper["scope"], keeper["resource"]) == (
        "read write",
        "https://mcp.example.com/",
    )
    assert keeper["pending_file"] == "/run/egress-tokens/login-example-pending"
    # The sandbox gets no placeholder: the agent never sees a token.
    assert "example" not in box.egress.environment()


def test_a_login_found_by_an_older_box_up_is_found_again(make_box, published):
    box = login_box(make_box, 'logins = ["example"]\n', extra=BY_URL)
    found = box.dir / "run" / "egress-proxy" / "logins" / "example.json"
    found.parent.mkdir(parents=True)
    found.write_text(
        '{"token_endpoint": "auth.example.com/tenant/token", "hosts": ["mcp.example.com"]}'
    )
    assert Box(str(box.dir)).egress.logins == []


# A login by url on a hoster's host: GitLab's MCP server on gitlab.com

GITLAB_MCP = {
    "https://gitlab.com/.well-known/oauth-protected-resource/api/v4/mcp": {
        "resource": "https://gitlab.com/api/v4/mcp",
        "authorization_servers": ["https://gitlab.com"],
        "scopes_supported": ["mcp"],
    },
    "https://gitlab.com/.well-known/oauth-authorization-server": {
        "issuer": "https://gitlab.com",
        "authorization_endpoint": "https://gitlab.com/oauth/authorize",
        "token_endpoint": "https://gitlab.com/oauth/token",
        "registration_endpoint": "https://gitlab.com/oauth/register",
        "code_challenge_methods_supported": ["plain", "S256"],
    },
}
BY_GITLAB = '\n[custom_logins.gitlab-mcp]\nurl = "https://gitlab.com/api/v4/mcp"\n'
GITLAB_REPO = '[[repos]]\nurl = "https://gitlab.com/group/project.git"\n'


@pytest.fixture
def gitlab_published(published):
    documents, _ = published
    documents.clear()
    documents.update(GITLAB_MCP)
    return published


def gitlab_box(make_box, repos=None):
    box = login_box(make_box, 'logins = ["gitlab-mcp"]\n', repos=repos, extra=BY_GITLAB)
    box.egress.discover_logins()
    return box


def site_of(caddyfile, name):
    return caddyfile[caddyfile.index(f"\n{name} {{") :].split("\n}\n")[0]


def test_the_token_goes_only_to_the_servers_path(make_box, gitlab_published):
    box = gitlab_box(make_box)
    [login] = box.egress.logins
    assert login.server_path == "/api/v4/mcp"
    caddyfile = box.egress.caddyfile()
    assert leftovers(caddyfile) == []
    site = site_of(caddyfile, "gitlab.com")
    assert "@login_gitlab_mcp_server path /api/v4/mcp /api/v4/mcp/*" in site
    assert "/oauth/token /oauth/authorize /oauth/register" in site
    # Everything else passes as the sandbox sends it, without the token.
    rest = site[site.rindex("\thandle {") :]
    assert "request_header" not in rest


def test_a_login_shares_the_hosters_site(make_box, gitlab_published):
    box = gitlab_box(make_box, repos=GITLAB_REPO)
    caddyfile = box.egress.caddyfile()
    assert leftovers(caddyfile) == []
    assert caddyfile.count("\ngitlab.com {") == 1
    site = site_of(caddyfile, "gitlab.com")
    # The login's rules first, then the repository's, then the API's.
    order = [
        site.index("@login_gitlab_mcp path"),
        site.index("@login_gitlab_mcp_server path /api/v4/mcp"),
        site.index("@repo_0 path /group/project.git"),
        site.index("@api path /api/v4/*"),
    ]
    assert order == sorted(order)
    # The keeper still reaches gitlab.com through its own listener.
    [login] = box.egress.logins
    port = login.ports["gitlab.com"]
    assert (
        f"http://:{port} {{\n\tbind 127.0.0.1\n\timport upstream gitlab.com"
        in caddyfile
    )
    proxy = box.units(False)["agent-containers-demo-egress-proxy.container"]
    assert proxy.count("alias=gitlab.com") == 1


def test_a_login_for_the_whole_host_does_not_share_it(make_box, published):
    documents, _ = published
    documents.clear()
    documents.update(
        {
            "https://gitlab.com/.well-known/oauth-protected-resource": {
                "resource": "https://gitlab.com/",
                "authorization_servers": ["https://gitlab.com"],
            },
            **{k: v for k, v in GITLAB_MCP.items() if "authorization-server" in k},
        }
    )
    whole = '\n[custom_logins.gitlab-mcp]\nurl = "https://gitlab.com/"\n'
    # Refused already when reading the box: its url names the whole host.
    with pytest.raises(Fail, match="one way only"):
        login_box(make_box, 'logins = ["gitlab-mcp"]\n', repos=GITLAB_REPO, extra=whole)


def test_a_login_not_found_yet_blocks_only_its_path(make_box, published):
    published[0].clear()
    box = gitlab_box(make_box, repos=GITLAB_REPO)
    assert box.egress.logins == []
    caddyfile = box.egress.caddyfile()
    assert leftovers(caddyfile) == []
    assert caddyfile.count("\ngitlab.com {") == 1
    site = site_of(caddyfile, "gitlab.com")
    assert "/api/v4/mcp /api/v4/mcp/*" in site
    assert "has not found the login gitlab-mcp yet" in site
    assert "@repo_0 path /group/project.git" in site


# A login by url on a self-managed host (config.toml)

SM = "https://git.example.test:8443"
SELF_MCP = {
    f"{SM}/.well-known/oauth-protected-resource/api/v4/mcp": {
        "resource": f"{SM}/api/v4/mcp",
        "authorization_servers": [SM],
        "scopes_supported": ["mcp"],
    },
    f"{SM}/.well-known/oauth-authorization-server": {
        "issuer": SM,
        "authorization_endpoint": f"{SM}/oauth/authorize",
        "token_endpoint": f"{SM}/oauth/token",
        "registration_endpoint": f"{SM}/oauth/register",
        "code_challenge_methods_supported": ["S256"],
    },
}
BY_SELF = (
    '\n[custom_logins.lab-mcp]\nurl = "https://git.example.test:8443/api/v4/mcp"\n'
)


@pytest.fixture
def self_published(published):
    documents, _ = published
    documents.clear()
    documents.update(SELF_MCP)
    return published


def self_box(make_box, repos=None):
    describe()
    box = login_box(make_box, 'logins = ["lab-mcp"]\n', repos=repos, extra=BY_SELF)
    box.egress.discover_logins()
    return box


def test_discover_on_a_self_managed_host_takes_its_ca_and_port(
    make_box, self_published
):
    box = self_box(make_box)
    assert _egress.fetch_json.ca == config.PATH.parent / "ca.pem"
    [login] = box.egress.logins
    # Names without the port: the aliases, the keeper's hosts.
    assert (login.host, login.path, login.hosts) == (
        "git.example.test",
        "/oauth/token",
        ["git.example.test"],
    )
    assert login.authorization_endpoint == f"{SM}/oauth/authorize"
    assert login.server_path == "/api/v4/mcp"


def test_a_login_alone_on_a_self_managed_host(make_box, self_published):
    box = self_box(make_box)
    caddyfile = box.egress.caddyfile()
    assert leftovers(caddyfile) == []
    # Its endpoints name the port; the sandbox reaches none of them.
    assert "/oauth/token /oauth/authorize /oauth/register\n" in caddyfile
    assert "git.example.test, git.example.test:8443 {" in caddyfile
    upstream = (
        "import upstream_host git.example.test 8443 "
        "/etc/caddy/upstream-ca/git.example.test.crt"
    )
    # The rest of the host and the keeper's listener; the server's path
    # with the step-up rules in its reverse_proxy.
    assert caddyfile.count(upstream) == 2
    lan = "import lan_upstream git.example.test 8443 /etc/caddy/upstream-ca/"
    assert f"{lan}git.example.test.crt\n\t\t\t\timport step_up lab-mcp" in caddyfile
    assert "import upstream git.example.test\n" not in caddyfile
    box.egress.dir.mkdir(parents=True, exist_ok=True)
    box.egress.write_upstream_cas()
    assert (box.egress.dir / "upstream-ca" / "git.example.test.crt").read_text() == CA


def test_a_login_shares_a_self_managed_hosters_site(make_box, self_published):
    box = self_box(make_box, repos=SELF)
    caddyfile = box.egress.caddyfile()
    assert leftovers(caddyfile) == []
    assert caddyfile.count("\ngit.example.test, git.example.test:8443 {") == 1
    site = site_of(caddyfile, "git.example.test, git.example.test:8443")
    order = [
        site.index("@login_lab_mcp path"),
        site.index("@login_lab_mcp_server path /api/v4/mcp /api/v4/mcp/*"),
        site.index("@repo_0 path /g/p.git"),
        site.index("@api path /api/v4/*"),
    ]
    assert order == sorted(order)
    server = site[site.index("handle @login_lab_mcp_server") :]
    assert "import lan_upstream git.example.test 8443" in server.split("\n\t}\n")[0]


@pytest.mark.parametrize(
    ("url", "described", "error"),
    [
        ("https://git.example.test:8443/api/v4/mcp", False, "describe the host first"),
        ("https://git.example.test/api/v4/mcp", True, "on port 8443, not 443"),
        ("https://git.example.test:9443/api/v4/mcp", True, "on port 8443, not 9443"),
        ("https://user@mcp.example.com/mcp", False, "https://<host>"),
    ],
)
def test_a_url_on_another_port_needs_its_host_described(
    make_box, url, described, error
):
    if described:
        describe()
    entry = f'\n[custom_logins.lab-mcp]\nurl = "{url}"\n'
    with pytest.raises(Fail, match=re.escape(error)):
        login_box(make_box, 'logins = ["lab-mcp"]\n', extra=entry)


def test_discover_refuses_another_port_of_the_server(self_published):
    documents, _ = self_published
    documents[f"{SM}/.well-known/oauth-authorization-server"]["token_endpoint"] = (
        "https://git.example.test:9443/oauth/token"
    )
    with pytest.raises(Fail, match="token endpoint is no https URL"):
        _egress.discover(f"{SM}/api/v4/mcp", config.PATH.parent / "ca.pem")


def test_discover_takes_the_metadata_its_401_names(published):
    documents, asked = published
    named = "https://mcp.example.com/meta/resource.json"
    documents[named] = documents.pop(
        "https://mcp.example.com/.well-known/oauth-protected-resource"
    )
    documents["401 https://mcp.example.com/mcp"] = named
    found = _egress.discover("https://mcp.example.com/mcp")
    assert found["token_endpoint"] == "auth.example.com/tenant/token"
    # The well-known URLs first; the request to the server only without them.
    assert asked.index("401 https://mcp.example.com/mcp") > asked.index(
        "https://mcp.example.com/.well-known/oauth-protected-resource"
    )


def test_discover_ignores_metadata_on_another_host(published):
    documents, _ = published
    named = "https://elsewhere.example.net/resource.json"
    documents[named] = documents.pop(
        "https://mcp.example.com/.well-known/oauth-protected-resource"
    )
    documents["401 https://mcp.example.com/mcp"] = named
    with pytest.raises(Fail, match="nor named by its 401"):
        _egress.discover("https://mcp.example.com/mcp")


AS = "https://auth.example.com/.well-known/oauth-authorization-server/tenant"


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"issuer": "https://auth.example.com/tenant/"}, "names the issuer"),
        ({"issuer": None}, "names the issuer"),
        ({"code_challenge_methods_supported": None}, "no PKCE with S256"),
        ({"code_challenge_methods_supported": ["plain"]}, "no PKCE with S256"),
    ],
)
def test_discover_refuses_what_the_spec_forbids(published, change, error):
    documents, _ = published
    documents[AS] = {**documents[AS], **change}
    with pytest.raises(Fail, match=error):
        _egress.discover("https://mcp.example.com/mcp")


@pytest.mark.parametrize(
    ("got", "required", "error"),
    [
        ({"code": "c", "state": "s"}, False, None),
        ({"code": "c", "iss": "https://auth.example.com/tenant"}, True, None),
        ({"code": "c", "iss": "https://evil.example.net"}, False, "another server"),
        ({"code": "c", "iss": "https://auth.example.com/tenant/"}, False, "another"),
        ({"code": "c"}, True, "names no issuer"),
        # An error from another server: refused, its text not shown.
        (
            {"error": "go to evil.example.net", "iss": "https://x.example"},
            False,
            "another",
        ),
        ({"error": "access_denied"}, False, "no login: access_denied"),
    ],
)
def test_box_login_checks_the_browsers_answer(got, required, error):
    from types import SimpleNamespace

    from cli.commands.box.login import check_answer

    target = SimpleNamespace(
        name="example", issuer="https://auth.example.com/tenant", iss_required=required
    )
    if error is None:
        check_answer(target, got)
        return
    with pytest.raises(Fail, match=error) as e:
        check_answer(target, got)
    assert "evil" not in str(e.value)
