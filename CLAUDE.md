# CLAUDE.md

This file guides Claude Code (claude.ai/code) when it works in this
repository.

## Project

Sandboxed dev environments for coding agents. Each box is a dev container
under gVisor (`runsc`), run by rootless Podman, plus optional sidecar
containers (crun) for test services. This repository holds the platform
(used directly, never copied) and the template for new boxes. Boxes live
outside it (e.g. `~/boxes/<name>/`) and hold their Dockerfile (FROM
`agent-containers-base`), settings, sidecars and the coding agent's clone.
Clients such as Orca reach the dev container over SSH through a per-host
jump host.

Read before changing the setup: `docs/README.md` (how it is built and used)
and `docs/findings.md` (what was tested about gVisor, Podman, networking and
SSH; check it before trying an alternative).

## Commands

```sh
./agent-containers jump up|down              # jump host, once per host, start first
./agent-containers box new BOX_DIR           # create a box from template/box/ (asks)
./agent-containers box up|down [BOX_DIR]     # a box: sidecars, then dev
./agent-containers jump autostart on|off     # start at login (podman-restart.service)
./agent-containers box autostart on|off [BOX_DIR]
experiments/sidecar-network.sh BOX_DIR       # reachability gVisor container <-> sidecar
experiments/network-matrix.sh BOX_DIR        # published-port variants (evidence in findings.md)
experiments/quadlet.sh                       # a box as Quadlet units (needs the jump host)
mise run lint                                # ruff check + format check, shellcheck, via hk
mise run fix                                 # apply ruff fixes and formatting
hk install --mise                            # once per clone: pre-push hook (or --global once per machine)
```

Development tools come from `mise.toml` (ruff, shellcheck, hk, pinned); using the CLI
needs none of them, only Python 3.10+. ruff settings are in `ruff.toml`;
the checks and the pre-push hook in `hk.pkl` (its schema URL is pinned to
the hk version in `mise.toml`: bump both together). Run `mise run fix`
before committing Python changes and `mise run lint` after shell changes, or
the push is refused.

No build system or test suite beyond these commands. A change is verified
by running `./agent-containers box up <box>` and reading its
`OK:`/`ERROR:` lines. A throwaway box comes from `./agent-containers box
new` (defaults without a terminal) under a short path: a box's sockets in
`run/` must stay within 107 bytes. Remove its volumes afterwards.

## Layout

- `agent-containers` — the command line; Python 3.10+, standard library
  only, so it runs from the clone without installing anything
- `cli/` — one module per command group (`box.py`, `jump.py`), shared
  helpers in `autostart.py`, `common.py`, `podman.py`, `ssh.py`
- `platform/` — used directly by every box, never copied; see
  `platform/README.md` for the contract of `agent-containers-base`
  - `base/` — the base image; `dev/compose.yaml` — how a dev container starts
  - `jump/` — jump host (crun); `sidecars/README.md` — rules for sidecars
- `experiments/` — tests of the substrate, not of this code; their results
  are the evidence in `docs/findings.md`
- `template/box/` — copied once into a new box (Dockerfile, `.env`,
  `gitconfig`, example sidecar), then owned by the box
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
- Keep the CLI small: settings belong in `.env` or compose files, not in
  code. Real work stays with Podman, Compose and ssh; the CLI orders the
  steps and checks the results.
- Nothing box-specific in the platform: box values reach the compose files
  through `BOX_DIR`, `BOX_NAME` and the box's `.env`.
- What the CLI relies on belongs in `platform/base/`; tools a project
  may change belong in the box's Dockerfile (template: `template/box/`).

## Gotchas

- Images are built with `podman build` by the CLI, not by Compose:
  docker compose builds in its own BuildKit container, which cannot see
  Podman's local `agent-containers-base`.
- Podman ignores a per-container runtime (`runtime:`, `HostConfig.Runtime`).
  The runtime comes from the private Podman service the CLI starts. Its
  containers.conf names the runsc wrapper by path, so the dev container
  stores the path and plain `podman start` (podman-restart.service) finds
  it; the name `runsc` stays defined only to replace older containers.
- `podman update` on a gVisor container stores the change, then fails
  ("cgroup cannot be nil"); the CLI checks the stored restart policy, not
  the exit code.
- gVisor needs `label=disable`; `podman cp` does not work into `dev`.
- `podman inspect` shows `UsernsMode=private` even with `keep-id`; check the
  effect, not the field.
- Every sidecar sets `oom_score_adj: 200` (Podman issue #30245); without it
  healthchecks fail and `up --wait` reports unhealthy.
- The host never runs git in `<box>/workspace/` after the first clone: the
  coding agent can write `.git/config` and hooks there.
