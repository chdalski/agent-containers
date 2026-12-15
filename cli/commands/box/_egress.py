"""The box's egress proxy: GitHub and GitLab without a key or token in the
sandbox.

A box gets one when its repos.toml (_repos.py) has an https repository on
GitHub or GitLab, or a host with api = true. Each host has a default
token, and a repository may name its own (`secret`); the proxy picks the
token by the repository's path. A token lives in the host's Secret
Service under the attributes `service agent-containers id <box ID>
secret <secret> key <github|gitlab> host <host>`, where <secret> is the
one repos.toml names or "default" (secret_attributes). The box ID
(_identity.py) keeps the entries with the box when it is renamed, and
apart from every other box. box up then renders the proxy's unit from
platform/sidecars/egress-proxy/, writes its Caddyfile, a CA and the sandbox's settings into
run/egress-proxy/, and creates one Podman secret per token that refers to
it. See platform/sidecars/egress-proxy/README.md.
"""

import os
import shutil
import subprocess
from pathlib import Path

from ... import quadlet
from ...common import REPO_DIR, Fail, host_env, info, run, succeeds, warn
from ._repos import DEFAULT_HOST, Repos

PLATFORM = REPO_DIR / "platform" / "sidecars" / "egress-proxy"
# The driver is installed outside the repository: a Podman secret names its
# driver by path, and needs that very path to be deleted again.
DRIVER_SOURCE = REPO_DIR / "platform" / "host" / "secret-service-driver.sh"
DRIVER = (
    Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    / "agent-containers"
    / "secret-service-driver"
)
# Where the driver keeps each secret's attributes, by secret ID.
SECRETS = DRIVER.parent / "secrets"
NAME = "egress-proxy"
# The box a Podman secret belongs to; box up and box remove delete only
# those of their box.
LABEL = "agent-containers.box"
# Where the sandbox sees the CA; the entrypoint trusts agent-containers-*.crt.
SANDBOX_CA = "/usr/local/share/ca-certificates/agent-containers-egress-proxy.crt"
# Where init-workspace sees it: for git only (GIT_SSL_CAINFO).
INIT_CA = "/etc/agent-containers/egress-proxy-ca.crt"


# The secret of a box's default token or key.
DEFAULT_SECRET = "default"


def secret_attributes(box_id: str | None, secret: str, key: str, host: str) -> list:
    """The Secret Service attributes of a box's token or key: its box ID,
    the secret repos.toml names (none: "default"), the kind of key and the
    host. Always all of them: a lookup finds every entry that has at least
    the attributes asked for, so the default key of github.com would
    otherwise also find a repository's own key there."""
    return [
        "service", "agent-containers", "id", box_id or "-",
        "secret", secret or DEFAULT_SECRET, "key", key, "host", host,
    ]  # fmt: skip


def secret_label(box_name: str, attributes: list) -> str:
    """The entry's label, which the Secret Service shows: the box name, for
    people; nothing looks it up by it."""
    values = dict(zip(attributes[::2], attributes[1::2]))
    secret = values["secret"] if values["secret"] != DEFAULT_SECRET else ""
    parts = [secret, values["key"], values["host"]]
    return " ".join(["agent-containers", box_name, *[p for p in parts if p]])


class Token:
    """One token the proxy holds: a Secret Service entry, its Podman secret
    and the variables it becomes in the proxy (TOKEN_<n>, AUTH_<n>)."""

    def __init__(self, hoster: "Hoster", secret: str, paths: list):
        self.secret = secret
        self.paths = paths
        self.label = hoster.label
        own_host = hoster.host != DEFAULT_HOST[hoster.key]
        self.attributes = secret_attributes(
            hoster.box_id, secret, hoster.key, hoster.host
        )
        parts = [f"{quadlet.PREFIX}{hoster.box_name}", hoster.key]
        if own_host:
            parts.append(hoster.host)
        if secret != hoster.default_secret:
            parts.append(secret)
        self.podman = "-".join(parts)
        self.user = hoster.user
        self.index = 0  # set by Egress: unique in the proxy

    @property
    def env(self) -> str:
        return f"TOKEN_{self.index}"

    @property
    def auth(self) -> str:
        return f"AUTH_{self.index}"


