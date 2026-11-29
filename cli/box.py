"""agent-containers box: a sandbox (gVisor) and its sidecars (crun),
with rootless Podman and systemd (Quadlet).

  box new BOX_DIR [--template NAME]
                       create a box from templates/ (default: minimal), asking
                       for its settings
  box templates        list the templates
  box up [BOX_DIR]     clone, build, start, test the SSH login
  box down [BOX_DIR]   stop and remove its units (volumes and workspace stay)
  box remove [BOX_DIR] [--yes] [--hostkey]
                       down, then delete its home, volumes, image and run/;
                       asks about the host key (default: keep) and the directory
  box autostart on|off [BOX_DIR]
                       start the box at login or not

BOX_DIR defaults to the current directory. A box is a directory outside
this repository:
  sandbox/     the sandbox image: Dockerfile (FROM agent-containers-base:
               <distro>-<version> + project tools), home/, home-setup.d/
  .env         SANDBOX_HOSTNAME, REPO_URL, SIDECARS, AUTOSTART
               (see templates/common/.env.example)
  gitconfig    the coding agent's Git identity, mounted as /etc/gitconfig
  sidecars/    one folder per sidecar with <name>.container, chosen by SIDECARS
  workspace/   the coding agent's clone (created here)
  run/         generated files (created here)
Its directory name is the box name. Units, containers, images, volumes and
networks are named agent-containers-<box>-..., so boxes do not collide.

Each box is a set of Quadlet units in
~/.config/containers/systemd/agent-containers/<box>/, rendered from
platform/box/: the sandbox (sandbox.container), its init container, its
networks, and its sidecars. The sandbox and the init container get gVisor
through --runtime; the sidecars run with the normal runtime (crun).
"""

import platform
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path

from . import autostart, config, quadlet
from . import jump as jump_host
from .common import (
    BOX_USER,
    PROG,
    REPO_DIR,
    Fail,
    ask,
    build_image,
    confirm,
    host_env,
    info,
    interactive,
    ok,
    read_env_file,
    run,
    succeeds,
    warn,
)
from .ssh import client_options, local_endpoint, write_authorized_keys

BIN = REPO_DIR / "bin"
PLATFORM = REPO_DIR / "platform" / "box"
GVISOR_URL = (
    "https://storage.googleapis.com/gvisor/releases/release/latest/"
    + platform.machine()
)
# The hostname is also the name on the jump host's network and in ssh_config.
HOSTNAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?")
IMAGE_LINE = re.compile(r"^Image=(\S+)", re.MULTILINE)
BASES = REPO_DIR / "platform" / "base"
TEMPLATES = REPO_DIR / "templates"
# FROM [localhost/]agent-containers-base[:<distro>-<version>] in a box's Dockerfile.
BASE_FROM = re.compile(
    r"^\s*FROM\s+(?:localhost/)?agent-containers-base(?::([a-z]+)-(\S+))?(\s|$)",
    re.MULTILINE | re.IGNORECASE,
)
VOLUME_LINE = re.compile(r"^Volume=([^:\s]+):", re.MULTILINE)


def register(commands) -> None:
    parser = commands.add_parser(
        "box",
        help="create, start and stop boxes",
        description=__doc__.split("\n\n", 1)[0],
    )
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    new_parser = actions.add_parser("new", help="create a box from a template (asks)")
    new_parser.add_argument("box_dir", metavar="BOX_DIR")
    new_parser.add_argument(
        "--template",
        default="minimal",
        metavar="NAME",
        help="a folder in templates/ (default: minimal; see: box templates)",
    )
    new_parser.set_defaults(func=new)
    actions.add_parser("templates", help="list the templates").set_defaults(
        func=list_templates
    )
    for name, func, text in (
        ("up", up, "clone, build, start, test the SSH login"),
        ("down", down, "stop and remove its units (volumes and workspace stay)"),
    ):
        p = actions.add_parser(name, help=text)
        p.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
        p.set_defaults(func=func)
    p = actions.add_parser(
        "remove", help="down, then delete its volumes, image and run/ (asks)"
    )
    p.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
    p.add_argument(
        "--yes",
        action="store_true",
        help="do not ask (the host key and the directory stay)",
    )
    p.add_argument(
        "--hostkey",
        action="store_true",
        help="also delete the SSH host key (clients see a new fingerprint)",
    )
    p.set_defaults(func=remove)
    p = actions.add_parser("autostart", help="start the box at login or not")
    p.add_argument("state", choices=("on", "off"))
    p.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
    p.set_defaults(func=set_autostart)


