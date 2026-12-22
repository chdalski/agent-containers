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

A box also gets one for the API keys of its box.toml (api_keys, ApiKey):
a key per host, under `key api_key host <host>`, which the proxy adds to
every request to that host in the header the box names. And for the
logins it names (logins, Login): a coding agent's subscription login,
whose tokens the proxy's keeper holds (keeper.py); the host keeps the
refresh token under `key login host <token endpoint's host>` and gives it
back after a restart (platform/host/login-sync.sh).
"""

import json
import os
import re
import shutil
import ssl
import subprocess
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from ... import config, quadlet
from ...common import PROG, REPO_DIR, Fail, host_env, info, run, succeeds, warn
from . import _repos, _settings
from ._repos import DEFAULT_HOST, HOST, Repos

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
# Where the proxy sees the CAs of self-managed hosts, and the public ones
# (Alpine's bundle, in Caddy's image), for a host without its own.
UPSTREAM_CA = "/etc/caddy/upstream-ca"
PUBLIC_CAS = "/etc/ssl/certs/ca-certificates.crt"
KEEPER_CONFIG = "/etc/caddy/logins.json"
IMAGE = "localhost/agent-containers-egress-proxy"
# The logins a box can name, and the keeper's ports in the proxy: its
# own, then one of Caddy's plain listeners per login, through which the
# keeper reaches the provider.
LOGINS = PLATFORM / "logins.toml"
KEEPER_PORT = 8090
SYNC = REPO_DIR / "platform" / "host" / "login-sync.sh"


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
    def what(self) -> str:
        return f"{self.label} token for {self.host}"

    @property
    def use(self) -> str:
        return ", ".join(self.paths) or "the API"

    def shell(self) -> str:
        """How the proxy's entrypoint writes this token's files. git sends
        the token as Basic auth with the hoster's user name, the API as
        Bearer; Caddy has no base64, so the shell makes it. %% is systemd's
        escape for %."""
        written = (
            f'printf "Basic %%s" "$(printf "{self.user}:%%s" "${self.env}" | base64 -w0)" '
            f">{self.basic}; "
        )
        if self.api:
            written += f'printf "Bearer %%s" "${self.env}" >{self.bearer}; '
        return written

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
        # A self-managed host (config.toml): its port and CA.
        self.self_managed = host.self_managed
        self.port = host.port
        self.ca = host.ca
        self.repos = [r.path for r in repos]
        # One token per host: a list all the same, as Egress counts them.
        self.tokens = [Token(self, self.repos)]

    def aliases(self) -> list:
        """The names the sandbox resolves to the proxy."""
        return [self.host]

    def ca_names(self) -> list:
        """The names the CA may sign; each covers its subdomains."""
        return [self.host]

    @property
    def ca_file(self) -> str:
        """The CA file the proxy checks the host's certificate against."""
        return f"{UPSTREAM_CA}/{self.host}.crt" if self.ca else PUBLIC_CAS

    @property
    def upstream(self) -> str:
        """The Caddyfile snippet, with its arguments, that reaches the host."""
        if self.self_managed:
            return f"upstream_host {self.host} {self.port} {self.ca_file}"
        return f"upstream {self.host}"

    @property
    def site(self) -> str:
        """The proxy's site address: the name, and with another https port
        that port too, as git and the API's links use the port the host
        names (on 443 the sandbox reaches it without one as well)."""
        return (
            self.host if self.port == 443 else f"{self.host}, {self.host}:{self.port}"
        )

    def caddy(self, login_handles: str = "") -> str:
        """This hoster's part of the Caddyfile; login_handles: those of a
        login by url on the hoster's host (Login.handles), first."""
        handles = ""
        for t in self.tokens:
            if not t.paths:
                continue
            paths = " ".join(f"/{p}.git /{p}.git/* /{p} /{p}/*" for p in t.paths)
            handles += (
                f"\t@repo_{t.index} path {paths}\n"
                f"\thandle @repo_{t.index} {{\n"
                f'\t\trequest_header Authorization "{{file.{t.basic}}}"\n'
                f"\t\timport {self.upstream}\n"
                "\t}\n"
            )
        [token] = self.tokens
        values = {
            "SITE": self.site,
            "UPSTREAM": self.upstream,
            "REPO_HANDLES": handles.rstrip("\n"),
            "LOGIN_HANDLES": login_handles.rstrip("\n"),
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
            # Without the port, also for a host on another one: glab
            # finds a repository's project only from a remote whose host
            # equals GITLAB_HOST, and a remote's host has no port. The
            # proxy serves the host on 443 too.
            lines.append(f"GITLAB_HOST={self.host}")
        return lines


HOSTERS = {h.key: h for h in (GitHub, GitLab)}

# box.toml's api_keys: a table per host.
KEY_FIELDS = {"header": str, "format": str, "env": str}
HEADER = re.compile(r"[A-Za-z0-9-]+")
# One {} for the key; no characters printf or the shell would read.
FORMAT = re.compile(r"[A-Za-z0-9 _.:=-]*\{\}[A-Za-z0-9 _.:=-]*")
ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*")
PLACEHOLDER = "replaced-by-the-egress-proxy"


class KeyToken:
    """The secret of an API key: like Token, written as one header value."""

    label = "API key"

    def __init__(self, key: "ApiKey"):
        self.key = key
        self.host = key.host
        self.paths = []
        self.attributes = secret_attributes(key.box_id, "api_key", key.host)
        self.podman = f"{quadlet.PREFIX}{key.box_name}-key-{key.host}"
        self.index = 0  # set by Egress

    @property
    def env(self) -> str:
        return f"TOKEN_{self.index}"

    @property
    def what(self) -> str:
        return f"API key for {self.host}"

    @property
    def use(self) -> str:
        return f"api_keys in {_settings.FILE}"

    @property
    def file(self) -> str:
        return f"{TOKENS}/key-{self.index}"

    def shell(self) -> str:
        value = self.key.format.replace("{}", "%%s")
        return f'printf "{value}" "${self.env}" >{self.file}; '


class ApiKey:
    """A key for an API (box.toml: api_keys), which the proxy adds to every
    request to its host, in its header: the sandbox has a placeholder."""

    def __init__(self, box_name: str, box_id: str | None, host: str, fields: dict):
        self.box_name = box_name
        self.box_id = box_id
        self.host = host
        self.header = fields.get("header", "Authorization")
        self.format = fields.get("format", "Bearer {}")
        self.env = fields.get("env", "")
        self.tokens = [KeyToken(self)]

    @classmethod
    def load(cls, box_name: str, box_id: str | None, source: Path, table: dict) -> list:
        keys = []
        for host, fields in table.items():
            where = f'{source}: api_keys."{host}"'
            if not HOST.fullmatch(host):
                raise Fail(f"{where}: not a host name", 2)
            if not isinstance(fields, dict):
                raise Fail(f"{where}: use a table (header, format, env)", 2)
            for name, value in fields.items():
                if name not in KEY_FIELDS:
                    raise Fail(
                        f"{where}: unknown key {name} (known: {', '.join(KEY_FIELDS)})",
                        2,
                    )
                if not isinstance(value, KEY_FIELDS[name]):
                    raise Fail(f"{where}: {name} = {value!r}: use a string", 2)
            key = cls(box_name, box_id, host, fields)
            if not HEADER.fullmatch(key.header):
                raise Fail(f"{where}: header = {key.header!r}: not a header name", 2)
            if not FORMAT.fullmatch(key.format):
                raise Fail(
                    f"{where}: format = {key.format!r}: use one {{}} for the key, "
                    "with letters, digits, blanks and _ . : = - around it",
                    2,
                )
            if key.env and not ENV_NAME.fullmatch(key.env):
                raise Fail(f"{where}: env = {key.env!r}: not a variable name", 2)
            keys.append(key)
        return keys

    def aliases(self) -> list:
        return [self.host]

    def ca_names(self) -> list:
        return [self.host]

    def caddy(self) -> str:
        [token] = self.tokens
        return (
            f"\n# An API key ({_settings.FILE}: api_keys), on every request; "
            "it replaces the sandbox's own.\n"
            f"{self.host} {{\n"
            "\timport proxy_ca\n"
            f'\trequest_header {self.header} "{{file.{token.file}}}"\n'
            f"\timport upstream {self.host}\n"
            "}\n"
        )

    def environment(self) -> list:
        return [f"{self.env}={PLACEHOLDER}"] if self.env else []


def check_names(source: Path, hosters: list, keys: list, logins: list) -> None:
    """The proxy serves a name one way only; except a login by url on a
    hoster's own host, limited to its server's path: its rules go into the
    hoster's site (Login.handles)."""
    taken = {
        a: f"the host {h.host} of {_repos.FILE}" for h in hosters for a in h.aliases()
    }
    shared = {h.host for h in hosters}
    for site, what in [(k, f'api_keys."{k.host}"') for k in keys] + [
        (g, f"the login {g.name}") for g in logins
    ]:
        for alias in site.aliases():
            if alias in shared and isinstance(site, Login) and site.shares(alias):
                continue
            if alias in taken:
                raise Fail(
                    f"{source}: {what}: {taken[alias]} has the name {alias} "
                    "already; the proxy serves a name one way only",
                    2,
                )
            taken[alias] = what


def login_presets() -> dict:
    return tomllib.loads(LOGINS.read_text())


LOGIN_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")


def url_host(url: str) -> tuple | None:
    """(name, port) of an https URL, or None."""
    parts = urlsplit(url)
    try:
        port = parts.port or 443
    except ValueError:
        return None
    if parts.scheme != "https" or not HOST.fullmatch(parts.hostname or ""):
        return None
    if parts.netloc not in (parts.hostname, f"{parts.hostname}:{parts.port}"):
        return None  # a user, or the name not as written
    return parts.hostname, port


# Placeholders go into the Caddyfile in quotes and into the keeper's JSON.
LOGIN_PLACEHOLDER = re.compile(r"[A-Za-z0-9._/-]{8,}")


def custom_login(source: Path, name: str, entry) -> dict:
    """A login of box.toml's custom_logins, in the form of logins.toml;
    placeholders <name>-proxy-managed-access/-refresh unless it names
    them (an agent that checks a token's form needs its own)."""
    where = f"{source}: custom_logins.{name}"
    if not LOGIN_NAME.fullmatch(name):
        raise Fail(f"{where}: a name of a-z, 0-9 and -", 2)
    if not isinstance(entry, dict):
        raise Fail(f"{where}: a table (url, or token_endpoint and hosts)", 2)
    unknown = set(entry) - {"url", "token_endpoint", "hosts", "access", "refresh"}
    if unknown:
        raise Fail(f"{where}: unknown key {', '.join(sorted(unknown))}", 2)
    if "url" in entry:
        if {"token_endpoint", "hosts"} & set(entry):
            raise Fail(f"{where}: url, or token_endpoint and hosts; not both", 2)
        if {"access", "refresh"} & set(entry):
            raise Fail(
                f"{where}: a login by url has no placeholders: the proxy logs in, "
                "the agent never sees a token",
                2,
            )
        url = entry["url"]
        if not (isinstance(url, str) and url_host(url)):
            raise Fail(
                f'{where}: url "https://<host>[:<port>]/…", the MCP server\'s', 2
            )
        server, port = url_host(url)
        hosts = config.git_hosts()
        if server in hosts and port != hosts[server].port:
            raise Fail(
                f"{where}: {config.PATH} has {server} on port {hosts[server].port}, "
                f"not {port}",
                2,
            )
        if server not in hosts and port != 443:
            raise Fail(
                f"{where}: {server} on port {port}: describe the host first "
                f"({PROG} host add)",
                2,
            )
        return {"url": url, "tested": False}
    placeholders = {
        "access": entry.get("access", f"{name}-proxy-managed-access"),
        "refresh": entry.get("refresh", f"{name}-proxy-managed-refresh"),
    }
    for key, value in placeholders.items():
        if not (isinstance(value, str) and LOGIN_PLACEHOLDER.fullmatch(value)):
            raise Fail(f"{where}: {key}: at least 8 of A-Z, a-z, 0-9, . _ / -", 2)
    endpoint = entry.get("token_endpoint")
    host, _, path = (
        endpoint.partition("/") if isinstance(endpoint, str) else ("", "", "")
    )
    if not (HOST.fullmatch(host) and re.fullmatch(r"[A-Za-z0-9._~/-]+", path)):
        raise Fail(
            f'{where}: token_endpoint "<host>/<path>", such as "mcp.example.com/token"',
            2,
        )
    hosts = entry.get("hosts")
    if not (
        isinstance(hosts, list)
        and hosts
        and all(isinstance(h, str) and HOST.fullmatch(h) for h in hosts)
    ):
        raise Fail(f"{where}: hosts, a list of host names", 2)
    return {"token_endpoint": endpoint, "hosts": hosts, **placeholders, "tested": False}


# The paths of a server's published OAuth metadata (RFC 9728, RFC 8414,
# OpenID Connect): the keeper checks them on a login's hosts.
METADATA = (
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-authorization-server",
    "/.well-known/openid-configuration",
)


def fetch_json(url: str, ca: Path | None = None) -> dict | None:
    """A public JSON document, without a token; None if there is none. ca:
    the CA of a self-managed host (config.toml), instead of the public
    ones."""
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": "agent-containers"}
    )
    try:
        context = ssl.create_default_context(cafile=str(ca)) if ca else None
        with urllib.request.urlopen(request, timeout=10, context=context) as response:
            data = json.loads(response.read(1 << 20))
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def fetch_challenge(url: str, ca: Path | None = None) -> str | None:
    """The resource_metadata URL of an MCP server's 401 (WWW-Authenticate,
    RFC 9728 5.1), to a request without a token; None without one. The
    spec lets a server name its metadata this way instead of the
    well-known URL."""
    request = urllib.request.Request(
        url,
        data=b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "agent-containers",
        },
    )
    try:
        context = ssl.create_default_context(cafile=str(ca)) if ca else None
        with urllib.request.urlopen(request, timeout=10, context=context):
            return None
    except urllib.error.HTTPError as e:
        challenge = e.headers.get("WWW-Authenticate", "") if e.code == 401 else ""
    except (urllib.error.URLError, OSError, ValueError):
        return None
    found = re.search(r'resource_metadata="([^"]+)"', challenge)
    return found.group(1) if found else None


