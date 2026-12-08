# agent-containers

Sandboxed dev environments for coding agents. Each environment is a **box**:
a sandbox under gVisor (`runsc`) plus optional sidecar containers,
run by rootless Podman as systemd units (Quadlet). Clients such as Orca
reach a box over SSH through the host's **jump host**.

What we tested on the way to this design, about gVisor, Podman and the
network, is in [findings.md](findings.md); the terms used here are defined
in [glossary.md](glossary.md). How the parts work together, as diagrams, is
in [architecture.md](architecture.md).

## Building blocks

| Block | What it is | Where | How it is used |
|---|---|---|---|
| **Platform** | Command line, base image, unit templates of the box and of the jump host, rules for sidecars | `agent-containers`, `cli/`, `platform/` in this repository | Used directly by every box, never copied. `git pull` updates it for all boxes. |
| **Template** | Start of a new box | `templates/box/<name>/` in this repository, on top of `templates/box/common/` | Copied once; the copy belongs to the box. |
| **Box** | One project: its sandbox image, settings, sidecars and the coding agent's clone | A directory outside this repository, e.g. `~/boxes/<name>/` | Started with `agent-containers box up <box>`. |
| **Jump host** | The host's only SSH port into the boxes | `platform/jump/` | One per host, started once before any box. |
| **Sidecar** | A further container of a box, e.g. a test database | `<box>/sidecars/<name>/<name>.container` | A Quadlet unit; runs without gVisor; reachable only over the box's network. |

Boxes live outside this repository for two reasons. Their files decide what
runs on the host and what gets mounted, so they must be out of reach of the
coding agent and of anyone who can change a project repo. And a box holds
work, which a `git clean -fdx` or a fresh checkout of this repository must
not touch.

### The sandbox image of a box

```
platform/base/ubuntu/  →  agent-containers-base:ubuntu-<version>   platform part; updated with this repository
<box>/sandbox/          →  agent-containers-<box>-sandbox   FROM agent-containers-base:ubuntu-26.04 + the project's tools
                       →  container agent-containers-<box>-sandbox, with the box's .env, gitconfig, workspace/
```

The base holds what agent-containers relies on (its contract is in
[platform/README.md](../platform/README.md)). The box's Dockerfile adds the
project's tools and is free to change. Install tools system-wide
(`/usr/local`, `/opt`), not into `/home/box-user`: the home is a volume, and
once it exists it hides what the image puts there.

The box chooses its base in its `FROM` line:
`localhost/agent-containers-base:<distribution>-<version>`. The distribution
is a folder in `platform/base/` (today `ubuntu`); the version is passed to
its Dockerfile as `VERSION`, e.g. `ubuntu-24.04` builds on `ubuntu:24.04`.
`box up` builds the base the `FROM` line names and tags it so. A version
works if the base's Dockerfile does on it.

### Containers and networks

```
Host
│  JUMP_BIND:JUMP_PORT ── rootlessport ──► jump (crun): key login for user jump, forwarding only
│
├── network agent-containers-ssh-access (owned by jump, no default route): jump and the sandboxes of all boxes
│     └── ssh -J jump@<host>:<port> box-user@<SANDBOX_HOSTNAME>
├── network agent-containers-<box>-outbound (default route to the gateway): the sandbox, the init container, the gateway
├── network agent-containers-<box>-egress (bridge, internet): the gateway and the egress proxy
└── network agent-containers-<box>-services (internal, no internet): the sandbox and the box's sidecars
```

