"""The box's egress proxy: GitHub without a key or token in the sandbox.

A box turns it on with an egress.toml next to its .env:

  [github]
  repos = ["owner/repo"]      # the token goes to git only for these
  api = true                  # and to the API and the MCP server (default:
                              # false, git only)

The token lives in the host's Secret Service under the attributes
`service agent-containers box <box> key github`. box up then renders the
proxy's unit from platform/sidecars/egress-proxy/, writes its Caddyfile, a
CA and the sandbox's settings into run/egress-proxy/, and creates the
Podman secret that refers to the token. See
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
NAME = "egress-proxy"
FILE = "egress.toml"
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
# Where the sandbox sees the CA; the entrypoint trusts agent-containers-*.crt.
SANDBOX_CA = "/usr/local/share/ca-certificates/agent-containers-egress-proxy.crt"
# The names the proxy answers for; the CA is valid for these only.
CA_NAMES = ("github.com", "api.githubcopilot.com")  # github.com covers api.


class Egress:
    """The egress settings of one box, from its egress.toml."""

    def __init__(self, box_dir: Path, box_name: str, repos: list, api: bool):
        self.box_name = box_name
        self.repos = repos
        self.api = api
        self.dir = box_dir / "run" / NAME
        self.ca = self.dir / "ca"
        self.secret = f"{quadlet.PREFIX}{box_name}-github"
        self.attributes = [
            "service",
            "agent-containers",
            "box",
            box_name,
            "key",
            "github",
        ]

    @classmethod
    def load(cls, box_dir: Path, box_name: str) -> "Egress | None":
        path = box_dir / FILE
        if not path.is_file():
            return None
        try:
            settings = tomllib.loads(path.read_text())
        except tomllib.TOMLDecodeError as e:
            raise Fail(f"{path}: {e}", 2) from e
        repos = settings.get("github", {}).get("repos", [])
        if not isinstance(repos, list) or not repos:
            raise Fail(f'{path}: [github] repos = ["owner/repo", …] is missing', 2)
        for repo in repos:
            if not isinstance(repo, str) or not REPO.fullmatch(repo):
                raise Fail(f"{path}: [github] repos: '{repo}' is not owner/repo", 2)
        api = settings["github"].get("api", False)
        if not isinstance(api, bool):
            raise Fail(f"{path}: [github] api: use true or false", 2)
        return cls(box_dir, box_name, repos, api)

    def sandbox_volumes(self) -> str:
        """The lines for ${EGRESS_SANDBOX} in the sandbox's unit."""
        return (
            f"Volume={self.ca}/root.crt:{SANDBOX_CA}:ro\n"
            f"Volume={self.dir}/environment:/etc/agent-containers/environment.d/{NAME}:ro"
        )

    def prepare(self) -> None:
        """Everything the units need before they start; leaves what exists."""
        self.dir.mkdir(exist_ok=True)
        self._write_ca()
        values = {
            "BOX_NAME": self.box_name,
            "REPO_PATHS": " ".join(
                f"/{r}.git /{r}.git/* /{r} /{r}/*" for r in self.repos
            ),
            # Without api the sandbox's own header goes too: nothing it sends
            # passes as a login.
            "API_AUTHORIZATION": 'request_header Authorization "Bearer {env.GITHUB_TOKEN}"'
            if self.api
            else "request_header -Authorization",
        }
        caddyfile = quadlet.PLACEHOLDER.sub(
            lambda m: values.get(m.group(1), m.group(0)),
            (PLATFORM / "Caddyfile").read_text(),
        )
        (self.dir / "Caddyfile").write_text(caddyfile)
        # SSH sessions in the sandbox get these through pam_env. gh needs some
        # token to run at all; with api the proxy replaces this placeholder.
        # The git settings turn SSH remotes into HTTPS without touching the
        # gitconfig.
        (self.dir / "environment").write_text(
            f"NODE_EXTRA_CA_CERTS={SANDBOX_CA}\n"
            + ("GH_TOKEN=replaced-by-the-egress-proxy\n" if self.api else "")
            + "GIT_CONFIG_COUNT=1\n"
            "GIT_CONFIG_KEY_0=url.https://github.com/.insteadOf\n"
            "GIT_CONFIG_VALUE_0=git@github.com:\n"
        )
        self._check_token()
        self._create_secret()

    def _write_ca(self) -> None:
        """Once per box: a CA valid only for GitHub's names (name
        constraints). The key stays in run/, which only the proxy mounts."""
        if (self.ca / "root.key").is_file():
            return
        info(f"Creating the egress proxy's CA in {self.ca}")
        self.ca.mkdir(mode=0o700, exist_ok=True)
        permitted = ",".join(f"permitted;DNS:{n}" for n in CA_NAMES)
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

    def _check_token(self) -> None:
        """The token must be in the Secret Service, or the proxy never
        starts. A locked one asks to unlock here."""
        found = subprocess.run(
            ["secret-tool", "lookup", *self.attributes],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        ).stdout
        if not found.strip():
            raise Fail(
                f"no GitHub token for box {self.box_name} in the Secret Service; "
                "store a fine-grained token for "
                f"{', '.join(self.repos)} with: secret-tool store "
                f"--label='agent-containers {self.box_name} github' "
                + " ".join(self.attributes),
                2,
            )

    def _create_secret(self) -> None:
        """The Podman secret: a reference to the Secret Service entry,
        through the shell driver. Made again if it points to another
        driver (a moved repository)."""
        install_driver()
        lookup = f"{DRIVER} lookup"
        shown = run(
            ["podman", "secret", "inspect", self.secret,
             "--format", "{{.Spec.Driver.Options.lookup}}"],
            env=host_env(), capture=True, check=False,
        ).strip()  # fmt: skip
        if shown == lookup:
            return
        if shown and not succeeds(
            ["podman", "secret", "rm", self.secret], env=host_env()
        ):
            old = shown.removesuffix(" lookup")
            raise Fail(
                f"the Podman secret {self.secret} uses the driver {old}, which is "
                f"gone; Podman needs it to delete the secret: ln -s {DRIVER} {old} "
                f"&& podman secret rm {self.secret} && rm {old}"
            )
        options = ",".join(
            f"{op}={DRIVER} {op}" for op in ("list", "lookup", "store", "delete")
        )
        subprocess.run(
            ["podman", "secret", "create", "--driver", "shell",
             "--driver-opts", options, self.secret, "-"],
            input=" ".join(self.attributes).encode(),
            env=host_env(), stdout=subprocess.DEVNULL, check=True,
        )  # fmt: skip
        info(f"Created the Podman secret {self.secret} (a reference, no value)")

    def remove_secret(self) -> None:
        succeeds(["podman", "secret", "rm", self.secret], env=host_env())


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
