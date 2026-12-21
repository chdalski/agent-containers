"""repos.toml: what it accepts, and how a former box's box.toml repo and
egress.toml become one."""

import tomllib
from pathlib import Path

import pytest

from cli import config
from cli.commands.box import _repos, _settings
from cli.commands.box._box import Box
from cli.common import Fail


def load(make_box, text, name="demo"):
    box = make_box(name, repos=text)
    return _repos.Repos.load(box, name)


@pytest.mark.parametrize(
    "url,parsed",
    [
        ("https://github.com/o/r.git", ("https", "github.com", "o/r", None)),
        ("https://github.com/o/r", ("https", "github.com", "o/r", None)),
        ("https://gitlab.com/g/sub/p.git/", ("https", "gitlab.com", "g/sub/p", None)),
        ("git@github.com:o/r.git", ("ssh", "github.com", "o/r", None)),
        ("ssh://git@git.example.org/g/p.git", ("ssh", "git.example.org", "g/p", None)),
        (
            "ssh://git@git.example.org:2224/g/p.git",
            ("ssh", "git.example.org", "g/p", 2224),
        ),
        (
            "https://git.example.org:8443/g/p.git",
            ("https", "git.example.org", "g/p", 8443),
        ),
    ],
)
def test_urls(url, parsed):
    assert _repos.parse_url(url) == parsed


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/o/r.git",  # no TLS
        "https://user@github.com/o/r.git",  # credentials in the URL
        "https://github.com/r.git",  # no owner
        "https://github.com/o/../r.git",
        "https://localhost/o/r.git",  # no dot
        "me@github.com:o/r.git",
        "ssh://git@git.example.org:0/g/p.git",
        "ssh://git@git.example.org:65536/g/p.git",
        "ssh://git@git.example.org:/g/p.git",
        "/srv/git/r.git",
    ],
)
def test_bad_urls(url):
    with pytest.raises(Fail):
        _repos.parse_url(url)


def test_an_ssh_repository_keeps_its_port(make_box):
    repos = load(
        make_box,
        '[[repos]]\nurl = "ssh://git@git.example.org:2224/g/a.git"\n'
        '[[repos]]\nurl = "ssh://git@git.example.org:2224/g/b.git"\n'
        '[[repos]]\nurl = "git@github.com:o/r.git"\n',
    )
    assert [(r.host, r.port) for r in repos.repos] == [
        ("git.example.org", 2224),
        ("git.example.org", 2224),
        ("github.com", None),
    ]


def test_defaults(make_box):
    repos = load(make_box, '[[repos]]\nurl = "https://github.com/o/r.git"\n')
    [repo] = repos.repos
    assert (repo.name, repo.deploy_key, repo.scheme) == ("r", False, "https")
    host = repos.hosts["github.com"]
    assert (host.type, host.api) == ("github", False)


def test_hosts_and_own_names(make_box):
    repos = load(
        make_box,
        '[[repos]]\nurl = "git@git.example.org:g/sub/p.git"\nname = "pp"\n'
        'deploy_key = true\n[hosts."git.example.org"]\ntype = "gitlab"\n'
        "api = true\n",
    )
    [repo] = repos.repos
    assert (repo.name, repo.deploy_key, repo.path) == ("pp", True, "g/sub/p")
    host = repos.hosts["git.example.org"]
    assert (host.type, host.api) == ("gitlab", True)


@pytest.mark.parametrize(
    "text",
    [
        '[[repos]]\nurl = "git@github.com:o/r.git"\nsecret = "own"\n',
        (
            '[[repos]]\nurl = "https://github.com/o/r.git"\n'
            '[hosts."github.com"]\nsecret = "project"\n'
        ),
    ],
)
def test_secret_is_gone_and_says_what_replaced_it(make_box, text):
    with pytest.raises(Fail, match="secret is gone.*deploy_key = true"):
        load(make_box, text)


def test_a_host_without_type_gets_no_token(make_box):
    repos = load(make_box, '[[repos]]\nurl = "https://codeberg.org/o/r.git"\n')
    assert repos.hosts["codeberg.org"].type == ""


