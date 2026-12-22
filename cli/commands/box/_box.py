"""What several `box` subcommands share."""

import json
import re
import subprocess
import time
from pathlib import Path

from ... import config, quadlet
from ...common import (
    BOX_USER,
    PROG,
    REPO_DIR,
    Fail,
    build_image,
    host_env,
    info,
    ok,
    run,
    succeeds,
    warn,
)
from ...ssh import jump_options, local_endpoint
from ..jump import _jump as jump_host
from . import _egress, _gateway, _gvisor, _identity, _repos, _settings, _ssh_proxy

PLATFORM = REPO_DIR / "platform" / "box"
BASES = REPO_DIR / "platform" / "base"
TEMPLATES = REPO_DIR / "templates" / "box"
# The hostname is also the name on the jump host's network and in ssh_config.
HOSTNAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?")
# A hostname is one DNS label: at most 63 characters (RFC 1035).
HOSTNAME_MAX = 63
# Where the sandbox mounts the repos volume (platform/box/sandbox.container).
REPOS = "/workspace/repos"
# A file of the box directory mounted into the sandbox: with keep-id it
# belongs to box-user (uid 1000) inside, without it to root.
KEEP_ID_PROBE = f"/etc/ssh/authorized_keys/{BOX_USER}"
IMAGE_LINE = re.compile(r"^Image=(\S+)", re.MULTILINE)
VOLUME_LINE = re.compile(r"^Volume=([^:\s]+):", re.MULTILINE)
# FROM [localhost/]agent-containers-base[:<distro>-<version>] in a box's Dockerfile.
# After this many days `box status` and `doctor` suggest `agent-containers
# update`: security updates reach a box only through a new image.
UPDATE_AFTER_DAYS = 7
BASE_FROM = re.compile(
    r"^\s*FROM\s+(?:localhost/)?agent-containers-base(?::([a-z]+)-(\S+))?(\s|$)",
    re.MULTILINE | re.IGNORECASE,
)


def templates() -> dict:
    """Template name -> description, the first comment line of its
    sandbox/Dockerfile without the leading "<name>:"."""
    found = {}
    for dockerfile in sorted(TEMPLATES.glob("*/sandbox/Dockerfile")):
        name = dockerfile.parent.parent.name
        first = (
            dockerfile.read_text().splitlines()[0] if dockerfile.stat().st_size else ""
        )
        found[name] = first.lstrip("# ").removeprefix(f"{name}:").strip()
    return found


# Characters a box directory's path may not hold: units carry it as written.
# Quadlet splits GlobalArgs= at whitespace and removes quotes and
# backslashes, Volume= takes ':' as separator, and systemd expands '%'
# specifiers and '$' variables in ExecStart= (tried with quadlet -dryrun).
UNIT_UNSAFE = set("%$:'\"\\")
HOSTNAME_LINE = re.compile(r"^HostName=(\S+)$", re.MULTILINE)


def check_dir(path: Path) -> None:
    """Refuses a box directory whose path the units cannot carry."""
    bad = sorted(
        {c for c in str(path) if c in UNIT_UNSAFE or c.isspace() or not c.isprintable()}
    )
    if bad:
        shown = " ".join(repr(c) for c in bad)
        raise Fail(
            f"{path}: units cannot carry {shown} in a box directory's path; "
            "use a path without whitespace, control characters or % $ : ' \" \\",
            2,
        )


def check_hostname(name: str, hostname: str) -> None:
    """Refuses a hostname another box on this host already uses: both
    sandboxes would claim the same alias on agent-containers-ssh-access, and
    a login could reach either. Read from the units of the other boxes, so a
    box after down no longer counts."""
    if not quadlet.ROOT.is_dir():
        return
    for unit_dir in sorted(quadlet.ROOT.iterdir()):
        if unit_dir.name in (name, jump_host.UNIT_DIR.name):
            continue
        unit = sandbox_unit_file(unit_dir.name)
        if unit.is_file() and hostname in HOSTNAME_LINE.findall(unit.read_text()):
            raise Fail(
                f"hostname {hostname} is used by the box {unit_dir.name} already; "
                f"choose another in {_settings.FILE} (it must be unique per host)",
                2,
            )


def check_hostname_form(hostname: str, where: str) -> None:
    """Refuses a hostname that is no single DNS label."""
    if not HOSTNAME.fullmatch(hostname):
        raise Fail(
            f"{where}hostname '{hostname}': lowercase letters, digits and inner "
            "hyphens only",
            2,
        )
    if len(hostname) > HOSTNAME_MAX:
        raise Fail(
            f"{where}hostname '{hostname}' has {len(hostname)} characters, at most "
            f"{HOSTNAME_MAX} are allowed; choose a shorter one, or a short name for "
            f"this host as [host] name in {config.PATH}",
            2,
        )


