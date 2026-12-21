"""doctor's leftovers: images and volumes no known box uses."""

from cli.commands.doctor import _leftovers
from cli.commands.doctor._report import Report


def leftovers(monkeypatch, images, volumes=()):
    def names(cmd):
        if cmd[1] == "images" and "--quiet" not in cmd:
            return images
        if cmd[1] == "volume":
            return list(volumes)
        return []

    monkeypatch.setattr(_leftovers, "names", names)
    report = Report()
    lines = []
    monkeypatch.setattr(report, "line", lambda mark, text, hint="": lines.append(text))
    _leftovers.check_leftovers(report, [], [])
    return lines


def test_shared_images_are_no_leftovers(monkeypatch):
    shared = [
        "localhost/agent-containers-gateway:latest",
        "localhost/agent-containers-jump:latest",
        "localhost/agent-containers-base:ubuntu-26.04",
    ]
    assert leftovers(monkeypatch, shared) == ["none"]


def test_an_image_of_a_gone_box_is_one(monkeypatch):
    lines = leftovers(monkeypatch, ["localhost/agent-containers-old-sandbox:latest"])
    assert lines == ["images of no known box: localhost/agent-containers-old-sandbox"]


def test_the_test_gitlabs_volumes_are_no_leftovers(monkeypatch):
    volumes = ["agent-containers-testenv-gitlab-data", "agent-containers-old-home"]
    lines = leftovers(monkeypatch, [], volumes)
    assert lines == ["volumes of no known box: agent-containers-old-home"]
