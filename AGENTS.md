# AGENTS.md

This file guides coding agents (Claude Code, Codex and others that read
`AGENTS.md`) when they work in this repository.

## Project

Sandboxed dev environments for coding agents. Each box is a sandbox (a
container under gVisor, `runsc`) plus sidecar containers (crun): a
gateway, optionally an egress proxy that holds the GitHub/GitLab tokens
and API keys, and an SSH proxy that holds the SSH keys, and test services. Rootless Podman runs them as systemd units (Quadlet).
Clients such as Orca reach the sandbox over SSH through a per-host jump
host. This repository holds the platform (used directly, never copied)
and the templates for new boxes; boxes live outside it.

## Read first

| Before you | Read |
|---|---|
| do anything | `docs/concepts.md` (the parts and their names) |
| change how something works | `docs/architecture.md`, then `docs/findings.md` (what was tested; check it before trying an alternative) |
| touch the sandbox, networks, SSH, secrets or images | `docs/security.md` |
| add or change a command, file or setting | `docs/reference.md` |
| change the base image, templates or sidecars | `docs/boxes.md`, `platform/README.md` (the base contract) |
| use or debug a box | `docs/usage.md` |

Terms are defined in `docs/glossary.md`; use them as written there.

## Development

```sh
mise run lint     # ruff check + format check, shellcheck, via hk
mise run fix      # apply ruff fixes and formatting
mise run test     # tests/ (pytest), without containers
mise run conformance  # conformance/: a gVisor release with real containers
hk install --mise # once per clone: pre-push hook (or --global once per machine)
```

Development tools come from `mise.toml` (ruff, shellcheck, hk, pytest,
pinned); using the CLI needs none of them, only Python 3.11+. ruff
settings are in `ruff.toml`; the checks and the pre-push hook in `hk.pkl`
(its schema URL is pinned to the hk version in `mise.toml`: bump both
together). Run `mise run fix` before committing Python changes and `mise
run lint` after shell changes, or the push is refused.

`tests/` covers what the CLI renders and reads (`repos.toml`,
`gateway.toml`, the Caddyfile, the nftables rules, units, `config.toml`,
health output, box names, autostart), without containers and outside the
user's files (`tmp_path`). `conftest.py` stubs the subnet discovery, so
tests never ask Podman. Add a test with every change to that logic; a
rendering mistake otherwise shows only in a real box. `up`, `down`,
`remove` and `doctor` have no tests: verify them by running
`./agent-containers box up <box>` and reading its `OK:`/`ERROR:` lines. A
throwaway box comes from `./agent-containers box new` (defaults without a
terminal); remove it with `./agent-containers box remove --yes <box>` and
`rm -rf <box>`; `--hostkey --repos` deletes its other volumes too.

`conformance/` is the acceptance test of a gVisor release: what the
boxes need from gVisor and rootless Podman, with real containers
(`mise run conformance`, the pinned release; `-- --release candidate`
the candidate of `platform/gvisor.toml`, also as a whole throwaway box
through the jump host; `-- --release <release>` any release, `-- --runsc
<path>` an own build, both without the box). Its `test_upstream.py`
holds what we work around (xfail); an XPASS means a release fixed it:
update `docs/findings.md`, then drop the workaround. A new requirement on
gVisor or Podman gets a test there. It needs the base image (`box up`
builds it) and the internet; it writes one unit into
`~/.config/containers/systemd/` and removes it.

`testenv/gitlab/` is a self-managed GitLab CE for tests (rootless
Quadlet, https on 8443 with a CA of its own, SSH on 2224):
`testenv/gitlab/testenv-gitlab up` (also `host add`), `seed`, `box <box>`
(keys, a token and `repos.toml` entries for a box); see its `README.md`.

`experiments/` tests the substrate (gVisor, Podman, networking), not this
code; the results are the evidence in `docs/findings.md`. Run them again
after an update of gVisor or Podman. Most need a box that was started once;
`quadlet.sh` writes throwaway `acq-*` units into
`~/.config/containers/systemd/`.

A new setting of a box: add it to `KEYS` and the defaults in
`cli/commands/box/_settings.py`, read it in `Box.__init__`
(`cli/commands/box/_box.py`), hand it to the units as a `${…}` value in
`Box.units()`, document it in `docs/reference.md` and
`templates/box/common/box.toml.example`, and extend the `make_box` fixture in
`tests/conftest.py` for its test.

## Layout

- `agent-containers` — the command line; Python 3.11+, standard library
  only, so it runs from the clone without installing anything
- `cli/` — the command line, laid out like its commands: every command is a
  package `cli/commands/<command>/` whose `__init__.py` registers it; in it,
  a module without a leading underscore is a subcommand
  (`commands/box/up.py` is `box up`), one with an underscore is internal
  code (`commands/box/_box.py`, `commands/doctor/_host.py`). A command
  without subcommands (`doctor`) has only `_` modules. Helpers used by
  several commands directly in `cli/`: `quadlet.py` (render, install, start
  units), `config.py` (the host configuration), `autostart.py`,
  `common.py`, `ssh.py`
