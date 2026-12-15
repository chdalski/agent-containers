"""agent-containers box repo add|list: the repositories of a box.

add writes a [[repos]] entry into repos.toml; the next box up clones it
(init-workspace) and checks its token or key. list compares repos.toml
with the repos volume. Neither deletes anything: the CLI cannot see work
that was never pushed, as the host runs no git on the repositories. A
directory that is no longer in repos.toml stays in the volume until it is
removed in the box.
"""

import subprocess

from ...common import PROG, host_env, info
from . import _repos
from ._box import REPOS, Box, repos_volume

WAYS = {
    "ssh": "SSH proxy, key",
    "proxy": "egress proxy, token",
    "direct": "direct, no token",
}


def cloned_names(box: Box) -> set | None:
    """The directories in the repos volume: an empty set without the
    volume, None if they cannot be read. Read through podman unshare (the
    volume's files belong to the box's user namespace), by name only."""
    if box.id is None:
        return set()  # never up: no volume yet
    volume = repos_volume(box)
    mountpoint = subprocess.run(
        ["podman", "volume", "inspect", volume, "--format", "{{.Mountpoint}}"],
        env=host_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    if mountpoint.returncode != 0:
        return set()
    listed = subprocess.run(
        ["podman", "unshare", "ls", "-A", mountpoint.stdout.strip()],
        env=host_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    if listed.returncode != 0:
        return None
    return set(listed.stdout.split())


def _secret(repos: _repos.Repos, repo: _repos.Repo) -> str:
    """The Secret Service entry its way needs, or empty."""
    way = repos.way(repo)
    if way == "direct":
        return ""
    kind = "SSH key" if way == "ssh" else "token"
    name = repo.secret or repos.hosts[repo.host].secret
    return f"{kind} for {repo.host}" + (f" (secret {name})" if name else "")


def add(args) -> None:
    box = Box(args.box_dir)
    box.migrate()
    entry = {"url": args.url}
    if args.name:
        entry["name"] = args.name
    if args.secret:
        entry["secret"] = args.secret
    repo = _repos.add(box.dir, entry)
    repos = _repos.Repos.load(box.dir, box.name)
    info(f"Added {repo.url} to {box.dir}/{_repos.FILE}: {REPOS}/{repo.name}")
    info(f"  way      {WAYS[repos.way(repo)]}")
    secret = _secret(repos, repo)
    if secret:
        info(f"  needs    a Secret Service entry: {secret} (box up checks it)")
    info(f"Clone it: {PROG} box up {box.dir}")


def list_repos(args) -> None:
    box = Box(args.box_dir)
    cloned = cloned_names(box)
    configured = {r.name for r in box.repos.repos}
    extra_dirs = sorted((cloned or set()) - configured)
    width = max((len(n) for n in [*configured, *extra_dirs]), default=0) + 2
    info(f"box {box.name}  {box.dir}/{_repos.FILE}  ({REPOS})")
    if not box.repos.repos:
        info("  no repositories")
    for repo in box.repos.repos:
        if cloned is None:
            state = "unknown"
        elif repo.name in cloned:
            state = "cloned"
        else:
            state = "not cloned yet"
        extra = f"  secret {repo.secret}" if repo.secret else ""
        way = box.repos.way(repo)
        info(f"  {repo.name:<{width}}{state:<16}{way:<8}{repo.url}{extra}")
    for name in extra_dirs:
        info(f"  {name:<{width}}not in repos.toml")
    if cloned is None:
        info(f"  (could not read the volume {repos_volume(box)})")
    elif extra_dirs:
        info(
            "Directories not in repos.toml stay in the volume; remove them in the "
            "box once nothing in them is needed (the CLI deletes no repository)."
        )
    if box.repos.repos and cloned is not None and configured - cloned:
        info(f"Clone the missing ones: {PROG} box up {box.dir}")