def discover(url: str, ca: Path | None = None) -> dict:
    """The token endpoint and hosts of an MCP server's login, from its
    published metadata: the protected resource names its authorization
    server, whose metadata names the token endpoint. ca: the server's
    host is self-managed (config.toml), with this CA. Raises Fail."""
    server = urlsplit(url)
    origin = f"https://{server.netloc}"

    def fetch(where: str) -> dict | None:
        return fetch_json(where, ca) if ca else fetch_json(where)

    def challenge() -> list:
        """The metadata URL of the server's 401, if it is on its host: the
        proxy serves the login on the server's names only."""
        named = fetch_challenge(url, ca) if ca else fetch_challenge(url)
        parts = urlsplit(named or "")
        if parts.scheme == "https" and parts.netloc == server.netloc:
            return [named]
        return []

    def https(parts) -> bool:
        """An https URL on a public host, or on the server's own host and
        port (a self-managed host: the proxy reaches no other port)."""
        if parts.scheme != "https":
            return False
        if parts.netloc == server.netloc:
            return True
        return bool(HOST.fullmatch(parts.netloc)) and parts.netloc != server.hostname

    path = server.path.rstrip("/")

    def resource_metadata() -> dict | None:
        """The well-known URLs first (RFC 9728: the path's, then the
        host's), then the one the server's 401 names."""
        for candidate in dict.fromkeys(
            [f"{origin}{METADATA[0]}{path}", f"{origin}{METADATA[0]}"]
        ):
            found = fetch(candidate)
            if found and found.get("authorization_servers"):
                return found
        for candidate in challenge():
            found = fetch(candidate)
            if found and found.get("authorization_servers"):
                return found
        return None

    resource = resource_metadata()
    if resource is None:
        raise Fail(
            f"{url}: no metadata of a login, neither at {origin}{METADATA[0]} "
            "nor named by its 401"
        )
    named_issuer = str(resource["authorization_servers"][0])
    issuer = urlsplit(named_issuer)
    if not https(issuer):
        raise Fail(f"{url}: its authorization server is no https URL")
    at = f"https://{issuer.netloc}"
    ipath = issuer.path.rstrip("/")
    for candidate in dict.fromkeys(
        [
            f"{at}{METADATA[1]}{ipath}",
            f"{at}{METADATA[2]}{ipath}",
            f"{at}{ipath}{METADATA[2]}",
        ]
    ):
        metadata = fetch(candidate)
        if metadata and metadata.get("token_endpoint"):
            break
    else:
        raise Fail(f"{url}: no metadata of its authorization server {at}")
    # RFC 8414 3.3: the metadata is that of the server named, character
    # for character; otherwise it may send the login elsewhere.
    if metadata.get("issuer") != named_issuer:
        raise Fail(
            f"{url}: its authorization server's metadata names the issuer "
            f"{metadata.get('issuer')!r}, not {named_issuer!r}"
        )
    # PKCE (MCP spec: the client refuses without it); the keeper uses S256.
    if "S256" not in (metadata.get("code_challenge_methods_supported") or []):
        raise Fail(f"{url}: its authorization server names no PKCE with S256")
    endpoints = {}
    for key in ("token_endpoint", "authorization_endpoint", "registration_endpoint"):
        value = metadata.get(key)
        if value is None and key == "registration_endpoint":
            continue
        parts = urlsplit(str(value))
        if not https(parts):
            raise Fail(f"{url}: its {key.replace('_', ' ')} is no https URL")
        endpoints[key] = str(value)
    token = urlsplit(endpoints["token_endpoint"])
    scopes = resource.get("scopes_supported") or metadata.get("scopes_supported") or []
    return {
        # Names without the port: the proxy's aliases and the keeper's.
        "token_endpoint": token.hostname + (token.path or "/"),
        "hosts": [server.hostname],
        # What the proxy's keeper needs to log in itself.
        "authorization_endpoint": endpoints["authorization_endpoint"],
        "registration_endpoint": endpoints.get("registration_endpoint", ""),
        "scope": " ".join(str(s) for s in scopes),
        "resource": str(resource.get("resource") or url),
        # For the browser's answer (RFC 9207): box login checks its iss.
        "issuer": named_issuer,
        "iss_required": metadata.get("authorization_response_iss_parameter_supported")
        is True,
    }


