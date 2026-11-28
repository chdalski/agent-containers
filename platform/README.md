# Platform

Everything that is the same for every box. The `agent-containers` command
uses these files directly from this repository; they are never copied into
a box. A `git pull` updates the platform for every box at its next start.

| Part | What it does |
|---|---|
| `base/` | Builds `agent-containers-base`, the image every box's Dockerfile starts `FROM` |
| `dev/` | Unit templates of a box: `dev.container` (gVisor, keep-id, mounts, networks) and its two networks |
| `jump/` | The jump host: image and unit templates; one per host, the only SSH port for all boxes |
| `sidecars/README.md` | Rules for the sidecars of a box |

## The contract of agent-containers-base

agent-containers and the jump host rely on these. A box's Dockerfile may add
anything, but must not undo them:

- sshd on port 22, login by key only, only for the user `ubuntu` (uid 1000)
- the entrypoint: creates the host key on its volume, fixes owners after
  keep-id, starts sshd; keep `ENTRYPOINT`
- `ssh-agent-relink`, `/etc/ssh/sshrc` and `/etc/profile.d/ssh-agent-sock.sh`:
  a forwarded ssh-agent that survives reconnects
- `/workspace` for the bind-mounted clone
- git, curl and tar: Orca creates worktrees and installs its server

Tools a project may change (editors, toolchains, CLIs) belong in the box's
Dockerfile, which starts as a copy of `template/box/Dockerfile`.