class Hoster:
    """One host with a token in repos.toml. Subclasses say what is
    particular to the hoster: its names, and what the sandbox needs to use
    it."""

    key = ""  # github or gitlab: the Secret Service key
    label = ""
    user = ""  # git's user name with a token (Basic auth)

    def __init__(self, box_name: str, box_id: str | None, host, repos: list):
        self.box_name = box_name
        self.box_id = box_id
        self.host = host.name
        self.api = host.api
        self.default_secret = host.secret
        self.repos = [r.path for r in repos]
        groups = {}
        for r in repos:
            groups.setdefault(r.secret or host.secret, []).append(r.path)
        if self.api:
            groups.setdefault(host.secret, [])
        # Repositories with their own token first; the paths do not overlap,
        # the order only keeps the Caddyfile easy to read.
        order = sorted(groups, key=lambda s: (s == host.secret, s))
        self.tokens = [Token(self, s, groups[s]) for s in order]

    def default_token(self) -> "Token | None":
        for t in self.tokens:
            if t.secret == self.default_secret:
                return t
        return None

    def aliases(self) -> list:
        """The names the sandbox resolves to the proxy."""
        return [self.host]

    def ca_names(self) -> list:
        """The names the CA may sign; each covers its subdomains."""
        return [self.host]

    def caddy(self) -> str:
        """This hoster's part of the Caddyfile."""
        handles = ""
        for t in self.tokens:
            if not t.paths:
                continue
            paths = " ".join(f"/{p}.git /{p}.git/* /{p} /{p}/*" for p in t.paths)
            handles += (
                f"\t@repo_{t.index} path {paths}\n"
                f"\thandle @repo_{t.index} {{\n"
                f'\t\trequest_header Authorization "Basic {{env.{t.auth}}}"\n'
                f"\t\timport upstream {self.host}\n"
                "\t}\n"
            )
        default = self.default_token()
        values = {
            "HOST": self.host,
            "REPO_HANDLES": handles.rstrip("\n"),
            # Without api the sandbox's own header goes too: nothing it sends
            # passes as a login.
            "API_AUTHORIZATION": f'request_header Authorization "Bearer {{env.{default.env}}}"'
            if self.api and default
            else "request_header -Authorization",
        }
        return quadlet.PLACEHOLDER.sub(
            lambda m: values.get(m.group(1), m.group(0)),
            (PLATFORM / f"{self.key}.caddy").read_text(),
        )

    def environment(self) -> list:
        """Variables for SSH sessions in the sandbox."""
        return []


class GitHub(Hoster):
    key = "github"
    label = "GitHub"
    user = "x-access-token"

    def aliases(self) -> list:
        return ["github.com", "api.github.com", "api.githubcopilot.com"]

    def ca_names(self) -> list:
        return ["github.com", "api.githubcopilot.com"]

    def environment(self) -> list:
        # gh needs some token to run at all; the proxy replaces it.
        return ["GH_TOKEN=replaced-by-the-egress-proxy"] if self.api else []


class GitLab(Hoster):
    key = "gitlab"
    label = "GitLab"
    user = "oauth2"

    def environment(self) -> list:
        if not self.api:
            return []
        # glab needs some token to run at all; the proxy replaces it.
        lines = ["GITLAB_TOKEN=replaced-by-the-egress-proxy"]
        if self.host != DEFAULT_HOST["gitlab"]:
            lines.append(f"GITLAB_HOST={self.host}")
        return lines


HOSTERS = {h.key: h for h in (GitHub, GitLab)}