def default_hostname(name: str) -> str:
    """<box>-<host>: unique across hosts, as OpenSSH's known_hosts wants;
    the box name in the characters a hostname allows."""
    box = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return f"{box}-{config.host_name()}"


def _read(path: Path) -> str:
    return path.read_text() if path.is_file() else ""


def check_name(name: str) -> None:
    """A box name becomes part of unit, container and volume names. "jump"
    is the jump host's: its unit directory and its hostkeys volume would be
    the box's, and box up would remove the jump host's units."""
    if not quadlet.UNIT_NAME.fullmatch(name):
        raise Fail(f"box name '{name}': letters, digits, '.', '_' and '-' only", 2)
    if name == jump_host.UNIT_DIR.name:
        raise Fail(f"box name '{name}' is the jump host's; choose another", 2)


def check_name_free(name: str, directory: Path, box_id: str | None = None) -> None:
    """Refuses a box name another box on this host has: both would share
    units, containers, networks, image and Podman secrets. Known from the
    host's records (_identity), also after down, and from the units of a
    box without a record. A former directory that is gone, or that names
    its box differently now, means the box moved or was renamed: its name
    is free."""
    other = _identity.claimant(name, box_id)
    if other is not None and other.dir != directory:
        _name_taken(name, directory, other.dir)
    unit_dir = unit_box_dir(sandbox_unit_file(name))
    if unit_dir is None or unit_dir == directory or not _settings.exists(unit_dir):
        return
    if box_id is not None and _identity.read_quietly(unit_dir) == box_id:
        return  # this box's units, from before it moved here (a copy is refused)
    try:
        claimed = _settings.read(unit_dir)["name"]
    except Fail:
        claimed = name  # unreadable: count it as the other box's
    if claimed == name:
        _name_taken(name, directory, unit_dir)


def _name_taken(name: str, directory: Path, other: Path) -> None:
    raise Fail(
        f"box name '{name}' is used by the box in {other} already; choose "
        f"another as name in {directory}/{_settings.FILE} (it must be unique "
        "per host)",
        2,
    )


