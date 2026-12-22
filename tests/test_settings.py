"""box.toml: the box name apart from its directory, checked settings, a
former box's .env, box new, and one name per host."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from cli import config, quadlet
from cli.commands.box import _settings, new
from cli.commands.box._box import Box, check_name_free, discover
from cli.common import Fail


def test_the_name_comes_from_box_toml_not_the_directory(make_box):
    box = Box(str(make_box("foo", directory="somewhere")))
    assert box.name == "foo"
    assert box.container == "agent-containers-foo-sandbox"


def test_without_a_name_the_directory_names_the_box(make_box):
    box_dir = make_box("demo")
    (box_dir / "box.toml").write_text('hostname = "demo"\n')
    assert Box(str(box_dir)).name == "demo"


def test_an_unknown_setting_is_refused(make_box):
    box_dir = make_box()
    (box_dir / "box.toml").write_text('hostname = "demo"\nsidecar = ["pg"]\n')
    with pytest.raises(Fail, match="unknown setting sidecar"):
        Box(str(box_dir))


@pytest.mark.parametrize(
    "line", ['autostart = "yes"', 'sidecars = "postgres"', "repo = 1", "sidecars = [1]"]
)
def test_a_setting_of_the_wrong_type_is_refused(make_box, line):
    box_dir = make_box()
    (box_dir / "box.toml").write_text(f'hostname = "demo"\n{line}\n')
    with pytest.raises(Fail, match="use "):
        Box(str(box_dir))


def legacy_box(make_box):
    box_dir = make_box("old")
    (box_dir / "box.toml").unlink()
    (box_dir / "sidecars" / "postgres").mkdir(parents=True)
    (box_dir / "sidecars" / "postgres" / "postgres.container").write_text("")
    (box_dir / ".env").write_text(
        "SANDBOX_HOSTNAME=old-host\nREPO_URL=git@example.com:o/r.git\n"
        "SIDECARS=postgres\nAUTOSTART=yes\n"
    )
    return box_dir


def test_a_former_box_is_read_from_its_env_without_writing(make_box):
    box_dir = legacy_box(make_box)
    box = Box(str(box_dir))
    assert (box.name, box.hostname, box.legacy_repo, box.autostart) == (
        "old", "old-host", "git@example.com:o/r.git", True,
    )  # fmt: skip
    assert [r.url for r in box.repos.repos] == ["git@example.com:o/r.git"]
    assert "postgres" in box.sidecars
    assert not (box_dir / "box.toml").exists()


def test_migrate_replaces_the_env_with_the_same_settings(make_box):
    box_dir = legacy_box(make_box)
    before = _settings.read(box_dir)
    Box(str(box_dir)).migrate()
    assert not (box_dir / ".env").exists()
    # repo moves on into repos.toml.
    assert _settings.read(box_dir) == {**before, "repo": ""}
    assert 'url = "git@example.com:o/r.git"' in (box_dir / "repos.toml").read_text()
    assert "# Hostname of the sandbox" in (box_dir / "box.toml").read_text()


def test_values_survive_writing_and_reading(tmp_path):
    settings = {
        "name": "demo",
        "hostname": "demo",
        "repo": 'https://example.com/a"b\\c ä',
        "sidecars": ["one", "two"],
        "autostart": True,
        "gvisor": "candidate",
        "api_keys": {},
        "logins": ["claude"],
        "custom_logins": {},
    }
    _settings.write(tmp_path, settings)
    assert "\napi_keys" not in (tmp_path / "box.toml").read_text()
    assert _settings.read(tmp_path) == settings


def test_set_autostart_keeps_the_rest(make_box):
    box_dir = make_box()
    _settings.set_autostart(box_dir, True)
    _settings.set_autostart(box_dir, False)
    _settings.set_autostart(box_dir, True)
    text = (box_dir / "box.toml").read_text()
    assert text.count("autostart") == 1
    assert _settings.read(box_dir)["autostart"] is True
    assert _settings.read(box_dir)["hostname"] == "demo"


def test_box_new_writes_box_toml_with_the_template_defaults(tmp_path):
    box_dir = tmp_path / "boxes" / "pg"
    new.new(SimpleNamespace(box_dir=str(box_dir), template="postgres"))
    settings = _settings.read(box_dir)
    assert settings["name"] == "pg"
    assert settings["hostname"] == "pg-testhost"
    assert settings["sidecars"] == ["postgres"]
    assert not (box_dir / ".env").exists()
    assert not (box_dir / "box.toml.example").exists()
    assert not (box_dir / "defaults.toml").exists()
    Box(str(box_dir))


def install_units(box_dir):
    """Writes a box's units the way box up does, without systemd."""
    box = Box(str(box_dir))
    box.unit_dir.mkdir(parents=True)
    for name, text in box.units(False).items():
        (box.unit_dir / name).write_text(text)


