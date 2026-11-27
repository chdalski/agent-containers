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
platform/jump/run-jump.sh [up|down]      # jump host, once per host, start first
./agent-containers new BOX_DIR           # create a box from template/box/ (asks)
./agent-containers up|down [BOX_DIR]     # a box: sidecars, then dev
./test-sidecar-network.sh BOX_DIR        # reachability gVisor container <-> sidecar
./test-network-matrix.sh BOX_DIR         # published-port variants (evidence in findings.md)
bash -n <script>                         # syntax check after editing a script
```

No build system or test suite beyond these scripts. A change is verified by
running `./agent-containers up <box>` and reading its `OK:`/`ERROR:` lines.
A throwaway box comes from `./agent-containers new` (defaults without a
terminal); remove its volumes afterwards.

## Layout

- `agent-containers` — the start script
- `platform/` — used directly by every box, never copied; see
  `platform/README.md` for the contract of `agent-containers-base`
  - `base/` — the base image; `dev/compose.yaml` — how a dev container starts
  - `jump/` — jump host (crun); `sidecars/README.md` — rules for sidecars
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
- Keep the scripts small: settings belong in `.env` or compose files, not in
  script logic.
- Nothing box-specific in the platform: box values reach the compose files
  through `BOX_DIR`, `BOX_NAME` and the box's `.env`.
- What the script relies on belongs in `platform/base/`; tools a project
  may change belong in the box's Dockerfile (template: `template/box/`).

## Gotchas

- Images are built with `podman build` by the script, not by Compose:
  docker compose builds in its own BuildKit container, which cannot see
  Podman's local `agent-containers-base`.
- Podman ignores a per-container runtime (`runtime:`, `HostConfig.Runtime`).
  The runtime comes from the private Podman service the script starts; run
  `podman` by hand on `dev` only with
  `CONTAINERS_CONF_OVERRIDE=<box>/run/containers.conf`.
- gVisor needs `label=disable`; `podman cp` does not work into `dev`.
- `podman inspect` shows `UsernsMode=private` even with `keep-id`; check the
  effect, not the field.
- Every sidecar sets `oom_score_adj: 200` (Podman issue #30245); without it
  healthchecks fail and `up --wait` reports unhealthy.
- The host never runs git in `<box>/workspace/` after the first clone: the
  coding agent can write `.git/config` and hooks there.
