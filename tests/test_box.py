"""Reading a box: names ("jump" belongs to the jump host, whose unit
directory and hostkeys volume a box of that name would share), that
reading writes nothing, the paths units can carry, and
doctor on a box whose directory is gone."""

from types import SimpleNamespace

import pytest

from cli.commands.box import new
from cli.commands.box._box import Box, check_dir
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


def test_doctor_names_the_clean_up_for_a_box_directory_that_is_gone(tmp_path, capsys):
    report = Report()
    assert check_box(report, "gone", tmp_path / "gone", "", quick=True) is None
    assert report.failed
    shown = capsys.readouterr().out
    assert "box directory" in shown and "is gone" in shown
    assert "Check and repair" in shown
