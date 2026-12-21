"""repos.toml: the repositories of a box and the hosts it reaches them on.

  [[repos]]
  url = "https://github.com/owner/repo.git"   # the scheme picks the way
  name = "repo"         # optional: the directory (default: from the URL)
  deploy_key = true     # optional, SSH only: a key for this repository alone

  [hosts."github.com"]  # only where the defaults do not fit
  api = true            # the API and MCP get the host's token

github.com and gitlab.com are built in; a self-managed host is described
once per machine, in config.toml ([hosts."<host>"]: type, ca, port), as
all boxes reach the same server. Any other host gets no token: its https
repositories pass without one. A box uses a host only through its
repositories there or api; the description alone activates nothing. HTTPS repositories on a
host with a type get the host's token from the egress proxy (_egress.py),
one token per host and box: the API and MCP use it as well, and name no
repository a proxy could pick another token by. SSH repositories
(git@host:path, ssh://git@host[:port]/path), on any host, get a key from the SSH
proxy (_ssh_proxy.py): the host's, or with deploy_key their own; SSH has no
API, so a key per repository changes nothing but git.

A `type` in repos.toml is from before config.toml described the hosts:
it is read the same way, and box up moves it there (move_types).

Boxes from before repos.toml name their repository as `repo` in box.toml
and the proxy's in egress.toml. They are read the same way; box up
replaces them with a repos.toml (migrate), so the read-only commands
never change a box.
"""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from ... import config
from ...common import PROG, REPO_DIR, Fail
from . import _settings

FILE = "repos.toml"
LEGACY = "egress.toml"
EXAMPLE = REPO_DIR / "templates" / "box" / "common" / "repos.toml.example"
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
HOST = config.HOST_NAME
SEGMENT = r"[A-Za-z0-9_.-]+"
# What a hoster calls a repository: GitHub owner/repo, GitLab
# group(/subgroup)*/project.
PATHS = {
    "github": re.compile(rf"{SEGMENT}/{SEGMENT}"),
    "gitlab": re.compile(rf"{SEGMENT}(/{SEGMENT})+"),
}
FORMS = {"github": "owner/repo", "gitlab": "group/project"}
KNOWN = config.BUILT_IN
DEFAULT_HOST = {kind: host for host, kind in KNOWN.items()}
HOST_KEYS = {"api": bool, "type": str}  # type: before config.toml
REPO_KEYS = {"url": str, "name": str, "deploy_key": bool}
# Keys of earlier versions, with what replaced them.
REMOVED = {
    "secret": "secret is gone: a host has one token per box; for a key of "
    "its own, give an SSH repository deploy_key = true",
}


@dataclass
class Repo:
    url: str
    scheme: str  # https or ssh
    host: str
    path: str  # without .git
    name: str  # the directory
    deploy_key: bool  # SSH: its own key, not the host's
    port: int | None = None  # the port the URL names, if any


@dataclass
class Host:
    name: str
    type: str  # github, gitlab, or empty: no token
    api: bool
    ca: Path | None = None  # config.toml: the CA of its https certificate
    port: int = 443  # its https port
    self_managed: bool = False  # described in config.toml (or a moved type)


def parse_url(url: str) -> tuple:
    """(scheme, host, path without .git, port) of an https or SSH URL; port
    is the one the URL names, else None. A self-managed git host often has
    SSH on another port than 22, as its own sshd holds that, and https on
    another than 443."""
    for scheme, pattern in (
        (
            "https",
            r"https://(?P<host>[^/@:]+)(:(?P<port>[0-9]{1,5}))?/(?P<path>[^?#]+?)/?",
        ),
        ("ssh", r"git@(?P<host>[^/@:]+):(?P<path>[^?#]+?)/?"),
        (
            "ssh",
            r"ssh://git@(?P<host>[^/@:]+)(:(?P<port>[0-9]{1,5}))?/(?P<path>[^?#]+?)/?",
        ),
    ):
        m = re.fullmatch(pattern, url)
        if m and HOST.fullmatch(m["host"]):
            path = m["path"].removesuffix(".git")
            port = m.groupdict().get("port")
            if port is not None and not 0 < int(port) < 65536:
                break
            if re.fullmatch(rf"{SEGMENT}(/{SEGMENT})+", path) and ".." not in path:
                return scheme, m["host"], path, int(port) if port else None
    raise Fail(
        f"'{url}' is no repository URL (https://host/owner/repo, "
        "git@host:owner/repo or ssh://git@host[:port]/owner/repo; https and "
        "ssh:// may name a port)",
        2,
    )