class Box:
    """Paths, names and settings of one box directory."""

    def __init__(self, box_dir: str):
        self.dir = Path(box_dir).absolute()
        if not self.dir.is_dir():
            raise Fail(f"{box_dir} is not a directory", 2)
        if (self.dir / "Dockerfile").is_file() and not (
            self.dir / "sandbox" / "Dockerfile"
        ).is_file():
            raise Fail(
                f"{self.dir}/Dockerfile: the sandbox image lives in sandbox/ now; "
                f"move it there: mkdir -p {self.dir}/sandbox && "
                f"mv {self.dir}/Dockerfile {self.dir}/sandbox/",
                2,
            )
        if (self.dir / "sandbox" / "home").is_dir() or (
            "/etc/agent-containers/home/" in _read(self.dir / "sandbox" / "Dockerfile")
        ):
            raise Fail(
                f"{self.dir}/sandbox: the home defaults are called home-defaults "
                f"now: mv {self.dir}/sandbox/home {self.dir}/sandbox/home-defaults, "
                "and in sandbox/Dockerfile: "
                "COPY home-defaults/ /etc/agent-containers/home-defaults/",
                2,
            )
        if not _settings.exists(self.dir):
            raise Fail(
                f"{self.dir} has no {_settings.FILE}; create boxes with: "
                f"{PROG} box new BOX_DIR",
                2,
            )
        for f in ("gitconfig", "sandbox/Dockerfile"):
            if not (self.dir / f).is_file():
                raise Fail(
                    f"{self.dir} has no {f}; create boxes with: {PROG} box new BOX_DIR",
                    2,
                )
        settings = _settings.read(self.dir)
        self.settings_file = _settings.file(self.dir)
        self.name = settings["name"]
        check_name(self.name)
        # None before the first up (or box new): take_identity writes one.
        self.id = _identity.read(self.dir)
        self.run = self.dir / "run"
        self.runtime = self.run / "runsc-rootless"
        prefix = f"{quadlet.PREFIX}{self.name}"
        self.image = f"localhost/{prefix}-sandbox"
        self.container = f"{prefix}-sandbox"
        self.unit_dir = quadlet.ROOT / self.name
        self.sandbox_unit = f"{prefix}-sandbox.container"
        self.init_home_unit = f"{prefix}-init-home.container"
        self.init_workspace_unit = f"{prefix}-init-workspace.container"
        self.egress_unit = f"{prefix}-egress.network"
        self.services_unit = f"{prefix}-services.network"
        self.outbound_unit = f"{prefix}-outbound.network"
        self.git_ssh_unit = f"{prefix}-git-ssh.network"
        self.hostname = settings["hostname"]
        check_hostname_form(self.hostname, f"{self.settings_file}: ")
        self.legacy_repo = settings["repo"]  # moved to repos.toml by migrate
        self.repos = _repos.Repos.load(self.dir, self.name, self.legacy_repo)
        self.autostart = settings["autostart"]
        # The gVisor channel (platform/gvisor.toml): "pinned", or
        # "candidate" to run the release under test.
        self.gvisor = settings["gvisor"]
        if self.gvisor not in _gvisor.CHANNELS:
            raise Fail(
                f"{self.settings_file}: gvisor = {self.gvisor!r}: use "
                + " or ".join(f'"{c}"' for c in _gvisor.CHANNELS),
                2,
            )
        # Sidecar name -> (its unit file name, its source file in the box).
        self.sidecars = {}
        for name in settings["sidecars"]:
            source = self.dir / "sidecars" / name / f"{name}.container"
            if not source.is_file():
                raise Fail(f"no sidecars/{name}/{name}.container in {self.dir}", 2)
            self.sidecars[name] = (f"{prefix}-{name}.container", source)
        # The gateway is a sidecar from the platform, in every box.
        if _gateway.NAME in self.sidecars:
            raise Fail(
                f"{self.settings_file}: sidecars names {_gateway.NAME}, which the "
                "platform provides for every box; rename that sidecar",
                2,
            )
        self.gateway = _gateway.Gateway.load(self.dir, self.name)
        self.sidecars[_gateway.NAME] = (
            f"{prefix}-{_gateway.NAME}.container",
            _gateway.PLATFORM / f"{_gateway.NAME}.container",
        )
        # The egress proxy is a sidecar from the platform, for the
        # repositories and hosts of repos.toml that need a token, and for
        # the API keys of box.toml.
        self.egress = _egress.Egress.load(
            self.dir,
            self.name,
            self.id,
            self.repos,
            settings["api_keys"],
            settings["logins"],
            settings["custom_logins"],
        )
        if self.egress:
            if _egress.NAME in self.sidecars:
                raise Fail(
                    f"{self.settings_file}: sidecars names {_egress.NAME}, which "
                    f"{_repos.FILE} now provides; remove it from sidecars and "
                    f"delete {self.dir}/sidecars/{_egress.NAME}/",
                    2,
                )
            self.sidecars[_egress.NAME] = (
                f"{prefix}-{_egress.NAME}.container",
                _egress.PLATFORM / f"{_egress.NAME}.container",
            )
        # The SSH proxy likewise, for the SSH repositories of repos.toml.
        self.ssh_proxy = _ssh_proxy.SshProxy.load(
            self.dir, self.name, self.id, self.repos
        )
        if self.ssh_proxy:
            if _ssh_proxy.NAME in self.sidecars:
                raise Fail(
                    f"{self.settings_file}: sidecars names {_ssh_proxy.NAME}, which "
                    f"the platform provides for SSH repositories; rename that sidecar",
                    2,
                )
            self.sidecars[_ssh_proxy.NAME] = (
                f"{prefix}-{_ssh_proxy.NAME}.container",
                _ssh_proxy.PLATFORM / f"{_ssh_proxy.NAME}.container",
            )

    def migrate(self) -> None:
        """A former box's .env becomes its box.toml; only commands that
        write call this."""
        if _settings.migrate(self.dir):
            self.settings_file = self.dir / _settings.FILE
            info(f"Replaced {self.dir}/{_settings.LEGACY} with {self.settings_file}.")
        if _repos.migrate(self.dir, self.name, self.legacy_repo):
            self.legacy_repo = ""
            self.repos.legacy = False
            info(
                f"Wrote {self.dir}/{_repos.FILE} from repo in {_settings.FILE} and "
                f"{_repos.LEGACY}, and removed those."
            )
        for host in _repos.move_types(self.dir, self.repos):
            info(
                f"Moved the type of {host} from {self.dir}/{_repos.FILE} to "
                f"{config.PATH}: its description is the same for every box"
            )

    def sidecar_services(self) -> list:
        return [quadlet.service(unit) for unit, _ in self.sidecars.values()]

    def services(self) -> list:
        """Sidecars first, then the sandbox; systemd orders them anyway. Not
        the init containers: the sandbox pulls them in (Wants=), and a
        failed init must not make the start fail."""
        return [*self.sidecar_services(), quadlet.service(self.sandbox_unit)]

    def secrets(self) -> set:
        """The Podman secrets of the box's tokens and keys."""
        used = {t.podman for t in self.egress.tokens()} if self.egress else set()
        if self.ssh_proxy:
            used |= {k.podman for k in self.ssh_proxy.keys}
        return used

    def inits(self) -> list:
        """(label, unit) of the box's init containers: init-home always,
        init-workspace when repos.toml lists a repository."""
        inits = [("init-home", self.init_home_unit)]
        if self.repos.repos:
            inits.append(("init-workspace", self.init_workspace_unit))
        return inits

    def repos_list(self) -> str:
        """run/repos for init-workspace: <name> <way> <url> per line. The
        names and URLs hold no blanks (_repos checks them)."""
        return "".join(
            f"{r.name} {self.repos.way(r)} {r.url}\n" for r in self.repos.repos
        )

    def plain_units(self) -> dict:
        """The box's systemd units outside Quadlet (quadlet.install_plain)."""
        return self.egress.user_units(self.unit_values()) if self.egress else {}

    def units(self, on: bool) -> dict:
        values = self.unit_values()
        return self.render_units(values, on)

    def unit_values(self) -> dict:
        values = {
            "BOX_NAME": self.name,
            "BOX_ID": self.id or "",
            "BOX_DIR": str(self.dir),
            "SANDBOX_HOSTNAME": self.hostname,
            "RUNTIME": str(self.runtime),
            "EGRESS_NETWORK": self.egress_unit,
            "SERVICES_NETWORK": self.services_unit,
            "OUTBOUND_NETWORK": self.outbound_unit,
            "GATEWAY_SERVICE": quadlet.service(self.sidecars[_gateway.NAME][0]),
            "SIDECAR_SERVICES": " ".join(self.sidecar_services()),
            "INIT_HOME_SERVICE": quadlet.service(self.init_home_unit),
            "INIT_WORKSPACE_SERVICE": quadlet.service(self.init_workspace_unit)
            if self.repos.repos
            else "",
            "EGRESS_SERVICE": quadlet.service(self.sidecars[_egress.NAME][0])
            if self.egress
            else "",
            "SSH_PROXY_SERVICE": quadlet.service(self.sidecars[_ssh_proxy.NAME][0])
            if self.ssh_proxy
            else "",
            "EGRESS_SANDBOX": "",
            "EGRESS_INIT": "",
            "SSH_PROXY_SANDBOX": "",
            "SSH_PROXY_INIT": "",
            **self.gateway.unit_values(),
        }
        if self.egress:
            values.update(self.egress.unit_values())
        if self.ssh_proxy:
            values.update(self.ssh_proxy.unit_values())
        return values

    def render_units(self, values: dict, on: bool) -> dict:
        units = {
            self.egress_unit: quadlet.render(PLATFORM / "egress.network", values),
            self.services_unit: quadlet.render(PLATFORM / "services.network", values),
            self.outbound_unit: quadlet.render(PLATFORM / "outbound.network", values),
            self.sandbox_unit: quadlet.render(
                PLATFORM / "sandbox.container", values, on
            ),
            self.init_home_unit: quadlet.render(
                PLATFORM / "init-home.container", values
            ),
        }
        if self.ssh_proxy:
            units[self.git_ssh_unit] = quadlet.render(
                PLATFORM / "git-ssh.network", values
            )
        if self.repos.repos:
            units[self.init_workspace_unit] = quadlet.render(
                PLATFORM / "init-workspace.container", values
            )
        for unit, source in self.sidecars.values():
            units[unit] = quadlet.render(source, values)
        return units


