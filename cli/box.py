"""agent-containers box: a dev container (gVisor) and its sidecars (crun),
with rootless Podman.

  box new BOX_DIR      create a box from template/box/, asking for its settings
  box up [BOX_DIR]     clone, build, start, test the SSH login
  box down [BOX_DIR]   stop and remove (volumes and workspace stay)
  box autostart on|off [BOX_DIR]
                       start the box at login (podman-restart.service) or not

BOX_DIR defaults to the current directory. A box is a directory outside
this repository:
  Dockerfile   the dev image: FROM agent-containers-base + project tools
  .env         DEV_HOSTNAME, REPO_URL, SIDECARS, AUTOSTART
               (see template/box/.env.example)
  gitconfig    the coding agent's Git identity, mounted as /etc/gitconfig
  sidecars/    one folder per sidecar, chosen by SIDECARS
  workspace/   the coding agent's clone (created here)
  run/         generated files (created here)
Its directory name is the box name: Compose projects, volumes and networks
are named after it, so boxes do not collide.

Two Compose projects per box, because Podman ignores a per-container
runtime and starts every container of a service with that service's
default runtime:
  sidecars  through a Podman service with the normal runtime (crun)
  dev       through a Podman service whose default runtime is runsc
Both services are private to the box (run/*.sock).
"""

import json
import platform
import re
import shlex
import shutil
import subprocess
import time
from contextlib import ExitStack
from pathlib import Path

from . import autostart
from . import jump as jump_host
from .common import (
    PROG,
    REPO_DIR,
    Fail,
    ask,
    host_env,
    info,
    interactive,
    ok,
    read_env_file,
    run,
    succeeds,
)
from .podman import compose, podman_service
from .ssh import client_options, local_endpoint, write_authorized_keys

BIN = REPO_DIR / "bin"
GVISOR_URL = (
    "https://storage.googleapis.com/gvisor/releases/release/latest/"
    + platform.machine()
)
# The hostname is also the name on the ssh-access network and in ssh_config.
HOSTNAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?")


def register(commands) -> None:
    parser = commands.add_parser(
        "box",
        help="create, start and stop boxes",
        description=__doc__.split("\n\n", 1)[0],
    )
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    new_parser = actions.add_parser(
        "new", help="create a box from template/box/ (asks)"
    )
    new_parser.add_argument("box_dir", metavar="BOX_DIR")
    new_parser.set_defaults(func=new)
    for name, func, text in (
        ("up", up, "clone, build, start, test the SSH login"),
        ("down", down, "stop and remove (volumes and workspace stay)"),
    ):
        p = actions.add_parser(name, help=text)
        p.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
        p.set_defaults(func=func)
    p = actions.add_parser(
        "autostart", help="start the box at login (podman-restart.service) or not"
    )
    p.add_argument("state", choices=("on", "off"))
    p.add_argument("box_dir", metavar="BOX_DIR", nargs="?", default=".")
    p.set_defaults(func=set_autostart)


# --- box new ---------------------------------------------------------------


def new(args) -> None:
    """Copies template/box/, asks for the settings (or takes the defaults
    without a terminal) and writes .env and gitconfig."""
    box = Path(args.box_dir)
    if box.exists():
        raise Fail(f"{box} exists already", 2)
    host, repo = box.name, ""
    gname, gmail = "Coding Agent", "agent@example.invalid"
    if interactive():
        info(f"New box {box}:")
        host = ask(f"Hostname of the dev container, unique per host [{host}]", host)
        repo = ask(
            "Repository to clone, e.g. git@github.com:me/project.git (empty: none)"
        )
        gname = ask(f"Git name of the coding agent [{gname}]", gname)
        gmail = ask(f"Git email of the coding agent [{gmail}]", gmail)
    if not HOSTNAME.fullmatch(host):
        raise Fail(
            f"hostname '{host}': lowercase letters, digits and inner hyphens only", 2
        )

    box.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(REPO_DIR / "template" / "box", box)
    settings = {"DEV_HOSTNAME": host, "REPO_URL": repo}
    lines = []
    for line in (box / ".env.example").read_text().splitlines(keepends=True):
        key = line.split("=", 1)[0]
        lines.append(
            f"{key}={settings[key]}\n" if "=" in line and key in settings else line
        )
    (box / ".env").write_text("".join(lines))
    (box / ".env.example").unlink()
    (box / "gitconfig.example").rename(box / "gitconfig")
    run(["git", "config", "--file", str(box / "gitconfig"), "user.name", gname])
    run(["git", "config", "--file", str(box / "gitconfig"), "user.email", gmail])
    info(f"Created {box} (DEV_HOSTNAME={host}).")
    info(
        f"Next: add the project's tools to {box}/Dockerfile, then: {PROG} box up {box}"
    )


# --- box up / down ---------------------------------------------------------


