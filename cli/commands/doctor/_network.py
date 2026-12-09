"""Access from the network: what workstations elsewhere need, by mDNS in
the LAN or by NetBird from any network."""

import json
import re
import shutil
import socket

from ...common import PROG, read_env_file
from ..jump import _jump as jump_host
from ._report import NOTE, OK, WARN, Report, output


def check_lan(report: Report, published: str) -> None:
    """Whether workstations on the network can reach the jump host. The
    firewall's open ports are not checkable without root."""
    report.section("Access from the network")
    settings = read_env_file(jump_host.ENV_FILE) if jump_host.ENV_FILE.is_file() else {}
    bind = settings.get("JUMP_BIND", "127.0.0.1")
    port = settings.get("JUMP_PORT", "2222")
    if bind != "0.0.0.0":
        report.line(
            NOTE,
            f"the jump host listens on {bind} only: reachable from this host, not the network",
            f"to open it: set JUMP_BIND=0.0.0.0 in {jump_host.ENV_FILE}, then {PROG} jump up",
        )
        return
    if published and not published.startswith("0.0.0.0:"):
        report.line(
            WARN,
            f"JUMP_BIND is 0.0.0.0, but the jump host publishes {published}",
            f"{PROG} jump up",
        )
    overlay = check_netbird(report, port)
    # With NetBird a host needs no mDNS: its gaps are only worth a note.
    gap = NOTE if overlay else WARN
    _, state = output(["systemctl", "is-active", "avahi-daemon"])
    if state == "active":
        report.line(OK, "avahi-daemon active (mDNS)")
    else:
        report.line(
            gap,
            f"avahi-daemon {state or 'not found'}: workstations cannot find this "
            "host by its .local name",
            "sudo systemctl enable --now avahi-daemon",
        )
    try:
        with open("/etc/nsswitch.conf") as f:
            hosts = next((line for line in f if line.startswith("hosts:")), "")
    except OSError:
        hosts = ""
    if re.search(r"\bmdns", hosts):
        report.line(OK, "nss-mdns in /etc/nsswitch.conf (.local names resolve here)")
    else:
        report.line(
            gap,
            "no mdns in the hosts line of /etc/nsswitch.conf; this host resolves no .local names",
            "install nss-mdns",
        )
    name = socket.gethostname().split(".")[0] + ".local"
    if output(["getent", "hosts", name])[0] == 0:
        report.line(OK, f"{name} resolves")
    else:
        report.line(gap, f"{name} does not resolve", "check avahi-daemon and nss-mdns")
    report.line(
        NOTE,
        f"firewall: not checkable without root; for mDNS, port {port}/tcp should be "
        "open only in the zone of your trusted networks",
        "sudo firewall-cmd --list-all --zone=<trusted zone>",
    )


def netbird_state(status_json: str) -> dict | None:
    """What `netbird status --json` says: connected, name, address and when
    the login expires; None if it is not readable."""
    try:
        status = json.loads(status_json)
    except ValueError:
        return None
    if not isinstance(status, dict):
        return None
    management = status.get("management") or {}
    return {
        "connected": status.get("daemonStatus") == "Connected"
        and bool(management.get("connected")),
        "status": status.get("daemonStatus") or "unknown",
        "fqdn": status.get("fqdn") or "",
        "ip": (status.get("netbirdIp") or "").split("/")[0],
        "expires": status.get("sessionExpiresAt") or "",
    }


def check_netbird(report: Report, port: str) -> bool:
    """Whether this host is on NetBird's overlay; True if connected."""
    if not shutil.which("netbird"):
        report.line(
            NOTE,
            "NetBird not installed: workstations in other networks cannot reach this host",
            "see docs/usage.md, Several hosts",
        )
        return False
    code, out = output(["netbird", "status", "--json"])
    state = netbird_state(out) if code == 0 else None
    if state is None or not state["connected"]:
        report.line(
            WARN,
            f"NetBird installed, but not connected ({state['status'] if state else 'no status'})",
            "netbird up",
        )
        return False
    report.line(OK, f"NetBird connected: {state['fqdn']} ({state['ip']})")
    if state["expires"]:
        report.line(
            NOTE,
            f"NetBird login expires {state['expires']}: then the host drops out of the overlay",
            "NetBird dashboard: Peers → this host → Login expiration off",
        )
    # Reading the zone needs no root (firewalld's info actions).
    if not shutil.which("firewall-cmd"):
        return True
    code, zone = output(["firewall-cmd", "--get-zone-of-interface=wt0"])
    if code == 0 and zone == "trusted":
        report.line(
            NOTE,
            "wt0 is in firewalld's trusted zone: only NetBird's policies filter the "
            f"overlay; let them allow TCP {port} only",
            "see docs/security.md, SSH access",
        )
    return True
