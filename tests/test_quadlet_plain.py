"""quadlet.install_plain: a box's plain systemd units (timers), next to
other boxes' and the user's own."""

from cli import quadlet


def test_plain_units_of_a_box_and_only_its_own(tmp_path, monkeypatch):
    monkeypatch.setattr(quadlet, "SYSTEMD_USER", tmp_path)
    stopped = []
    monkeypatch.setattr(quadlet, "stop", lambda services: stopped.extend(services))
    other = tmp_path / "agent-containers-demo-2-login-sync.timer"
    own = tmp_path / "my-own.timer"
    other.write_text("")
    own.write_text("")
    units = {
        "agent-containers-demo-login-sync.timer": "timer",
        "agent-containers-demo-login-sync.service": "service",
    }
    quadlet.install_plain("agent-containers-demo-", units)
    assert (tmp_path / "agent-containers-demo-login-sync.timer").read_text() == "timer"
    quadlet.install_plain("agent-containers-demo-", {})
    assert not (tmp_path / "agent-containers-demo-login-sync.timer").exists()
    assert not (tmp_path / "agent-containers-demo-login-sync.service").exists()
    assert stopped == [
        "agent-containers-demo-login-sync.timer",
        "agent-containers-demo-login-sync.service",
    ]
    assert other.exists() and own.exists()