def write_runtime_wrapper(box: Box, runsc: Path) -> None:
    """run/runsc-rootless, the runtime of the box's gVisor containers: the
    runsc of its channel's release, with the platform's flags."""
    box.runtime.write_text(_gvisor.wrapper(runsc))
    box.runtime.chmod(0o755)


def prepare_workspace(box: Box) -> None:
    """run/repos, the list init-workspace clones from into the repos volume.
    A workspace/ of a box from before the volume is left alone: it may hold
    work that was never pushed."""
    (box.run / "repos").write_text(box.repos_list())
    old = box.dir / "workspace"
    if old.is_dir() and any(old.iterdir()):
        warn(
            f"{old} is no longer used: the repositories live in the volume "
            f"{repos_volume(box)} at {REPOS}, cloned there by init-workspace. "
            f"Move what you still need with {PROG} box file put, then delete it"
        )


def bases(box: Box) -> list:
    """The bases the box's FROM lines name: (tag, build arguments). The tag
    <distro>-<version> names the folder in platform/base/ and the release
    passed as VERSION."""
    dockerfile = box.dir / "sandbox" / "Dockerfile"
    found = []
    for distro, version, _ in BASE_FROM.findall(dockerfile.read_text()):
        if not distro:
            raise Fail(
                f"{dockerfile}: FROM agent-containers-base needs a tag "
                "naming the base, e.g. FROM localhost/agent-containers-base:ubuntu-26.04",
                2,
            )
        if not (BASES / distro / "Dockerfile").is_file():
            known = ", ".join(sorted(p.parent.name for p in BASES.glob("*/Dockerfile")))
            raise Fail(f"no base '{distro}' in {BASES} (there are: {known})", 2)
        arguments = config.base_build_args(distro, version)
        arguments["VERSION"] = version
        found.append((f"localhost/agent-containers-base:{distro}-{version}", arguments))
    return found


