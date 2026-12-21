"""agent-containers update: what it builds, in which order, and what it
reports. Podman is stubbed; nothing is built or started."""

import pytest

from cli import quadlet
from cli.commands import update as update_cmd
from cli.commands.box import _box, _egress, _ssh_proxy
from cli.common import Fail


@pytest.fixture
def host(make_box, monkeypatch):
    """Two boxes on one base; records every build and pull."""
    boxes = {name: make_box(name) for name in ("alpha", "beta")}
    monkeypatch.setattr(_box, "discover", lambda: dict(boxes))
    calls = []
    monkeypatch.setattr(
        _box,
        "build_base",
        lambda tag, args, fresh=False: calls.append(("base", tag, fresh)),
    )
    monkeypatch.setattr(
        _box,
        "build_sandbox",
        lambda box, fresh=False: calls.append(("box", box.name, fresh)),
    )
    monkeypatch.setattr(
        _box, "build_gateway", lambda fresh=False: calls.append(("gateway", fresh))
    )
    monkeypatch.setattr(
        update_cmd,
        "build_image",
        lambda tag, *a, **kw: calls.append(("jump", kw["fresh"])),
    )
    monkeypatch.setattr(
        _box, "build_ssh_proxy", lambda fresh=False: calls.append(("ssh-proxy", fresh))
    )
    monkeypatch.setattr(
        _box,
        "build_egress_proxy",
        lambda fresh=False: calls.append(("egress-proxy", fresh)),
    )
    # Every image exists but the proxies', which no box here needs.
    monkeypatch.setattr(
        update_cmd,
        "image_inspect",
        lambda image, field: (
            "" if image in (_ssh_proxy.IMAGE, _egress.IMAGE) else "id-" + image
        ),
    )
    monkeypatch.setattr(update_cmd, "_running_images", dict)

    def no_restart(*_):
        raise AssertionError("update restarted a unit")

    monkeypatch.setattr(quadlet, "restart", no_restart)
    return boxes, calls


def test_each_base_once_then_every_image_fresh(host):
    _, calls = host
    update_cmd.update(None)
    assert calls == [
        ("base", "localhost/agent-containers-base:ubuntu-26.04", True),
        ("box", "alpha", True),
        ("box", "beta", True),
        ("gateway", True),
        ("jump", True),
    ]


def test_a_box_with_an_ssh_repository_gets_the_ssh_proxy_fresh(
    host, make_box, monkeypatch
):
    boxes, calls = host
    boxes["gamma"] = make_box(
        "gamma", repos='[[repos]]\nurl = "git@github.com:o/r.git"\n'
    )
    update_cmd.update(None)
    assert ("ssh-proxy", True) in calls


def test_a_failing_box_does_not_stop_the_others(host, monkeypatch):
    _, calls = host

    def build_sandbox(box, fresh=False):
        if box.name == "alpha":
            raise Fail("podman build failed")
        calls.append(("box", box.name, fresh))

    monkeypatch.setattr(_box, "build_sandbox", build_sandbox)
    with pytest.raises(Fail, match="box alpha"):
        update_cmd.update(None)
    assert ("box", "beta", True) in calls and ("gateway", True) in calls


def test_outdated_compares_the_running_image_with_the_tag(monkeypatch):
    monkeypatch.setattr(
        update_cmd,
        "image_inspect",
        lambda image, field: {"new": "bbbb2222"}.get(image, ""),
    )
    running = {
        "c-old": ("new", "aaaa1111"),
        "c-current": ("new", "bbbb"),
        "c-gone": ("missing", "cccc"),
    }
    assert update_cmd.outdated(
        ["c-old", "c-current", "c-gone", "c-stopped"], running
    ) == ["c-old"]