def inner_upstream(upstream: str) -> str:
    """The inside of an upstream snippet (Caddyfile: upstream ->
    public_upstream, upstream_host -> lan_upstream), for a reverse_proxy
    with more in it."""
    snippet, _, args = upstream.partition(" ")
    return {"upstream": "public_upstream", "upstream_host": "lan_upstream"}[
        snippet
    ] + f" {args}"


class Login:
    """A login whose tokens the proxy keeps (box.toml: logins; keeper.py).
    The agent's (claude, one with token_endpoint): the agent logs in, the
    proxy answers its token endpoint and replaces the access placeholder
    on its hosts. The proxy's (one by url, an MCP server): the proxy logs
    in (box login), sets the token on every request to the server and
    hides the login from the sandbox. No Podman secret: the host gives the
    refresh token to the running proxy (login-sync.sh)."""

    def __init__(
        self,
        box_name: str,
        box_id: str | None,
        name: str,
        preset: dict,
        box_dir: Path | None = None,
    ):
        self.name = name
        self.box_name, self.box_id = box_name, box_id
        self.access = preset.get("access", "")
        self.refresh = preset.get("refresh", "")
        self.tested = preset.get("tested", False)
        # Set by Egress: the port of Caddy's plain listener per host.
        self.ports = {}
        self.tokens = []
        self.container = f"{quadlet.PREFIX}{box_name}-{NAME}"
        # A login by its MCP server's url: what box up found last.
        self.url = preset.get("url")
        self.found = (
            box_dir / "run" / NAME / "logins" / f"{name}.json" if self.url else None
        )
        # The proxy logs in itself: a login by url.
        self.proxy = bool(self.url)
        # Its server on a self-managed host (config.toml): reached on its
        # port, with its CA, through the LAN's DNS, like a hoster there.
        self.git_host = (
            config.git_hosts().get(urlsplit(self.url).hostname) if self.url else None
        )
        self.host = None
        if self.url and self.found and self.found.is_file():
            try:
                self.take(json.loads(self.found.read_text()))
            except (KeyError, ValueError):
                # Found by an older box up: found again at the next.
                self.host = None
        elif not self.url:
            self.take(preset)

    def take(self, found: dict) -> None:
        if self.proxy:
            self.authorization_endpoint = found["authorization_endpoint"]
            self.registration_endpoint = found["registration_endpoint"]
            self.scope = found["scope"]
            self.resource = found["resource"]
            self.issuer = found["issuer"]
            self.iss_required = found["iss_required"]
        self.host, _, path = found["token_endpoint"].partition("/")
        self.path = "/" + path
        self.hosts = list(found["hosts"])
        self.attributes = secret_attributes(self.box_id, "login", self.host)
        self.label = secret_label(self.box_name, self.attributes)

    @property
    def ready(self) -> bool:
        """False for a login by url that box up has not looked up yet."""
        return self.host is not None

    def discover(self) -> None:
        """Looks the login up at its MCP server (box up only); keeps what it
        found last when the server does not answer."""
        try:
            found = discover(self.url, self.git_host.ca if self.git_host else None)
        except Fail as e:
            if self.ready:
                # Safe: the keeper blocks metadata that has changed since.
                warn(f"custom_logins.{self.name}: {e}; using what box up found last")
            else:
                warn(
                    f"custom_logins.{self.name}: {e}; the proxy blocks "
                    f"{urlsplit(self.url).netloc} until a box up finds the login"
                )
            return
        self.found.parent.mkdir(parents=True, exist_ok=True)
        self.found.write_text(json.dumps(found, indent=2) + "\n")
        self.take(found)

    @classmethod
    def load(
        cls,
        box_name: str,
        box_id: str | None,
        source: Path,
        names: list,
        custom: dict | None = None,
    ) -> list:
        presets = login_presets()
        for name, entry in (custom or {}).items():
            if name in presets:
                raise Fail(
                    f"{source}: custom_logins.{name}: {LOGINS} has a login of this "
                    "name; name yours otherwise",
                    2,
                )
            presets[name] = custom_login(source, name, entry)
        logins = []
        for name in names:
            if name not in presets:
                raise Fail(
                    f"{source}: logins: unknown login {name!r} (known: "
                    f"{', '.join(presets)}; see {LOGINS})",
                    2,
                )
            if name in [g.name for g in logins]:
                raise Fail(f"{source}: logins names {name} twice", 2)
            logins.append(cls(box_name, box_id, name, presets[name], source.parent))
        return logins

    @property
    def access_file(self) -> str:
        return f"{TOKENS}/login-{self.name}-access"

    @property
    def refresh_file(self) -> str:
        return f"{TOKENS}/login-{self.name}-refresh"

    def aliases(self) -> list:
        if not self.ready:
            return [urlsplit(self.url).hostname]
        return list(dict.fromkeys([self.host, *self.hosts]))

    def self_managed(self, host: str) -> bool:
        return bool(self.git_host and host == self.git_host.name)

    def upstream(self, host: str) -> str:
        """The Caddyfile snippet, with its arguments, that reaches a host."""
        if self.self_managed(host):
            ca = f"{UPSTREAM_CA}/{host}.crt" if self.git_host.ca else PUBLIC_CAS
            return f"upstream_host {host} {self.git_host.port} {ca}"
        return f"upstream {host}"

    def address(self, host: str) -> str:
        """The proxy's site address: with another https port that port too."""
        if self.self_managed(host) and self.git_host.port != 443:
            return f"{host}, {host}:{self.git_host.port}"
        return host

    @property
    def server_path(self) -> str:
        """The path the access token goes to: the resource the server names
        (RFC 9728) on the url's host, or the url's; "" for the whole host."""
        url = urlsplit(self.url)
        if not self.ready:
            return url.path.rstrip("/")
        resource = urlsplit(self.resource)
        path = resource.path if resource.netloc == url.netloc else url.path
        return path.rstrip("/")

    def shares(self, host: str) -> bool:
        """Whether this login's rules can go into another site of the
        host: a proxy's login whose token goes to a path, not the host."""
        if not self.ready:
            return bool(self.url and self.server_path)
        return bool(self.proxy and (host not in self.hosts or self.server_path))

    def handles(self, host: str, upstream: str) -> str:
        """A proxy's login on one host: 403 to the login (the OAuth
        metadata, the login's endpoints on this host), and on the server's
        path the access token, without the server's WWW-Authenticate.
        Named matchers: Caddy keeps their order, so these go first."""
        tag = "login_" + self.name.replace("-", "_")
        if not self.ready:
            # Not found yet: blocked, not passed (see caddy()).
            path = self.server_path
            return (
                f"\t@{tag} path {' '.join(f'{p}*' for p in METADATA)} {path} {path}/*\n"
                f"\thandle @{tag} {{\n"
                f'\t\trespond "the egress proxy has not found the login {self.name} '
                'yet: agent-containers box up" 503\n'
                "\t}\n"
            )
        hidden = [f"{p}*" for p in METADATA] + [
            path for on, path in self.endpoints() if on == host
        ]
        text = (
            f"\t@{tag} path {' '.join(hidden)}\n"
            f"\thandle @{tag} {{\n"
            f'\t\trespond "the egress proxy keeps the login {self.name}: '
            f'agent-containers box login {self.name}" 403\n'
            "\t}\n"
        )
        if host in self.hosts and self.server_path:
            path = self.server_path
            text += (
                f"\t@{tag}_server path {path} {path}/*\n"
                f"\thandle @{tag}_server {{\n" + self.to_server(upstream) + "\t}\n"
            )
        return text

    def to_server(self, upstream: str) -> str:
        """The inside of the handle that reaches the server: the access
        token, the server's WWW-Authenticate removed. Without a token (just
        after a restart, or after a refused refresh) 503, not a request
        without one: its 401 would make the agent try to log in itself,
        and a client such as Claude Code then gives the server up."""
        tag = "login_" + self.name.replace("-", "_")
        return (
            f"\t\t@{tag}_none not file {{\n"
            "\t\t\troot /\n"
            f"\t\t\ttry_files {self.access_file}\n"
            "\t\t}\n"
            f"\t\thandle @{tag}_none {{\n"
            f'\t\t\trespond "the egress proxy has no token for {self.name}: try '
            f'again in a moment, or agent-containers box login {self.name}" 503\n'
            "\t\t}\n"
            "\t\thandle {\n"
            f'\t\t\trequest_header Authorization "{{file.{self.access_file}}}"\n'
            "\t\t\theader {\n"
            "\t\t\t\t-WWW-Authenticate\n"
            "\t\t\t\tdefer\n"
            "\t\t\t}\n"
            "\t\t\treverse_proxy {\n"
            f"\t\t\t\timport {inner_upstream(upstream)}\n"
            f"\t\t\t\timport step_up {self.name}\n"
            "\t\t\t}\n"
            "\t\t}\n"
        )

    def endpoints(self) -> list:
        """(host, path) of a proxy's login that the sandbox must not reach:
        with them the agent could log in past the proxy."""
        found = [(self.host, self.path)]
        for url in (self.authorization_endpoint, self.registration_endpoint):
            if url:
                parts = urlsplit(url)
                # The name without a port: the proxy's sites match names.
                found.append((parts.hostname, parts.path or "/"))
        return found

    def ca_names(self) -> list:
        return self.aliases()

    def swap(self) -> str:
        """Only the placeholder becomes the access token: other credentials
        (an API key, a session's own) pass as they are."""
        return (
            f'\t@login header Authorization "Bearer {self.access}"\n'
            f'\trequest_header @login Authorization "{{file.{self.access_file}}}"\n'
        )

    def caddy(self, shared: tuple = ()) -> str:
        """A site per host: its OAuth metadata to the keeper, which checks
        that it names no token endpoint past the proxy; the token endpoint
        to the keeper; the rest upstream, the placeholder replaced on the
        login's hosts. And a plain listener per host, the keeper's way to
        the provider."""
        if not self.ready:
            # Blocked, not passed: the agent would log in past the proxy.
            [host] = self.aliases()
            if host in shared:
                return ""
            return (
                f"\n# The {self.name} login ({_settings.FILE}: logins), not found yet.\n"
                f"{self.address(host)} {{\n"
                "\timport proxy_ca\n"
                f'\trespond "the egress proxy has not found the login {self.name} yet: '
                'agent-containers box up" 503\n'
                "}\n"
            )
        if self.proxy:
            return self.proxy_caddy(shared)
        paths = " ".join(f"{p}*" for p in METADATA)
        site = f"\n# The {self.name} login ({_settings.FILE}: logins).\n"
        for host in self.aliases():
            site += (
                f"{host} {{\n"
                "\timport proxy_ca\n"
                f"\t@metadata path {paths}\n"
                "\thandle @metadata {\n"
                f"\t\treverse_proxy 127.0.0.1:{KEEPER_PORT}\n"
                "\t}\n"
            )
            if host == self.host:
                site += (
                    f"\thandle {self.path} {{\n"
                    f"\t\treverse_proxy 127.0.0.1:{KEEPER_PORT}\n"
                    "\t}\n"
                )
            site += (
                "\thandle {\n"
                + (self.swap().replace("\t", "\t\t") if host in self.hosts else "")
                + f"\t\timport upstream {host}\n"
                "\t}\n"
                "}\n"
                f"http://:{self.ports[host]} {{\n"
                "\tbind 127.0.0.1\n"
                f"\timport upstream {host}\n"
                "}\n"
            )
        return site

    def proxy_caddy(self, shared: tuple = ()) -> str:
        """The proxy logs in: the sandbox gets no way to the login (the
        metadata, the login's endpoints, the server's WWW-Authenticate),
        and the server's path the access token. A host in shared is a
        hoster's: these rules go into its site (Egress.caddyfile)."""
        site = (
            f"\n# The {self.name} login ({_settings.FILE}: logins), kept by the "
            "proxy.\n"
        )
        for host in self.aliases():
            if host not in shared:
                whole = host in self.hosts and not self.server_path
                upstream = self.upstream(host)
                site += (
                    f"{self.address(host)} {{\n"
                    "\timport proxy_ca\n"
                    + self.handles(host, upstream)
                    + "\thandle {\n"
                    + (
                        self.to_server(upstream)
                        if whole
                        else f"\t\timport {upstream}\n"
                    )
                    + "\t}\n"
                    "}\n"
                )
            site += (
                f"http://:{self.ports[host]} {{\n"
                "\tbind 127.0.0.1\n"
                f"\timport {self.upstream(host)}\n"
                "}\n"
            )
        return site

    @property
    def pending_file(self) -> str:
        return f"{TOKENS}/login-{self.name}-pending"

    def environment(self) -> list:
        return []

    def keeper(self) -> dict:
        return {
            "name": self.name,
            "host": self.host,
            "path": self.path,
            "hosts": self.hosts,
            # Caddy's plain listener per host, the keeper's way upstream.
            "upstreams": self.ports,
            **(
                {
                    "proxy": True,
                    "token_endpoint": f"https://{self.host}{self.path}",
                    "authorization_endpoint": self.authorization_endpoint,
                    "registration_endpoint": self.registration_endpoint,
                    "scope": self.scope,
                    "resource": self.resource,
                    "pending_file": self.pending_file,
                    "step_up_file": f"{TOKENS}/login-{self.name}-step-up",
                }
                if self.proxy
                else {}
            ),
            "access": self.access,
            "refresh": self.refresh,
            "access_file": self.access_file,
            "refresh_file": self.refresh_file,
        }

    def sync(self) -> str:
        """The command that copies the refresh token between the proxy and
        the Secret Service, for a unit's Exec line."""
        return " ".join(
            [
                str(SYNC),
                self.container,
                self.refresh_file,
                f'"{self.label}"',
                *self.attributes,
            ]
        )