# --- box new ---------------------------------------------------------------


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


def list_templates(_args) -> None:
    for name, description in templates().items():
        info(f"{name:12} {description}")


def new(args) -> None:
    """Copies templates/common/ and the template over it, asks for the
    settings (or takes the defaults without a terminal) and writes .env and
    gitconfig. The template's defaults.env presets values of .env."""
    box = Path(args.box_dir)
    if box.exists():
        raise Fail(f"{box} exists already", 2)
    if not quadlet.UNIT_NAME.fullmatch(box.name):
        raise Fail(f"box name '{box.name}': letters, digits, '.', '_' and '-' only", 2)
    if args.template not in templates():
        raise Fail(
            f"no template '{args.template}' (there are: {', '.join(templates())})", 2
        )
    template = TEMPLATES / args.template
    settings = {"REPO_URL": ""}
    if (template / "defaults.env").is_file():
        settings.update(read_env_file(template / "defaults.env"))
    settings["SANDBOX_HOSTNAME"] = box.name
    gname, gmail = "Coding Agent", "agent@example.invalid"
    if interactive():
        info(f"New box {box} from template {args.template}:")
        settings["SANDBOX_HOSTNAME"] = ask(
            f"Hostname of the sandbox, unique per host [{box.name}]", box.name
        )
        settings["REPO_URL"] = ask(
            "Repository to clone, e.g. git@github.com:me/project.git (empty: none)"
        )
        gname = ask(f"Git name of the coding agent [{gname}]", gname)
        gmail = ask(f"Git email of the coding agent [{gmail}]", gmail)
    host = settings["SANDBOX_HOSTNAME"]
    if not HOSTNAME.fullmatch(host):
        raise Fail(
            f"hostname '{host}': lowercase letters, digits and inner hyphens only", 2
        )

    box.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(TEMPLATES / "common", box)
    shutil.copytree(
        template, box, dirs_exist_ok=True, ignore=shutil.ignore_patterns("defaults.env")
    )
    lines, written = [], set()
    for line in (box / ".env.example").read_text().splitlines(keepends=True):
        key = line.split("=", 1)[0]
        if "=" in line and not line.startswith("#") and key in settings:
            lines.append(f"{key}={settings[key]}\n")
            written.add(key)
        else:
            lines.append(line)
    # Keys a template sets that templates/common/.env.example does not know.
    for key, value in settings.items():
        if key not in written:
            lines.append(f"{key}={value}\n")
    (box / ".env").write_text("".join(lines))
    (box / ".env.example").unlink()
    (box / "gitconfig.example").rename(box / "gitconfig")
    run(["git", "config", "--file", str(box / "gitconfig"), "user.name", gname])
    run(["git", "config", "--file", str(box / "gitconfig"), "user.email", gmail])
    info(f"Created {box} from template {args.template} (SANDBOX_HOSTNAME={host}).")
    info(
        f"Next: add the project's tools to {box}/sandbox/Dockerfile, then: "
        f"{PROG} box up {box}"
    )


