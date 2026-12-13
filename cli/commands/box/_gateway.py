"""The box's gateway: the route of its sandbox and init containers to the
internet.

Every box gets one. The sandbox and the init containers sit on the box's
outbound network, whose one default route points to the gateway's fixed
address; the gateway forwards to the internet and drops everything to
private ranges (LAN, host, other container networks). A box may allow some
private addresses in a gateway.toml next to its box.toml:

  allow = ["192.168.178.10:443", "192.168.178.0/24"]

ADDRESS[/PREFIX][:PORT]; a port holds for TCP and UDP. box up writes the
rules into run/gateway/gateway.nft. See docs/architecture.md and
experiments/gateway.sh.
"""

import hashlib
import ipaddress
import subprocess
import tomllib
from pathlib import Path

from ... import quadlet
from ...common import REPO_DIR, Fail, host_env

PLATFORM = REPO_DIR / "platform" / "gateway"
NAME = "gateway"
FILE = "gateway.toml"
IMAGE = "localhost/agent-containers-gateway"
# Outbound subnets come from here, one /24 per box, unused on this host.
POOL = ipaddress.ip_network("10.90.0.0/16")
PRIVATE = [
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
        "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/3",
    )
]  # fmt: skip


def outbound_network(box_name: str) -> str:
    return f"{quadlet.PREFIX}{box_name}-outbound"


def _podman(*args: str) -> str:
    return subprocess.run(
        ["podman", *args], env=host_env(), stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, check=False,
    ).stdout  # fmt: skip


def existing_subnet(box_name: str):
    """The subnet of the box's outbound network if it exists, so a box keeps
    its subnet (and its units stay the same) from one box up to the next."""
    shown = _podman(
        "network", "inspect", outbound_network(box_name),
        "--format", "{{range .Subnets}}{{.Subnet}} {{end}}",
    ).split()  # fmt: skip
    return ipaddress.ip_network(shown[0]) if shown else None


def used_subnets() -> list:
    """Subnets of all Podman networks and the destinations of the host's
    routes (LAN, VPN, Docker bridges)."""
    podman = _podman(
        "network", "ls", "--format", "{{range .Subnets}}{{.Subnet}} {{end}}"
    )
    routes = subprocess.run(
        ["ip", "-4", "-o", "route", "show"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    ).stdout
    words = podman.split() + [
        line.split()[0] for line in routes.splitlines() if line.strip()
    ]
    found = []
    for word in words:
        if "/" not in word:
            continue
        try:
            network = ipaddress.ip_network(word, strict=False)
        except ValueError:
            continue
        if network.version == 4:
            found.append(network)
    return found


def choose_subnet(box_name: str, used: list):
    """A /24 of POOL that overlaps nothing in use. The search starts at a
    place given by the box's name, so a box mostly gets the same one again."""
    candidates = list(POOL.subnets(new_prefix=24))
    start = int(hashlib.sha256(box_name.encode()).hexdigest(), 16) % len(candidates)
    for candidate in candidates[start:] + candidates[:start]:
        if not any(candidate.overlaps(u) for u in used):
            return candidate
    raise Fail(f"no free /24 left in {POOL} for the gateway of box {box_name}")


def parse_allow(entry, where: str) -> tuple:
    """ADDRESS[/PREFIX][:PORT] -> (network, port or None)."""
    if not isinstance(entry, str):
        raise Fail(f'{where}: allow: use strings like "192.168.178.10:443"', 2)
    address, port = entry, None
    if ":" in entry:
        address, _, text = entry.rpartition(":")
        if not text.isdigit() or not 1 <= int(text) <= 65535:
            raise Fail(f"{where}: allow: '{entry}': the port is not 1 to 65535", 2)
        port = int(text)
    try:
        network = ipaddress.ip_network(address, strict=False)
    except ValueError:
        raise Fail(f"{where}: allow: '{entry}' is not ADDRESS[/PREFIX][:PORT]", 2)
    if network.version != 4:
        raise Fail(f"{where}: allow: '{entry}': IPv4 only, the box has no IPv6", 2)
    if not any(network.subnet_of(p) for p in PRIVATE):
        raise Fail(
            f"{where}: allow: '{entry}' is not in a private range; the "
            "internet is open anyway",
            2,
        )
    return network, port


class Gateway:
    """The gateway settings of one box: its exceptions, its subnet."""

    def __init__(self, box_dir: Path, box_name: str, allow: list):
        self.box_name = box_name
        self.allow = allow
        self.dir = box_dir / "run" / NAME
        self._subnet = None

    @classmethod
    def load(cls, box_dir: Path, box_name: str) -> "Gateway":
        path = box_dir / FILE
        allow = []
        if path.is_file():
            try:
                settings = tomllib.loads(path.read_text())
            except tomllib.TOMLDecodeError as e:
                raise Fail(f"{path}: {e}", 2) from e
            unknown = set(settings) - {"allow"}
            if unknown:
                raise Fail(
                    f"{path}: unknown keys {', '.join(sorted(unknown))}; use allow", 2
                )
            entries = settings.get("allow", [])
            if not isinstance(entries, list):
                raise Fail(f'{path}: allow = ["ADDRESS[/PREFIX][:PORT]", …]', 2)
            allow = [parse_allow(e, str(path)) for e in entries]
        return cls(box_dir, box_name, allow)

    @property
    def subnet(self):
        if self._subnet is None:
            self._subnet = existing_subnet(self.box_name) or choose_subnet(
                self.box_name, used_subnets()
            )
        return self._subnet

    @property
    def address(self) -> str:
        """The gateway's fixed address: the first after the bridge's."""
        return str(self.subnet.network_address + 2)

    def unit_values(self) -> dict:
        upper = list(self.subnet.subnets(new_prefix=self.subnet.prefixlen + 1))[1]
        return {
            "OUTBOUND_SUBNET": str(self.subnet),
            "OUTBOUND_RANGE": str(upper),
            "GATEWAY_IP": self.address,
        }

    def rules(self) -> str:
        lines = []
        for network, port in self.allow:
            target = f"ip daddr {network}"
            if port is not None:
                target += f" meta l4proto {{ tcp, udp }} th dport {port}"
            lines.append(f"    {target} accept")
        values = {
            "OUTBOUND_SUBNET": str(self.subnet),
            "ALLOW_RULES": "\n".join(lines) if lines else "    # (none)",
        }
        return quadlet.PLACEHOLDER.sub(
            lambda m: values.get(m.group(1), m.group(0)),
            (PLATFORM / "gateway.nft").read_text(),
        )

    def prepare(self) -> None:
        """Writes the rules the gateway loads at its start."""
        self.dir.mkdir(exist_ok=True)
        (self.dir / "gateway.nft").write_text(self.rules())