def build_base(tag: str, arguments: dict, fresh: bool = False) -> None:
    distro = tag.rsplit(":", 1)[1].split("-", 1)[0]
    build_image(
        tag, BASES, BASES / distro / "Dockerfile", arguments, fresh=fresh, pull=fresh
    )


def build_sandbox(box: Box, fresh: bool = False) -> None:
    build_image(
        box.image,
        box.dir / "sandbox",
        build_args=config.sandbox_build_args(),
        fresh=fresh,
    )


def build_gateway(fresh: bool = False) -> None:
    build_image(_gateway.IMAGE, _gateway.PLATFORM, fresh=fresh, pull=fresh)


def build_ssh_proxy(fresh: bool = False) -> None:
    build_image(_ssh_proxy.IMAGE, _ssh_proxy.PLATFORM, fresh=fresh, pull=fresh)


def build_egress_proxy(fresh: bool = False) -> None:
    build_image(_egress.IMAGE, _egress.PLATFORM, fresh=fresh, pull=fresh)


def build_images(box: Box) -> None:
    """The bases the box's FROM lines name, the box's image on top, the
    gateway's, and the SSH proxy's if the box has one. Podman's cache makes
    an unchanged build cheap."""
    for tag, arguments in bases(box):
        build_base(tag, arguments)
    build_sandbox(box)
    build_gateway()
    if box.egress:
        build_egress_proxy()
    if box.ssh_proxy:
        build_ssh_proxy()


def sidecar_images(box: Box) -> list:
    """The registry images of the box's sidecars (not ours under localhost/)."""
    return [
        image
        for _, source in box.sidecars.values()
        for image in IMAGE_LINE.findall(source.read_text())
        if not image.startswith("localhost/")
    ]


def containers(box: Box) -> list:
    """The names of the box's long-running containers."""
    return [box.container] + [f"{quadlet.PREFIX}{box.name}-{n}" for n in box.sidecars]


def pull_sidecar_images(box: Box) -> None:
    """Pulls missing sidecar images before the units start: a pull inside a
    unit counts against systemd's start timeout and shows no progress."""
    for image in sidecar_images(box):
        if not succeeds(["podman", "image", "exists", image], env=host_env()):
            info(f"Pulling {image}")
            run(["podman", "pull", "-q", image], env=host_env(), quiet=True)


def check_ssh_access() -> None:
    if not succeeds(
        ["podman", "network", "exists", "agent-containers-ssh-access"], env=host_env()
    ):
        raise Fail(
            "network agent-containers-ssh-access missing; "
            f"start the jump host first ({PROG} jump up)"
        )


