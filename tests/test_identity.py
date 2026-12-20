"""The box ID (.box-id) and the host's records: volumes and Secret Service
entries follow the ID, a copied directory is refused, a moved or renamed
box keeps its volumes, a name stays taken after down, and box copy."""

from types import SimpleNamespace

import pytest
from conftest import ID

from cli import quadlet
from cli.commands.box import _box, _egress, _identity, copy, new
from cli.commands.box._box import Box, check_name_free, take_identity
from cli.common import Fail


@pytest.fixture(autouse=True)
def no_podman(monkeypatch, tmp_path):
    """take_identity removes a former name's units, image and Podman
    secrets; the tests record what it would remove instead."""
    monkeypatch.setattr(quadlet, "ROOT", tmp_path / "units")
    removed = []
    monkeypatch.setattr(_box, "remove_units", removed.append)
    monkeypatch.setattr(_box, "succeeds", lambda *a, **k: True)
    monkeypatch.setattr(_egress, "remove_unused_secrets", lambda *a: None)
    return removed


# The ID


def test_box_new_writes_an_id_and_records_it(tmp_path):
    new.new(SimpleNamespace(box_dir=str(tmp_path / "demo"), template="minimal"))
    box = Box(str(tmp_path / "demo"))
    assert _identity.ID.fullmatch(box.id)
    assert (tmp_path / "demo" / ".box-id").read_text().startswith("# ")
    assert _identity.record(box.id) == _identity.Record(
        box.id, tmp_path / "demo", "demo"
    )


def test_the_volumes_are_named_by_the_id(make_box):
    box = Box(str(make_box()))
    assert _box.volumes(box)[0] == f"agent-containers-{ID}-home"
    assert _box.hostkey_volume(box) == f"agent-containers-{ID}-hostkeys"
    sandbox = box.units(False)["agent-containers-demo-sandbox.container"]
    assert f"Volume=agent-containers-{ID}-home:/home/box-user\n" in sandbox
    # What up makes again keeps the name.
    assert "ContainerName=agent-containers-demo-sandbox\n" in sandbox


def test_a_box_without_an_id_has_no_volumes_and_reading_it_writes_none(make_box):
    box_dir = make_box(box_id=None)
    box = Box(str(box_dir))
    assert box.id is None and _box.volumes(box) == []
    assert not (box_dir / ".box-id").exists()


def test_up_writes_an_id_once(make_box):
    box_dir = make_box(box_id=None)
    (box_dir / "run").mkdir()
    (box_dir / "run" / "known_hosts").write_text("demo ssh-ed25519 OLD\n")
    box = take_identity(Box(str(box_dir)))
    # A new ID is a new host key: the one the login test kept is gone.
    assert not (box_dir / "run" / "known_hosts").exists()
    assert _identity.ID.fullmatch(box.id)
    assert take_identity(Box(str(box_dir))).id == box.id
    assert _identity.record(box.id).dir == box_dir


@pytest.mark.parametrize("text", ["", "abc\n", f"{ID}\n{ID}\n", "0123456789AB\n"])
def test_a_changed_id_file_is_refused(make_box, text):
    box_dir = make_box()
    (box_dir / ".box-id").write_text(text)
    with pytest.raises(Fail, match="no box ID"):
        Box(str(box_dir))


# Copied, moved, renamed


def test_a_copied_directory_is_refused(make_box):
    first = make_box("foo", directory="a")
    take_identity(Box(str(first)))
    copied = make_box("bar", directory="b")  # the same ID
    with pytest.raises(Fail, match="is a copy") as refused:
        take_identity(Box(str(copied)))
    assert "box copy" in str(refused.value)
    assert _identity.record(ID).dir == first


def test_a_moved_box_takes_its_record_over(make_box, tmp_path, no_podman):
    first = make_box("foo", directory="a")
    take_identity(Box(str(first)))
    first.rename(tmp_path / "moved")
    box = take_identity(Box(str(tmp_path / "moved")))
    assert box.id == ID
    assert _identity.record(ID).dir == tmp_path / "moved"
    assert no_podman == []