def _typed(value, kind, where: str, key: str):
    if not isinstance(value, kind):
        expected = {str: "a string", bool: "true or false"}[kind]
        raise Fail(f"{where}: {key} = {value!r}: use {expected}", 2)
    return value


def _check_keys(table, known: dict, where: str) -> None:
    if not isinstance(table, dict):
        raise Fail(f"{where}: use a table", 2)
    for key, hint in REMOVED.items():
        if key in table:
            raise Fail(f"{where}: {hint}", 2)
    unknown = sorted(set(table) - set(known))
    if unknown:
        raise Fail(
            f"{where}: unknown key {', '.join(unknown)} (known: {', '.join(known)})", 2
        )


class Repos:
    """The repositories and hosts of one box."""

    def __init__(
        self, repos: list, hosts: dict, legacy: bool = False, moved: dict | None = None
    ):
        self.repos = repos
        self.hosts = hosts
        self.legacy = legacy  # read from box.toml and egress.toml
        # Host -> the type repos.toml still names: box up moves it into
        # config.toml, or drops it where config.toml or the built-in
        # hosts have it (move_types).
        self.moved = moved or {}

    @classmethod
    def parse(cls, settings: dict, where: str) -> "Repos":
        _check_keys(settings, {"repos": list, "hosts": dict}, where)
        if not isinstance(settings.get("repos", []), list):
            raise Fail(f"{where}: repos: use [[repos]] entries", 2)
        if not isinstance(settings.get("hosts", {}), dict):
            raise Fail(f'{where}: hosts: use [hosts."<host>"] tables', 2)
        described = config.git_hosts()
        hosts, moved = {}, {}

        def host_of(name: str, api: bool = False) -> Host:
            if name in described:
                d = described[name]
                return Host(name, d.type, api, d.ca, d.port, True)
            return Host(name, KNOWN.get(name, ""), api)

        for host, table in settings.get("hosts", {}).items():
            at = f'{where} [hosts."{host}"]'
            if not HOST.fullmatch(host):
                raise Fail(f"{at}: '{host}' is not a host name", 2)
            _check_keys(table, HOST_KEYS, at)
            api = _typed(table.get("api", False), bool, at, "api")
            found = host_of(host, api)
            if "type" in table:
                kind = _typed(table["type"], str, at, "type")
                if host in KNOWN:
                    if kind != KNOWN[host]:
                        raise Fail(f"{at}: {host} is {KNOWN[host]}", 2)
                elif kind == "github":
                    raise Fail(f"{at}: GitHub Enterprise is not supported", 2)
                elif kind not in config.HOST_TYPES:
                    raise Fail(
                        f"{at}: type = '{kind}': use {' or '.join(config.HOST_TYPES)}",
                        2,
                    )
                elif host in described and described[host].type != kind:
                    raise Fail(
                        f"{at}: type = '{kind}', but {config.PATH} describes {host} "
                        f"as {described[host].type}; remove the type here",
                        2,
                    )
                elif host not in described:
                    found = Host(host, kind, api, None, 443, True)
                moved[host] = kind
            if api and not found.type:
                raise Fail(
                    f"{at}: api needs a host with a type: describe {host} in "
                    f"{config.PATH} ({PROG} host add)",
                    2,
                )
            hosts[host] = found
        repos = []
        entries = settings.get("repos", [])
        for i, entry in enumerate(entries):
            at = f"{where} [[repos]] #{i + 1}"
            _check_keys(entry, REPO_KEYS, at)
            if "url" not in entry:
                raise Fail(f"{at}: url is missing", 2)
            url = _typed(entry["url"], str, at, "url")
            scheme, host, path, port = parse_url(url)
            if host not in hosts:
                hosts[host] = host_of(host)
            kind = hosts[host].type
            if scheme == "https" and kind and port not in (None, hosts[host].port):
                raise Fail(
                    f"{at}: port {port}: the https port of {host} is "
                    f"{hosts[host].port} ({config.PATH})",
                    2,
                )
            if kind and not PATHS[kind].fullmatch(path):
                raise Fail(f"{at}: '{path}' is not {FORMS[kind]} on {host}", 2)
            name = _typed(entry.get("name", path.rsplit("/", 1)[-1]), str, at, "name")
            if not NAME.fullmatch(name):
                raise Fail(f"{at}: name '{name}': letters, digits, _ . -", 2)
            deploy_key = _typed(entry.get("deploy_key", False), bool, at, "deploy_key")
            if deploy_key and scheme != "ssh":
                raise Fail(
                    f"{at}: deploy_key needs an SSH URL; an https repository "
                    f"uses the token of {host}",
                    2,
                )
            repos.append(Repo(url, scheme, host, path, name, deploy_key, port))
        for kind, word in (("name", "directory"), ("url", "URL")):
            seen = set()
            for r in repos:
                value = getattr(r, kind) if kind == "name" else (r.host, r.path)
                if value in seen:
                    raise Fail(f"{where}: two repositories with the {word} {value}", 2)
                seen.add(value)
        _check_ports(repos, where)
        return cls(repos, hosts, moved=moved)

    @classmethod
    def load(cls, box_dir: Path, box_name: str, repo: str = "") -> "Repos":
        """repos.toml, or the former box.toml `repo` and egress.toml."""
        path = box_dir / FILE
        if path.is_file():
            if repo:
                raise Fail(
                    f"{box_dir / _settings.FILE}: repo: move it to {FILE} as a [[repos]] url",
                    2,
                )
            if (box_dir / LEGACY).is_file():
                raise Fail(
                    f"{box_dir / LEGACY}: {FILE} replaces it; move its entries there",
                    2,
                )
            return cls.parse(_read(path), str(path))
        settings = legacy_settings(box_dir, box_name, repo)
        repos = cls.parse(settings, str(box_dir / LEGACY))
        repos.legacy = bool(repo) or (box_dir / LEGACY).is_file()
        return repos

    def https(self) -> list:
        return [r for r in self.repos if r.scheme == "https"]

    def way(self, repo: Repo) -> str:
        """ssh (the SSH proxy), proxy (the egress proxy, with a token) or
        direct (no token: through the gateway)."""
        if repo.scheme == "ssh":
            return "ssh"
        return "proxy" if self.hosts[repo.host].type else "direct"