# --- the box and its units -------------------------------------------------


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
        for f in (".env", "gitconfig", "sandbox/Dockerfile"):
            if not (self.dir / f).is_file():
                raise Fail(
                    f"{self.dir} has no {f}; create boxes with: {PROG} box new BOX_DIR",
                    2,
                )
        self.name = self.dir.name
        if not quadlet.UNIT_NAME.fullmatch(self.name):
            raise Fail(
                f"box name '{self.name}': letters, digits, '.', '_' and '-' only", 2
            )
        self.run = self.dir / "run"
        self.env_file = self.dir / ".env"
        self.runtime = self.run / "runsc-rootless"
        prefix = f"{quadlet.PREFIX}{self.name}"
        self.image = f"localhost/{prefix}-sandbox"
        self.container = f"{prefix}-sandbox"
        self.unit_dir = quadlet.ROOT / self.name
        self.sandbox_unit = f"{prefix}-sandbox.container"
        self.init_unit = f"{prefix}-init.container"
        self.egress_unit = f"{prefix}-egress.network"
        self.services_unit = f"{prefix}-services.network"
        settings = read_env_file(self.env_file)
        # DEV_HOSTNAME is the former name; boxes created before still use it.
        self.hostname = settings.get(
            "SANDBOX_HOSTNAME", settings.get("DEV_HOSTNAME", "")
        )
        if not HOSTNAME.fullmatch(self.hostname):
            raise Fail(
                f"{self.env_file}: SANDBOX_HOSTNAME='{self.hostname}' is not valid", 2
            )
        self.repo_url = settings.get("REPO_URL", "")
        # Sidecar name -> (its unit file name, its source file in the box).
        self.sidecars = {}
        for name in settings.get("SIDECARS", "").split():
            source = self.dir / "sidecars" / name / f"{name}.container"
            if not source.is_file():
                raise Fail(f"no sidecars/{name}/{name}.container in {self.dir}", 2)
            self.sidecars[name] = (f"{prefix}-{name}.container", source)
        self.run.mkdir(exist_ok=True)

    def sidecar_services(self) -> list:
        return [quadlet.service(unit) for unit, _ in self.sidecars.values()]

    def services(self) -> list:
        """Sidecars first, then the sandbox; systemd orders them anyway. Not
        the init container: the sandbox pulls it in (Wants=), and a failed
        init must not make
        the start fail."""
        return [*self.sidecar_services(), quadlet.service(self.sandbox_unit)]

    def units(self, on: bool) -> dict:
        values = {
            "BOX_NAME": self.name,
            "BOX_DIR": str(self.dir),
            "SANDBOX_HOSTNAME": self.hostname,
            "RUNTIME": str(self.runtime),
            "EGRESS_NETWORK": self.egress_unit,
            "SERVICES_NETWORK": self.services_unit,
            "SIDECAR_SERVICES": " ".join(self.sidecar_services()),
            "INIT_SERVICE": quadlet.service(self.init_unit),
        }
        units = {
            self.egress_unit: quadlet.render(PLATFORM / "egress.network", values),
            self.services_unit: quadlet.render(PLATFORM / "services.network", values),
            self.sandbox_unit: quadlet.render(
                PLATFORM / "sandbox.container", values, on
            ),
            self.init_unit: quadlet.render(PLATFORM / "init.container", values),
        }
        for unit, source in self.sidecars.values():
            units[unit] = quadlet.render(source, values)
        return units


def install_runsc() -> None:
    if (BIN / "runsc").exists():
        return
    BIN.mkdir(exist_ok=True)
    info(f"Downloading gVisor into {BIN}")
    for f in ("gvisor.tar.zstd", "gvisor.tar.zstd.sha512"):
        run(["curl", "-fsSLO", f"{GVISOR_URL}/{f}"], cwd=BIN)
    run(["sha512sum", "-c", "gvisor.tar.zstd.sha512"], cwd=BIN)
    # runsc looks for gvisor-bin/ next to itself, so unpack both here.
    run(["tar", "--zstd", "-xf", "gvisor.tar.zstd"], cwd=BIN)
    for f in ("gvisor.tar.zstd", "gvisor.tar.zstd.sha512"):
        (BIN / f).unlink()


def write_runtime_wrapper(box: Box) -> None:
    # Rootless, runsc cannot create cgroups: without --ignore-cgroups the
    # start fails ("systemd error: Access denied"). Limits for the sandbox would
    # have to come from systemd outside gVisor; see docs/README.md.
    box.runtime.write_text(f'#!/bin/sh\nexec "{BIN}/runsc" --ignore-cgroups "$@"\n')
    box.runtime.chmod(0o755)


def clone_workspace(box: Box) -> None:
    """Clones REPO_URL once into workspace/<name>, with the host's
    ssh-agent, before the coding agent ever had access. Never runs git
    there again: from then on the clone is the coding agent's, and the host
    executes nothing from it."""
    (box.dir / "workspace").mkdir(exist_ok=True)
    if not box.repo_url:
        return
    name = box.repo_url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
    target = box.dir / "workspace" / name
    if (target / ".git").is_dir():
        return
    info(f"Cloning {box.repo_url} into workspace/{name}")
    run(["git", "clone", box.repo_url, str(target)])