| Container | Runtime | Role |
|---|---|---|
| `jump` | crun | Only SSH port of the host. User `jump`, no shell (`ForceCommand /sbin/nologin`), forwarding only to port 22 (`PermitOpen *:22`). |
| `sandbox` | runsc, gVisor's own netstack | sshd, Orca's server, coding agents, the clone. Named `SANDBOX_HOSTNAME` on `agent-containers-ssh-access`. |
| `init` | runsc | Prepares the home before each start of the sandbox (see [Preparing the home](#preparing-the-home)), then exits. |
| `gateway` | crun | The only way out of sandbox and init container: forwards to the internet, drops private ranges (see [Gateway](#gateway)). |
| Sidecars | crun | Test services, only on `agent-containers-<box>-services`. |

The sandbox publishes no port. The jump host reaches its sshd over
`agent-containers-ssh-access`; SSH logs in and encrypts end to end from the
client to the sandbox, so the jump host sees only encrypted traffic. The sandbox
has no container API: a coding agent in it reaches sidecars only over the
network and cannot start containers outside gVisor.

### Gateway

Every box has a gateway (`platform/gateway/`, an Alpine container with
nftables). The sandbox and the init container sit on the box's `outbound`
network, which has no route of its own (`no_default_route`) and one
default route to the gateway's fixed address; `ssh-access` gives no default
route either. The gateway forwards to the internet through the box's
`egress` network and masquerades, and drops everything to private ranges:
the LAN (e.g. the router's web interface), the host (through bridge
addresses and `host.containers.internal`) and other container networks.
Root in the sandbox cannot route around it: gVisor refuses a route change
and raw sockets without `NET_ADMIN` and `NET_RAW`, which the sandbox does
not have (`experiments/gateway.sh`, findings "Firewall").

- **Exceptions:** a box that must reach something in the LAN names it in
  `gateway.toml` next to its `.env`; `ADDRESS[/PREFIX][:PORT]`, a port holds
  for TCP and UDP, private IPv4 ranges only:

  ```toml
  allow = ["192.168.178.10:443", "192.168.178.32/28"]
  ```

- `box up` renders the rules into `run/gateway/gateway.nft` and checks that
  the sandbox's only default route is the gateway.
- The outbound subnet is a `/24` from `10.90.0.0/16` that no Podman
  network and no host route uses; a box keeps it while its network
  exists. The gateway has `.2`.
- DNS does not pass the gateway: the sandbox asks Podman's resolver on its
  networks, which asks the host's.
- Not an allowlist: the internet stays open. Code goes to the model's
  provider anyway, and any list usable for work (GitHub, registries, the
  Claude API) is a way out of its own.

## Usage

### Once per host

Optional: put `agent-containers` into your `PATH`, e.g.
`ln -s "$PWD/agent-containers" ~/.local/bin/` in the clone of this
repository. Otherwise call it with its path.

```sh
agent-containers jump up           # or: jump down
agent-containers jump remove       # down, then delete host key volume, image, run/ (asks)
```

The first run asks whether the jump host is reachable from this host only
(`127.0.0.1`) or from the network (`0.0.0.0`), and for the port (default
`2222`), and writes `platform/jump/.env`. To change the settings, edit that
file or delete it and run again. Without a terminal, the defaults apply.
For the network, open the port only in the firewall zone of trusted
networks (see [Several hosts](#several-hosts)).

### A new box

```sh
agent-containers box templates               # minimal, postgres, claude-dev, …
agent-containers box new ~/boxes/myproject --template claude-dev   # default: minimal; asks for the settings
cd ~/boxes/myproject
$EDITOR sandbox/Dockerfile               # the project's tools
agent-containers box up                      # BOX_DIR defaults to the current directory
agent-containers box down                    # stops the box; volumes and workspace stay
agent-containers box remove                  # down, then delete volumes, image, run/ (asks)
agent-containers box status                  # state of the box: sandbox, init, sidecars, image, autostart
agent-containers box list                    # all boxes of this host, one line each
agent-containers doctor                      # check host, jump host and boxes; next step per problem
```

`box new` copies `templates/box/common/` (`.env`, `gitconfig`) and the chosen
template over it, asks for the sandbox's hostname (default: the
directory name), the repository to clone and the coding agent's Git name and
email, and writes `.env` and `gitconfig`. Without a terminal it takes the
defaults. Edit both files later as needed.

| Template | Content |
|---|---|
| `minimal` | Ubuntu 26.04 with common command-line tools |
| `postgres` | `minimal` plus a Postgres sidecar (`SIDECARS=postgres`), the example of a test service |
| `claude-dev` | Claude Code (in the home of `box-user`, where it updates itself; user settings with auto mode and no auto memory), fish with starship in terminals, mise for project tools (in the home volume, so they survive rebuilds), a C toolchain (`build-essential`, `pkg-config`) with which tools and libraries build without root, `gh` and `glab`, and the libraries for headless Electron apps under `xvfb` (e.g. VS Code extension tests) |

A template is a folder in `templates/box/` with the same layout as a box:
`sandbox/` with the `Dockerfile` (its first comment line is the description
`box templates` shows) and optionally `home-defaults/` and `home-setup.d/`;
optionally `sidecars/`; and optionally a `defaults.env` that presets values
of `.env`.

`templates/sidecars/` holds sidecars to add to an existing box by hand, each
with a README: today `ssh-agent` (a sketch). The egress proxy is part of the
platform instead: a box turns it on with an `egress.toml` (see
[platform/sidecars/egress-proxy/README.md](../platform/sidecars/egress-proxy/README.md)).

What a template installs into the home reaches a box only when its home
volume is new: Podman copies the image's home into a volume on first use
only. An existing box gets Claude Code from `claude-dev` after `box remove`
and `box up`, or by running its installer in the box.

In `claude-dev` the login shell stays bash and interactive terminals switch
to fish: commands over SSH (`ssh box 'cmd'`), Orca's installer and scripts
send sh syntax, which fish as login shell rejects (tested: `if [ … ]; then`
fails with "Missing end to balance this if statement").

| Box file | Content |
|---|---|
| `sandbox/` | The sandbox image, built with this folder as context: `Dockerfile` (`FROM localhost/agent-containers-base:ubuntu-26.04` plus tools) and optionally `home-defaults/` and `home-setup.d/` (see [Preparing the home](#preparing-the-home)) |
| `.env` | `SANDBOX_HOSTNAME` (prompt name and network name for the jump host, unique per host; boxes created before use the former name `DEV_HOSTNAME`, which still works), `REPO_URL`, `SIDECARS`, `AUTOSTART` |
| `gitconfig` | The coding agent's Git identity and settings; read-only as `/etc/gitconfig` |
| `gateway.toml` | Optional: private addresses the sandbox may reach past its gateway (see [Gateway](#gateway)) |
| `egress.toml` | Optional: GitHub and GitLab through the box's egress proxy, without a token in the sandbox (see [platform/sidecars/egress-proxy/README.md](../platform/sidecars/egress-proxy/README.md)) |
| `sidecars/<name>/<name>.container` | Sidecars as Quadlet units, started when named in `SIDECARS` (see [platform/sidecars/README.md](../platform/sidecars/README.md)) |
| `workspace/<name>/` | The coding agent's clone, `~/workspace/<name>` in the container |
| `run/` | Created by `box up` at each start (see below) |

The box name is the directory name. Everything of a box is named
`agent-containers-<box>-…`: units and their services (`-sandbox`, `-init`,
`-gateway`, `-<sidecar>`, `-egress`, `-services`, `-outbound`), the image
(`-sandbox`), containers, volumes (`-home`, `-hostkeys`) and networks
(`-egress`, `-services`, `-outbound`); the gateway's image is shared,
`agent-containers-gateway`. The jump host's are
`agent-containers-jump…` and the shared network `agent-containers-ssh-access`.

### Host configuration

`~/.config/agent-containers/config.toml` holds settings of this host; it is
optional, and without it every default applies. Today it sets build
arguments:

```toml
[build.base.ubuntu]              # every Ubuntu base on this host
APT_MIRROR = "http://ftp.fau.de/ubuntu"

[build.base."ubuntu-24.04"]      # one base tag; overrides the table above

[build.sandbox]                  # every sandbox image on this host

[boxes]
dir = "~/dev/boxes"              # where this host's boxes live, for box list
```

- The bases are shared by all boxes of a host, so their arguments belong
  to the host. `VERSION` cannot be set here: the tag in a box's `FROM` line
  is its only source.
- A Dockerfile uses an argument only if it declares it with `ARG`. The
  Ubuntu base knows `APT_MIRROR`: an Ubuntu mirror used instead of
  `archive.ubuntu.com` and `security.ubuntu.com`, also by every box image
  built on it. A mirror helps when Canonical's servers are unreachable; it
  may lag behind them by some hours.
- Changing a base argument rebuilds that base, and with it every box once.

### Autostart at login

```sh
agent-containers jump autostart on           # or off
agent-containers box autostart on [BOX_DIR]  # or off
```

- **Off by default**, for the jump host and for every box.
- **`on`** adds `[Install] WantedBy=default.target` to the unit of the jump
  host, or to the sandbox unit of the box, and writes `AUTOSTART=yes` into the
  `.env`. systemd then starts it at login; a box's sandbox unit pulls in its
  sidecars and networks. Nothing restarts: `daemon-reload` only rewires what
  starts at login.
- **`off`** removes the section and writes `AUTOSTART=no`.
- `box up` and `jump up` write the units with the `AUTOSTART` of the `.env`.
  Before a box's first `box up`, `box autostart` only writes the `.env`.
- When you log out, systemd stops the units again.
- SSH clients reach a box only through the jump host, so a box on autostart
  warns if the jump host is not. Access through Podman works without it.
- At login nothing checks the box (runtime, keep-id, login); the logs are in
  the journal (see [Units](#units)).

### SSH client and Orca

`~/.ssh/config` on the workstation:

```
Match originalhost devgw
  HostName 127.0.0.1                 # or <host>.local for another host
  Port 2222
  User jump

Host myproject
  HostName myproject                 # SANDBOX_HOSTNAME of the box
  User box-user
  ProxyJump devgw
  ForwardAgent yes
```

- The jump host is a `Match originalhost` block, not a `Host` block. OpenSSH
  treats both alike; Orca imports only `Host` blocks as targets, and the jump
  host is no target (it has no shell).
- In Orca, add the box from **Settings → SSH → Add Target → OpenSSH config**.
  Orca reads the alias at every connect (`ssh -G`), so changes to the config
  need a reconnect, not a restart. Targets with `ProxyJump` use the system
  OpenSSH and its `~/.ssh/known_hosts`.
- The first connect asks for the host key fingerprint. Orca opens several
  connections at once, so several prompts may appear; one confirmation is
  enough.
- A target removed in Orca is not imported again under the same alias.
  Bring it back with **Restore removed hosts…** or use a new alias.
- Orca installs its server in the box's home volume. Its pairing survives
  recreating the container.

### Several hosts

Every host that runs boxes has its own jump host. A workstation connects
boxes of all hosts at once, one alias per jump host.

On a host whose boxes other machines use, the jump host must be reachable
from the network, and only from trusted networks:

1. Answer "the network" when `agent-containers jump up` asks at its first run
   (`JUMP_BIND=0.0.0.0` in `platform/jump/.env`).
2. Open `JUMP_PORT` only in the firewall zone of trusted networks, never in
   the default zone. With firewalld, if trusted networks have a zone of
   their own:

   ```sh
   sudo firewall-cmd --zone=<trusted zone> --add-port=2222/tcp --permanent
   sudo firewall-cmd --reload
   ```

   rootless Podman forwards the port in user space, so firewalld's zones
   apply to it.
3. Make the host findable by name, e.g. with mDNS (`<host>.local`, Avahi
   and `nss-mdns`, the `mdns` service open in the trusted zone) and a
   unique hostname per host.

On the workstation:

```
Match originalhost devgw-<host>
  HostName <host>.local
  Port 2222
  User jump

Host <box>-<host>
  HostName <box>-<host>
  User box-user
  ProxyJump devgw-<host>
  ForwardAgent yes
```

- Keep `SANDBOX_HOSTNAME` unique across hosts. OpenSSH stores host keys under
  the name it connects to; two boxes with one name on two hosts would clash
  ("host key changed").
- `jump up` and `box up` authorize the keys from the ssh-agent of the host they run on.
  A host without the workstation's key in its agent needs that key added
  another way.
- The ssh-agent of the workstation is forwarded through the jump host to the
  sandbox; the jump host never gets it.

## How it works

### `agent-containers box up [BOX_DIR]`

1. Downloads gVisor into `bin/` of this repository if missing, and checks
   its checksum.
2. Writes `run/runsc-rootless` (runsc with `--ignore-cgroups`) in the box.
3. Writes `run/authorized_keys` from `ssh-add -L`.
4. Clones `REPO_URL` into `workspace/<name>` if the clone is missing (see
   [Workspace](#workspace)).
5. Builds the base its `FROM` line names (`platform/base/<distribution>/`
   with `VERSION`), then `agent-containers-<box>-sandbox` from the box's
   Dockerfile and `agent-containers-gateway` from `platform/gateway/`, with
   `podman build`, and pulls missing sidecar images. Build output shows
   only when a build fails. Writes the gateway's rules into `run/gateway/`.
6. Stops if `agent-containers-ssh-access` is missing (the jump host must run
   first).
7. Writes the box's units (see [Units](#units)) and runs `systemctl --user
   daemon-reload`.
8. Restarts the box's services. systemd starts the networks, the sidecars
   and the init container, then the sandbox: it waits until the init
   container is done and sidecars that declare `Notify=healthy` are
   healthy. The sandbox declares it too, so the restart returns once the
   sandbox takes logins (see the health checks under [Units](#units)).
9. Reports whether the init container succeeded, checks that the sandbox
   runs on runsc, that its only default route is the gateway and that
   keep-id is in effect, then logs in through the jump host the way a
   client does.

`box down` stops the services, removes the units and the box's networks.
Volumes and the workspace stay; `box up` brings the box back as it was.

`box status` and `box list` only read. `box list` shows every box with
units on this host (each that had a `box up`), and with `[boxes] dir` in the
host configuration also those after `box down` or before their first `up`.
Its STATE is the sandbox's: running, starting, restarting (systemd retries
after a failure), stopping, stopped, failed, or down (no units). INIT is the
init container's last run, from the journal. `box status` adds when each
part started, the image's build time, and the next step for a box that is
not running, e.g. the `journalctl` command for its logs.

`doctor` checks whether things work, from the bottom up: the host (tools,
Podman and Quadlet, the systemd user manager, subuid/subgid ranges, gVisor,
the host configuration, a key in the ssh-agent), the jump host (with a key
login), access from the network when the jump host listens on 0.0.0.0
(avahi-daemon, nss-mdns, the host's `.local` name), every box (running,
gVisor, keep-id, init, sidecars, a login through the jump host), autostart
of boxes without the jump host, and leftovers: volumes and images of no
known box, untagged images, build containers. Each problem comes with the
next step. It only reads: it never builds, starts, deletes or asks for
root, so the firewall stays unchecked (it names the command to check it).
It exits with 1 if a line is marked ✗. `doctor BOX_DIR` checks the host,
the jump host and that box; `--quick` skips the logins.

`box remove` does the same and then deletes the box's home, the volumes its
sidecars name, its image and `run/`. It asks first, default no; without a
terminal it needs `--yes`. Then it asks whether to delete the SSH host key
too, default no: kept, the box comes back with `box up` with a fresh home
and the same fingerprint, so clients notice nothing (`--hostkey` deletes it
without asking). Last it asks whether to delete the box directory, again
default no, and never without a terminal: the directory holds `workspace/`, whose clone may have work that
was never pushed (the host runs no git there to check). Folders root created
in the container belong to a subuid; remove what is left with
`podman unshare rm -rf <box>`. `jump remove` deletes the jump host's units,
image and `run/`, and the shared network once no box uses it; it asks about
its host key the same way (a new one changes the fingerprint for every
client); `platform/jump/.env` stays.

| `run/` file | Purpose |
|---|---|
| `authorized_keys` | Public keys from `ssh-add -L`, mounted read-only |
| `runsc-rootless` | runsc with `--ignore-cgroups`; the runtime (`--runtime`) of the sandbox and the init container |
| `known_hosts` | Host key of the sandbox, for the login test of `box up` |
| `egress-proxy/` | With an `egress.toml`: the proxy's CA (`ca/`, key included), `Caddyfile` and the sandbox's `environment` |

### Units

Each box is a directory of Quadlet units in
`~/.config/containers/systemd/agent-containers/<box>/`, the jump host in
`…/agent-containers/jump/`. They are generated from `platform/box/`,
`platform/jump/` and the box's `sidecars/`; edit those and run `up` again,
not the units. Podman's generator turns each `X.container` into
`X.service` and each `X.network` into `X-network.service`.

| Unit | From | Role |
|---|---|---|
| `agent-containers-<box>-sandbox.container` | `platform/box/sandbox.container` | the sandbox under gVisor (`--runtime`), keep-id, mounts, networks; `Wants=` and `After=` on the init container and the sidecars |
| `agent-containers-<box>-init.container` | `platform/box/init.container` | the init container: a oneshot, the sandbox's image under gVisor, as `box-user`, with the home volume, out through the gateway |
| `agent-containers-<box>-<name>.container` | `<box>/sidecars/<name>/<name>.container` | a sidecar (crun) |
| `agent-containers-<box>-gateway.container` | `platform/gateway/gateway.container` | the gateway (crun, `NET_ADMIN` in its own namespace, forwarding on), a sidecar of every box |
| `agent-containers-<box>-egress.network`, `-services.network`, `-outbound.network` | `platform/box/*.network` | the box's networks |
| `agent-containers-jump.container`, `agent-containers-jump-ssh-access.network` | `platform/jump/` | the jump host and the shared network |

- `Wants=`, not `Requires=`: restarting a sidecar leaves the sandbox and the
  coding agents in it running.
- **Health checks:** the sandbox is healthy while sshd listens and no login
  hangs before authentication for more than 300 seconds
  (`platform/base/common/sshd/healthcheck`); the egress proxy while Caddy
  listens. Podman checks every 30 seconds; after three failures it kills
  the container and `Restart=on-failure` starts it again. A startup check
  runs every 2 seconds until it passes once. With
  `Notify=healthy` a start counts as done only once the check passes, so
  `box up` and the units after it wait for a box that takes logins.
  `box status` and `doctor` show the state; `podman healthcheck run
  agent-containers-<box>-sandbox` checks at once.
- The prefix keeps a unit from hiding a system unit of the same name.

```sh
systemctl --user list-units 'agent-containers-*'
systemctl --user status agent-containers-<box>-sandbox
journalctl --user -u agent-containers-<box>-sandbox
journalctl --user -u agent-containers-<box>-init      # what the init container did
podman quadlet list
```

### Preparing the home

The home is a volume, and Podman copies the image's home into it only when
the volume is new: what an image adds under `/home/box-user` later stays
hidden. So the image never prepares the home itself; the box's init
container does, before every start of the sandbox, as `box-user` under
gVisor (`platform/base/common/home-init`):

- **Home defaults**, `/etc/agent-containers/home-defaults/` in the image: copied into
  the home when missing there. Existing files, also edited ones, stay.
- **Home setup scripts**, `/etc/agent-containers/home-setup.d/`: run in name
  order when new or changed for this home; a checksum per script is kept
  in `~/.local/state/agent-containers/`. They must be safe to run again.
  A failing script is reported, the others still run, and the sandbox
  starts anyway; `box up` warns.

Templates and boxes fill both with `COPY` in their Dockerfile, from folders
next to it in `sandbox/`: `home-defaults/` and `home-setup.d/`. `claude-dev` uses them for the
cargo config (`~/.cargo/config.toml`, linking with mold), Claude Code's
user settings (`~/.claude/settings.json`: auto mode, no auto memory, no
attribution lines) and Claude Code's installer. An existing box gets a new default or script with its
next `box up`, without a fresh home. What needs root (system packages)
belongs in the Dockerfile; a project's own tools belong in its repository
(e.g. `mise.toml`, `rust-toolchain.toml`).

### Workspace

The coding agent's clone lives on the host in `<box>/workspace/<name>` and
is bind-mounted to `~/workspace` (`/home/box-user/workspace`), inside the
home volume. It is in the host's backup, can be viewed
and edited locally, and is safe from `podman volume prune`.

- **First clone:** `box up` clones `REPO_URL` once, with the host's
  ssh-agent, before the container starts. After that the host never runs
  git in this clone: it belongs to the coding agent, which can write
  `.git/config` (e.g. `core.fsmonitor`) and hooks there. View and edit files
  on the host; if you must run git there, use
  `git -c core.fsmonitor= -c core.hooksPath=/dev/null`; build and test only
  in the container.
- **Owners:** the container runs with `keep-id:uid=1000,gid=1000`. The host
  user, whatever its own uid, is uid 1000 inside (`box-user`), so the
  workspace belongs to `box-user` in the container and everything
  `box-user` creates belongs to the host user. Root in the
  container is a subuid: what root creates in a bind mount does not belong
  to the host user.
- **A clone of your own** for host work is separate from the box's clone;
  the two meet only through the remote.

### Home, host key and volumes

| Volume | Content |
|---|---|
| `agent-containers-<box>-home` | `/home/box-user`: Orca's server and worktrees (`~/orca/workspaces`), dotfiles, logins |
| `agent-containers-<box>-hostkeys` | sshd's host key, created once; a new one means a new fingerprint |

Volumes survive `down` and every restart: Quadlet creates the container anew
at each start and removes it when the box stops.

**Never run `podman volume prune`** (or `podman system prune --volumes`).
Whenever a box is not running (after `down`, after a logout without
autostart, after `systemctl --user stop`), no container uses its volumes,
and prune deletes them: the home with Orca's server and worktrees, and the
host key, which gives the box a new fingerprint. Remove volumes by name:
`podman volume rm agent-containers-<box>-home`.

### Forwarded ssh-agent across reconnects

A forwarded ssh-agent socket lives only as long as its SSH connection. Orca's
server, terminals and coding agents outlive a reconnect, so they use a fixed
path, `~/.ssh/agent.sock`, a symlink that `ssh-agent-relink` keeps pointing
at a live socket:

- `/etc/ssh/sshrc` runs it at each SSH session, preferring that session's
  socket; `/etc/profile.d/ssh-agent-sock.sh` runs it at shell start and sets
  `SSH_AUTH_SOCK` to the link, and `/etc/fish/conf.d/` does the same for
  fish, which does not read `/etc/profile`.
- A live link stays, so a short second session cannot take it over and
  leave it dead.
- A socket counts as live only if `ssh-add -l` reaches it; the file of a
  dropped connection can stay behind.

Processes Orca starts directly (not through bash) get the link as well.

### Git identity

`<box>/gitconfig` is mounted read-only as `/etc/gitconfig`. A
`git config --global` in the container writes `~/.gitconfig` in the home
volume and wins over it.

## Working with Podman by hand

- Start and stop boxes with agent-containers or `systemctl --user`, not with
  `podman start/stop`: systemd owns the containers.
- `podman exec`, `inspect` and `logs` on `agent-containers-<box>-sandbox` work as
  usual; the container stored the path of its runtime.
- A runsc container by hand: `podman --runtime <box>/run/runsc-rootless run
  --security-opt label=disable …`.
- `podman update` on the sandbox stores its change and then fails with "cgroup
  cannot be nil": rootless runsc has no cgroups to update.
- `podman cp` into the sandbox does not work (the file system is inside gVisor);
  write files with `podman exec -i … sh -c 'cat > …'`.
- `podman inspect` shows `UsernsMode=private` for the sandbox although keep-id is
  in effect.

## Known limitations

- No CPU or memory limits for the sandbox yet: rootless runsc cannot set
  up cgroups, so the sandbox would not see its limits (see
  `docs/findings.md`, "Resource limits"). Sidecars (crun) take limits from
  their unit (e.g. `MemoryMax=` in `[Service]`, or `PodmanArgs=--memory`).
- All sandboxes share `agent-containers-ssh-access` and can reach each
  other's port 22.
- The internet is open to the sandbox (see [Gateway](#gateway) for why),
  DNS included; only private ranges are closed.
- `ssh-access` without a default route takes effect only for a network
  created with it: Podman keeps an existing one as it is. On a host set up
  before, remove it once with all boxes and the jump host down (`box down`
  each, `jump down`, `podman network rm agent-containers-ssh-access`), then
  `jump up` and `box up`. `box up` and `doctor` report a sandbox with a
  default route past its gateway.
- Orca's worktrees are in the home volume and not safe from
  `podman volume prune` whenever the box is not running.

## Experiments

Scripts that test the substrate (gVisor, Podman, networking), not this
repository's code. Their results are the evidence in
[findings.md](findings.md); run them again after an update of gVisor or
Podman.

```sh
experiments/sidecar-network.sh <box>   # gVisor container <-> sidecar, with and without network=host
experiments/network-matrix.sh <box>    # published-port variants for a gVisor container
experiments/quadlet.sh                  # a throwaway box as Quadlet units (systemd)
experiments/gateway.sh <box>           # a gateway that keeps a gVisor container out of the LAN
```

The first two need a box that was started once (for its
`run/runsc-rootless`) and the image `agent-containers-base:ubuntu-26.04`;
`quadlet.sh` needs the jump host.
