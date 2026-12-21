"""The box's SSH proxy: git over SSH without a key in the sandbox.

A box gets one when its repos.toml (_repos.py) has an SSH repository
(git@host:path, ssh://git@host[:port]/path). Each host has a key, and a
repository with deploy_key its own: a deploy key holds for one repository
at the hoster. A key lives in the host's Secret Service under the
attributes `service agent-containers id <box ID> key ssh host <host>`, a
deploy key under `… key deploy_key host <host> repo <path>`
(_egress.secret_attributes). The sandbox's ssh_config sends the git hosts
to the proxy, one port per host; the proxy allows git's commands for the
repositories of repos.toml only and runs them at the host with the
repository's key (platform/sidecars/ssh-proxy/git-route). The git hosts'
own keys are confirmed once per machine and kept next to config.toml
(ssh_known_hosts), for every box. See
platform/sidecars/ssh-proxy/README.md.
"""

import json
import subprocess
import sys
import urllib.request
from pathlib import Path

from ... import config, quadlet
from ...common import REPO_DIR, Fail, host_env, info, run
from ._egress import DEPLOY_KEY, check_secret, create_secret, secret_attributes
from ._repos import Repos

PLATFORM = REPO_DIR / "platform" / "sidecars" / "ssh-proxy"
NAME = "ssh-proxy"
IMAGE = "localhost/agent-containers-ssh-proxy"
# The proxy's name on the git-ssh network; also the name its host key goes
# by in the sandbox's known_hosts (HostKeyAlias).
ALIAS = "ssh-proxy"
# The first git host's port; the next ones count up.
FIRST_PORT = 2200
# A box's own file of the git hosts' keys, from before they were kept once
# per machine (config.known_hosts_path); box up merges it into that.
KNOWN_HOSTS = "ssh_known_hosts"
# Where the sandbox and init-workspace see their files.
SANDBOX_CONFIG = "/etc/ssh/ssh_config.d/agent-containers-ssh-proxy.conf"
SANDBOX_KNOWN_HOSTS = "/etc/agent-containers/ssh-proxy-known_hosts"
GITHUB_META = "https://api.github.com/meta"


