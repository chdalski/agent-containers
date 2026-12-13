"""init-workspace: its unit, and the list box up writes for it."""

from cli import quadlet
from cli.commands.box import _egress
from cli.commands.box._box import Box

UNIT = "agent-containers-demo-init-workspace.container"
SANDBOX = "agent-containers-demo-sandbox.container"
REPOS = (
    '[[repos]]\nurl = "https://github.com/o/r.git"\n'
    '[[repos]]\nurl = "https://codeberg.org/o/public.git"\n'
    '[[repos]]\nurl = "git@git.example.org:g/p.git"\nname = "p"\n'
)


def line(unit: str, key: str) -> list:
    return (
        next(x for x in unit.splitlines() if x.startswith(key)).split("=", 1)[1].split()
    )


def test_no_repositories_no_init_workspace(make_box):
    box = Box(str(make_box()))
    units = box.units(False)
    assert UNIT not in units
    assert "init-workspace.service" not in units[SANDBOX]
    assert [label for label, _ in box.inits()] == ["init-home"]
    assert box.repos_list() == ""


def test_the_sandbox_waits_for_it(make_box):
    box = Box(str(make_box(repos=REPOS)))
    units = box.units(False)
    for text in units.values():
        assert quadlet.PLACEHOLDER.findall(text) == []
    for key in ("Wants=", "After="):
        assert "agent-containers-demo-init-workspace.service" in line(
            units[SANDBOX], key
        )
    assert [label for label, _ in box.inits()] == ["init-home", "init-workspace"]


def test_it_runs_like_the_sandbox_and_trusts_the_ca_for_git_only(make_box):
    unit = Box(str(make_box(repos=REPOS))).units(False)[UNIT]
    assert "Image=localhost/agent-containers-demo-sandbox\n" in unit
    assert "User=1000\n" in unit
    assert "Network=agent-containers-demo-outbound.network\n" in unit
    assert "Network=agent-containers-demo-services.network\n" in unit
    assert "/workspace:/home/box-user/workspace\n" in unit
    assert "/run/repos:/etc/agent-containers/repos:ro\n" in unit
    assert f"root.crt:{_egress.INIT_CA}:ro\n" in unit
    assert f"Environment=GIT_SSL_CAINFO={_egress.INIT_CA}\n" in unit
    # Not the home: that stays the sandbox's and init-home's.
    assert "-home:" not in unit
    assert "TimeoutStartSec=infinity\n" in unit
    for key in ("Wants=", "After="):
        assert "agent-containers-demo-egress-proxy.service" in line(unit, key)


def test_without_a_proxy_no_ca_and_no_proxy_to_wait_for(make_box):
    text = '[[repos]]\nurl = "https://codeberg.org/o/public.git"\n'
    unit = Box(str(make_box(repos=text))).units(False)[UNIT]
    assert "Environment=GIT_SSL_CAINFO" not in unit
    assert line(unit, "Wants=") == ["agent-containers-demo-gateway.service"]


def test_the_list_names_the_way(make_box):
    box = Box(str(make_box(repos=REPOS)))
    assert box.repos_list() == (
        "r proxy https://github.com/o/r.git\n"
        "public direct https://codeberg.org/o/public.git\n"
        "p ssh git@git.example.org:g/p.git\n"
    )
