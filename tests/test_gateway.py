"""The gateway: its subnet, gateway.toml, the rules, and the units."""

import ipaddress

import pytest

from cli import quadlet
from cli.commands.box import _gateway
from cli.commands.box._box import Box
from cli.common import Fail


def gateway(make_box, toml=None, name="demo"):
    box = make_box(name)
    if toml is not None:
        (box / "gateway.toml").write_text(toml)
    return _gateway.Gateway.load(box, name)


# The subnet


def test_the_subnet_is_a_free_24_of_the_pool_and_the_same_for_a_name():
    first = _gateway.choose_subnet("demo", [])
    assert first.prefixlen == 24 and first.subnet_of(_gateway.POOL)
    assert _gateway.choose_subnet("demo", []) == first


def test_the_subnet_avoids_what_is_in_use():
    taken = _gateway.choose_subnet("demo", [])
    other = _gateway.choose_subnet(
        "demo", [taken, ipaddress.ip_network("172.16.0.0/12")]
    )
    assert other != taken and not other.overlaps(taken)


def test_a_box_keeps_the_subnet_of_its_existing_network(make_box, monkeypatch):
    monkeypatch.setattr(
        _gateway, "existing_subnet", lambda name: ipaddress.ip_network("10.90.7.0/24")
    )
    values = gateway(make_box).unit_values()
    assert values == {
        "OUTBOUND_SUBNET": "10.90.7.0/24",
        "OUTBOUND_RANGE": "10.90.7.128/25",
        "GATEWAY_IP": "10.90.7.2",
    }


def test_no_free_subnet_fails():
    with pytest.raises(Fail, match="no free"):
        _gateway.choose_subnet("demo", [_gateway.POOL])


# gateway.toml and the rules


def test_without_gateway_toml_private_ranges_are_all_dropped(make_box):
    rules = gateway(make_box).rules()
    assert quadlet.PLACEHOLDER.findall(rules) == []
    assert "192.168.0.0/16" in rules and "ip daddr $private counter drop" in rules
    assert " accept\n" in rules  # the internet
    assert "dport" not in rules


def test_allowed_addresses_come_before_the_drop(make_box):
    rules = gateway(
        make_box, 'allow = ["192.168.178.10:443", "192.168.178.0/28"]\n'
    ).rules()
    port = "ip daddr 192.168.178.10/32 meta l4proto { tcp, udp } th dport 443 accept"
    whole = "ip daddr 192.168.178.0/28 accept"
    assert port in rules and whole in rules
    assert rules.index(port) < rules.index("ip daddr $private counter drop")


def test_the_rules_masquerade_only_the_outbound_subnet(make_box):
    g = gateway(make_box)
    assert f"define outbound = {g.subnet}" in g.rules()


@pytest.mark.parametrize(
    "toml",
    [
        'allow = "192.168.178.10"\n',  # not a list
        'allow = ["8.8.8.8:53"]\n',  # the internet is open anyway
        'allow = ["192.168.178.10:0"]\n',
        'allow = ["192.168.178.10:http"]\n',
        'allow = ["fd00::1"]\n',
        'allow = ["nas.local"]\n',
        'deny = ["192.168.178.10"]\n',  # unknown key
        "allow = [\n",  # no TOML
    ],
)
def test_invalid_gateway_toml_fails(make_box, toml):
    with pytest.raises(Fail):
        gateway(make_box, toml)


# The units


def test_every_box_gets_the_gateway_and_leaves_through_it(make_box):
    box = Box(str(make_box()))
    units = box.units(False)
    gw = units["agent-containers-demo-gateway.container"]
    outbound = units["agent-containers-demo-outbound.network"]
    sandbox = units["agent-containers-demo-sandbox.container"]
    init = units["agent-containers-demo-init-home.container"]
    for text in units.values():
        assert quadlet.PLACEHOLDER.findall(text) == []
    address = box.gateway.address
    assert f"Network=agent-containers-demo-outbound.network:ip={address}\n" in gw
    assert "Network=agent-containers-demo-egress.network\n" in gw
    assert "Options=no_default_route=true\n" in outbound
    assert f"PodmanArgs=--route=0.0.0.0/0,{address}\n" in outbound
    # Sandbox and init leave only through the outbound network.
    for unit in (sandbox, init):
        assert "Network=agent-containers-demo-outbound.network\n" in unit
        assert "egress.network" not in unit
        assert "agent-containers-demo-gateway.service" in unit  # Wants=, After=


def test_a_sidecar_named_gateway_collides(make_box):
    box = make_box(sidecars="gateway")
    (box / "sidecars" / "gateway").mkdir(parents=True)
    (box / "sidecars" / "gateway" / "gateway.container").write_text("")
    with pytest.raises(Fail, match="sidecars names gateway"):
        Box(str(box))


def test_the_sandbox_wants_init_home(make_box):
    units = Box(str(make_box())).units(False)
    sandbox = units["agent-containers-demo-sandbox.container"]
    init = units["agent-containers-demo-init-home.container"]
    assert "agent-containers-demo-init.container" not in units
    assert "ContainerName=agent-containers-demo-init-home\n" in init
    for key in ("Wants=", "After="):
        line = next(x for x in sandbox.splitlines() if x.startswith(key))
        assert "agent-containers-demo-init-home.service" in line.split()