- `platform/` — used directly by every box, never copied:
  - `gvisor.toml` — the gVisor releases (channels `pinned` and an optional
    `candidate`, which a box picks with `gvisor` in `box.toml`) and their
    SHA-512 per architecture (`cli/commands/box/_gvisor.py`); a new release
    is a candidate first, and becomes the pinned one after passing
    `mise run conformance -- --release candidate`, with the "Tested with"
    line in `docs/findings.md`
  - `base/` — `common/` files and one folder per base distribution (`ubuntu/`)
  - `box/` — unit templates of a box (sandbox, init containers, networks)
  - `jump/` — jump host image and units (crun)
  - `gateway/` — the gateway of every box (Alpine, nftables;
    `cli/commands/box/_gateway.py`)
  - `sidecars/egress-proxy/` — the egress proxy (Caddy;
    `cli/commands/box/_egress.py`)
  - `sidecars/ssh-proxy/` — the SSH proxy (Alpine, sshd;
    `cli/commands/box/_ssh_proxy.py`)
  - `host/` — what runs on the host: the Podman secret driver for the
    Secret Service
- `templates/box/` — copied once by `box new`, then owned by the box:
  `common/` plus `minimal`, `postgres`, `claude-dev`
- `tests/`, `conformance/`, `experiments/`, `testenv/` — see Development
- `bin/`, `platform/jump/.env`, `platform/jump/run/` — generated or
  personal, gitignored

## Language

Everything written to this repository is in English, whatever language
the user chats in: code, comments, docs, tests, templates, unit files,
CLI output, commit messages, and local notes such as `TODO.md`. No
exceptions: translate quoted non-English material (the user's words,
notes from a box or a project) before it goes into a file or a commit
message. Chat replies may use the user's language.

## Conventions

- **Docs describe the current state.** Each fact lives in one document
  (see the list in `README.md`): the parts and their names in
  `concepts.md`; commands, files and settings in
  `reference.md`; how it works in `architecture.md`; why it is safe and
  what stays open in `security.md`; what a box contains in `boxes.md`;
  tasks in `usage.md`; test results in `findings.md`. Link to the owner
  instead of repeating a fact; a copy drifts when one is updated and the
  other is not. Update the owning document in the same commit as the
  code. Plans and rejected options go nowhere in the repository.
- No personal data in tracked files (names, domains, private paths, hosts).
  Personal values go into gitignored files with a tracked `.example`.
- Comments explain why, especially for workarounds; each workaround names
  its cause (for example the Podman issue number).
- Keep the CLI small: settings belong in `box.toml` (a box), `.env` (the
  jump host) or unit templates, not in code. Real work stays with Podman,
  systemd and ssh; the CLI renders the units, orders the steps and checks
  the results.
- The CLI sets up and manages boxes; it does not test them from
  outside. No command reaches a git host, an API or a service to check
  a box or a token (no request with a token, no `git ls-remote`).
  `doctor` checks the host's prerequisites and the boxes' configuration,
  locally; whether git works shows in the box. What setting up needs
  from public sources it may fetch, without a token: a gVisor release,
  the git hosts' published SSH host keys, an MCP server's published
  OAuth metadata and the `401` of its endpoint to a request without a
  token, which names that metadata (`box up`, for `custom_logins` with
  `url`).
- Every unit, container, image, volume and network is named
  `agent-containers-…`, so nothing hides a system unit or collides.
- Nothing box-specific in the platform: box values reach the unit
  templates as `${BOX_DIR}`, `${BOX_NAME}` etc., filled in by
  `quadlet.render`. Units are generated: edit the templates, not
  `~/.config/containers/systemd/agent-containers/`.
- What the CLI relies on belongs in `platform/base/`; tools a project
  may change belong in the box's `sandbox/Dockerfile` (templates:
  `templates/box/`).
- Commands that only read (`host list`, `box status`, `box list`, `box
  repo list`, `doctor`) write
  nothing, not even `run/`.

## Gotchas

- Images are built with `podman build` by the CLI: `box up` with the
  cache, `update` without it (`--no-cache`, and `--pull=newer` for images
  FROM a registry); units use them with `Pull=never`, so a container takes
  a new image at its next start.
- `--runtime` works per container only through the plain podman CLI, which
  Quadlet uses (`GlobalArgs=--runtime=…`); the Docker-compatible API ignores
  `runtime:` and `HostConfig.Runtime`.
- The sandbox wants its sidecars and init containers with `Wants=`, not
  `Requires=`: `Requires=` restarts the sandbox, and the coding agents in
  it, whenever a sidecar restarts, and a failed init would block it.
- What an image puts under `/home/box-user` reaches a home volume only when
  it is new. Home files and setup come through init-home
  (`home-defaults/`, `home-setup.d/` in `sandbox/`), never directly.
- gVisor needs `SecurityLabelDisable=true`; `podman cp` does not work into
  the sandbox; `podman update` on it fails after storing its change ("cgroup
  cannot be nil").
- `systemctl stop a b c` stops nothing when one of the units is unknown;
  `quadlet.stop` passes only units systemd knows (a box's list of units
  can name one its last `up` did not write).
- `quadlet.install` deletes and stops units in a unit directory that it
  no longer renders. A box name that equals another unit directory
  (`jump`) would remove that one's units; `check_name` refuses it.
- Podman keeps an existing network as it was created; a changed `.network`
  template (e.g. `Options=`) takes effect only after `podman network rm`.
- `podman inspect` shows `UsernsMode=private` even with `keep-id`; check the
  effect, not the field.
- An unknown `${…}` in a unit template stays as written; a misspelt
  placeholder passes silently into the unit.
- The repositories live in the repos volume (`/workspace/repos`), not on
  the host; init-workspace clones them in the box and sets `origin` there.
  The coding agent can write `.git/config` and hooks: never run git on
  them from the host.
- Never `podman volume prune`, not even to clean up after a test: a box that
  is not running has no container, so prune deletes its repositories, home
  and host key.
  Remove volumes by name.
