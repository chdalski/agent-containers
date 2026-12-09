"""The box's egress proxy: GitHub and GitLab without a key or token in the
sandbox.

A box turns it on with an egress.toml next to its box.toml, one table per
hoster:

  tokens = "myproject"            # optional: the name the tokens are
                                  # stored under (default: the box's name)

  [github]
  repos = ["owner/repo"]          # the token goes to git only for these
  api = true                      # and to the API and the MCP server
                                  # (default: false, git only)

  [gitlab]
  host = "gitlab.com"             # the default; or a self-managed GitLab
  repos = ["group/project"]
  api = true

Each hoster's token lives in the host's Secret Service under the attributes
`service agent-containers box <tokens> key <hoster>`; <tokens> is the box's
name unless egress.toml names it, so boxes of one project on several hosts
can share one entry (e.g. in a synced KeePassXC database). box up then renders the
proxy's unit from platform/sidecars/egress-proxy/, writes its Caddyfile, a
CA and the sandbox's settings into run/egress-proxy/, and creates one
Podman secret per hoster that refers to its token. See
platform/sidecars/egress-proxy/README.md.
"""

import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

from ... import quadlet
from ...common import REPO_DIR, Fail, host_env, info, run, succeeds, warn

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
FILE = "egress.toml"
TOKENS = re.compile(r"[A-Za-z0-9_.-]+")
HOST = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")
# Where the sandbox sees the CA; the entrypoint trusts agent-containers-*.crt.
SANDBOX_CA = "/usr/local/share/ca-certificates/agent-containers-egress-proxy.crt"


def secret_name(box_name: str, key: str) -> str:
    """The Podman secret of one hoster's token in one box."""
    return f"{quadlet.PREFIX}{box_name}-{key}"


class Hoster:
    """One table of egress.toml. Subclasses say what is particular to the
    hoster: its names, and what the sandbox needs to use it."""

    key = ""  # the table's name, the Secret Service key, the token variable
    label = ""
    repo = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
    repo_form = "owner/repo"

    def __init__(self, box_name: str, tokens: str, settings: dict, where: str):
        self.box_name = box_name
        self.tokens = tokens
        repos = settings.get("repos", [])
        if not isinstance(repos, list) or not repos:
            raise Fail(f'{where}: repos = ["{self.repo_form}", …] is missing', 2)
        for repo in repos:
            if not isinstance(repo, str) or not self.repo.fullmatch(repo):
                raise Fail(f"{where}: repos: '{repo}' is not {self.repo_form}", 2)
        self.repos = repos
        self.api = settings.get("api", False)
        if not isinstance(self.api, bool):
            raise Fail(f"{where}: api: use true or false", 2)
        self.host = self.default_host
        self.secret = secret_name(box_name, self.key)
        self.attributes = [
            "service", "agent-containers", "box", tokens, "key", self.key,
        ]  # fmt: skip

    default_host = ""

    def aliases(self) -> list:
        """The names the sandbox resolves to the proxy."""
        return [self.host]

    def ca_names(self) -> list:
        """The names the CA may sign; each covers its subdomains."""
        return [self.host]

    def caddy(self) -> str:
        """This hoster's part of the Caddyfile."""
        token = f"{{env.{self.key.upper()}_TOKEN}}"
        values = {
            "HOST": self.host,
            "REPO_PATHS": " ".join(
                f"/{r}.git /{r}.git/* /{r} /{r}/*" for r in self.repos
            ),
            # Without api the sandbox's own header goes too: nothing it sends
            # passes as a login.
            "API_AUTHORIZATION": f'request_header Authorization "Bearer {token}"'
            if self.api
            else "request_header -Authorization",
        }
        return quadlet.PLACEHOLDER.sub(
            lambda m: values.get(m.group(1), m.group(0)),
            (PLATFORM / f"{self.key}.caddy").read_text(),
        )

    def environment(self) -> list:
        """Variables for SSH sessions in the sandbox, besides insteadOf."""
        return []


class GitHub(Hoster):
    key = "github"
    label = "GitHub"
    default_host = "github.com"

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
    default_host = "gitlab.com"
    # Projects may sit in subgroups: group/subgroup/project.
    repo = re.compile(r"[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)+")
    repo_form = "group/project"

    def __init__(self, box_name: str, tokens: str, settings: dict, where: str):
        super().__init__(box_name, tokens, settings, where)
        host = settings.get("host", self.default_host)
        if not isinstance(host, str) or not HOST.fullmatch(host):
            raise Fail(f"{where}: host: '{host}' is not a host name", 2)
        self.host = host

    def environment(self) -> list:
        if not self.api:
            return []
        # glab needs some token to run at all; the proxy replaces it.
        lines = ["GITLAB_TOKEN=replaced-by-the-egress-proxy"]
        if self.host != self.default_host:
            lines.append(f"GITLAB_HOST={self.host}")
        return lines


HOSTERS = (GitHub, GitLab)