class Box:
    """Paths, names and settings of one box directory."""

    def __init__(self, box_dir: str):
        self.dir = Path(box_dir).absolute()
        if not self.dir.is_dir():
            raise Fail(f"{box_dir} is not a directory", 2)
        for f in (".env", "gitconfig", "Dockerfile"):
            if not (self.dir / f).is_file():
                raise Fail(
                    f"{self.dir} has no {f}; create boxes with: {PROG} box new BOX_DIR",
                    2,
                )
        self.name = self.dir.name
        self.run = self.dir / "run"
        self.env_file = self.dir / ".env"
        self.dev_project = f"{self.name}-dev"
        self.sidecar_project = f"{self.name}-sidecars"
        self.net_egress = f"{self.name}-egress"
        self.net_services = f"{self.name}-services"
        self.containers_conf = self.run / "containers.conf"
        self.runtime = self.run / "runsc-rootless"
        self.dev_container = f"{self.dev_project}-dev-1"
        self.dev_sock = self.run / "podman-dev.sock"
        self.sidecar_sock = self.run / "podman-sidecars.sock"
        settings = read_env_file(self.env_file)
        self.sidecars = settings.get("SIDECARS", "").split()
        self.repo_url = settings.get("REPO_URL", "")
        self.run.mkdir(exist_ok=True)

    # Read by the compose files.
    def compose_env(self) -> dict:
        return {"BOX_DIR": str(self.dir), "BOX_NAME": self.name}

    def dev(self, args: list, **kwargs):
        return compose(
            self.dev_sock,
            self.dev_project,
            REPO_DIR / "platform" / "dev" / "compose.yaml",
            self.env_file,
            args,
            env=self.compose_env(),
            **kwargs,
        )

    def sidecars_compose(self, args: list):
        return compose(
            self.sidecar_sock,
            self.sidecar_project,
            self.run / "sidecars.compose.yaml",
            self.env_file,
            args,
            env=self.compose_env(),
        )

    def dev_podman(self, args: list, **kwargs):
        return run(
            ["podman", *args],
            env=host_env(CONTAINERS_CONF_OVERRIDE=str(self.containers_conf)),
            **kwargs,
        )

    def containers(self) -> list:
        """dev and the sidecars, as far as they exist."""
        return autostart.project_containers(
            self.dev_project
        ) + autostart.project_containers(self.sidecar_project)

    def services(self) -> ExitStack:
        """Both private Podman services; they stop when the block ends."""
        stack = ExitStack()
        stack.enter_context(podman_service(self.sidecar_sock))
        stack.enter_context(podman_service(self.dev_sock, self.containers_conf))
        return stack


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


def write_runtime_config(box: Box) -> None:
    # Rootless, runsc cannot create cgroups: without --ignore-cgroups the
    # start fails ("systemd error: Access denied"). Limits for dev would
    # have to come from outside (systemd-run); see docs/README.md.
    box.runtime.write_text(f'#!/bin/sh\nexec "{BIN}/runsc" --ignore-cgroups "$@"\n')
    box.runtime.chmod(0o755)
    # The wrapper is the default runtime of the dev service: Podman ignores
    # the `runtime:` key that Compose sends and silently falls back to crun.
    # As a path, not as a name: a container stores its runtime as given, and
    # a later plain `podman start` (podman-restart.service at login) knows no
    # name that only this file defines.
    # The name runsc stays defined for containers created before, which
    # stored it: without it the service cannot stop and replace them.
    box.containers_conf.write_text(
        f'[engine]\nruntime = "{box.runtime}"\n\n'
        f'[engine.runtimes]\nrunsc = ["{box.runtime}"]\n'
    )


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
    """The platform image, then the box's image on top of it. With podman
    build, not Compose: docker compose builds in its own BuildKit
    container, which cannot see Podman's local agent-containers-base.
    Podman's cache makes an unchanged build cheap."""
    run(
        [
            "podman",
            "build",
            "-q",
            "-t",
            "agent-containers-base",
            str(REPO_DIR / "platform" / "base"),
        ],
        env=host_env(),
        quiet=True,
    )
    run(
        ["podman", "build", "-q", "-t", box.dev_project, str(box.dir)],
        env=host_env(),
        quiet=True,
    )
    ok(f"images agent-containers-base and {box.dev_project} built")


def create_networks(box: Box) -> None:
    """The command owns the networks: Compose only creates a network some
    service of the project uses, and without sidecars no one uses
    services."""
    if not succeeds(["podman", "network", "exists", "ssh-access"]):
        raise Fail(
            f"network ssh-access missing; start the jump host first ({PROG} jump up)"
        )
    if not succeeds(["podman", "network", "exists", box.net_egress]):
        run(["podman", "network", "create", box.net_egress], quiet=True)
    if not succeeds(["podman", "network", "exists", box.net_services]):
        run(["podman", "network", "create", "--internal", box.net_services], quiet=True)


def remove_networks(box: Box) -> None:
    succeeds(["podman", "network", "rm", box.net_egress, box.net_services])