class Egress:
    """The egress settings of one box, from its repos.toml."""

    def __init__(self, box_dir: Path, box_name: str, hosters: list):
        self.box_name = box_name
        self.hosters = hosters
        self.dir = box_dir / "run" / NAME
        self.ca = self.dir / "ca"
        for i, t in enumerate(self.tokens()):
            t.index = i

    @classmethod
    def load(
        cls, box_dir: Path, box_name: str, box_id: str | None, repos: Repos
    ) -> "Egress | None":
        """A proxy for every host with a type and https repositories or
        api; None if there is none."""
        hosters = []
        for host in repos.hosts.values():
            if not host.type:
                continue
            on_host = [r for r in repos.https() if r.host == host.name]
            if on_host or host.api:
                hosters.append(HOSTERS[host.type](box_name, box_id, host, on_host))
        return cls(box_dir, box_name, hosters) if hosters else None

    def tokens(self) -> list:
        return [t for h in self.hosters for t in h.tokens]

    def unit_values(self) -> dict:
        """The values the proxy's and the sandbox's units need."""
        aliases = ["egress-proxy"] + [a for h in self.hosters for a in h.aliases()]
        return {
            "EGRESS_ALIASES": ",".join(f"alias={a}" for a in aliases),
            "EGRESS_SECRETS": "\n".join(
                f"Secret={t.podman},type=env,target={t.env}" for t in self.tokens()
            ),
            # git sends a token as Basic auth with the hoster's user name;
            # Caddy has no base64, so the shell makes it at the start. %% is
            # systemd's escape for %.
            "EGRESS_AUTH": "".join(
                f'export {t.auth}="$(printf "{t.user}:%%s" "${t.env}" | base64 -w0)"; '
                for t in self.tokens()
            ),
            "EGRESS_INIT": (
                f"Volume={self.ca}/root.crt:{INIT_CA}:ro\n"
                f"Environment=GIT_SSL_CAINFO={INIT_CA}"
            ),
            "EGRESS_SANDBOX": (
                f"Volume={self.ca}/root.crt:{SANDBOX_CA}:ro\n"
                f"Volume={self.dir}/environment:/etc/agent-containers/environment.d/{NAME}:ro"
            ),
        }

    def caddyfile(self) -> str:
        """The proxy's Caddyfile: the shared part, then one per hoster."""
        base = quadlet.PLACEHOLDER.sub(
            lambda m: {"BOX_NAME": self.box_name}.get(m.group(1), m.group(0)),
            (PLATFORM / "Caddyfile").read_text(),
        )
        return base + "".join(h.caddy() for h in self.hosters)

    def environment(self) -> str:
        """Variables for SSH sessions in the sandbox (pam_env). Nothing
        rewrites SSH remotes to HTTPS: each remote takes the way of its
        scheme (SSH: the SSH proxy)."""
        lines = [f"NODE_EXTRA_CA_CERTS={SANDBOX_CA}"]
        for h in self.hosters:
            lines += h.environment()
        return "\n".join(lines) + "\n"

    def prepare(self) -> None:
        """Everything the units need before they start; leaves what exists."""
        self.dir.mkdir(exist_ok=True)
        self.write_ca()
        (self.dir / "Caddyfile").write_text(self.caddyfile())
        (self.dir / "environment").write_text(self.environment())
        for t in self.tokens():
            check_secret(
                self.box_name,
                t.attributes,
                f"{t.label} token" + (f" '{t.secret}'" if t.secret else ""),
                ", ".join(t.paths) or "the API",
            )
            create_secret(self.box_name, t.podman, t.attributes)

    def write_ca(self) -> None:
        """A CA valid only for the hosters' names (name constraints), made
        again when they change. The key stays in run/, which only the
        proxy mounts."""
        names = sorted({n for h in self.hosters for n in h.ca_names()})
        recorded = self.ca / "names"
        if (self.ca / "root.key").is_file() and (
            recorded.is_file() and recorded.read_text().split() == names
        ):
            return
        info(f"Creating the egress proxy's CA for {', '.join(names)} in {self.ca}")
        self.ca.mkdir(mode=0o700, exist_ok=True)
        permitted = ",".join(f"permitted;DNS:{n}" for n in names)
        # openssl reports progress on stderr; show it only on failure.
        result = subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "ec",
                "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "3650",
                "-keyout", str(self.ca / "root.key"), "-out", str(self.ca / "root.crt"),
                "-subj", f"/CN=agent-containers {self.box_name} egress proxy",
                "-addext", "basicConstraints=critical,CA:TRUE",
                "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                "-addext", f"nameConstraints=critical,{permitted}",
            ],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        if result.returncode != 0:
            raise Fail(f"openssl could not create the CA: {result.stderr.strip()}")
        (self.ca / "root.key").chmod(0o600)
        # The sandbox reads the certificate as box-user; Claude Code ignores
        # one it cannot read.
        (self.ca / "root.crt").chmod(0o644)
        recorded.write_text("\n".join(names) + "\n")