class Key:
    """One key the proxy holds: a Secret Service entry, its Podman secret
    and the variable it becomes in the proxy (KEY_<n>). deploy: the
    repository a deploy key is for (its name in the box and its path), or
    None for the host's key."""

    def __init__(
        self, box_name: str, box_id: str | None, host: str, paths: list,
        index: int, deploy=None,
    ):  # fmt: skip
        self.host = host
        self.paths = paths
        self.index = index
        self.deploy = deploy
        parts = [f"{quadlet.PREFIX}{box_name}", "ssh", host]
        if deploy:
            self.attributes = secret_attributes(box_id, DEPLOY_KEY, host, deploy.path)
            # The repository's name: unique in the box, and fit for a
            # Podman secret's name, which its path (a /) is not.
            parts.append(deploy.name)
        else:
            self.attributes = secret_attributes(box_id, "ssh", host)
        self.podman = "-".join(parts)

    @property
    def what(self) -> str:
        if self.deploy:
            return f"deploy key for {self.deploy.path} on {self.host}"
        return f"SSH key for {self.host}"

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
        # The port a host's URLs name, if any (_repos allows one per host).
        named = {r.host: r.port for r in ssh if r.port}
        # The git host's own SSH port.
        self.upstream = {h: named.get(h, 22) for h in self.hosts}
        # The proxy's port for each host, which tells it the host: the one
        # the URLs name, as git connects to it (ssh -p) and that overrides
        # the sandbox's ssh_config; else one from FIRST_PORT up.
        free = (p for p in range(FIRST_PORT, 65536) if p not in named.values())
        self.ports = {h: named[h] if h in named else next(free) for h in self.hosts}
        # The host's key for its repositories without one of their own,
        # then a deploy key per repository that has one.
        groups, deploys = {}, {}
        for r in ssh:
            own = r.path if r.deploy_key else ""
            deploys[(r.host, own)] = r if own else None
            groups.setdefault((r.host, own), []).append(r.path)
        self.keys = [
            Key(box_name, box_id, host, paths, i, deploys[(host, own)])
            for i, ((host, own), paths) in enumerate(groups.items())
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
            "SSH_PROXY_PORT": str(next(iter(self.ports.values()))),
            "SSH_PROXY_SECRETS": "\n".join(
                f"Secret={k.podman},type=env,target={k.env}" for k in self.keys
            ),
            "SSH_PROXY_SANDBOX": mounts,
            "SSH_PROXY_INIT": mounts,
        }

    def known_name(self, host: str) -> str:
        """The host as ssh names it in known_hosts: with its port, if not 22."""
        port = self.upstream[host]
        return host if port == 22 else f"[{host}]:{port}"

    def routes(self) -> dict:
        """The proxy's files in run/ssh-proxy/routes/, but the git hosts'
        keys: hosts (<proxy port> <host> <host's port>) and repos (<host>
        <path> <key>)."""
        return {
            "hosts": "".join(
                f"{p} {h} {self.upstream[h]}\n" for h, p in self.ports.items()
            ),
            "repos": "".join(
                f"{k.host} {path} {k.index}\n" for k in self.keys for path in k.paths
            ),
        }

    def ssh_config(self) -> str:
        """The sandbox's ssh settings: each git host is reached through
        the proxy, on its port, checked against the proxy's host key. No
        identity and no agent: the proxy holds the keys.

        HostName stays the git host, and nc carries the connection to the
        proxy: gh and glab take a remote's host from HostName (as ssh -G
        gives it), and with HostName ssh-proxy they knew no project."""
        lines = [
            "# Written by agent-containers box up: git over SSH goes through the",
            "# box's SSH proxy, which holds the keys.",
        ]
        for host, port in self.ports.items():
            lines += [
                f"Host {host}",
                f"  HostName {host}",
                f"  Port {port}",
                f"  ProxyCommand nc {ALIAS} %p",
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
            confirm_known_hosts(self.box_dir, [self.known_name(h) for h in self.hosts])
        )
        (self.dir / "ssh_config").write_text(self.ssh_config())
        for k in self.keys:
            check_secret(
                self.box_name,
                k.attributes,
                k.what,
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
    their fingerprints: the scan itself trusts the network. host as in
    known_hosts: name, or [name]:port."""
    name, _, port = host.removeprefix("[").partition("]:")
    scanned = subprocess.run(
        ["ssh-keyscan", "-q", "-t", "ed25519,ecdsa,rsa", "-p", port or "22", name],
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


HEADER = (
    "# The SSH host keys of the git hosts the boxes' SSH proxies reach\n"
    "# (repos.toml), confirmed once for every box of this host. Delete a\n"
    "# host's lines to fetch them again.\n"
)


def merge_box_known_hosts(box_dir: Path, path: Path, text: str) -> str:
    """A box's own ssh_known_hosts, from before the keys were kept per
    machine, merged into the machine's text: its hosts were confirmed
    already. Two different keys for one host stop box up. The box's file
    is removed once merged."""
    own = box_dir / KNOWN_HOSTS
    if not own.is_file() or own.resolve() == path.resolve():
        return text
    known = known_hosts_lines(text)
    added = []
    for host, lines in known_hosts_lines(own.read_text()).items():
        if host not in known:
            added += lines
        elif sorted(known[host]) != sorted(lines):
            raise Fail(
                f"{own} and {path} hold different SSH host keys for {host}; keep "
                f"the right ones in {path} and delete {own}",
                2,
            )
    if added:
        text = text.rstrip("\n") + "\n" + "\n".join(added) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    own.unlink()
    info(f"Moved the SSH host keys of {own} to {path}, for every box")
    return text


def confirm_known_hosts(box_dir: Path, hosts: list) -> str:
    """The git hosts' keys for the proxy, from the machine's ssh_known_hosts
    (and a box's own one from before, merged into it); hosts as
    known_hosts names them (name, or [name]:port). A host missing there is
    added: GitHub's from its API, any other's by ssh-keyscan once the user
    confirmed it, for every box from then on."""
    path = config.known_hosts_path()
    text = path.read_text() if path.is_file() else HEADER
    text = merge_box_known_hosts(box_dir, path, text)
    known = known_hosts_lines(text)
    added = []
    for host in hosts:
        if host in known:
            continue
        lines = github_keys() if host == "github.com" else scanned_keys(host, path)
        known[host] = lines
        added += lines
    if added:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.rstrip("\n") + "\n" + "\n".join(added) + "\n")
        info(f"Added the SSH host keys of the git hosts to {path}")
    return "".join(line + "\n" for host in hosts for line in known[host])
