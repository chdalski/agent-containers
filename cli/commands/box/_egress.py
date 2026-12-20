"""The box's egress proxy: GitHub and GitLab without a key or token in the
sandbox.

A box gets one when its repos.toml (_repos.py) has an https repository on
GitHub or GitLab, or a host with api = true. Each host has one token per
box, for git on the box's repositories and, with api, for the API and MCP:
the token's own permissions are the limit on every way, so a repository
can have no other. A token lives in the host's Secret Service under the
attributes `service agent-containers id <box ID> key <github|gitlab> host
<host>` (secret_attributes). The box ID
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
# The proxy's tmpfs with the Authorization values (egress-proxy.container).
TOKENS = "/run/egress-tokens"


# The kind of a repository's own SSH key (repos.toml: deploy_key).
DEPLOY_KEY = "deploy_key"


def secret_attributes(box_id: str | None, key: str, host: str, repo: str = "") -> list:
    """The Secret Service attributes of a box's token or key: its box ID,
    the kind of key (github, gitlab, ssh, deploy_key), the host, and for a
    deploy key the repository's path. A lookup finds every entry that has
    at least the attributes asked for; the kinds differ, so the host's key
    does not find a deploy key. Entries of earlier versions carry `secret
    <name>` too and are still found; check_secret refuses more than one."""
    found = [
        "service", "agent-containers", "id", box_id or "-",
        "key", key, "host", host,
    ]  # fmt: skip
    return found + (["repo", repo] if repo else [])


def secret_label(box_name: str, attributes: list) -> str:
    """The entry's label, which the Secret Service shows: the box name, for
    people; nothing looks it up by it."""
    values = dict(zip(attributes[::2], attributes[1::2]))
    parts = [values["key"], values.get("repo", ""), values["host"]]
    return " ".join(["agent-containers", box_name, *[p for p in parts if p]])


class Token:
    """The token the proxy holds for a host: a Secret Service entry, its
    Podman secret, the variable it arrives in (TOKEN_<n>) and the files in
    the proxy's tmpfs that Caddy reads the Authorization values from."""

    def __init__(self, hoster: "Hoster", paths: list):
        self.paths = paths
        self.label = hoster.label
        self.host = hoster.host
        self.key = hoster.key
        self.attributes = secret_attributes(hoster.box_id, hoster.key, hoster.host)
        parts = [f"{quadlet.PREFIX}{hoster.box_name}", hoster.key]
        if hoster.host != DEFAULT_HOST[hoster.key]:
            parts.append(hoster.host)
        self.podman = "-".join(parts)
        self.user = hoster.user
        self.api = hoster.api
        self.index = 0  # set by Egress: unique in the proxy

    @property
    def env(self) -> str:
        return f"TOKEN_{self.index}"

    @property
    def basic(self) -> str:
        """The file with "Basic <base64 of user:token>", for git."""
        return f"{TOKENS}/basic-{self.index}"

    @property
    def bearer(self) -> str:
        """The file with "Bearer <token>", for the API."""
        return f"{TOKENS}/bearer-{self.index}"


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
        self.repos = [r.path for r in repos]
        # One token per host: a list all the same, as Egress counts them.
        self.tokens = [Token(self, self.repos)]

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
                f'\t\trequest_header Authorization "{{file.{t.basic}}}"\n'
                f"\t\timport upstream {self.host}\n"
                "\t}\n"
            )
        [token] = self.tokens
        values = {
            "HOST": self.host,
            "REPO_HANDLES": handles.rstrip("\n"),
            # Without api the sandbox's own header goes too: nothing it sends
            # passes as a login.
            "API_AUTHORIZATION": f'request_header Authorization "{{file.{token.bearer}}}"'
            if self.api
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
        return [
            "github.com",
            "api.github.com",
            "uploads.github.com",
            "api.githubcopilot.com",
        ]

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
            # The Authorization values go into files in the proxy's tmpfs,
            # which Caddy reads at each request ({file.*}): a writer can
            # replace one while the proxy runs, by rename (an overwrite in
            # place lets a request read it half written). git sends the
            # token as Basic auth with the hoster's user name, the API as
            # Bearer; Caddy has no base64, so the shell makes it. The
            # variables go before Caddy starts. %% is systemd's escape for %.
            "EGRESS_AUTH": "umask 077; "
            + "".join(
                f'printf "Basic %%s" "$(printf "{t.user}:%%s" "${t.env}" | base64 -w0)" >{t.basic}; '
                + (f'printf "Bearer %%s" "${t.env}" >{t.bearer}; ' if t.api else "")
                for t in self.tokens()
            )
            + f"unset {' '.join(t.env for t in self.tokens())}; ",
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
                f"{t.label} token for {t.host}",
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
    matches = matching_entries(attributes)
    if len(matches) > 1:
        asked = dict(zip(attributes[::2], attributes[1::2]))
        lines = []
        for label, found in matches:
            extra = [f"{k} {v}" for k, v in found.items() if asked.get(k) != v]
            clear = " ".join(attributes + extra)
            lines.append(
                f"  {label}" + (f" ({', '.join(extra)})" if extra else "")
                + f"\n    delete it: secret-tool clear {clear}"
            )  # fmt: skip
        raise Fail(
            f"{len(matches)} Secret Service entries match the {what} of box "
            f"{box_name}, and a container would get any one of them. Keep the "
            f"one for {use}, delete the others (an entry with `secret <name>` "
            "is from an earlier version):\n" + "\n".join(lines),
            2,
        )


# The attributes agent-containers gives its entries; a Secret Service may
# show more (KeePassXC: Title, Uuid, Path …), which nothing looks up.
ATTRIBUTES = ("service", "id", "secret", "key", "host", "repo")


def matching_entries(attributes: list) -> list:
    """(label, attributes) of each Secret Service entry a lookup with
    these attributes may return; never their values. secret-tool search
    prints the values as well; only its label and attribute lines are
    read."""
    shown = subprocess.run(
        ["secret-tool", "search", "--all", *attributes],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    ).stdout
    entries = []
    for line in shown.splitlines():
        if line.startswith("[/"):
            entries.append(("", {}))
        elif not entries:
            continue
        elif line.startswith("label = "):
            entries[-1] = (line.removeprefix("label = "), entries[-1][1])
        elif line.startswith("attribute."):
            name, _, value = line.removeprefix("attribute.").partition(" = ")
            if name in ATTRIBUTES:
                entries[-1][1][name] = value
    return entries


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