@pytest.mark.parametrize(
    "text",
    [
        "[repos]\n",  # a table, not a list
        "nonsense = 1\n",
        '[[repos]]\nname = "x"\n',  # no url
        '[[repos]]\nurl = "https://github.com/o/r.git"\nbranch = "x"\n',
        '[[repos]]\nurl = "https://github.com/g/sub/r.git"\n',  # no subgroups
        '[[repos]]\nurl = "https://github.com/o/r.git"\nname = "../x"\n',
        '[[repos]]\nurl = "https://github.com/o/r.git"\ndeploy_key = true\n',  # https
        '[[repos]]\nurl = "git@github.com:o/r.git"\ndeploy_key = "yes"\n',
        (  # same directory
            '[[repos]]\nurl = "https://github.com/o/r.git"\n'
            '[[repos]]\nurl = "https://github.com/x/r.git"\n'
        ),
        (  # same repository
            '[[repos]]\nurl = "https://github.com/o/r.git"\n'
            '[[repos]]\nurl = "git@github.com:o/r.git"\nname = "r2"\n'
        ),
        (  # two ports on one host
            '[[repos]]\nurl = "ssh://git@git.example.org:2224/g/a.git"\n'
            '[[repos]]\nurl = "git@git.example.org:g/b.git"\n'
        ),
        (  # one port on two hosts
            '[[repos]]\nurl = "ssh://git@git.example.org:2224/g/a.git"\n'
            '[[repos]]\nurl = "ssh://git@git.example.net:2224/g/b.git"\n'
        ),
        '[hosts."github.com"]\ntype = "gitlab"\n',
        '[hosts."git.example.org"]\ntype = "github"\n',  # GitHub Enterprise
        '[hosts."git.example.org"]\ntype = "gitea"\n',
        '[hosts."codeberg.org"]\napi = true\n',  # api without a type
        '[hosts."github.com"]\napi = "yes"\n',
        '[hosts."github.com"]\nhost = "x"\n',
        '[hosts."not a host"]\n',
        "[[repos\n",  # no TOML
    ],
)
def test_invalid_files_fail(make_box, text):
    with pytest.raises(Fail):
        load(make_box, text)


# Former boxes

EGRESS = 'tokens = "proj"\n[github]\nrepos = ["o/r", "o/other"]\napi = true\n'


def former(make_box, repo, egress=EGRESS):
    box = make_box(egress=egress)
    if repo:
        toml = box / "box.toml"
        toml.write_text(
            toml.read_text() + f'\n# Repository the box works on.\nrepo = "{repo}"\n'
        )
    return box


def test_a_former_box_is_read_without_changing_it(make_box):
    box = former(make_box, "git@github.com:o/r.git")
    repos = Box(str(box)).repos
    assert repos.legacy
    # The SSH repo the proxy serves becomes its https URL, first.
    assert [r.url for r in repos.repos] == [
        "https://github.com/o/r.git",
        "https://github.com/o/other.git",
    ]
    # egress.toml's tokens named the entry; a lookup finds it without.
    assert repos.hosts["github.com"].api
    assert (box / "egress.toml").is_file()
    assert not (box / "repos.toml").exists()


def test_box_up_writes_repos_toml_and_removes_the_former_files(make_box):
    box = former(make_box, "git@github.com:o/r.git")
    b = Box(str(box))
    b.migrate()
    assert not (box / "egress.toml").exists()
    settings = (box / "box.toml").read_text()
    assert "repo" not in settings and "Repository the box works on" not in settings
    written = tomllib.loads((box / "repos.toml").read_text())
    assert written == {
        "repos": [
            {"url": "https://github.com/o/r.git"},
            {"url": "https://github.com/o/other.git"},
        ],
        "hosts": {"github.com": {"api": True}},
    }
    assert [r.url for r in Box(str(box)).repos.repos] == [r.url for r in b.repos.repos]
    assert not Box(str(box)).repos.legacy


def test_a_repo_the_proxy_does_not_serve_stays_as_it_is(make_box):
    box = former(make_box, "git@git.example.org:g/p.git", egress=None)
    Box(str(box)).migrate()
    written = tomllib.loads((box / "repos.toml").read_text())
    assert written["repos"] == [{"url": "git@git.example.org:g/p.git"}]


def test_a_self_managed_gitlab_moves_its_type_to_the_host(make_box):
    box = former(
        make_box, "", egress='[gitlab]\nhost = "git.example.org"\nrepos = ["g/p"]\n'
    )
    Box(str(box)).migrate()
    written = tomllib.loads((box / "repos.toml").read_text())
    assert "hosts" not in written
    assert config.git_hosts()["git.example.org"].type == "gitlab"
    assert Box(str(box)).repos.hosts["git.example.org"].type == "gitlab"


# Self-managed hosts: described in config.toml


SELF = '[[repos]]\nurl = "https://git.example.org/g/p.git"\n'


def describe(text):
    config.PATH.write_text(text)


def test_a_described_host_gets_its_type_ca_and_port(make_box):
    describe('[hosts."git.example.org"]\ntype = "gitlab"\nca = "ca.pem"\nport = 8443\n')
    host = load(make_box, SELF).hosts["git.example.org"]
    assert (host.type, host.ca, host.port) == (
        "gitlab", config.PATH.parent / "ca.pem", 8443,
    )  # fmt: skip
    assert host.self_managed and not host.api


def test_without_a_description_a_host_gets_no_token(make_box):
    repos = load(make_box, SELF)
    assert repos.way(repos.repos[0]) == "direct"