def build_images(box: Box) -> None:
    """The base the box's FROM line names, then the box's image on top of
    it. The tag <distro>-<version> names the folder in platform/base/ and
    the release passed as VERSION. Podman's cache makes an unchanged build
    cheap."""
    dockerfile = box.dir / "sandbox" / "Dockerfile"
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
        tag = f"localhost/agent-containers-base:{distro}-{version}"
        arguments = config.base_build_args(distro, version)
        arguments["VERSION"] = version
        build_image(tag, BASES, BASES / distro / "Dockerfile", arguments)
    build_image(box.image, box.dir / "sandbox", build_args=config.sandbox_build_args())


def pull_sidecar_images(box: Box) -> None:
    """Pulls missing sidecar images before the units start: a pull inside a
    unit counts against systemd's start timeout and shows no progress."""
    for _, source in box.sidecars.values():
        for image in IMAGE_LINE.findall(source.read_text()):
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


def check_init(box: Box) -> None:
    """The init container prepares the home; the sandbox starts even when it
    fails,
    so say so here."""
    service = quadlet.service(box.init_unit)
    result = quadlet.result_of(service)
    if result == "success":
        ok("home prepared (init container)")
    else:
        warn(
            f"the init container did not succeed ({result}); the sandbox runs anyway. "
            f"Details: journalctl --user -u {service}"
        )


def check_runtime(box: Box) -> None:
    runtime = run(
        ["podman", "inspect", box.container, "--format", "{{.OCIRuntime}}"],
        env=host_env(),
        capture=True,
    ).strip()
    if runtime != str(box.runtime):
        raise Fail(f"the sandbox runs on '{runtime}', not on gVisor ({box.runtime})")
    ok("sandbox runs on gVisor (runsc)")


def check_keep_id(box: Box) -> None:
    """podman inspect reports UsernsMode "private" even with keep-id; check
    the effect: the host-owned workspace must belong to uid 1000 inside."""
    owner = run(
        ["podman", "exec", box.container, "stat", "-c", "%u", "/workspace"],
        env=host_env(),
        capture=True,
        check=False,
    ).strip()
    if owner != "1000":
        raise Fail(
            f"keep-id not in effect (/workspace owned by uid '{owner}', not 1000)"
        )
    ok("keep-id in effect (workspace belongs to the container user)")


def test_login(box: Box) -> None:
    """Logs in through the jump host, the way an SSH client does with
    ProxyJump. The test always connects locally; clients on other machines
    use this host's name or address instead."""
    published = jump_host.published_port()
    if not published:
        raise Fail(f"jump host not running ({PROG} jump up)")
    jbind, jport, jhost = local_endpoint(published)
    name = box.hostname
    opts = client_options(box.run / "known_hosts")
    proxy = shlex.join(["ssh", *opts, "-W", "%h:%p", "-p", jport, f"jump@{jhost}"])
    info(f"Testing: ssh -J jump@{jhost}:{jport} {BOX_USER}@{name}")
    for _ in range(20):
        if (
            subprocess.run(
                [
                    "ssh",
                    "-n",
                    *opts,
                    "-o",
                    f"ProxyCommand={proxy}",
                    f"{BOX_USER}@{name}",
                    "dmesg | head -1; hostname",
                ],
                check=False,
            ).returncode
            == 0
        ):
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


# --- box up / down / autostart ---------------------------------------------


def up(args) -> None:
    quadlet.check_systemd()
    box = Box(args.box_dir)
    install_runsc()
    write_runtime_wrapper(box)
    write_authorized_keys(box.run / "authorized_keys")
    clone_workspace(box)
    build_images(box)
    pull_sidecar_images(box)
    check_ssh_access()
    on = autostart.enabled_in(box.env_file)
    quadlet.install(box.unit_dir, box.units(on))
    quadlet.restart(box.services())
    check_init(box)
    check_runtime(box)
    check_keep_id(box)
    test_login(box)
    report_autostart(box, on)