def check_secret(box_name: str, attributes: list, what: str, use: str,
                 source: str = "") -> None:  # fmt: skip
    """The entry must be in the Secret Service, or its sidecar never
    starts. A locked one asks to unlock here. source: how secret-tool gets
    the value (empty: it asks)."""
    found = subprocess.run(
        ["secret-tool", "lookup", *attributes],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    ).stdout
    if not found.strip():
        raise Fail(
            f"no {what} for box {box_name} in the Secret Service; store one for "
            f"{use} with: secret-tool store "
            f"--label='{secret_label(box_name, attributes)}' "
            + " ".join(attributes)
            + (f" {source}" if source else ""),
            2,
        )


def create_secret(box_name: str, name: str, attributes: list) -> None:
    """The Podman secret: a reference to the Secret Service entry, through
    the shell driver. Made again if it points to another driver (a moved
    repository) or entry (secret changed)."""
    install_driver()
    lookup = f"{DRIVER} lookup"
    # A missing secret is the usual case here, not an error to show.
    secret_id, _, shown = subprocess.run(
        ["podman", "secret", "inspect", name,
         "--format", "{{.ID}}|{{.Spec.Driver.Options.lookup}}"],
        env=host_env(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, check=False,
    ).stdout.strip().partition("|")  # fmt: skip
    if shown == lookup and stored_attributes(secret_id) == attributes:
        return
    if shown and not succeeds(["podman", "secret", "rm", name], env=host_env()):
        old = shown.removesuffix(" lookup")
        raise Fail(
            f"the Podman secret {name} uses the driver {old}, which is "
            f"gone; Podman needs it to delete the secret: ln -s {DRIVER} {old} "
            f"&& podman secret rm {name} && rm {old}"
        )
    options = ",".join(
        f"{op}={DRIVER} {op}" for op in ("list", "lookup", "store", "delete")
    )
    subprocess.run(
        ["podman", "secret", "create", "--driver", "shell",
         "--driver-opts", options, "--label", f"{LABEL}={box_name}",
         name, "-"],
        input=" ".join(attributes).encode(),
        env=host_env(), stdout=subprocess.DEVNULL, check=True,
    )  # fmt: skip
    info(f"Created the Podman secret {name} (a reference, no value)")


def box_secrets(box_name: str) -> list:
    """The Podman secrets of a box: those with its label, and those of
    boxes from before the label (named -github, -gitlab)."""
    prefix = f"{quadlet.PREFIX}{box_name}-"
    legacy = {f"{prefix}{key}" for key in HOSTERS}
    found = []
    names = run(["podman", "secret", "ls", "--format", "{{.Name}}"],
                env=host_env(), capture=True, check=False).split()  # fmt: skip
    for name in names:
        if not name.startswith(prefix):
            continue
        label = run(
            ["podman", "secret", "inspect", name,
             "--format", f'{{{{index .Spec.Labels "{LABEL}"}}}}'],
            env=host_env(), capture=True, check=False,
        ).strip()  # fmt: skip
        if label == box_name or (not label and name in legacy):
            found.append(name)
    return found


def remove_unused_secrets(box_name: str, used: set) -> None:
    """Deletes the box's Podman secrets its repos.toml no longer needs (all
    of them with an empty set). Run after the units are replaced: the
    proxies' old units still refer to them."""
    for name in box_secrets(box_name):
        if name in used:
            continue
        if succeeds(["podman", "secret", "rm", name], env=host_env()):
            info(f"Removed the Podman secret {name}: no repository needs it now")
        else:
            warn(f"could not remove the Podman secret {name}")


def stored_attributes(secret_id: str) -> list:
    """The attributes the driver keeps for a secret (see the driver)."""
    path = SECRETS / secret_id
    return path.read_text().split() if secret_id and path.is_file() else []


def check_forward_agent(hostname: str) -> None:
    """With a forwarded agent the coding agent pushes with the user's key
    around the proxy."""
    shown = run(["ssh", "-G", hostname], capture=True, check=False)
    if "\nforwardagent yes" in "\n" + shown:
        warn(
            f"ForwardAgent is on for {hostname} in ~/.ssh/config: the sandbox can use "
            "your keys around the egress proxy; set ForwardAgent no for it"
        )


def install_driver() -> None:
    if not DRIVER.is_file() or DRIVER.read_bytes() != DRIVER_SOURCE.read_bytes():
        DRIVER.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(DRIVER_SOURCE, DRIVER)
        DRIVER.chmod(0o755)
