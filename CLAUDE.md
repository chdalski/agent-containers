# CLAUDE.md

This file guides Claude Code (claude.ai/code) when it works in this
repository.

## Project

Sandboxed dev environments for coding agents. Each box is a sandbox (a
container under gVisor, `runsc`) plus optional sidecar containers (crun) for
test services, run by rootless Podman as systemd units (Quadlet). This
repository holds the platform (used directly, never copied) and the
templates for new boxes. Terms are defined in `docs/glossary.md`. Boxes live
outside it (e.g. `~/boxes/<name>/`) and hold their Dockerfile (FROM
`agent-containers-base:<distribution>-<version>`), settings, sidecars and the coding agent's clone.
Clients such as Orca reach the sandbox over SSH through a per-host
jump host.

Read before changing the setup: `docs/README.md` (how it is built and used)
and `docs/findings.md` (what was tested about gVisor, Podman, networking and
SSH; check it before trying an alternative).

## Commands

```sh
./agent-containers jump up|down              # jump host, once per host, start first
./agent-containers box new BOX_DIR [--template NAME]   # from templates/box/ (asks)
./agent-containers box templates             # list the templates
./agent-containers box up|down [BOX_DIR]     # a box: sidecars and init, then the sandbox
./agent-containers box|jump remove [--yes] [--hostkey]   # down, then delete home, image, run/
./agent-containers box status [BOX_DIR] | box list      # read-only state of one box / all boxes
./agent-containers doctor [BOX_DIR] [--quick]           # read-only check of host, jump host, boxes
./agent-containers jump autostart on|off     # start at login (systemd)
./agent-containers box autostart on|off [BOX_DIR]
experiments/sidecar-network.sh BOX_DIR       # reachability gVisor container <-> sidecar
experiments/network-matrix.sh BOX_DIR        # published-port variants (evidence in findings.md)
experiments/quadlet.sh                       # a box as Quadlet units (needs the jump host)
mise run lint                                # ruff check + format check, shellcheck, via hk
mise run fix                                 # apply ruff fixes and formatting
hk install --mise                            # once per clone: pre-push hook (or --global once per machine)
```

Development tools come from `mise.toml` (ruff, shellcheck, hk, pytest, pinned); using the CLI
needs none of them, only Python 3.11+. ruff settings are in `ruff.toml`;
the checks and the pre-push hook in `hk.pkl` (its schema URL is pinned to
the hk version in `mise.toml`: bump both together). Run `mise run fix`
before committing Python changes and `mise run lint` after shell changes, or
the push is refused.

`mise run test` runs `tests/` (pytest): what the CLI renders and reads
(`egress.toml`, the Caddyfile, units, `config.toml`), without containers
and outside the user's files (`tmp_path`). Add a test with every change to
that logic; a rendering mistake otherwise shows only in a real box. Beyond
that, a change is verified by running `./agent-containers box up <box>` and
reading its
`OK:`/`ERROR:` lines; `systemctl --user status agent-containers-<box>-sandbox`
and `journalctl --user -u …` show the units. A throwaway box comes from
`./agent-containers box new` (defaults without a terminal); remove it with
`./agent-containers box remove --yes <box>` and `rm -rf <box>` (or
`podman unshare rm -rf <box>` if root wrote in its workspace).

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
  units), `config.py` (the host's `~/.config/agent-containers/config.toml`),
  `autostart.py`, `common.py`, `ssh.py`
- `platform/` — used directly by every box, never copied; see
  `platform/README.md` for the contract of `agent-containers-base`
  - `base/` — `common/` files and one folder per base distribution (`ubuntu/`);
    `box/` — unit templates of a box (sandbox, init container, networks)
  - `jump/` — jump host image and units (crun); `sidecars/README.md` — rules
    for sidecars; `sidecars/egress-proxy/` — the egress proxy (GitHub,
    GitLab), rendered for a box with an `egress.toml`
    (`cli/commands/box/_egress.py`)
  - `gateway/` — the gateway of every box (Alpine, nftables): the only way
    out of sandbox and init container, no private ranges but what a box's
    `gateway.toml` allows (`cli/commands/box/_gateway.py`)
  - `host/` — what runs on the host: the Podman secret driver for the
    Secret Service
- `tests/` — tests of this code (pytest, `mise run test`)
- `experiments/` — tests of the substrate, not of this code; their results
  are the evidence in `docs/findings.md`
- `templates/` — copied once, then owned by the box:
  - `box/` — the start of a new box: `common/` (`.env`, `gitconfig`) plus
    one template folder laid out like a box: `sandbox/` (`Dockerfile`,
    optional `home-defaults/`, `home-setup.d/`), optional `sidecars/` and
    `defaults.env`: `minimal`, `postgres`, `claude-dev`
  - `sidecars/` — sidecars to add to a box by hand, each with a README of
    the steps (today `ssh-agent`, a sketch)
- `bin/`, `platform/jump/.env`, `platform/jump/run/` — generated or
  personal, gitignored

## Conventions

- Docs describe the current state. Test results about the substrate go to
  `docs/findings.md`; plans and rejected options go nowhere in the repo.
- Everything in English: code, comments, docs.
- No personal data in tracked files (names, domains, private paths, hosts).
  Personal values go into gitignored files with a tracked `.example`.
- Comments explain why, especially for workarounds; each workaround names
  its cause (for example the Podman issue number).
- Keep the CLI small: settings belong in `.env` or unit templates, not in
  code. Real work stays with Podman, systemd and ssh; the CLI renders the
  units, orders the steps and checks the results.
- Every unit, container, image, volume and network is named
  `agent-containers-…`, so nothing hides a system unit or collides.
- Nothing box-specific in the platform: box values reach the unit
  templates as `${BOX_DIR}`, `${BOX_NAME}` etc., filled in by
  `quadlet.render`. Units are generated: edit the templates, not
  `~/.config/containers/systemd/agent-containers/`.
- What the CLI relies on belongs in `platform/base/`; tools a project
  may change belong in the box's `sandbox/Dockerfile` (templates:
  `templates/box/`).

## Gotchas

- Images are built with `podman build` by the CLI; units use them with
  `Pull=never`.
- `--runtime` works per container only through the plain podman CLI, which
  Quadlet uses (`GlobalArgs=--runtime=…`); the Docker-compatible API ignores
  `runtime:` and `HostConfig.Runtime`.
- The sandbox wants its sidecars and init container with `Wants=`, not
  `Requires=`: `Requires=` restarts the sandbox, and the coding agents in
  it, whenever a sidecar restarts, and a failed init would block it.
- What an image puts under `/home/box-user` reaches a home volume only when
  it is new. Home files and setup come through the init container
  (`home/`, `home-setup.d/` in `sandbox/`), never directly.
- gVisor needs `SecurityLabelDisable=true`; `podman cp` does not work into
  the sandbox; `podman update` on it fails after storing its change ("cgroup
  cannot be nil").
- `systemctl stop a b c` stops nothing when one of the units is unknown;
  `quadlet.stop` passes only units systemd knows (a box's list of units
  can name one its last `up` did not write).
- Podman keeps an existing network as it was created; a changed `.network`
  template (e.g. `Options=`) takes effect only after `podman network rm`.
- `podman inspect` shows `UsernsMode=private` even with `keep-id`; check the
  effect, not the field.
- The host never runs git in `<box>/workspace/` after the first clone: the
  coding agent can write `.git/config` and hooks there.
- Never `podman volume prune`, not even to clean up after a test: a box that
  is not running has no container, so prune deletes its home and host key.
  Remove volumes by name.
