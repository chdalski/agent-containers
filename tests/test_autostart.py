"""box autostart: before the first box up only the .env changes."""

from types import SimpleNamespace

from cli import autostart as autostart_env
from cli import quadlet
from cli.commands.box import autostart


def test_before_the_first_box_up_only_the_env_changes(make_box, monkeypatch, tmp_path):
    monkeypatch.setattr(quadlet, "check_systemd", lambda: None)
    monkeypatch.setattr(quadlet, "ROOT", tmp_path / "units")
    box_dir = make_box()
    for state, enabled in (("on", True), ("off", False)):
        autostart.set_autostart(SimpleNamespace(box_dir=str(box_dir), state=state))
        assert autostart_env.enabled_in(box_dir / ".env") is enabled
    assert not (tmp_path / "units").exists()