def workspace_messages(service: str) -> list:
    """What init-workspace said in its last run: its own lines, once (the
    journal holds them from podman and from the unit's output)."""
    invocation = quadlet.show(service, "InvocationID").get("InvocationID", "")
    if not invocation:
        return []
    output = subprocess.run(
        ["journalctl", "--user", f"_SYSTEMD_INVOCATION_ID={invocation}",
         "_TRANSPORT=stdout", "-o", "cat", "--no-pager"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False,
    ).stdout  # fmt: skip
    prefix = "workspace-init: "
    return [
        line[len(prefix) :] for line in output.splitlines() if line.startswith(prefix)
    ]


def check_init(box: Box) -> None:
    """init-home prepares the home, init-workspace clones the repositories
    and keeps their origin; the sandbox starts even when one fails, so say
    so here, with what init-workspace did."""
    done = {"init-home": "home prepared", "init-workspace": "repositories ready"}
    for label, unit in box.inits():
        service = quadlet.service(unit)
        result = quadlet.result_of(service)
        if label == "init-workspace":
            for message in workspace_messages(service):
                if message.startswith("warning: "):
                    warn(f"init-workspace: {message.removeprefix('warning: ')}")
                else:
                    info(f"    init-workspace: {message}")
        if result == "success":
            ok(f"{done[label]} ({label})")
        else:
            warn(
                f"{label} did not succeed ({result}); the sandbox runs anyway. "
                f"Details: journalctl --user -u {service}"
            )


def sandbox_runtime(box: Box) -> str:
    """The OCI runtime the running sandbox uses; empty if it does not run."""
    return run(
        ["podman", "inspect", box.container, "--format", "{{.OCIRuntime}}"],
        env=host_env(),
        capture=True,
        check=False,
    ).strip()


def keep_id_owner(box: Box) -> str:
    """The uid that owns a file of the box directory inside the running
    sandbox: 1000 with keep-id."""
    return run(
        ["podman", "exec", box.container, "stat", "-c", "%u", KEEP_ID_PROBE],
        env=host_env(),
        capture=True,
        check=False,
    ).strip()


def check_runtime(box: Box) -> None:
    runtime = sandbox_runtime(box)
    if runtime != str(box.runtime):
        raise Fail(f"the sandbox runs on '{runtime}', not on gVisor ({box.runtime})")
    release = _gvisor.release_of(_gvisor.wrapper_runsc(box.runtime))
    ok(f"sandbox runs on gVisor (runsc), release {release} ({box.gvisor})")


def default_routes(box: Box) -> list:
    """The sandbox's default gateways, from /proc/net/route (hex, little
    endian), as dotted addresses."""
    table = subprocess.run(
        ["podman", "exec", box.container, "cat", "/proc/net/route"],
        env=host_env(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, check=False,
    ).stdout  # fmt: skip
    found = []
    for line in table.splitlines()[1:]:
        fields = line.split()
        if len(fields) > 2 and fields[1] == "00000000":
            found.append(".".join(str(b) for b in bytes.fromhex(fields[2])[::-1]))
    return found


def gateway_problem(box: Box) -> str:
    """Why the sandbox's way out is not the gateway alone; empty if it is."""
    routes = default_routes(box)
    if routes == [box.gateway.address]:
        return ""
    if box.gateway.address not in routes:
        return f"the sandbox's default routes {routes or 'none'} miss its gateway"
    return (
        f"the sandbox has default routes past its gateway ({', '.join(routes)}); "
        "a network made before no_default_route? Recreate "
        "agent-containers-ssh-access: box down for every box, jump down, "
        "podman network rm agent-containers-ssh-access, jump up, box up"
    )


def check_gateway(box: Box) -> None:
    problem = gateway_problem(box)
    if problem:
        raise Fail(problem)
    ok(f"the sandbox's only default route is its gateway ({box.gateway.address})")


def check_keep_id(box: Box) -> None:
    """podman inspect reports UsernsMode "private" even with keep-id; check
    the effect: a file the host user owns must belong to uid 1000 inside."""
    owner = keep_id_owner(box)
    if owner != "1000":
        raise Fail(
            f"keep-id not in effect ({KEEP_ID_PROBE} owned by uid '{owner}', not 1000)"
        )
    ok("keep-id in effect (the box directory's files belong to the container user)")


def login_works(box: Box, published: str, quiet: bool = False) -> bool:
    """One login through the jump host at `published` (podman port output),
    the way an SSH client does with ProxyJump."""
    output = subprocess.DEVNULL if quiet else None
    return (
        subprocess.run(
            [
                "ssh",
                "-n",
                *jump_options(box.run / "known_hosts", published),
                f"{BOX_USER}@{box.hostname}",
                "dmesg | head -1; hostname",
            ],
            stdout=output,
            stderr=output,
            check=False,
        ).returncode
        == 0
    )


def test_login(box: Box) -> None:
    """Logs in through the jump host, the way an SSH client does with
    ProxyJump. The test always connects locally; clients on other machines
    use this host's name or address instead."""
    published = jump_host.published_port()
    if not published:
        raise Fail(f"jump host not running ({PROG} jump up)")
    jbind, jport, jhost = local_endpoint(published)
    name = box.hostname
    info(f"Testing: ssh -J jump@{jhost}:{jport} {BOX_USER}@{name}")
    for _ in range(20):
        if login_works(box, published):
            ok(
                f"box {box.name}: SSH login through the jump host works (tested via {jhost}:{jport})"
            )
            info(
                f"    ssh_config: HostName {name}, User {BOX_USER}, ProxyJump to the jump host on port {jport}"
            )
            if jbind == "0.0.0.0":
                info(
                    "    the jump host listens on 0.0.0.0: other machines reach it under this host's name"
                )
            return
        time.sleep(1)
    raise Fail("SSH login through the jump host failed")


def report_autostart(box: Box, on: bool) -> None:
    if not on:
        info(f"Autostart of box {box.name}: off ({PROG} box autostart on {box.dir})")
        return
    ok(f"box {box.name} starts at login")
    if not jump_host.has_autostart():
        # Access through Podman (e.g. attaching an editor) works without it.
        warn(
            "the jump host does not start at login, so SSH clients cannot reach "
            f"this box until it runs. To start it too: {PROG} jump autostart on"
        )


def stop(box: Box) -> None:
    """Stops the box and removes its units and networks."""
    remove_units(box.name)


def remove_units(name: str) -> None:
    """Stops the units of a box name, removes them and its networks. The
    units are those in its unit directory: what its last up wrote."""
    unit_dir = quadlet.ROOT / name
    # The network units too: they stay "active (exited)" otherwise.
    if unit_dir.is_dir():
        quadlet.stop([quadlet.service(u.name) for u in sorted(unit_dir.iterdir())])
    quadlet.install_plain(f"{quadlet.PREFIX}{name}-", {})
    quadlet.uninstall(unit_dir)
    for network in (
        f"agent-containers-{name}-egress",
        f"agent-containers-{name}-services",
        f"agent-containers-{name}-git-ssh",
        _gateway.outbound_network(name),
    ):
        succeeds(["podman", "network", "rm", network], env=host_env())


def take_identity(box: Box) -> Box:
    """For the commands that write units (up, autostart): the box's ID,
    written if it has none, checked against the host's records (a copy is
    refused, a moved box takes its record over) and recorded with its name
    and directory. A former name of the box (renamed in box.toml) leaves:
    its units, networks, image and Podman secrets. Returns the box, read
    again if it got its ID just now."""
    if box.id is None:
        _identity.write(box.dir, _identity.new_id())
        box = Box(str(box.dir))
        # A new ID is a new host key volume: the key the login test kept
        # belonged to the former one, and strict checking would refuse.
        (box.run / "known_hosts").unlink(missing_ok=True)
        info(
            f"box {box.name}: a new box ID in {box.dir / _identity.FILE}; its "
            "volumes and Secret Service entries are found by it"
        )
    _identity.check_not_a_copy(box.id, box.dir)
    check_name_free(box.name, box.dir, box.id)
    former = _identity.record(box.id)
    _identity.save(box.id, box.dir, box.name)
    if former is not None and former.name != box.name:
        retire_name(former.name, box)
    return box


def retire_name(former: str, box: Box) -> None:
    """Removes what a renamed box made under its former name, unless
    another box has taken that name over since."""
    if _identity.claimant(former, box.id) is not None:
        return
    if unit_box_dir(sandbox_unit_file(former)) not in (None, box.dir):
        return
    remove_units(former)
    succeeds(
        ["podman", "rmi", f"localhost/{quadlet.PREFIX}{former}-sandbox"],
        env=host_env(),
    )
    _egress.remove_unused_secrets(former, set())
    info(
        f"box {box.name} was {former}: removed the units, networks, image and "
        f"Podman secrets of {former}; its volumes stay with the box ID"
    )


def volume(box: Box, kind: str) -> str:
    """A volume of the box, named by its ID; a box without one (before its
    first up) has none."""
    if box.id is None:
        raise Fail(f"box {box.name} has no box ID yet, so no volumes", 2)
    return f"{quadlet.PREFIX}{box.id}-{kind}"


def hostkey_volume(box: Box) -> str:
    return volume(box, "hostkeys")


def repos_volume(box: Box) -> str:
    return volume(box, "repos")


def volumes(box: Box) -> list:
    """The box's named volumes but the host key and the repositories: home
    and those its sidecars name (Volume=<name>:… without a path). Taken
    from the units, never from a name pattern. None without a box ID."""
    if box.id is None:
        return []
    names = [volume(box, "home")]
    kept = [hostkey_volume(box), repos_volume(box)]
    for unit, text in box.units(False).items():
        if unit.endswith(".container"):
            for source in VOLUME_LINE.findall(text):
                if "/" not in source and source not in names + kept:
                    names.append(source)
    return names


# A sandbox unit names its box directory in the mount of run/authorized_keys;
# units from before the repos volume also in the workspace's bind mount.
BOX_DIR_VOLUME = re.compile(
    r"^Volume=(\S+)/run/authorized_keys:\S+$|^Volume=(\S+)/workspace:\S+$",
    re.MULTILINE,
)


def unit_box_dir(unit: Path) -> Path | None:
    """The box directory a sandbox unit mounts; None without the unit."""
    match = BOX_DIR_VOLUME.search(unit.read_text()) if unit.is_file() else None
    if match is None:
        return None
    return Path(match.group(1) or match.group(2))


def sandbox_unit_file(name: str) -> Path:
    return quadlet.ROOT / name / f"{quadlet.PREFIX}{name}-sandbox.container"


def health(container: str) -> tuple:
    """(status, reason) of a container's health check: status healthy,
    unhealthy or starting, and the last check's output; ("", "") without a
    check or container."""
    shown = subprocess.run(
        ["podman", "inspect", container],
        env=host_env(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, check=False,
    ).stdout  # fmt: skip
    try:
        state = (json.loads(shown) or [{}])[0].get("State", {})
    except json.JSONDecodeError:
        return "", ""
    checked = state.get("Health") or {}
    log = checked.get("Log") or [{}]
    return checked.get("Status", ""), (log[-1].get("Output") or "").strip()


def sandbox_state(name: str) -> str:
    """running, starting, restarting (after a failure), stopping, stopped,
    failed, or down (no units: never up, or after down)."""
    if not sandbox_unit_file(name).is_file():
        return "down"
    shown = quadlet.show(
        quadlet.service(sandbox_unit_file(name).name),
        "ActiveState",
        "SubState",
        "NRestarts",
    )
    # A failing start cycles through activating, deactivating and
    # auto-restart; the restart counter tells that apart from a first start
    # or a deliberate stop.
    if shown.get("SubState") == "auto-restart" or (
        shown.get("ActiveState") in ("activating", "deactivating")
        and shown.get("NRestarts", "0") != "0"
    ):
        return "restarting"
    return {
        "active": "running",
        "activating": "starting",
        "reloading": "starting",
        "deactivating": "stopping",
        "failed": "failed",
    }.get(shown.get("ActiveState", ""), "stopped")


def init_result(name: str, init: str = "init-home") -> tuple:
    """(result, when) of an init container's last run: success or failed,
    and the local time; ("-", "") if it never ran. Read from the journal:
    systemd forgets the result once it unloads the inactive unit."""
    output = subprocess.run(
        [
            "journalctl",
            "--user",
            "-u",
            f"{quadlet.PREFIX}{name}-{init}.service",
            "-o",
            "json",
            "--output-fields=JOB_TYPE,JOB_RESULT",
            "--no-pager",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    ).stdout
    last = None
    for line in output.splitlines():
        entry = json.loads(line)
        if entry.get("JOB_TYPE") == "start" and "JOB_RESULT" in entry:
            last = entry
    if last is None:
        return ("-", "")
    result = "success" if last["JOB_RESULT"] == "done" else "failed"
    seconds = int(last.get("__REALTIME_TIMESTAMP", "0")) // 1_000_000
    return (result, time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(seconds)))


def init_summary(name: str) -> str:
    """One word for all init containers of a box with units: failed if one
    failed, - if one never ran, else success."""
    inits = ["init-home"]
    if (
        quadlet.ROOT / name / f"{quadlet.PREFIX}{name}-init-workspace.container"
    ).is_file():
        inits.append("init-workspace")
    results = [init_result(name, init)[0] for init in inits]
    for word in ("failed", "-"):
        if word in results:
            return word
    return "success"


def discover() -> dict:
    """Box name -> box directory (or None if unknown): every box with units
    on this host, every box the host's records name (also after down), and
    every directory with a box.toml under [boxes] dir of the host
    configuration (boxes before their first up), under the name its
    settings give."""
    found = {}
    if quadlet.ROOT.is_dir():
        for unit_dir in sorted(quadlet.ROOT.iterdir()):
            if not unit_dir.is_dir() or unit_dir.name == "jump":
                continue
            found[unit_dir.name] = unit_box_dir(sandbox_unit_file(unit_dir.name))
    directories = [r.dir for r in _identity.records() if r.holds_id()]
    boxes = config.boxes_dir()
    if boxes is not None and boxes.is_dir():
        directories += sorted(boxes.iterdir())
    for directory in directories:
        if directory.is_dir() and _settings.exists(directory):
            try:
                name = _settings.read(directory)["name"]
            except Fail:
                name = directory.name
            found.setdefault(name, directory)
    return found


def short_path(path: Path | None) -> str:
    if path is None:
        return "?"
    home = str(Path.home())
    text = str(path)
    return "~" + text[len(home) :] if text.startswith(home + "/") else text
