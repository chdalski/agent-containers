"""box repo add|list: repos.toml written and compared with the volume."""

import tomllib
from types import SimpleNamespace

import pytest

from cli.commands.box import _repos, repo
from cli.commands.box._box import Box
from cli.common import Fail

REPOS = """# The box's repositories.
[[repos]]
url = "git@github.com:owner/app.git"

# Hosts below.
[hosts."github.com"]
api = true
"""


def args(box, **values):
    defaults = {"box_dir": str(box), "url": "", "name": "", "deploy_key": False}
    return SimpleNamespace(**{**defaults, **values})


def test_add_puts_the_entry_before_the_hosts_and_keeps_the_rest(make_box):
    box = make_box(repos=REPOS)
    repo.add(args(box, url="git@github.com:owner/lib.git", deploy_key=True))
    text = (box / "repos.toml").read_text()
    assert text.startswith("# The box's repositories.\n")
    assert "# Hosts below." in text
    assert text.index('url = "git@github.com:owner/lib.git"') < text.index(
        '[hosts."github.com"]'
    )
    settings = tomllib.loads(text)
    assert settings["repos"][1] == {
        "url": "git@github.com:owner/lib.git",
        "deploy_key": True,
    }
    assert settings["hosts"]["github.com"] == {"api": True}


def test_add_writes_a_repos_toml_when_there_is_none(make_box):
    box = make_box()
    repo.add(args(box, url="https://codeberg.org/someone/tool.git", name="tool2"))
    settings = tomllib.loads((box / "repos.toml").read_text())
    assert settings["repos"] == [
        {"url": "https://codeberg.org/someone/tool.git", "name": "tool2"}
    ]


@pytest.mark.parametrize(
    "url, name",
    [
        ("https://github.com/owner/app.git", ""),  # the same repository
        ("https://github.com/other/app.git", ""),  # the same directory
        ("https://github.com/owner/x.git", "a/b"),  # no directory name
        ("ftp://github.com/owner/x.git", ""),  # no repository URL
    ],
)
def test_add_refuses_and_changes_nothing(make_box, url, name):
    box = make_box(repos=REPOS)
    with pytest.raises(Fail):
        repo.add(args(box, url=url, name=name))
    assert (box / "repos.toml").read_text() == REPOS


def test_add_refuses_a_deploy_key_for_https(make_box):
    box = make_box(repos=REPOS)
    with pytest.raises(Fail, match="deploy_key needs an SSH URL"):
        repo.add(args(box, url="https://github.com/owner/x.git", deploy_key=True))
    assert (box / "repos.toml").read_text() == REPOS


def test_add_names_the_entry_its_way_needs(make_box, capsys):
    box = make_box(repos=REPOS)
    repo.add(args(box, url="git@gitlab.com:group/sub/project.git", deploy_key=True))
    out = capsys.readouterr().out
    assert "/workspace/repos/project" in out
    assert "SSH proxy" in out
    assert "deploy key for group/sub/project on gitlab.com" in out
    repo.add(args(box, url="git@gitlab.com:group/other.git"))
    assert "SSH key for gitlab.com" in capsys.readouterr().out
    repo.add(args(box, url="https://codeberg.org/someone/tool.git"))
    out = capsys.readouterr().out
    assert "direct, no token" in out and "needs" not in out


def test_way_follows_the_scheme_and_the_host_type(make_box):
    box = Box(
        str(
            make_box(
                repos=REPOS
                + '[[repos]]\nurl = "https://github.com/owner/lib.git"\n'
                + '[[repos]]\nurl = "https://codeberg.org/someone/tool.git"\n'
            )
        )
    )
    assert [box.repos.way(r) for r in box.repos.repos] == ["ssh", "proxy", "direct"]


def test_list_compares_repos_toml_with_the_volume(make_box, monkeypatch, capsys):
    box = make_box(
        repos=REPOS + '[[repos]]\nurl = "https://github.com/owner/lib.git"\n'
    )
    monkeypatch.setattr(repo, "cloned_names", lambda b: {"app", "old"})
    repo.list_repos(args(box))
    lines = capsys.readouterr().out.splitlines()
    app = next(line for line in lines if line.strip().startswith("app "))
    lib = next(line for line in lines if line.strip().startswith("lib "))
    old = next(line for line in lines if line.strip().startswith("old "))
    assert "cloned" in app and "ssh" in app
    assert "not cloned yet" in lib and "proxy" in lib
    assert "not in repos.toml" in old
    assert any("deletes no repository" in line for line in lines)
    assert any("box up" in line for line in lines)


def test_list_without_a_readable_volume(make_box, monkeypatch, capsys):
    box = make_box(repos=REPOS)
    monkeypatch.setattr(repo, "cloned_names", lambda b: None)
    repo.list_repos(args(box))
    out = capsys.readouterr().out
    assert "unknown" in out and "could not read the volume" in out


def test_list_writes_nothing(make_box, monkeypatch):
    box = make_box(repos=REPOS)
    monkeypatch.setattr(repo, "cloned_names", lambda b: set())
    before = sorted(p.relative_to(box) for p in box.rglob("*"))
    repo.list_repos(args(box))
    assert sorted(p.relative_to(box) for p in box.rglob("*")) == before


def test_add_checks_the_file_it_writes(make_box):
    box = make_box(repos=REPOS)
    r = _repos.add(box, {"url": "git@github.com:owner/tool.git"})
    assert (r.name, r.scheme, r.host, r.path) == (
        "tool",
        "ssh",
        "github.com",
        "owner/tool",
    )
