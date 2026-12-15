"""The sandbox's networks (docs/findings.md, "A gVisor container and its
sidecars", "Firewall"): gVisor's own netstack on Podman's bridge networks."""

from conftest import banner, sshd_listens, wait_for


def test_the_sandbox_reaches_a_sidecar_by_name(podman):
    net = podman.network()
    side = podman.sidecar("--network", net)
    name = podman.sandbox("--network", net, command=("sleep", "infinity"))
    wait_for(lambda: sshd_listens(podman, side), "sshd in the sidecar")
    assert banner(podman, name, side) == "SSH-2.0"


def test_the_jump_host_reaches_the_sandbox_by_name(podman):
    # No published port: the jump host (crun) connects over the network.
    net = podman.network()
    alias = "conformance-box"
    name = podman.sandbox(
        "--network",
        f"{net}:alias={alias}",
        "-v",
        f"{podman.volume()}:/etc/ssh/hostkeys",
    )
    jump = podman.sidecar("--network", net)
    wait_for(lambda: sshd_listens(podman, name), "sshd in the sandbox")
    assert banner(podman, jump, alias) == "SSH-2.0"


def default_routes(podman, container) -> list[str]:
    out = podman.exec(
        container, "awk", 'NR > 1 && $2 == "00000000" {print $3}', "/proc/net/route"
    ).stdout.split()
    return [".".join(str(int(h[i : i + 2], 16)) for i in (6, 4, 2, 0)) for h in out]


def test_the_only_default_route_is_the_networks_route(podman):
    # Like the box: outbound without its own default route, but a route to
    # the gateway; a second network (services) without any. gVisor must
    # take exactly that.
    outbound = podman.network(
        "--subnet", "10.231.7.0/24", "--opt", "no_default_route=true",
        "--route", "0.0.0.0/0,10.231.7.2",
    )  # fmt: skip
    services = podman.network("--opt", "no_default_route=true")
    name = podman.sandbox(
        "--network", outbound, "--network", services, command=("sleep", "infinity")
    )
    assert default_routes(podman, name) == ["10.231.7.2"]


def test_dns_and_https_from_the_own_netstack(podman):
    # Needs the internet. On a normal bridge network, as the gateway has it.
    name = podman.sandbox("--network", podman.network(), command=("sleep", "infinity"))
    assert podman.exec(name, "getent", "hosts", "example.com").stdout
    code = podman.exec(
        name, "curl", "-s", "-o", "/dev/null", "-m", "15", "-w", "%{http_code}",
        "https://example.com/",
    ).stdout  # fmt: skip
    assert code == "200"