def write_sidecars_compose(box: Box) -> None:
    """One folder per sidecar in the box. Loaded through `include`, not one
    -f per file: with several -f files Compose resolves every relative path
    against the first file's folder, while an included file keeps its own."""
    lines = ["# Generated by agent-containers from SIDECARS in .env.", "include:"]
    for name in box.sidecars:
        f = box.dir / "sidecars" / name / "compose.yaml"
        if not f.is_file():
            raise Fail(f"no sidecars/{name}/compose.yaml in {box.dir}", 2)
        lines.append(f"  - {f}")
    (box.run / "sidecars.compose.yaml").write_text("\n".join(lines) + "\n")


def check_runtime(box: Box) -> None:
    runtime = box.dev_podman(
        ["inspect", box.dev_container, "--format", "{{.OCIRuntime}}"],
        capture=True,
    ).strip()
    if runtime != str(box.runtime):
        raise Fail(f"dev runs on '{runtime}', not on gVisor ({box.runtime})")
    ok("dev runs on gVisor (runsc)")


def check_keep_id(box: Box) -> None:
    """podman inspect reports UsernsMode "private" even with keep-id; check
    the effect: the host-owned workspace must belong to uid 1000 inside."""
    owner = box.dev_podman(
        ["exec", box.dev_container, "stat", "-c", "%u", "/workspace"],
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
    published = subprocess.run(
        ["podman", "port", jump_host.CONTAINER, "22"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    if published.returncode != 0 or not published.stdout.strip():
        raise Fail(f"jump host not running ({PROG} jump up)")
    jbind, jport, jhost = local_endpoint(published.stdout)
    name = json.loads(box.dev(["config", "--format", "json"], capture=True))[
        "services"
    ]["dev"]["hostname"]
    opts = client_options(box.run / "known_hosts")
    proxy = shlex.join(["ssh", *opts, "-W", "%h:%p", "-p", jport, f"jump@{jhost}"])
    info(f"Testing: ssh -J jump@{jhost}:{jport} ubuntu@{name}")
    for _ in range(20):
        if (
            subprocess.run(
                [
                    "ssh",
                    "-n",
                    *opts,
                    "-o",
                    f"ProxyCommand={proxy}",
                    f"ubuntu@{name}",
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
                f"    ssh_config: HostName {name}, User ubuntu, ProxyJump to the jump host on port {jport}"
            )
            if jbind == "0.0.0.0":
                info(
                    "    the jump host listens on 0.0.0.0: other machines reach it under this host's name"
                )
            return
        time.sleep(1)
    raise Fail("SSH login through the jump host failed")


def up(args) -> None:
    box = Box(args.box_dir)
    install_runsc()
    write_runtime_config(box)
    write_authorized_keys(box.run / "authorized_keys")
    write_sidecars_compose(box)
    clone_workspace(box)
    build_images(box)
    with box.services():
        create_networks(box)
        if box.sidecars:
            box.sidecars_compose(["up", "-d", "--wait", "--remove-orphans"])
        box.dev(["up", "-d", "--force-recreate"])
        check_runtime(box)
        check_keep_id(box)
        test_login(box)
    apply_autostart(box, autostart.enabled_in(box.env_file))


def down(args) -> None:
    box = Box(args.box_dir)
    write_runtime_config(box)
    write_sidecars_compose(box)
    with box.services():
        box.dev(["down"])
        if box.sidecars:
            box.sidecars_compose(["down", "--remove-orphans"])
        remove_networks(box)


# --- box autostart ---------------------------------------------------------


def check_autostart(box: Box) -> None:
    """What podman-restart.service needs to start dev under gVisor with a
    plain `podman start`."""
    info_ = autostart.inspect(box.dev_container)
    if not info_:
        raise Fail(f"box {box.name} has no dev container; run: {PROG} box up {box.dir}")
    runtime = info_.get("OCIRuntime", "")
    if runtime != str(box.runtime):
        raise Fail(
            f"dev was created with the runtime '{runtime}', which a plain podman "
            f"start cannot find; recreate it once: {PROG} box up {box.dir}"
        )
    if not (box.runtime.is_file() and (BIN / "runsc").is_file()):
        raise Fail(
            f"{box.runtime} or {BIN}/runsc missing; run: {PROG} box up {box.dir}"
        )
    autostart.check_systemd()


def apply_autostart(box: Box, on: bool) -> None:
    """Sets the restart policy of all containers of the box; with on, also
    enables podman-restart.service and warns if the jump host stays off."""
    if on:
        check_autostart(box)
    autostart.set_policy(box.containers(), on)
    if not on:
        info(f"Autostart of box {box.name}: off ({PROG} box autostart on {box.dir})")
        return
    autostart.enable_service()
    ok(f"box {box.name} starts at login ({autostart.POLICY[True]})")
    autostart.warn_without_jump(jump_host.CONTAINER, f"{PROG} jump autostart on")


def set_autostart(args) -> None:
    box = Box(args.box_dir)
    on = args.state == "on"
    apply_autostart(box, on)
    autostart.record(box.env_file, on, f"{PROG} box autostart")
