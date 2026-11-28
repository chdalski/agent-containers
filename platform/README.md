# Platform

Everything that is the same for every box. The `agent-containers` command
uses these files directly from this repository; they are never copied into
a box. A `git pull` updates the platform for every box at its next start.

| Part | What it does |
|---|---|
| `base/` | The bases a box's Dockerfile starts `FROM`: `common/` (files of every base) and one folder per distribution (`ubuntu/`), built as `agent-containers-base:<distribution>-<version>` |
| `dev/` | Unit templates of a box: `dev.container` (gVisor, keep-id, mounts, networks) and its two networks |
| `jump/` | The jump host: image and unit templates; one per host, the only SSH port for all boxes |
| `sidecars/README.md` | Rules for the sidecars of a box |

## The contract of agent-containers-base

agent-containers and the jump host rely on these, on every base. A box's
Dockerfile may add anything, but must not undo them:

- sshd on port 22, login by key only, only for the user `box-user` (uid 1000)
- the entrypoint: creates the host key on its volume, fixes owners after
  keep-id, starts sshd; keep `ENTRYPOINT`
- `ssh-agent-relink`, `/etc/ssh/sshrc`, `/etc/profile.d/ssh-agent-sock.sh` and
  its fish version in `/etc/fish/conf.d/`: a forwarded ssh-agent that
  survives reconnects
- `/workspace` for the bind-mounted clone
- git, curl and tar: Orca creates worktrees and installs its server

Tools a project may change (editors, toolchains, CLIs) belong in the box's
Dockerfile, which starts as a copy of a template's (`templates/`).

## A new base

A folder `base/<distribution>/` with a Dockerfile that takes `ARG VERSION`,
starts `FROM` that distribution's image, fulfils the contract above (create
`box-user` with uid 1000, removing a user that holds the uid) and copies the
files from `common/`; it is built with `base/` as context. Check that the
coding agents' and Orca's tools run on it: a musl-based distribution such as
Alpine may not run prebuilt glibc programs.
