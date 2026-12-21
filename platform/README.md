# Platform

What every box uses directly from this repository, never copied. A change
here reaches a box at its next `box up` (and the jump host at its next
`jump up`); a start at login keeps the units and images it has. What each
part is: [docs/architecture.md](../docs/architecture.md); what a box gets
from it: [docs/boxes.md](../docs/boxes.md#in-every-box).

## The contract of agent-containers-base

agent-containers and the jump host rely on these, on every base. A box's
Dockerfile may add anything, but must not undo them:

- sshd on port 22, login by key only, only for the user `box-user` (uid 1000)
- the entrypoint (`common/sshd/entrypoint.sh`): creates the host key and
  the machine id on their volume and writes the id to `/etc/machine-id`, trusts the egress proxy's CA (`update-ca-certificates`), adds
  `/etc/agent-containers/environment.d/*` to `/etc/environment`, removes
  the last Orca server's lock from the home
  (`/usr/local/bin/agent-containers-orca-stale-lock`, see
  `common/sshd/orca-stale-lock`), starts sshd; keep `ENTRYPOINT`
- `ssh-agent-relink`, `/etc/ssh/sshrc`, `/etc/profile.d/ssh-agent-sock.sh` and
  its fish version in `/etc/fish/conf.d/`: a forwarded ssh-agent that
  survives reconnects
- `/workspace`, owned by root (755), and `/workspace/repos`, owned by the
  box user: the repos volume is mounted there
- `/usr/local/bin/agent-containers-home-init` and the folders
  `/etc/agent-containers/home-defaults/` and `/etc/agent-containers/home-setup.d/`:
  init-home prepares the home from them (see `common/home-init`)
- `/usr/local/bin/agent-containers-workspace-init` (bash): init-workspace
  clones the box's repositories with it (see `common/workspace-init`)
- `/usr/local/bin/agent-containers-healthcheck` (bash, `/proc`): the
  sandbox unit's health check (see `common/sshd/healthcheck`)
- git, curl and tar: Orca creates worktrees and installs its server
- `nc` (OpenBSD netcat): ssh reaches the SSH proxy with it (the
  `ProxyCommand` that `box up` writes)

## A new base

A folder `base/<distribution>/` with a Dockerfile that takes `ARG VERSION`
(without a default: the box's `FROM` tag is its only source),
starts `FROM` that distribution's image, fulfils the contract above (create
`box-user` with uid 1000, removing a user that holds the uid) and copies the
files from `common/`; it is built with `base/` as context. Check that the
coding agents' and Orca's tools run on it: a musl-based distribution such as
Alpine may not run prebuilt glibc programs.
