"""Access from the network: what workstations on the LAN need."""

import re
import socket

from ...common import PROG, read_env_file
from ..jump import _jump as jump_host
from ._report import NOTE, OK, WARN, Report, output


def check_lan(report: Report, published: str) -> None:
    """Whether workstations on the network can reach the jump host. The
    firewall is not checkable without root."""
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
    _, state = output(["systemctl", "is-active", "avahi-daemon"])
    if state == "active":
        report.line(OK, "avahi-daemon active (mDNS)")
    else:
        report.line(
            WARN,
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
            WARN,
            "no mdns in the hosts line of /etc/nsswitch.conf; this host resolves no .local names",
            "install nss-mdns",
        )
    name = socket.gethostname().split(".")[0] + ".local"
    if output(["getent", "hosts", name])[0] == 0:
        report.line(OK, f"{name} resolves")
    else:
        report.line(WARN, f"{name} does not resolve", "check avahi-daemon and nss-mdns")
    report.line(
        NOTE,
        f"firewall: not checkable without root; port {port}/tcp should be open "
        "only in the zone of your trusted networks",
        "sudo firewall-cmd --list-all --zone=<trusted zone>",
    )
