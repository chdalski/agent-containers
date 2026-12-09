"""box autostart: before the first box up only box.toml changes."""

from types import SimpleNamespace

from cli import quadlet
from cli.commands.box import _settings, autostart


def test_before_the_first_box_up_only_box_toml_changes(make_box, monkeypatch, tmp_path):
    monkeypatch.setattr(quadlet, "check_systemd", lambda: None)
    monkeypatch.setattr(quadlet, "ROOT", tmp_path / "units")
    box_dir = make_box()
    for state, enabled in (("on", True), ("off", False)):
        autostart.set_autostart(SimpleNamespace(box_dir=str(box_dir), state=state))
        assert _settings.read(box_dir)["autostart"] is enabled
    assert not (tmp_path / "units").exists()