def _check_ports(repos: list, where: str) -> None:
    """One SSH port per host, and a port a URL names on one host only: the
    SSH proxy tells the hosts apart by the port the sandbox connects to,
    and git connects to the one a URL names (ssh -p)."""
    ports = {}
    for r in repos:
        if r.scheme != "ssh":
            continue
        port = ports.setdefault(r.host, r.port)
        if port != r.port:
            named = " and ".join(str(p or "none") for p in (port, r.port))
            raise Fail(
                f"{where}: the SSH URLs of {r.host} name different ports "
                f"({named}); use one",
                2,
            )
    named = [p for p in ports.values() if p]
    for p in set(named):
        if named.count(p) > 1:
            hosts = ", ".join(h for h, q in ports.items() if q == p)
            raise Fail(f"{where}: SSH port {p} for more than one host ({hosts})", 2)


def _read(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise Fail(f"{path}: {e}", 2) from None


def legacy_settings(box_dir: Path, box_name: str, repo: str) -> dict:
    """repos.toml's settings from a former box: the egress proxy's
    repositories as https URLs, and box.toml's repo first. An SSH repo the
    proxy serves becomes its https URL: git took that way already, through
    the insteadOf of earlier versions, and the box has a token for it, not
    a key. init-workspace then sets the clone's origin to it."""
    egress = _read(box_dir / LEGACY) if (box_dir / LEGACY).is_file() else {}
    # tokens named the host's Secret Service entry; a lookup without the
    # name finds it as well (_egress.secret_attributes).
    egress.pop("tokens", None)
    hosts, urls = {}, []
    for kind in PATHS:
        table = egress.pop(kind, None)
        if table is None:
            continue
        where = f"{box_dir / LEGACY} [{kind}]"
        if not isinstance(table, dict):
            raise Fail(f"{where}: use a table", 2)
        host = table.get("host", DEFAULT_HOST[kind])
        if kind == "github" and "host" in table:
            raise Fail(f"{where}: host: GitHub has none", 2)
        entry = {}
        if host not in KNOWN:
            entry["type"] = kind
        if table.get("api", False):
            entry["api"] = table["api"]
        hosts[host] = entry
        repos = table.get("repos", [])
        if not isinstance(repos, list) or not all(isinstance(r, str) for r in repos):
            raise Fail(f'{where}: repos = ["{FORMS[kind]}", …]', 2)
        urls += [f"https://{host}/{r}.git" for r in repos]
    if egress:
        raise Fail(f"{box_dir / LEGACY}: unknown {', '.join(sorted(egress))}", 2)
    if repo:
        _, host, path, _ = parse_url(repo)
        proxied = f"https://{host}/{path}.git"
        if proxied in urls:
            urls.remove(proxied)
            urls.insert(0, proxied)
        else:
            urls.insert(0, repo)
    return {"repos": [{"url": u} for u in urls], "hosts": hosts}


def render(settings: dict) -> str:
    """A repos.toml: the commented example, then these entries."""
    lines = [EXAMPLE.read_text().rstrip("\n"), ""]
    for entry in settings.get("repos", []):
        lines.append("[[repos]]")
        lines += [f"{k} = {_settings.toml_value(v)}" for k, v in entry.items()]
        lines.append("")
    for host, table in settings.get("hosts", {}).items():
        lines.append(f"[hosts.{_settings.toml_value(host)}]")
        lines += [f"{k} = {_settings.toml_value(v)}" for k, v in table.items()]
        lines.append("")
    return "\n".join(lines)


def add(box_dir: Path, entry: dict) -> Repo:
    """Adds a [[repos]] entry to repos.toml, before its first [hosts.…]
    table, and keeps the rest as written. Checks the whole file first, so
    a duplicate or an invalid entry changes nothing."""
    path = box_dir / FILE
    text = path.read_text() if path.is_file() else render({})
    block = "[[repos]]\n" + "".join(
        f"{k} = {_settings.toml_value(v)}\n" for k, v in entry.items()
    )
    lines = text.splitlines(keepends=True)
    at = next(
        (i for i, line in enumerate(lines) if line.startswith("[hosts.")), len(lines)
    )
    before = "".join(lines[:at]).rstrip("\n")
    after = "".join(lines[at:])
    new = before + "\n\n" + block + ("\n" + after if after else "")
    try:
        settings = tomllib.loads(new)
    except tomllib.TOMLDecodeError as e:
        raise Fail(f"{path}: {e}", 2) from None
    repos = Repos.parse(settings, str(path))
    path.write_text(new)
    return next(r for r in repos.repos if r.url == entry["url"])


def _drop_type(text: str, host: str) -> str:
    """repos.toml without `type` in the host's table, and without the table
    if nothing else is left in it."""
    lines = text.splitlines(keepends=True)
    header = re.compile(rf'\[hosts\.(?:"{re.escape(host)}"|{re.escape(host)})\]\s*')
    start = next(
        (i for i, x in enumerate(lines) if header.fullmatch(x.rstrip("\n"))), None
    )
    if start is None:
        return text
    end = start + 1
    while end < len(lines) and not lines[end].lstrip().startswith("["):
        end += 1
    body = [x for x in lines[start + 1 : end] if not re.match(r"\s*type\s*=", x)]
    if any(x.strip() and not x.lstrip().startswith("#") for x in body):
        return "".join(lines[: start + 1] + body + lines[end:])
    return re.sub(r"\n{3,}", "\n\n", "".join(lines[:start] + lines[end:]))


def move_types(box_dir: Path, repos: Repos) -> list:
    """Moves the types repos.toml names into config.toml, where the host's
    description lives now, and removes them from repos.toml; a host
    config.toml or the built-in hosts have already loses only the line.
    Returns the hosts moved into config.toml."""
    if not repos.moved:
        return []
    described = config.git_hosts()
    added = []
    for host, kind in repos.moved.items():
        if host not in described and host not in KNOWN:
            config.set_git_host(config.GitHost(host, kind, None, 443))
            added.append(host)
    path = box_dir / FILE
    if path.is_file():
        text = path.read_text()
        for host in repos.moved:
            text = _drop_type(text, host)
        path.write_text(text)
    repos.moved = {}
    return added


def write(box_dir: Path, urls: list) -> None:
    """A new box's repos.toml with these URLs."""
    (box_dir / FILE).write_text(render({"repos": [{"url": u} for u in urls]}))


def migrate(box_dir: Path, box_name: str, repo: str) -> bool:
    """Writes repos.toml from a former box's repo (box.toml) and
    egress.toml, then removes those; True if it did."""
    if (box_dir / FILE).is_file() or not (repo or (box_dir / LEGACY).is_file()):
        return False
    text = render(legacy_settings(box_dir, box_name, repo))
    Repos.parse(tomllib.loads(text), str(box_dir / FILE))  # still valid
    (box_dir / FILE).write_text(text)
    if (box_dir / LEGACY).is_file():
        (box_dir / LEGACY).unlink()
    if repo:
        _settings.remove_key(box_dir, "repo")
    return True
