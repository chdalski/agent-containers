"""agent-containers box new."""

import shutil
from pathlib import Path

from ... import quadlet
from ...common import (
    PROG,
    Fail,
    ask,
    info,
    interactive,
    read_env_file,
    run,
)
from ._box import (
    HOSTNAME,
    TEMPLATES,
    templates,
)


def new(args) -> None:
    """Copies templates/box/common/ and the template over it, asks for the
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
    # Keys a template sets that templates/box/common/.env.example does not know.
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