class Egress:
    """The egress settings of one box, from its egress.toml."""

    def __init__(self, box_dir: Path, box_name: str, hosters: list):
        self.box_name = box_name
        self.hosters = hosters
        self.dir = box_dir / "run" / NAME
        self.ca = self.dir / "ca"

    @classmethod
    def load(cls, box_dir: Path, box_name: str) -> "Egress | None":
        path = box_dir / FILE
        if not path.is_file():
            return None
        try:
            settings = tomllib.loads(path.read_text())
        except tomllib.TOMLDecodeError as e:
            raise Fail(f"{path}: {e}", 2) from e
        tokens = settings.pop("tokens", box_name)
        if not isinstance(tokens, str) or not TOKENS.fullmatch(tokens):
            raise Fail(
                f"{path}: tokens: '{tokens}' is not a name (letters, digits, _ . -)", 2
            )
        known = {h.key: h for h in HOSTERS}
        for table in settings:
            if table not in known:
                raise Fail(f"{path}: [{table}]: use {', '.join(known)}", 2)
        hosters = [
            h(box_name, tokens, settings[h.key], f"{path} [{h.key}]")
            for h in HOSTERS
            if h.key in settings
        ]
        if not hosters:
            raise Fail(f"{path}: name a hoster, e.g. [github]", 2)
        return cls(box_dir, box_name, hosters)

    def unit_values(self) -> dict:
        """The values the proxy's and the sandbox's units need."""
        aliases = ["egress-proxy"] + [a for h in self.hosters for a in h.aliases()]
        return {
            "EGRESS_ALIASES": ",".join(f"alias={a}" for a in aliases),
            "EGRESS_SECRETS": "\n".join(
                f"Secret={h.secret},type=env,target={h.key.upper()}_TOKEN"
                for h in self.hosters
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
        """Variables for SSH sessions in the sandbox (pam_env). The git
        settings turn SSH remotes into HTTPS without touching the gitconfig."""
        lines = [f"NODE_EXTRA_CA_CERTS={SANDBOX_CA}"]
        for h in self.hosters:
            lines += h.environment()
        lines.append(f"GIT_CONFIG_COUNT={len(self.hosters)}")
        for i, h in enumerate(self.hosters):
            lines += [
                f"GIT_CONFIG_KEY_{i}=url.https://{h.host}/.insteadOf",
                f"GIT_CONFIG_VALUE_{i}=git@{h.host}:",
            ]
        return "\n".join(lines) + "\n"

    def prepare(self) -> None:
        """Everything the units need before they start; leaves what exists."""
        self.dir.mkdir(exist_ok=True)
        self.write_ca()
        (self.dir / "Caddyfile").write_text(self.caddyfile())
        (self.dir / "environment").write_text(self.environment())
        for h in self.hosters:
            self._check_token(h)
            self._create_secret(h)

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

    def _check_token(self, h: Hoster) -> None:
        """The token must be in the Secret Service, or the proxy never
        starts. A locked one asks to unlock here."""
        found = subprocess.run(
            ["secret-tool", "lookup", *h.attributes],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        ).stdout
        if not found.strip():
            raise Fail(
                f"no {h.label} token '{h.tokens}' for box {self.box_name} in the "
                f"Secret Service; store one for {', '.join(h.repos)} with: "
                f"secret-tool store --label='agent-containers {h.tokens} {h.key}' "
                + " ".join(h.attributes),
                2,
            )

    def _create_secret(self, h: Hoster) -> None:
        """The Podman secret: a reference to the Secret Service entry,
        through the shell driver. Made again if it points to another
        driver (a moved repository) or entry (tokens changed)."""
        install_driver()
        lookup = f"{DRIVER} lookup"
        secret_id, _, shown = run(
            ["podman", "secret", "inspect", h.secret,
             "--format", "{{.ID}}|{{.Spec.Driver.Options.lookup}}"],
            env=host_env(), capture=True, check=False,
        ).strip().partition("|")  # fmt: skip
        if shown == lookup and stored_attributes(secret_id) == h.attributes:
            return
        if shown and not succeeds(["podman", "secret", "rm", h.secret], env=host_env()):
            old = shown.removesuffix(" lookup")
            raise Fail(
                f"the Podman secret {h.secret} uses the driver {old}, which is "
                f"gone; Podman needs it to delete the secret: ln -s {DRIVER} {old} "
                f"&& podman secret rm {h.secret} && rm {old}"
            )
        options = ",".join(
            f"{op}={DRIVER} {op}" for op in ("list", "lookup", "store", "delete")
        )
        subprocess.run(
            ["podman", "secret", "create", "--driver", "shell",
             "--driver-opts", options, h.secret, "-"],
            input=" ".join(h.attributes).encode(),
            env=host_env(), stdout=subprocess.DEVNULL, check=True,
        )  # fmt: skip
        info(f"Created the Podman secret {h.secret} (a reference, no value)")

    def remove_secrets(self) -> None:
        for h in self.hosters:
            succeeds(["podman", "secret", "rm", h.secret], env=host_env())


def remove_unused_secrets(box_name: str, egress: "Egress | None") -> None:
    """Deletes the Podman secrets of hosters egress.toml no longer names
    (or of all, without egress.toml). Run after the units are replaced:
    the proxy's old unit still refers to them."""
    used = {h.secret for h in egress.hosters} if egress else set()
    for h in HOSTERS:
        name = secret_name(box_name, h.key)
        if name in used or not succeeds(
            ["podman", "secret", "exists", name], env=host_env()
        ):
            continue
        if succeeds(["podman", "secret", "rm", name], env=host_env()):
            info(f"Removed the Podman secret {name}: {FILE} names no {h.label} now")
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