@pytest.fixture
def units(monkeypatch, tmp_path):
    monkeypatch.setattr(quadlet, "ROOT", tmp_path / "units")


def test_a_name_another_directory_uses_is_refused(make_box, units, tmp_path):
    first = make_box("foo", directory="a")
    install_units(first)
    second = make_box("foo", directory="b")
    with pytest.raises(Fail, match=f"used by the box in {first}"):
        check_name_free("foo", second)
    check_name_free("foo", first)  # its own units
    check_name_free("bar", second)


def test_a_moved_box_takes_its_units_over(make_box, units, tmp_path):
    first = make_box("foo", directory="a")
    install_units(first)
    first.rename(tmp_path / "moved")
    check_name_free("foo", tmp_path / "moved")


def test_a_renamed_box_leaves_its_name_free(make_box, units, tmp_path):
    first = make_box("foo", directory="a")
    install_units(first)
    (first / "box.toml").write_text('name = "bar"\nhostname = "bar"\n')
    check_name_free("foo", make_box("foo", directory="b"))


def test_box_new_refuses_a_name_another_box_uses(make_box, units, tmp_path):
    install_units(make_box("foo", directory="a"))
    with pytest.raises(Fail, match="used by the box in"):
        new.new(
            SimpleNamespace(box_dir=str(tmp_path / "b" / "foo"), template="minimal")
        )
    assert not (tmp_path / "b").exists()


def test_discover_lists_boxes_under_their_name(make_box, units, monkeypatch, tmp_path):
    make_box("foo", directory="boxes/a")
    monkeypatch.setattr(config, "boxes_dir", lambda: tmp_path / "boxes")
    assert discover() == {"foo": tmp_path / "boxes" / "a"}


def test_the_proposed_hostname_is_box_and_host(tmp_path):
    from cli.commands.box._box import default_hostname

    assert default_hostname("My_Box.2") == "my-box-2-testhost"
    config.PATH.write_text('[host]\nname = "tux"\n')
    assert default_hostname("rlsp") == "rlsp-tux"


@pytest.mark.parametrize("value", ['"Tux"', '"a_b"', "1", '"-a"'])
def test_an_invalid_host_name_is_refused(value):
    config.PATH.write_text(f"[host]\nname = {value}\n")
    with pytest.raises(Fail, match=r"\[host\] name"):
        config.host_name()


def test_a_hostname_longer_than_63_characters_is_refused(make_box):
    box_dir = make_box()
    (box_dir / "box.toml").write_text(f'hostname = "{"a" * 64}"\n')
    with pytest.raises(Fail, match="64 characters, at most 63"):
        Box(str(box_dir))
    (box_dir / "box.toml").write_text(f'hostname = "{"a" * 63}"\n')
    Box(str(box_dir))


def test_box_new_refuses_a_proposed_hostname_that_is_too_long(tmp_path):
    config.PATH.write_text(f'[host]\nname = "{"h" * 60}"\n')
    with pytest.raises(Fail, match="at most 63"):
        new.new(SimpleNamespace(box_dir=str(tmp_path / "longbox"), template="minimal"))
    assert not (tmp_path / "longbox").exists()


def test_discover_reads_units_from_before_the_repos_volume(units, tmp_path):
    # Older sandbox units named the box directory only in the workspace's
    # bind mount.
    unit_dir = tmp_path / "units" / "old"
    unit_dir.mkdir(parents=True)
    (unit_dir / "agent-containers-old-sandbox.container").write_text(
        "[Container]\nVolume=/boxes/old/workspace:/home/box-user/workspace\n"
    )
    assert discover() == {"old": Path("/boxes/old")}


def test_a_box_runs_the_pinned_gvisor_by_default(make_box):
    assert Box(str(make_box())).gvisor == "pinned"


def test_a_box_can_take_the_gvisor_candidate(make_box):
    assert Box(str(make_box(gvisor="candidate"))).gvisor == "candidate"


def test_an_unknown_gvisor_channel_is_refused(make_box):
    with pytest.raises(Fail, match='gvisor = .beta.: use "pinned" or "candidate"'):
        Box(str(make_box(gvisor="beta")))


def test_a_missing_setting_goes_before_the_tables(tmp_path):
    text = 'name = "demo"\n\n[api_keys."api.example.com"]\nenv = "KEY"\n'
    written = _settings.set_key(text, "autostart", True)
    (tmp_path / "box.toml").write_text(written)
    read = _settings.read(tmp_path)
    assert read["autostart"] is True
    assert read["api_keys"] == {"api.example.com": {"env": "KEY"}}