def test_api_stays_with_the_box(make_box):
    describe('[hosts."git.example.org"]\ntype = "gitlab"\n')
    repos = load(make_box, SELF + '[hosts."git.example.org"]\napi = true\n')
    assert repos.hosts["git.example.org"].api
    assert not load(make_box, SELF, name="other").hosts["git.example.org"].api


def test_an_https_url_names_the_hosts_port_or_none(make_box):
    describe('[hosts."git.example.org"]\ntype = "gitlab"\nport = 8443\n')
    good = '[[repos]]\nurl = "https://git.example.org:8443/g/p.git"\n'
    assert load(make_box, good).repos[0].port == 8443
    with pytest.raises(Fail, match="https port of git.example.org is 8443"):
        load(
            make_box,
            '[[repos]]\nurl = "https://git.example.org:9443/g/p.git"\n',
            name="b",
        )


@pytest.mark.parametrize(
    "text",
    [
        '[hosts."github.com"]\ntype = "github"\n',  # built in
        '[hosts."git.example.org"]\ntype = "github"\n',  # GitHub Enterprise
        '[hosts."git.example.org"]\n',  # no type
        '[hosts."git.example.org"]\ntype = "gitlab"\nport = 0\n',
        '[hosts."git.example.org"]\ntype = "gitlab"\nport = true\n',
        '[hosts."git.example.org"]\ntype = "gitlab"\nca = 1\n',
        '[hosts."git.example.org"]\ntype = "gitlab"\nsecret = "x"\n',
        '[hosts."not a host"]\ntype = "gitlab"\n',
    ],
)
def test_invalid_descriptions_fail(text):
    describe(text)
    with pytest.raises(Fail):
        config.git_hosts()


def test_a_type_in_repos_toml_moves_and_the_rest_stays(make_box):
    box = make_box(
        repos=SELF
        + '\n[hosts."git.example.org"]\ntype = "gitlab"\napi = true\n'
        + '\n[hosts."gitlab.com"]\ntype = "gitlab"\n'
    )
    b = Box(str(box))
    assert b.repos.hosts["git.example.org"].type == "gitlab"  # read as before
    b.migrate()
    written = tomllib.loads((box / "repos.toml").read_text())
    assert written["hosts"] == {"git.example.org": {"api": True}}
    assert list(config.git_hosts()) == ["git.example.org"]


def test_a_type_that_contradicts_the_description_fails(make_box):
    describe('[hosts."git.example.org"]\ntype = "gitlab"\n')
    with pytest.raises(Fail, match="git.example.org"):
        load(make_box, '[hosts."git.example.org"]\ntype = "gitea"\n')


def test_set_and_remove_keep_the_rest_of_config_toml():
    describe(
        '[boxes]\ndir = "~/boxes"\n\n# ours\n[hosts."a.example.org"]\ntype = "gitlab"\n'
    )
    host = config.GitHost("b.example.org", "gitlab", None, 8443)
    assert not config.set_git_host(host, "~/ca.pem")
    assert config.set_git_host(config.GitHost("a.example.org", "gitlab", None, 443))
    hosts = config.git_hosts()
    assert (hosts["b.example.org"].port, hosts["b.example.org"].ca) == (
        8443, Path("~/ca.pem").expanduser(),
    )  # fmt: skip
    assert config.remove_git_host("a.example.org")
    assert not config.remove_git_host("a.example.org")
    assert list(config.git_hosts()) == ["b.example.org"]
    assert config.load()["boxes"] == {"dir": "~/boxes"}


def test_a_box_without_repositories_gets_no_file(make_box):
    box = make_box()
    Box(str(box)).migrate()
    assert not (box / "repos.toml").exists()


def test_both_forms_at_once_fail(make_box):
    box = former(make_box, "", egress=EGRESS)
    (box / "repos.toml").write_text("")
    with pytest.raises(Fail, match="replaces it"):
        Box(str(box))


def test_new_writes_the_example_with_the_url(tmp_path):
    _repos.write(tmp_path, ["https://github.com/o/r.git"])
    text = (tmp_path / "repos.toml").read_text()
    assert text.startswith("# Repositories of this box")
    assert tomllib.loads(text) == {"repos": [{"url": "https://github.com/o/r.git"}]}
    _repos.write(tmp_path, [])
    assert tomllib.loads((tmp_path / "repos.toml").read_text()) == {}


def test_remove_key_takes_its_comment_along(tmp_path):
    (tmp_path / "box.toml").write_text(
        'name = "x"\n\n# about repo\n# more\nrepo = "u"\n\nsidecars = []\n'
    )
    _settings.remove_key(tmp_path, "repo")
    assert (tmp_path / "box.toml").read_text() == 'name = "x"\n\nsidecars = []\n'
