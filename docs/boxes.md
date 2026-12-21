# What a box brings

A box is built from four layers. The lower ones are the same for every
box; the upper ones belong to the box.

| Layer | Where | Who changes it | How it reaches a box |
|---|---|---|---|
| Platform | `platform/` in this repository | this repository | Used directly, never copied; takes effect at the next `box up` |
| Template | `templates/box/<name>/` | this repository | Copied once by `box new`; the copy belongs to the box |
| The box's own files: `Dockerfile`, `box.toml`, `repos.toml`, sidecars, `gateway.toml` | the box directory | you | Read by every `box up` |
| Home | the home volume | the coding agent, tools, you | Survives restarts and rebuilds of the image |

## In every box

From the platform, whatever the template:

- **Sandbox** under gVisor, with sshd on port 22: key login only, only
  for `box-user` (uid 1000), no root login, no password. Its keys are
  those in your ssh-agent at the last `box up`.
- **Init containers** before each start: init-home prepares the home
  ([how](architecture.md#preparing-the-home)), init-workspace clones the
  missing repositories of `repos.toml`
  ([how](architecture.md#cloning-the-repositories)).
- **Gateway** as the sandbox's way to the internet: no LAN, no host, no
  IPv6 ([why](security.md#gateway)).
- **Networks** `outbound` (sandbox, init containers, gateway), `egress`
  (gateway, egress proxy, SSH proxy), `services` (sandbox, egress proxy
  and sidecars, no internet), with SSH repositories `git-ssh` (sandbox,
  init-workspace, SSH proxy, no internet), and the shared `ssh-access` to
  the jump host.
- **Volumes** for the home, the repositories (`/workspace/repos`) and
  the SSH host key.
- **Health check:** systemd restarts a sandbox whose sshd stops listening
  or whose logins hang ([details](architecture.md#units)).
- **Base image** `agent-containers-base:<distribution>-<version>`:
  - `openssh-server`, `git`, `curl`, `ca-certificates`, `tar`, `gzip`,
    `jq`, `tmux` (a coding agent in tmux keeps working after the client
    disconnects), `netcat-openbsd` (ssh reaches the SSH proxy with `nc`);
  - GitHub's SSH host keys in `/etc/ssh/ssh_known_hosts`, fetched at
    build time, so a clone over SSH needs no fingerprint prompt;
  - `box-user` with bash; `/workspace` (root's) with `/workspace/repos`
    (the box user's) for the repos volume; no `sudo`, so `box-user`
    cannot become root;
  - the ssh-agent link `~/.ssh/agent.sock`, which survives reconnects
    ([how](architecture.md#forwarded-ssh-agent));
  - the entrypoint, the health check and `agent-containers-home-init`.

The base is the platform's part of the image; its rules for a new base
are in [platform/README.md](../platform/README.md).

## Templates

| Template | Adds to the base |
|---|---|
| `minimal` | `less`, `nano`, `vim`, `ripgrep`, `fd-find`, `make`; a commented example for a Rust toolchain |
| `postgres` | `minimal`, plus a Postgres 17 sidecar (`sidecars = ["postgres"]`, alias `postgres`, password `test`, no volume: the data is gone after a restart) |
| `claude-dev` | See below |

`claude-dev`, for coding agents that build and test:

- **Packages:** `fish`, `less`, `nano`, `vim`, `ripgrep`, `fd-find`,
  `make`, `unzip`, `xz-utils`, `build-essential`, `pkg-config`, `procps`,
  `gnupg`, `bind9-dnsutils`, `rustup`, `mold`, `gh`, `glab`, and `xvfb`
  with the libraries for headless Electron apps (e.g. tests of VS Code
  extensions).
- **starship** and **mise** in `/usr/local/bin`, installed at build time
  from their install scripts, unpinned.
- **Shells:** the login shell is bash; interactive terminals switch to
  fish. Commands over SSH (`ssh box 'cmd'`), Orca's installer and scripts
  send sh syntax, which fish does not run. Both shells get mise's tools,
  `~/.local/bin` and `~/.cargo/bin` on `PATH`; fish gets the starship
  prompt.
- **Home defaults:** `~/.cargo/config.toml` (link with mold) and
  `~/.claude/settings.json`: permission mode `bypassPermissions` without
  its confirmation dialog, for every way Claude Code is started (terminal,
  Orca, `ssh box 'claude …'`); no auto memory, auto compaction, no
  attribution lines in commits and pull requests. A box keeps the
  `settings.json` already in its home; change the mode there by hand.
- **Home setup script** `10-claude-code.sh`: installs Claude Code into
  the home (`~/.local/bin/claude`), where it updates itself.
- Tools from mise and rustup live in the home volume, so they survive
  rebuilds of the image. Ubuntu's `rustup` has no default toolchain:
  give the project a `rust-toolchain.toml`, or run `rustup default
  stable` once in the box.

A template is a folder with the layout of a box: `sandbox/` with the
`Dockerfile` (its first comment line is what `box templates` shows) and
optionally `home-defaults/` and `home-setup.d/`; optionally `sidecars/`
and `defaults.toml`.

## The box's Dockerfile

- Start `FROM localhost/agent-containers-base:<distribution>-<version>`.
  The distribution is a folder in `platform/base/` (today `ubuntu`), the
  version its release; `box up` builds that base first.
- Add what needs root: system packages, libraries. Keep the
  `ENTRYPOINT` and do not replace what the base installs.
- Install system-wide (`/usr/local`, `/opt`), never into
  `/home/box-user`: the home is a volume and hides what the image puts
  there once the volume exists.
- Files for the home go into `sandbox/home-defaults/`, installers that
  run as `box-user` into `sandbox/home-setup.d/`; copy both in with
  `COPY home-defaults/ /etc/agent-containers/home-defaults/` and
  `COPY home-setup.d/ /etc/agent-containers/home-setup.d/`.
- A project's own tools belong in its repository (`mise.toml`,
  `rust-toolchain.toml`); the coding agent installs them in the home.
- The sandbox has no `sudo`. A package installed by hand in the running
  container is gone at the next start: put it into the Dockerfile and run
  `box up`.

## Optional parts

| Part | Turned on by | Gives | Details |
|---|---|---|---|
| Sidecars | `sidecars/<name>/` and `sidecars` in `box.toml` | Test services next to the sandbox | [below](#sidecars) |
| Egress proxy | `repos.toml` (https on GitHub or GitLab) | git, `gh`, `glab` and the hosters' MCP servers with a token the sandbox never sees | [usage](usage.md#git-through-the-egress-proxy), [security](security.md#egress-proxy) |
| SSH proxy | `repos.toml` (SSH URLs) | git over SSH with a key per repository the sandbox never sees | [usage](usage.md#git-over-ssh), [security](security.md#ssh-proxy) |
| LAN exceptions | `gateway.toml` | Named private addresses and ports past the gateway | [reference](reference.md#gatewaytoml) |
| Home defaults, setup scripts | `sandbox/home-defaults/`, `sandbox/home-setup.d/` | Files and installers for the home | [architecture](architecture.md#preparing-the-home) |
| Autostart | `box autostart on` | The box starts at login | [usage](usage.md#autostart-at-login) |

### Sidecars

A sidecar is a container next to the sandbox for a test service, e.g. a
database. It runs with crun, not gVisor, and the sandbox reaches it only
over the network: the sandbox has no container API, so nothing in it can
start a container outside gVisor.

- **Files:** `<box>/sidecars/<name>/<name>.container`, a Quadlet unit
  (`podman-systemd.unit(5)`), plus files it needs (seeds, config).
  `templates/box/postgres/sidecars/postgres/` shows the pattern.
- **Start:** name it in `sidecars` in `box.toml`. agent-containers pulls each `Image=`
  that is missing and fills in the [placeholders](reference.md#sidecar-units).
- **Network:** `Network=${SERVICES_NETWORK}` only, and a `NetworkAlias=`
  for the name the sandbox uses. Never `${EGRESS_NETWORK}` for a test
  service ([why](security.md#sidecars)).
- **Order:** the sandbox wants each sidecar (`Wants=`, not `Requires=`),
  so a restarting sidecar leaves the sandbox and the coding agents
  running. With `HealthCmd=` and `Notify=healthy` the sandbox starts only
  after the sidecar is healthy.
- **No `[Install]` section:** the sandbox pulls its sidecars in, also at
  login.
- **Data:** without a volume, the data is gone at every restart (Quadlet
  removes the container). A named volume keeps it, e.g. for Postgres
  `Volume=agent-containers-${BOX_NAME}-postgres:/var/lib/postgresql/data`.
  `box remove` deletes every named volume in the box's sidecar units, so
  do not name a volume another box uses.
- **Limits:** sidecars take CPU and memory limits from their unit (e.g.
  `PodmanArgs=--memory=1g`); the sandbox cannot have them yet
  ([findings](findings.md#resource-limits)).

Next: [usage.md](usage.md), how to set up a host, create a box and work with it.
