"""gVisor as the sandbox's runtime under rootless Podman (docs/findings.md,
"gVisor with rootless Podman" and "Choosing the runtime")."""

import statistics
import time

from conftest import sh, wait_for


def test_runsc_reports_its_version(runsc, pytestconfig):
    out = sh(runsc, "--version").stdout
    release = pytestconfig.getoption("release")
    if release:
        assert f"release-{release}" in out


def test_the_sandbox_runs_under_gvisor(podman, sandbox, runtimes):
    # gVisor's own kernel writes its banner into the guest's dmesg.
    assert "gVisor" in podman.exec(sandbox, "dmesg").stdout
    stored = sh("podman", "inspect", "--format", "{{.OCIRuntime}}", sandbox).stdout
    assert stored.strip() == str(runtimes["box"])


def test_a_plain_start_takes_gvisor_again(podman):
    # After a reboot systemd or podman start the container without
    # --runtime: it must find the wrapper by the path it stored.
    name = podman.sandbox("-v", f"{podman.volume()}:/etc/ssh/hostkeys")
    sh("podman", "stop", "-t", "0", name)
    sh("podman", "start", name)
    assert "gVisor" in podman.exec(name, "dmesg").stdout


def test_files_are_written_through_exec(podman, sandbox):
    # podman cp does not work into gVisor; the CLI writes files this way.
    podman.exec(sandbox, "sh", "-c", "cat > /tmp/probe", input="written\n")
    assert podman.exec(sandbox, "cat", "/tmp/probe").stdout == "written\n"


def test_an_exec_is_quick_enough_for_the_health_check(podman, sandbox):
    # HealthTimeout in sandbox.container is 20 s; an exec took 0.5 to 1.5 s
    # when it was set. A release that makes execs much slower kills
    # healthy sandboxes under load.
    times = []
    for _ in range(5):
        start = time.monotonic()
        podman.exec(sandbox, "true")
        times.append(time.monotonic() - start)
    print(f"exec: median {statistics.median(times):.2f} s, max {max(times):.2f} s")
    assert max(times) < 5


def test_root_in_the_sandbox_cannot_route_or_send_raw_packets(podman, sandbox):
    # The gateway is the sandbox's only way out (findings, "Firewall"):
    # root inside must not add a route past it or open raw sockets.
    # perl, because the base image has no python; the netlink message is
    # RTM_NEWROUTE for 192.0.2.1/32 via 10.0.0.1.
    script = r"""
use Socket;
for my $t ([PF_INET, "AF_INET"], [17, "AF_PACKET"]) {
  if (socket(my $s, $t->[0], SOCK_RAW, 1)) { print "raw $t->[1] allowed\n" }
  else { print "raw $t->[1] refused\n" }
}
socket(my $nl, 16, SOCK_RAW, 0) or die "netlink: $!";
sub attr { my ($type, $data) = @_; pack("SS", 4 + length $data, $type) . $data }
my $rtm = pack("CCCCCCCCL", AF_INET, 32, 0, 0, 254, 3, 0, 1, 0);
my $body = $rtm . attr(1, inet_aton("192.0.2.1")) . attr(5, inet_aton("10.0.0.1"));
send($nl, pack("LSSLL", 16 + length $body, 24, 0x1 | 0x400 | 0x4, 1, 0) . $body, 0);
recv($nl, my $answer, 4096, 0);
my $err = unpack("l", substr($answer, 16, 4));
print $err == 0 ? "route allowed\n" : "route refused\n";
"""
    out = podman.exec(sandbox, "perl", "-e", script).stdout
    assert out.split("\n")[:3] == [
        "raw AF_INET refused",
        "raw AF_PACKET refused",
        "route refused",
    ], out


def test_the_health_check_passes(podman, sandbox):
    result = podman.exec(
        sandbox, "/usr/local/bin/agent-containers-healthcheck", check=False
    )
    assert result.returncode == 0, result.stdout


def test_an_unhealthy_sandbox_is_killed(podman):
    # HealthOnFailure=kill: Podman kills it (137) and systemd's Restart=
    # starts it again.
    name = podman.sandbox(
        "--health-cmd", "false", "--health-retries", "1",
        "--health-interval", "1s", "--health-on-failure", "kill",
        command=("sleep", "infinity"),
    )  # fmt: skip

    def state():
        return sh(
            "podman", "inspect", "--format", "{{.State.Status}} {{.State.ExitCode}}",
            name,
        ).stdout.split()  # fmt: skip

    wait_for(lambda: state()[0] != "running", "the kill", timeout=30)
    assert state() == ["exited", "137"]
