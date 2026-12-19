from cli.commands.box import file
from cli.commands.box._box import Box


def scp(make_box, source, target):
    box = Box(str(make_box()))
    return box, file.scp_command(box, "127.0.0.1:2222", source, target)


def test_scp_goes_through_the_jump_host_with_known_keys_only(make_box):
    box, command = scp(make_box, "a", "b")
    assert command[:2] == ["scp", "-r"]
    assert "StrictHostKeyChecking=yes" in command
    assert f"UserKnownHostsFile={box.run / 'known_hosts'}" in command
    proxy = next(o for o in command if o.startswith("ProxyCommand="))
    assert "-p 2222 jump@127.0.0.1" in proxy
    assert "StrictHostKeyChecking=yes" in proxy
    assert command[-3:] == ["--", "a", "b"]


def test_remote_paths_name_the_box_user_and_hostname(make_box):
    box = Box(str(make_box()))
    assert file.remote(box, "notes/a b.txt") == "box-user@demo:notes/a b.txt"
    assert file.remote(box, "") == "box-user@demo:"


def test_a_local_path_with_a_colon_stays_local():
    assert file.local_path("a:b") == "./a:b"
    assert file.local_path("dir/a:b") == "dir/a:b"
    assert file.local_path("/tmp/a:b") == "/tmp/a:b"
    assert file.local_path("-x") == "-x"  # after --, still a path


def test_shell_logs_in_as_box_user_through_the_jump_host(make_box):
    from cli.commands.box import shell

    box = Box(str(make_box()))
    command = shell.ssh_command(box, "127.0.0.1:2222")
    assert command[:2] == ["ssh", "-t"]
    assert "StrictHostKeyChecking=yes" in command
    assert f"UserKnownHostsFile={box.run / 'known_hosts'}" in command
    proxy = next(o for o in command if o.startswith("ProxyCommand="))
    assert "-p 2222 jump@127.0.0.1" in proxy
    assert command[-1] == "box-user@demo"
    assert shell.ssh_command(box, "127.0.0.1:2222", "fish")[-2:] == [
        "box-user@demo",
        "fish",
    ]


def test_attach_creates_or_attaches_a_tmux_session(make_box):
    from cli.commands.box import attach, shell

    box = Box(str(make_box()))
    command = shell.ssh_command(box, "127.0.0.1:2222", attach.tmux_command("main"))
    assert command[:2] == ["ssh", "-t"]
    assert command[-1] == "tmux new-session -A -s main"


def test_attach_quotes_the_session_name():
    from cli.commands.box import attach

    assert attach.tmux_command("a b;x") == "tmux new-session -A -s 'a b;x'"
