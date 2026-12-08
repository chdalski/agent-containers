"""Box names: "jump" belongs to the jump host, whose unit directory and
hostkeys volume a box of that name would share."""

from types import SimpleNamespace

import pytest

from cli.commands.box import new
from cli.commands.box._box import Box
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