class Egress:
    """The egress settings of one box, from its repos.toml."""

    def __init__(self, box_dir: Path, box_name: str, hosters: list, keys=(), logins=()):
        self.box_name = box_name
        self.hosters = hosters
        self.keys = list(keys)
        self.source = box_dir / _settings.FILE
        # A login by url that box up has not looked up yet waits for it.
        self.all_logins = list(logins)
        self.take_logins()
        self.dir = box_dir / "run" / NAME
        self.ca = self.dir / "ca"
        for i, t in enumerate(self.tokens()):
            t.index = i

    @classmethod
    def load(
        cls,
        box_dir: Path,
        box_name: str,
        box_id: str | None,
        repos: Repos,
        api_keys: dict | None = None,
        logins: list | None = None,
        custom_logins: dict | None = None,
    ) -> "Egress | None":
        """A proxy for every host with a type and https repositories or
        api, and for the API keys and logins of box.toml; None if there is
        none."""
        hosters = []
        for host in repos.hosts.values():
            if not host.type:
                continue
            on_host = [r for r in repos.https() if r.host == host.name]
            if on_host or host.api:
                hosters.append(HOSTERS[host.type](box_name, box_id, host, on_host))
        source = box_dir / _settings.FILE
        keys = ApiKey.load(box_name, box_id, source, api_keys or {})
        logins = Login.load(box_name, box_id, source, logins or [], custom_logins)
        if not (hosters or keys or logins):
            return None
        return cls(box_dir, box_name, hosters, keys, logins)

    def take_logins(self) -> None:
        self.logins = [g for g in self.all_logins if g.ready]
        blocked = [g for g in self.all_logins if not g.ready]
        # What the proxy serves: the hosters, the API keys, the logins, and
        # the hosts of logins not found yet, which it blocks.
        self.sites = self.hosters + self.keys + self.logins + blocked
        check_names(self.source, self.hosters, self.keys, self.logins + blocked)
        port = KEEPER_PORT
        for g in self.logins:
            g.ports = {}
            for host in g.aliases():
                port += 1
                g.ports[host] = port

    def discover_logins(self) -> None:
        """Looks up the logins by url (box up only: it asks their servers)."""
        for g in self.all_logins:
            if g.url:
                g.discover()
        self.take_logins()

    def tokens(self) -> list:
        return [t for h in self.sites for t in h.tokens]

    def unit_values(self) -> dict:
        """The values the proxy's and the sandbox's units need."""
        # A login may share a hoster's host: each name once.
        aliases = list(
            dict.fromkeys(
                ["egress-proxy"] + [a for h in self.sites for a in h.aliases()]
            )
        )
        return {
            "EGRESS_ALIASES": ",".join(f"alias={a}" for a in aliases),
            "EGRESS_SECRETS": "\n".join(
                f"Secret={t.podman},type=env,target={t.env}" for t in self.tokens()
            ),
            # The values go into files in the proxy's tmpfs, which Caddy
            # reads at each request ({file.*}): a writer can replace one
            # while the proxy runs, by rename (an overwrite in place lets a
            # request read it half written). The variables go before Caddy
            # starts.
            "EGRESS_AUTH": "umask 077; "
            + "".join(t.shell() for t in self.tokens())
            + f"unset {' '.join(t.env for t in self.tokens())}; "
            # The keeper, next to Caddy, for the logins.
            + (
                f"python3 /usr/local/bin/keeper.py {KEEPER_CONFIG} & "
                if self.logins
                else ""
            ),
            "EGRESS_LOGINS_VOLUME": f"Volume={self.dir}/logins.json:{KEEPER_CONFIG}:ro,z"
            if self.logins
            else "",
            # The Secret Service's copy of each refresh token goes in once
            # Caddy listens; a timer copies new ones out while it runs, and
            # the stop before the container goes (Quadlet's own ExecStop
            # runs after these): a refresh shortly before a restart would
            # otherwise be lost, and with it a login whose refresh token
            # the provider replaces at each refresh.
            "EGRESS_LOGIN_SYNC": "\n".join(
                [f"ExecStartPost=-{g.sync()}" for g in self.logins]
                + [f"ExecStop=-{g.sync()}" for g in self.logins]
            ),
            "EGRESS_LOGIN_TIMER": f"Wants={self.sync_unit}.timer"
            if self.logins
            else "",
            "EGRESS_INIT": (
                f"Volume={self.ca}/root.crt:{INIT_CA}:ro\n"
                f"Environment=GIT_SSL_CAINFO={INIT_CA}"
            ),
            "EGRESS_SANDBOX": (
                f"Volume={self.ca}/root.crt:{SANDBOX_CA}:ro\n"
                f"Volume={self.dir}/environment:/etc/agent-containers/environment.d/{NAME}:ro"
            ),
        }

    @property
    def sync_unit(self) -> str:
        return f"{quadlet.PREFIX}{self.box_name}-login-sync"

    def user_units(self, values: dict) -> dict:
        """The systemd units outside Quadlet (it has no timers): a timer
        that copies the logins' new refresh tokens into the Secret Service
        while the proxy runs."""
        if not self.logins:
            return {}
        values = {
            **values,
            "LOGIN_SYNC": "\n".join(f"ExecStart={g.sync()}" for g in self.logins),
        }
        return {
            f"{self.sync_unit}.service": quadlet.render(
                PLATFORM / "login-sync.service", values
            ),
            f"{self.sync_unit}.timer": quadlet.render(
                PLATFORM / "login-sync.timer", values
            ),
        }

    def caddyfile(self) -> str:
        """The proxy's Caddyfile: the shared part, then one per hoster."""
        base = quadlet.PLACEHOLDER.sub(
            lambda m: {"BOX_NAME": self.box_name}.get(m.group(1), m.group(0)),
            (PLATFORM / "Caddyfile").read_text(),
        )
        # A login by url on a hoster's host: its rules in the hoster's site.
        shared = {h.host: h for h in self.hosters}
        extra = {
            host: "".join(
                g.handles(host, h.upstream)
                for g in self.all_logins
                if g.url and host in g.aliases()
            )
            for host, h in shared.items()
        }
        parts = []
        for h in self.sites:
            if h in self.hosters:
                parts.append(h.caddy(extra.get(h.host, "")))
            elif isinstance(h, Login):
                parts.append(h.caddy(tuple(shared)))
            else:
                parts.append(h.caddy())
        return base + "".join(parts)

    def environment(self) -> str:
        """Variables for SSH sessions in the sandbox (pam_env). Nothing
        rewrites SSH remotes to HTTPS: each remote takes the way of its
        scheme (SSH: the SSH proxy)."""
        lines = [f"NODE_EXTRA_CA_CERTS={SANDBOX_CA}"]
        for h in self.sites:
            lines += h.environment()
        return "\n".join(lines) + "\n"

    def prepare(self) -> None:
        """Everything the units need before they start; leaves what exists."""
        self.dir.mkdir(exist_ok=True)
        self.discover_logins()
        self.write_ca()
        self.write_upstream_cas()
        (self.dir / "Caddyfile").write_text(self.caddyfile())
        (self.dir / "environment").write_text(self.environment())
        keeper = self.dir / "logins.json"
        if self.logins:
            config = {"port": KEEPER_PORT, "logins": [g.keeper() for g in self.logins]}
            keeper.write_text(json.dumps(config, indent=2) + "\n")
        else:
            keeper.unlink(missing_ok=True)
        for g in self.logins:
            if not succeeds(["secret-tool", "lookup", *g.attributes]):
                how = (
                    f"{PROG} box login {g.name} {self.dir.parent.parent}"
                    if g.proxy
                    else "log in once in the box (for claude: /login)"
                )
                info(f"box {self.box_name}: no {g.name} login kept yet; {how}")
        box_dir = self.dir.parent.parent
        for t in self.tokens():
            check_secret(
                self.box_name, t.attributes, t.what, t.use,
                command=f"{PROG} box token set {t.host} {box_dir}",
            )  # fmt: skip
            create_secret(self.box_name, t.podman, t.attributes)

    def write_upstream_cas(self) -> None:
        """The CAs of the self-managed hosts (config.toml: ca), copied into
        run/ for the proxy's mount; the directory exists even when empty,
        as the unit mounts it."""
        target = self.dir / "upstream-ca"
        target.mkdir(exist_ok=True)
        wanted = {}
        # The hosters' hosts, and those of logins by url (one may be both).
        cas = {h.host: h.ca for h in self.hosters}
        cas.update(
            {g.git_host.name: g.git_host.ca for g in self.all_logins if g.git_host}
        )
        for host, ca in cas.items():
            if not ca:
                continue
            if not ca.is_file():
                raise Fail(f'{config.PATH}: [hosts."{host}"] ca: {ca} is not a file', 2)
            text = ca.read_text()
            if "-----BEGIN CERTIFICATE-----" not in text:
                raise Fail(f"{ca}: no PEM certificate (ca of {host})", 2)
            wanted[f"{host}.crt"] = text
        for old in target.iterdir():
            if old.name not in wanted:
                old.unlink()
        for name, text in wanted.items():
            (target / name).write_text(text)

    def write_ca(self) -> None:
        """A CA valid only for the hosters' names (name constraints), made
        again when they change. The key stays in run/, which only the
        proxy mounts."""
        names = sorted({n for h in self.sites for n in h.ca_names()})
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
                 source: str = "", command: str = "") -> None:  # fmt: skip
    """The entry must be in the Secret Service, or its sidecar never
    starts. A locked one asks to unlock here. source: how secret-tool gets
    the value (empty: it asks); command: ours that stores it, named
    instead of secret-tool."""
    found = subprocess.run(
        ["secret-tool", "lookup", *attributes],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    ).stdout
    if not found.strip() and command:
        raise Fail(
            f"no {what} for box {box_name} in the Secret Service; store one for "
            f"{use} with: {command}",
            2,
        )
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
    """Deletes the box's Podman secrets its repos.toml and api_keys no longer need (all
    of them with an empty set). Run after the units are replaced: the
    proxies' old units still refer to them."""
    for name in box_secrets(box_name):
        if name in used:
            continue
        if succeeds(["podman", "secret", "rm", name], env=host_env()):
            info(f"Removed the Podman secret {name}: nothing in the box needs it now")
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