def stop(box: Box) -> None:
    """Stops the box and removes its units and networks."""
    # The network units too: they stay "active (exited)" otherwise.
    quadlet.stop(
        box.services()
        + [
            quadlet.service(u)
            for u in (box.init_unit, box.egress_unit, box.services_unit)
        ]
    )
    quadlet.uninstall(box.unit_dir)
    for network in (
        f"agent-containers-{box.name}-egress",
        f"agent-containers-{box.name}-services",
    ):
        succeeds(["podman", "network", "rm", network], env=host_env())


def down(args) -> None:
    box = Box(args.box_dir)
    stop(box)
    info(f"Box {box.name} stopped; its units are removed (volumes and workspace stay).")


def hostkey_volume(box: Box) -> str:
    return f"{quadlet.PREFIX}{box.name}-hostkeys"


def volumes(box: Box) -> list:
    """The box's named volumes except the host key: home and those its
    sidecars name (Volume=<name>:… without a path). Taken from the units,
    never from a name pattern: agent-containers-rlsp-* would also match the
    box rlsp-tuxedo."""
    names = [f"{quadlet.PREFIX}{box.name}-home"]
    for unit, text in box.units(False).items():
        if unit.endswith(".container"):
            for source in VOLUME_LINE.findall(text):
                if "/" not in source and source not in names + [hostkey_volume(box)]:
                    names.append(source)
    return names


def remove(args) -> None:
    box = Box(args.box_dir)
    # All questions first, so nothing is half done when one is declined.
    delete_key = args.hostkey
    if not args.yes:
        if not interactive():
            raise Fail("box remove deletes data; run it in a terminal or pass --yes", 2)
        if not confirm(
            f"Remove box {box.name}: containers, home (Orca's worktrees, "
            "dotfiles, logins), sidecar volumes and image?"
        ):
            info("Nothing removed.")
            return
        # The host key is the box's identity for SSH clients; keeping it lets
        # the box come back with a fresh home and the same fingerprint.
        if not delete_key:
            delete_key = confirm(
                "Also delete its SSH host key? Clients will see a new fingerprint."
            )
    stop(box)
    for volume in volumes(box):
        succeeds(["podman", "volume", "rm", volume], env=host_env())
    if delete_key:
        succeeds(["podman", "volume", "rm", hostkey_volume(box)], env=host_env())
    succeeds(["podman", "rmi", box.image], env=host_env())
    shutil.rmtree(box.run, ignore_errors=True)
    ok(
        f"box {box.name} removed: units, containers, home and sidecar volumes, "
        "image, run/" + ("; host key deleted" if delete_key else "; host key kept")
    )
    # The directory holds the coding agent's clone, which may have work that
    # was never pushed; the host does not run git there to find out.
    if interactive() and confirm(
        f"Also delete {box.dir} (.env, gitconfig, sandbox/, sidecars/, "
        "workspace/ with the coding agent's clone)?"
    ):
        try:
            shutil.rmtree(box.dir)
        except OSError as e:
            # Files root created in the container belong to a subuid.
            raise Fail(
                f"could not delete everything in {box.dir} ({e}); "
                f"the rest: podman unshare rm -rf {box.dir}"
            ) from e
        ok(f"deleted {box.dir}")
        if not delete_key:
            info(
                f"The host key stays in the volume {hostkey_volume(box)}: a new box "
                f"named {box.name} takes it over; to delete it: "
                f"podman volume rm {hostkey_volume(box)}"
            )
    else:
        info(f"{box.dir} stays; {PROG} box up {box.dir} starts the box again.")


def set_autostart(args) -> None:
    quadlet.check_systemd()
    box = Box(args.box_dir)
    if not (box.unit_dir / box.sandbox_unit).is_file():
        raise Fail(f"box {box.name} has no units yet; run: {PROG} box up {box.dir}")
    on = args.state == "on"
    # A unit change takes effect without a restart: daemon-reload only
    # rewires what starts at login.
    quadlet.install(box.unit_dir, box.units(on))
    autostart.record(box.env_file, on, f"{PROG} box autostart")
    report_autostart(box, on)
