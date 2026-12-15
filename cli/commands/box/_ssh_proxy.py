"""The box's SSH proxy: git over SSH without a key in the sandbox.

A box gets one when its repos.toml (_repos.py) has an SSH repository
(git@host:path, ssh://git@host/path). Each host has a default key, and a
repository may name its own (`secret`), as with tokens. A key lives in the
host's Secret Service under the attributes `service agent-containers id
<box ID> secret <secret> key ssh host <host>`, <secret> as for tokens
(_egress.secret_attributes). The sandbox's ssh_config sends the git hosts
to the proxy, one port per host; the proxy allows git's commands for the
repositories of repos.toml only and runs them at the host with the
repository's key (platform/sidecars/ssh-proxy/git-route). The git hosts'
own keys are confirmed once and kept in the box's ssh_known_hosts. See
platform/sidecars/ssh-proxy/README.md.
"""

import json
import subprocess
import sys
import urllib.request
from pathlib import Path

from ... import quadlet
from ...common import REPO_DIR, Fail, host_env, info, run
from ._egress import check_secret, create_secret, secret_attributes
from ._repos import Repos

PLATFORM = REPO_DIR / "platform" / "sidecars" / "ssh-proxy"
NAME = "ssh-proxy"
IMAGE = "localhost/agent-containers-ssh-proxy"
# The proxy's name on the git-ssh network; also the name its host key goes
# by in the sandbox's known_hosts (HostKeyAlias).
ALIAS = "ssh-proxy"
# The first git host's port; the next ones count up.
FIRST_PORT = 2200
# The git hosts' keys, confirmed once; in the box directory, not run/: a
# trust decision to keep.
KNOWN_HOSTS = "ssh_known_hosts"
# Where the sandbox and init-workspace see their files.
SANDBOX_CONFIG = "/etc/ssh/ssh_config.d/agent-containers-ssh-proxy.conf"
SANDBOX_KNOWN_HOSTS = "/etc/agent-containers/ssh-proxy-known_hosts"
GITHUB_META = "https://api.github.com/meta"


class Key:
    """One key the proxy holds: a Secret Service entry, its Podman secret
    and the variable it becomes in the proxy (KEY_<n>)."""

    def __init__(
        self, box_name: str, box_id: str | None, host, secret: str, paths: list,
        index: int,
    ):  # fmt: skip
        self.host = host.name
        self.secret = secret
        self.paths = paths
        self.index = index
        self.attributes = secret_attributes(box_id, secret, "ssh", host.name)
        parts = [f"{quadlet.PREFIX}{box_name}", "ssh", host.name]
        if secret != host.secret:
            parts.append(secret)
        self.podman = "-".join(parts)

    @property
    def env(self) -> str:
        return f"KEY_{self.index}"


class SshProxy:
    """The SSH proxy settings of one box, from its repos.toml."""

    def __init__(self, box_dir: Path, box_name: str, box_id: str | None, repos: Repos):
        self.box_dir = box_dir
        self.box_name = box_name
        self.box_id = box_id
        self.dir = box_dir / "run" / NAME
        ssh = [r for r in repos.repos if r.scheme == "ssh"]
        self.hosts = list(dict.fromkeys(r.host for r in ssh))
        self.ports = {h: FIRST_PORT + i for i, h in enumerate(self.hosts)}
        groups = {}
        for r in ssh:
            secret = r.secret or repos.hosts[r.host].secret
            groups.setdefault((r.host, secret), []).append(r.path)
        self.keys = [
            Key(box_name, box_id, repos.hosts[host], secret, paths, i)
            for i, ((host, secret), paths) in enumerate(groups.items())
        ]

    @classmethod
    def load(
        cls, box_dir: Path, box_name: str, box_id: str | None, repos: Repos
    ) -> "SshProxy | None":
        """A proxy when repos.toml has an SSH repository; None if not."""
        if not any(r.scheme == "ssh" for r in repos.repos):
            return None
        return cls(box_dir, box_name, box_id, repos)

    @property
    def network(self) -> str:
        return f"{quadlet.PREFIX}{self.box_name}-git-ssh.network"

    def unit_values(self) -> dict:
        """The values the proxy's, the sandbox's and init-workspace's units
        need."""
        mounts = (
            f"Network={self.network}\n"
            f"Volume={self.dir}/ssh_config:{SANDBOX_CONFIG}:ro\n"
            f"Volume={self.dir}/known_hosts:{SANDBOX_KNOWN_HOSTS}:ro"
        )
        return {
            "GIT_SSH_NETWORK": self.network,
            "SSH_PROXY_PORT": str(FIRST_PORT),
            "SSH_PROXY_SECRETS": "\n".join(
                f"Secret={k.podman},type=env,target={k.env}" for k in self.keys
            ),
            "SSH_PROXY_SANDBOX": mounts,
            "SSH_PROXY_INIT": mounts,
        }

    def routes(self) -> dict:
        """The proxy's files in run/ssh-proxy/routes/, but the git hosts'
        keys: hosts (<port> <host>) and repos (<host> <path> <key>)."""
        return {
            "hosts": "".join(f"{p} {h}\n" for h, p in self.ports.items()),
            "repos": "".join(
                f"{k.host} {path} {k.index}\n" for k in self.keys for path in k.paths
            ),
        }

    def ssh_config(self) -> str:
        """The sandbox's ssh settings: each git host is the proxy, on its
        port, checked against the proxy's host key. No identity and no
        agent: the proxy holds the keys."""
        lines = [
            "# Written by agent-containers box up: git over SSH goes through the",
            "# box's SSH proxy, which holds the keys.",
        ]
        for host, port in self.ports.items():
            lines += [
                f"Host {host}",
                f"  HostName {ALIAS}",
                f"  Port {port}",
                "  User git",
                f"  HostKeyAlias {ALIAS}",
                f"  GlobalKnownHostsFile {SANDBOX_KNOWN_HOSTS}",
                "  UserKnownHostsFile /dev/null",
                "  StrictHostKeyChecking yes",
                "  IdentityFile none",
                "  IdentitiesOnly yes",
                "  IdentityAgent none",
                "  BatchMode yes",
            ]
        return "\n".join(lines) + "\n"

    def prepare(self) -> None:
        """Everything the units need but the proxy's host key (that needs
        its image; write_host_key): files, the git hosts' keys, the secrets."""
        routes = self.dir / "routes"
        routes.mkdir(parents=True, exist_ok=True)
        for name, text in self.routes().items():
            (routes / name).write_text(text)
        (routes / "known_hosts").write_text(
            confirm_known_hosts(self.box_dir, self.hosts)
        )
        (self.dir / "ssh_config").write_text(self.ssh_config())
        for k in self.keys:
            check_secret(
                self.box_name,
                k.attributes,
                "SSH key" + (f" '{k.secret}'" if k.secret else "") + f" for {k.host}",
                ", ".join(k.paths),
                "< PRIVATE_KEY_FILE",
            )
            create_secret(self.box_name, k.podman, k.attributes)

    def write_host_key(self) -> None:
        """The proxy's host key for the sandbox's known_hosts: made on the
        proxy's volume by its image, once, and read here before the units
        start, so the sandbox trusts it from its first login."""
        volume = f"{quadlet.PREFIX}{self.box_id}-{NAME}-hostkeys"
        shown = run(
            ["podman", "run", "--rm", "-v", f"{volume}:/var/lib/sshd",
             IMAGE, "hostkey"],
            env=host_env(), capture=True,
        ).split()  # fmt: skip
        if len(shown) < 2:
            raise Fail(f"the SSH proxy's image gave no host key ({IMAGE})")
        (self.dir / "known_hosts").write_text(f"{ALIAS} {shown[0]} {shown[1]}\n")