def test_a_renamed_box_keeps_its_id_and_leaves_its_former_name(make_box, no_podman):
    box_dir = make_box("foo")
    take_identity(Box(str(box_dir)))
    (box_dir / "box.toml").write_text('name = "bar"\nhostname = "bar"\n')
    box = take_identity(Box(str(box_dir)))
    assert (box.name, box.id) == ("bar", ID)
    assert _identity.record(ID).name == "bar"
    assert no_podman == ["foo"]


def test_a_former_name_another_box_took_over_stays(make_box, no_podman):
    box_dir = make_box("foo", directory="a")
    take_identity(Box(str(box_dir)))
    (box_dir / "box.toml").write_text('name = "bar"\nhostname = "bar"\n')
    _identity.save(
        "ba9876543210", make_box("foo", directory="b", box_id="ba9876543210"), "foo"
    )
    take_identity(Box(str(box_dir)))
    assert no_podman == []


# One name per host, also after down


def test_a_name_stays_taken_after_down(make_box):
    first = make_box("foo", directory="a")
    take_identity(Box(str(first)))  # recorded; no units, as after down
    second = make_box("foo", directory="b", box_id="ba9876543210")
    with pytest.raises(Fail, match=f"used by the box in {first}"):
        take_identity(Box(str(second)))
    with pytest.raises(Fail, match="used by the box in"):
        check_name_free("foo", second)  # as box new asks


def test_the_name_of_a_deleted_box_is_free(make_box):
    first = make_box("foo", directory="a")
    take_identity(Box(str(first)))
    (first / ".box-id").unlink()  # its directory no longer holds the ID
    second = make_box("foo", directory="b", box_id="ba9876543210")
    take_identity(Box(str(second)))


# box copy


def copy_args(source, target):
    return SimpleNamespace(source=str(source), box_dir=str(target))


def test_box_copy_gives_a_new_id_name_and_hostname(make_box, tmp_path, capsys):
    source = make_box("foo", repos='[[repos]]\nurl = "git@github.com:o/r.git"\n')
    (source / "run").mkdir()
    (source / "run" / "authorized_keys").write_text("")
    (source / "workspace").mkdir()
    copy.copy(copy_args(source, tmp_path / "bar"))
    box = Box(str(tmp_path / "bar"))
    assert (box.name, box.hostname) == ("bar", "bar-testhost")
    assert box.id != ID and _identity.ID.fullmatch(box.id)
    assert _identity.record(box.id).dir == tmp_path / "bar"
    assert (tmp_path / "bar" / "repos.toml").read_text() == (
        source / "repos.toml"
    ).read_text()
    assert not (tmp_path / "bar" / "run").exists()
    assert not (tmp_path / "bar" / "workspace").exists()
    # Its own Secret Service entries: found by its ID.
    assert box.ssh_proxy.keys[0].attributes[2:4] == ["id", box.id]
    assert "box up names the commands" in capsys.readouterr().out
    assert Box(str(source)).name == "foo"  # the source is unchanged


def test_box_copy_refuses_a_taken_name(make_box, tmp_path):
    source = make_box("foo", directory="a")
    take_identity(Box(str(source)))
    with pytest.raises(Fail, match="used by the box in"):
        copy.copy(copy_args(source, tmp_path / "b" / "foo"))
    assert not (tmp_path / "b").exists()


def test_box_copy_refuses_an_existing_directory(make_box):
    source = make_box("foo")
    with pytest.raises(Fail, match="exists already"):
        copy.copy(copy_args(source, make_box("bar")))


# The Secret Service entry


def test_the_label_names_the_box_for_people():
    attributes = _egress.secret_attributes(ID, "deploy_key", "github.com", "o/r")
    assert _egress.secret_label("foo", attributes) == (
        "agent-containers foo deploy_key o/r github.com"
    )
    default = _egress.secret_attributes(ID, "github", "github.com")
    assert (
        _egress.secret_label("foo", default) == "agent-containers foo github github.com"
    )
