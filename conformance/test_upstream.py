"""What agent-containers works around and waits for upstream. Each test is
expected to fail (xfail); XPASS in the summary means a release brought the
fix: check the issue, update docs/findings.md and drop the workaround."""

import pytest
from conftest import sh, wait_for

CGROUPS = (
    "rootless runsc cannot set up cgroups: gvisor#11543, PR gvisor#17702, "
    "gvisor#18039; workaround --ignore-cgroups (findings: Resource limits)"
)


def limited(podman, **kw):
    return podman.sandbox(
        "--memory", "512m", "--cpus", "2", runtime="plain",
        command=("sleep", "infinity"), **kw,
    )  # fmt: skip


@pytest.mark.xfail(reason=CGROUPS, strict=False)
def test_starts_without_ignore_cgroups(podman):
    limited(podman)


@pytest.mark.xfail(reason=CGROUPS, strict=False)
def test_the_guest_sees_its_limits(podman):
    name = limited(podman)
    assert podman.exec(name, "nproc").stdout.strip() == "2"
    meminfo = podman.exec(name, "cat", "/proc/meminfo").stdout
    total_kb = int(meminfo.split("MemTotal:")[1].split()[0])
    assert total_kb <= 512 * 1024


@pytest.mark.xfail(
    reason="podman update on a gVisor container: 'cgroup cannot be nil' "
    "(findings: Choosing the runtime)",
    strict=False,
)
def test_podman_update_works(podman, sandbox):
    sh("podman", "update", "--restart", "no", sandbox)


@pytest.mark.xfail(
    reason="podman cp into gVisor fails; the CLI writes through exec "
    "(findings: gVisor with rootless Podman)",
    strict=False,
)
def test_podman_cp_into_the_sandbox(podman, sandbox, tmp_path):
    source = tmp_path / "file"
    source.write_text("copied\n")
    sh("podman", "cp", source, f"{sandbox}:/tmp/copied")
    assert podman.exec(sandbox, "cat", "/tmp/copied").stdout == "copied\n"


@pytest.mark.xfail(
    reason="a published port does not reach gVisor's own netstack via "
    "127.0.0.1 (rootlessport hands over through the loopback; findings: "
    "Publishing a port); the jump host connects over the network instead",
    strict=False,
)
def test_a_published_port_answers_on_localhost(podman):
    name = podman.sandbox(
        "-p", "127.0.0.1::22", "-v", f"{podman.volume()}:/etc/ssh/hostkeys"
    )
    port = sh("podman", "port", name, "22").stdout.strip().rsplit(":", 1)[1]
    wait_for(
        lambda: sh(
            "bash", "-c",
            f"timeout 3 bash -c 'exec 3<>/dev/tcp/127.0.0.1/{port}; head -c 7 <&3'",
            check=False,
        ).stdout == "SSH-2.0",
        "the banner on 127.0.0.1", timeout=15,
    )  # fmt: skip
