"""Reading a box: names ("jump" belongs to the jump host, whose unit
directory and hostkeys volume a box of that name would share), that
reading writes nothing, the paths units can carry, unique hostnames, and
doctor on a box whose directory is gone."""

from types import SimpleNamespace

import pytest

from cli import quadlet
from cli.commands.box import new
from cli.commands.box._box import Box, check_dir, check_hostname
from cli.commands.doctor._boxes import check_box
from cli.commands.doctor._report import Report
from cli.common import Fail


def test_a_box_named_jump_is_refused(make_box):
    with pytest.raises(Fail, match="jump host"):
        Box(str(make_box("jump")))


def test_box_new_refuses_jump(tmp_path):
    with pytest.raises(Fail, match="jump host"):
        new.new(SimpleNamespace(box_dir=str(tmp_path / "jump"), template="minimal"))
    assert not (tmp_path / "jump").exists()


def test_other_names_pass(make_box):
    assert Box(str(make_box("jumper"))).name == "jumper"


def test_reading_a_box_writes_nothing(make_box):
    box_dir = make_box()
    Box(str(box_dir))
    assert not (box_dir / "run").exists()


@pytest.mark.parametrize("part", ["my boxes", "a%hb", "a:b", "a$HOME", "it's", "a\\b"])
def test_paths_units_cannot_carry_are_refused(tmp_path, part):
    with pytest.raises(Fail, match="units cannot carry") as refused:
        check_dir(tmp_path / part / "demo")
    assert refused.value.code == 2


def test_other_paths_pass(tmp_path):
    check_dir(tmp_path / "Kästen" / "a#b;c" / "demo")


def test_box_new_refuses_a_path_units_cannot_carry(tmp_path):
    with pytest.raises(Fail, match="units cannot carry"):
        new.new(
            SimpleNamespace(
                box_dir=str(tmp_path / "my boxes" / "demo"), template="minimal"
            )
        )
    assert not (tmp_path / "my boxes").exists()


def install_units(box_dir):
    """Writes a box's units the way box up does, without systemd."""
    box = Box(str(box_dir))
    box.unit_dir.mkdir(parents=True)
    for name, text in box.units(False).items():
        (box.unit_dir / name).write_text(text)


def test_a_hostname_another_box_uses_is_refused(make_box, monkeypatch, tmp_path):
    monkeypatch.setattr(quadlet, "ROOT", tmp_path / "units")
    install_units(make_box("first"))
    with pytest.raises(Fail, match="used by the box first"):
        check_hostname("second", "first")
    check_hostname("first", "first")  # its own units
    check_hostname("second", "second")


def test_box_new_refuses_a_hostname_another_box_uses(make_box, monkeypatch, tmp_path):
    monkeypatch.setattr(quadlet, "ROOT", tmp_path / "units")
    install_units(make_box("first"))
    monkeypatch.setattr(new, "interactive", lambda: True)
    monkeypatch.setattr(
        new,
        "ask",
        lambda prompt, default="": "first" if "Hostname" in prompt else default,
    )
    with pytest.raises(Fail, match="used by the box first"):
        new.new(SimpleNamespace(box_dir=str(tmp_path / "second"), template="minimal"))
    assert not (tmp_path / "second").exists()


def test_doctor_names_the_clean_up_for_a_box_directory_that_is_gone(tmp_path, capsys):
    report = Report()
    assert check_box(report, "gone", tmp_path / "gone", "", quick=True) is None
    assert report.failed
    shown = capsys.readouterr().out
    assert "box directory" in shown and "is gone" in shown
    assert "Check and repair" in shown