def known_hosts_lines(text: str) -> dict:
    """Host -> its lines, from a known_hosts text."""
    found = {}
    for line in text.splitlines():
        words = line.split()
        if len(words) >= 3 and not line.startswith("#"):
            found.setdefault(words[0], []).append(line)
    return found


def github_keys() -> list:
    """GitHub's SSH host keys from its API, over TLS: nothing to confirm."""
    try:
        with urllib.request.urlopen(GITHUB_META, timeout=30) as answer:
            keys = json.load(answer)["ssh_keys"]
    except (OSError, ValueError, KeyError) as e:
        raise Fail(f"could not fetch GitHub's SSH host keys from {GITHUB_META}: {e}")
    return [f"github.com {k}" for k in keys]


def scanned_keys(host: str, path: Path) -> list:
    """A host's SSH keys by ssh-keyscan, kept only once the user confirmed
    their fingerprints: the scan itself trusts the network."""
    scanned = subprocess.run(
        ["ssh-keyscan", "-q", "-t", "ed25519,ecdsa,rsa", host],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False,
    ).stdout  # fmt: skip
    lines = [line for line in scanned.splitlines() if line and not line.startswith("#")]
    if not lines:
        raise Fail(f"ssh-keyscan found no SSH host key for {host}")
    prints = subprocess.run(
        ["ssh-keygen", "-lf", "-"], input="\n".join(lines) + "\n",
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False,
    ).stdout  # fmt: skip
    if not sys.stdin.isatty():
        raise Fail(
            f"the SSH host keys of {host} are not confirmed yet; run box up in a "
            f"terminal to confirm their fingerprints, or put the keys {host} "
            f"publishes into {path}",
            2,
        )
    info(f"SSH host keys of {host}, as ssh-keyscan found them:")
    for line in prints.splitlines():
        info(f"    {line}")
    answer = input(
        f"Are these the fingerprints {host} publishes? Then the box trusts them [y/N] "
    )
    if answer.strip().lower() not in ("y", "yes"):
        raise Fail(f"the SSH host keys of {host} were not confirmed", 2)
    return lines


def confirm_known_hosts(box_dir: Path, hosts: list) -> str:
    """The git hosts' keys for the proxy, from the box's ssh_known_hosts;
    a host missing there is added: GitHub's from its API, any other's by
    ssh-keyscan once the user confirmed it."""
    path = box_dir / KNOWN_HOSTS
    text = path.read_text() if path.is_file() else (
        "# The SSH host keys of the git hosts the box's SSH proxy reaches\n"
        "# (repos.toml), confirmed once. Delete a host's lines to fetch them again.\n"
    )  # fmt: skip
    known = known_hosts_lines(text)
    added = []
    for host in hosts:
        if host in known:
            continue
        lines = github_keys() if host == "github.com" else scanned_keys(host, path)
        known[host] = lines
        added += lines
    if added:
        path.write_text(text.rstrip("\n") + "\n" + "\n".join(added) + "\n")
        info(f"Added the SSH host keys of the git hosts to {path}")
    return "".join(line + "\n" for host in hosts for line in known[host])
