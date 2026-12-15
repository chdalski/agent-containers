"""agent-containers box new."""

import shutil
from pathlib import Path

from ...common import (
    PROG,
    Fail,
    ask,
    info,
    interactive,
    run,
)
from . import _identity, _repos, _settings
from ._box import (
    TEMPLATES,
    check_dir,
    check_hostname,
    check_hostname_form,
    check_name,
    check_name_free,
    default_hostname,
    templates,
)

DEFAULTS = "defaults.toml"


def new(args) -> None:
    """Copies templates/box/common/ and the template over it, asks for the
    settings (or takes the defaults without a terminal) and writes box.toml
    and gitconfig. The template's defaults.toml presets values of box.toml."""
    box = Path(args.box_dir)
    if box.exists():
        raise Fail(f"{box} exists already", 2)
    check_dir(box.absolute())
    if args.template not in templates():
        raise Fail(
            f"no template '{args.template}' (there are: {', '.join(templates())})", 2
        )
    template = TEMPLATES / args.template
    settings = {"name": box.name}
    if (template / DEFAULTS).is_file():
        settings.update(_settings.read_defaults(template / DEFAULTS))
    gname, gmail = "Coding Agent", "agent@example.invalid"
    urls = []
    if interactive():
        info(f"New box {box} from template {args.template}:")
        settings["name"] = ask(f"Box name, unique per host [{box.name}]", box.name)
    check_name(settings["name"])
    check_name_free(settings["name"], box.absolute())
    settings["hostname"] = default_hostname(settings["name"])
    if interactive():
        settings["hostname"] = ask(
            f"Hostname of the sandbox, unique per host [{settings['hostname']}]",
            settings["hostname"],
        )
        url = ask(
            "Repository to clone, e.g. https://github.com/me/project.git (empty: none)"
        )
        if url:
            _repos.parse_url(url)
            urls.append(url)
        gname = ask(f"Git name of the coding agent [{gname}]", gname)
        gmail = ask(f"Git email of the coding agent [{gmail}]", gmail)
    host = settings["hostname"]
    check_hostname_form(host, "")
    check_hostname(settings["name"], host)

    box.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(TEMPLATES / "common", box)
    shutil.copytree(
        template, box, dirs_exist_ok=True, ignore=shutil.ignore_patterns(DEFAULTS)
    )
    _settings.write(box, settings)
    (box / f"{_settings.FILE}.example").unlink()
    box_id = _identity.new_id()
    _identity.write(box, box_id)
    _identity.save(box_id, box.absolute(), settings["name"])
    _repos.write(box, urls)
    (box / f"{_repos.FILE}.example").unlink()
    (box / "gitconfig.example").rename(box / "gitconfig")
    run(["git", "config", "--file", str(box / "gitconfig"), "user.name", gname])
    run(["git", "config", "--file", str(box / "gitconfig"), "user.email", gmail])
    info(
        f"Created {box} from template {args.template} "
        f"(name {settings['name']}, hostname {host})."
    )
    info(
        f"Next: add the project's tools to {box}/sandbox/Dockerfile, then: "
        f"{PROG} box up {box}"
    )
