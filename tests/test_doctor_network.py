"""doctor's reading of `netbird status --json`."""

import json

from cli.commands.doctor._network import netbird_state

CONNECTED = {
    "daemonStatus": "Connected",
    "management": {"url": "https://api.netbird.io:443", "connected": True, "error": ""},
    "fqdn": "host.netbird.cloud",
    "netbirdIp": "100.84.1.2/16",
    "sessionExpiresAt": "2026-12-10T09:25:40Z",
}


def test_a_connected_host_gives_its_name_address_and_expiry():
    state = netbird_state(json.dumps(CONNECTED))
    assert state == {
        "connected": True,
        "status": "Connected",
        "fqdn": "host.netbird.cloud",
        "ip": "100.84.1.2",
        "expires": "2026-12-10T09:25:40Z",
    }


def test_without_management_the_host_counts_as_not_connected():
    status = dict(CONNECTED, management={"connected": False})
    assert netbird_state(json.dumps(status))["connected"] is False


def test_a_stopped_daemon_is_not_connected():
    state = netbird_state(json.dumps({"daemonStatus": "NeedsLogin"}))
    assert state["connected"] is False
    assert state["status"] == "NeedsLogin"
    assert state["expires"] == ""


def test_unreadable_output_gives_none():
    assert netbird_state("Error: daemon not running") is None
    assert netbird_state("[]") is None
