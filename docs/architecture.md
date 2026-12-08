# Architecture

How agent-containers is built and how its parts work together. Commands
and files are listed in [reference.md](reference.md); why each part is
there for security, in [security.md](security.md); what was tested on
the way, in [findings.md](findings.md).

The coding agent works in a gVisor sandbox and sees neither your SSH key
nor a token. Clients reach the sandbox only through the host's jump host.
Git, `gh` and `glab` reach GitHub and GitLab through the box's egress
proxy, the only part that gets the token, at its start, from the host's
Secret Service. Everything else leaves through the box's gateway, which
keeps the sandbox out of the LAN.

## Overview

```mermaid
%%{init: {"theme": "neutral", "flowchart": {"htmlLabels": false, "curve": "step"}}}%%
flowchart LR
  ws["Workstation<br/>Orca, terminal"]
  subgraph host["Host"]
    jump["jump (crun)<br/>forwarding only"]
    subgraph box["Box"]
      sb["sandbox (gVisor)<br/>sshd, coding agent"]
      proxy["egress-proxy (crun)<br/>Caddy, own CA"]
      sec["Podman secret<br/>attributes only"]
      gw["gateway (crun)<br/>nftables"]
    end
    ss["Secret Service<br/>e.g. KeePassXC"]
  end
  hoster["GitHub, GitLab"]
  net["Internet"]
  lan["LAN, host"]

  ws -- "ssh -J" --> jump
  jump -- "port 22" --> sb
  sb -- "HTTPS" --> proxy
  proxy -- "+ token" --> hoster
  sec -- "secret-tool lookup" --> ss
  sec -- "token at start" --> proxy
  sb -. "no token" .-> gw
  gw -. "forwards" .-> net
  gw -- "dropped" --x lan
  linkStyle 3,4,5 stroke:#ff7a1a,stroke-width:3px
```

Arrows point from the caller. Orange marks the token: at the proxy's
start, Podman reads it through the secret's driver from the Secret Service
and hands it to the proxy, which adds it only to requests to the hosters.
The dotted arrows are the sandbox's other way out: through the box's
gateway to the internet, never to private ranges (LAN, host, other
container networks) except what the box's `gateway.toml` allows.

## Containers and networks

```
Host
│  JUMP_BIND:JUMP_PORT ── rootlessport ──► jump (crun): key login for user jump, forwarding only
│
├── network agent-containers-ssh-access (owned by jump, no default route): jump and the sandboxes of all boxes
│     └── ssh -J jump@<host>:<port> box-user@<SANDBOX_HOSTNAME>
├── network agent-containers-<box>-outbound (default route to the gateway): sandbox, init container, gateway
├── network agent-containers-<box>-egress (bridge, internet): gateway, egress proxy
└── network agent-containers-<box>-services (internal, no internet): sandbox, egress proxy, sidecars
```

| Container | Runtime | Role |
|---|---|---|
| `jump` | crun | The host's only SSH port. User `jump`, no shell, forwarding only to port 22. One per host. |
| `sandbox` | runsc (gVisor's own network stack) | sshd, Orca's server, coding agents, the clone. Named `SANDBOX_HOSTNAME` on `ssh-access`. |
| `init` | runsc | Prepares the home before each start of the sandbox, then exits. |
| `gateway` | crun | The sandbox's and the init container's route to the internet; drops private ranges. |
| `egress-proxy` | crun | With `egress.toml`: adds the tokens on the way to the hosters. |
| Sidecars | crun | Test services, only on `services`. |

The sandbox publishes no port; the jump host reaches its sshd over
`ssh-access`. The sandbox runs sshd as root inside gVisor; logins are
`box-user`.

## Units

Each box is a directory of Quadlet units in
`~/.config/containers/systemd/agent-containers/<box>/`, the jump host in
`…/jump/`. agent-containers renders them from templates and runs
`systemctl --user daemon-reload`; Podman's generator turns each
`X.container` into `X.service` and each `X.network` into
`X-network.service`. Quadlet creates each container anew at every start
(`--rm`) and removes it when it stops; volumes stay.

| Unit | Template | Role |
|---|---|---|
| `agent-containers-<box>-sandbox.container` | `platform/box/sandbox.container` | The sandbox: gVisor, keep-id, mounts, networks |
| `agent-containers-<box>-init.container` | `platform/box/init.container` | The init container: a oneshot with the sandbox's image, as `box-user`, with the home volume |
| `agent-containers-<box>-gateway.container` | `platform/gateway/gateway.container` | The gateway: `NET_ADMIN` in its own namespace, forwarding on |
| `agent-containers-<box>-egress-proxy.container` | `platform/sidecars/egress-proxy/egress-proxy.container` | The egress proxy, with `egress.toml` only |
| `agent-containers-<box>-<name>.container` | `<box>/sidecars/<name>/<name>.container` | A sidecar named in `SIDECARS` |
| `agent-containers-<box>-outbound.network`, `-egress.network`, `-services.network` | `platform/box/*.network` | The box's networks |
| `agent-containers-jump.container`, `agent-containers-jump-ssh-access.network` | `platform/jump/` | The jump host and the shared network |

**Order:** the sandbox `Wants=` and starts `After=` the init container and
every sidecar (gateway and egress proxy included); the init container
wants the gateway. `Wants=`, not `Requires=`: a restarting sidecar leaves
the sandbox and its coding agents running, and a failed init does not
block it. With autostart, only the sandbox unit has an `[Install]`
section; it pulls in the rest.

**Health checks:** Podman runs each check in the container. A startup
check runs every 2 seconds until it passes once; after that the check
runs every 30 seconds, and three failures kill the container, which
`Restart=on-failure` starts again. With `Notify=healthy` a start counts as
done only once the startup check passes, so units after it, and `box up`,
wait.

| Unit | Healthy when | Other settings |
|---|---|---|
| sandbox | sshd listens on port 22 and no login hangs before authentication for more than 300 s (`platform/base/common/sshd/healthcheck`) | Grace period 60 s |
| gateway | its nftables table is loaded | Its entrypoint deletes its own default route into `outbound` |
| egress proxy | Caddy listens on 443 | Waits for the Secret Service without a time limit; a failed start is retried every 30 s, without a limit |
| init | — | A oneshot; up to 15 minutes (installers) |
| jump | — | `Restart=on-failure` |

```sh
systemctl --user list-units 'agent-containers-*'
systemctl --user status agent-containers-<box>-sandbox
journalctl --user -u agent-containers-<box>-sandbox
journalctl --user -u agent-containers-<box>-init      # what the init container did
podman healthcheck run agent-containers-<box>-sandbox
```

**Rendering:** every template sees the same values (`${BOX_NAME}`,
`${BOX_DIR}`, the network names …). Unknown `${…}` and systemd's `%`
specifiers stay as written. Values come from the box directory and the
CLI, never from the environment of the sandbox.

## `box up`

Runs on the host as you, with your git and your ssh-agent:

1. Installs the gVisor release `platform/gvisor.toml` pins into `bin/`,
   if `bin/` holds another or none, and checks the download against the
   SHA-512 in that file.
2. Writes `run/runsc-rootless` (runsc with `--ignore-cgroups`) and
   `run/authorized_keys` from `ssh-add -L`.
3. Clones `REPO_URL` into `workspace/<name>` if the clone is missing, with
   your SSH key. The host never runs git there again.
4. Chooses the outbound subnet (once per network) and writes the
   gateway's rules from `gateway.toml` into `run/gateway/gateway.nft`.
5. With `egress.toml`: writes the CA, the Caddyfile and the sandbox's
   environment; checks with `secret-tool lookup` that each token exists (a
   locked Secret Service asks to unlock); creates one Podman secret per
   hoster with the attributes only; warns if `ForwardAgent` is on for the
   box's hostname.
6. Builds the base its `FROM` line names, the sandbox image and the
   gateway's image with `podman build` (output only on failure), and
   pulls missing sidecar images.
7. Stops if `agent-containers-ssh-access` is missing (the jump host must
   run first).
8. Writes the units, deletes units of the box it no longer renders, and
   runs `daemon-reload`.
9. Restarts the box's services. systemd starts the networks, the gateway,
   the sidecars and the init container, then the sandbox; the restart
   returns once the sandbox is healthy.
10. Deletes the Podman secrets of hosters `egress.toml` no longer names.
11. Checks: the init container succeeded, the sandbox runs on runsc, its
    only default route is the gateway, keep-id is in effect, and a login
    through the jump host works the way a client logs in.
12. Reports the autostart state.

`box down` stops the services and removes the units and the box's
networks. Volumes, workspace, `run/` and the Podman secrets stay; `box up`
brings the box back as it was.

## Login on the host (autostart)

With `AUTOSTART=yes`, without a command:

1. systemd starts the sandbox unit; `Wants=` pulls in the gateway, init,
   the proxy and the networks.
2. init copies missing home defaults and runs new or changed setup
   scripts, under gVisor.
3. The proxy needs its token. While the Secret Service is not running, its
   start fails and systemd retries every 30 seconds; while it is locked,
   the lookup opens the unlock dialog and the start waits.
4. The sandbox starts once the proxy's start has ended, in either way:
   - The start failed (no Secret Service): the sandbox starts at once.
     Git over HTTPS works from the proxy's next try on.
   - The start waits for the unlock: the sandbox starts after it.

Nothing checks the box at login (runtime, keep-id, login); the logs are in
the journal. The units and images are those of the last `box up`: a `git
pull` of this repository reaches a box only with its next `box up`.

## Preparing the home

The home is a volume, and Podman copies the image's home into it only when
the volume is new: what an image adds under `/home/box-user` later stays
hidden. So the image never prepares the home itself; the init container
does, before every start of the sandbox, as `box-user` under gVisor
(`platform/base/common/home-init`):

- **Home defaults**, `/etc/agent-containers/home-defaults/` in the image:
  files and symlinks copied into the home when missing there. Existing
  files, also edited ones, stay.
- **Home setup scripts**, `/etc/agent-containers/home-setup.d/`: regular
  files run with `sh` in the home (the shebang is ignored), in name order,
  when new or changed for this home. A checksum per script name is kept
  in `~/.local/state/agent-containers/home-setup/`; a renamed script runs
  again. They must be safe to run again. A failing script is reported,
  the others still run, the sandbox starts anyway, and `box up` warns.

An existing box gets a new default or script with its next `box up`.
The init container is only on `outbound`: setup scripts reach the
internet through the gateway, but not the egress proxy (no token) or the
sidecars.

## Workspace, home and volumes

The coding agent's clone lives on the host in `<box>/workspace/<name>`,
bind-mounted to `~/workspace` inside the home volume. It is in the host's
backup, can be read and edited on the host, and is safe from `podman
volume prune`.

The container runs with `keep-id:uid=1000,gid=1000`: the host user,
whatever its own uid, is uid 1000 (`box-user`) inside. Files `box-user`
creates belong to you on the host; files root creates belong to a subuid.
`podman inspect` shows `UsernsMode=private` even so; `box up` checks the
effect instead.

| Volume | Content |
|---|---|
| `agent-containers-<box>-home` | `/home/box-user`: Orca's server and worktrees, dotfiles, logins, tools from mise and rustup |
| `agent-containers-<box>-hostkeys` | sshd's host key, created by the entrypoint once |

Volumes survive `down` and every restart; `box remove` deletes the home
and asks about the host key.

`<box>/gitconfig` is mounted read-only as `/etc/gitconfig`. A `git config
--global` in the sandbox writes `~/.gitconfig` in the home volume and wins
over it.

## Forwarded ssh-agent

A forwarded ssh-agent socket lives only as long as its SSH connection.
Orca's server, terminals and coding agents outlive a reconnect, so they
use a fixed path, `~/.ssh/agent.sock`, a symlink that `ssh-agent-relink`
keeps pointing at a live socket:

- `/etc/ssh/sshrc` runs it at each SSH session, preferring that session's
  socket; `/etc/profile.d/ssh-agent-sock.sh` runs it at shell start and
  sets `SSH_AUTH_SOCK` to the link, and `/etc/fish/conf.d/` does the same
  for fish.
- A live link stays, so a short second session cannot take it over and
  leave it dead. A socket counts as live only if `ssh-add -l` reaches it.

With the egress proxy, use `ForwardAgent no` ([why](security.md#ssh-access)).

## Gateway

- **Subnet:** a `/24` from `10.90.0.0/16` that no Podman network and no
  host route uses (`ip -4 route`), searched from a start derived from the
  box name. A box keeps its subnet while its `outbound` network exists.
  The gateway has the fixed address `.2`; other containers get addresses
  from the upper half (`IPRange`).
- **Routes:** `outbound` has `no_default_route` and one route
  `0.0.0.0/0` to the gateway; the gateway deletes its own default route
  into `outbound` and leaves through `egress`.
- **Rules:** `platform/gateway/gateway.nft`, with the subnet and the
  `gateway.toml` exceptions filled in by `box up`, loaded by the
  entrypoint. The forward chain accepts answers, drops what does not come
  from the subnet, accepts the exceptions, drops private ranges, accepts
  the rest; masquerade on the way out; IPv6 forwarding dropped.
- **DNS** does not pass the gateway: the sandbox asks Podman's resolver on
  its networks, which asks the host's.
- A VPN that comes up after the subnet was chosen is not checked against
  it.

## Egress proxy

### What `box up` writes

| Where | What |
|---|---|
| `run/egress-proxy/ca/` | A CA valid only for the hosters' names (name constraints): `github.com` with its subdomains, `api.githubcopilot.com`, the GitLab host. 10 years; made again when the names change. Only the proxy mounts the key. |
| `run/egress-proxy/Caddyfile` | `platform/sidecars/egress-proxy/Caddyfile` plus one part per hoster (`github.caddy`, `gitlab.caddy`) |
| `run/egress-proxy/environment` | For the sandbox: `NODE_EXTRA_CA_CERTS`; with `api`, placeholder tokens `GH_TOKEN`, `GITLAB_TOKEN` (the CLIs need one to run; the proxy replaces it), and `GITLAB_HOST` for a self-managed GitLab; `insteadOf` from `git@<host>:` to `https://<host>/` as `GIT_CONFIG_*` variables, so the box's `gitconfig` stays as it is |
| Podman secrets `agent-containers-<box>-<hoster>` | Attributes of the Secret Service entry, read by `platform/host/secret-service-driver.sh`, which `box up` installs to `~/.local/share/agent-containers/`. A secret names its driver by path and needs it to be deleted again. |

The sandbox mounts the CA's certificate into
`/usr/local/share/ca-certificates/` and the environment file into
`/etc/agent-containers/environment.d/`, both read-only. Its entrypoint
runs `update-ca-certificates` and adds the environment to
`/etc/environment` (pam_env), so SSH sessions get it.

### Names and the way out

In the sandbox the hosters' names resolve to the proxy: they are aliases
of the proxy on the `services` network. They resolve to the proxy inside
the proxy too, so Caddy looks the real addresses up from `9.9.9.9` and
`1.1.1.1`, IPv4 only (the box's networks have no IPv6). The proxy starts
with the token as an environment variable; its entrypoint builds the
Basic auth values for git from it.

### A `git push` from the box

```mermaid
%%{init: {"theme": "neutral"}}%%
sequenceDiagram
  participant git as git in the sandbox
  participant proxy as egress-proxy
  participant hoster as GitHub
  Note over git: remote git@github.com:owner/repo<br/>insteadOf turns it into https://github.com/…
  git->>proxy: HTTPS to github.com (resolves to the proxy)
  Note over git,proxy: TLS with the proxy's CA,<br/>valid only for the hosters' names
  proxy->>proxy: path in repos? add the token
  proxy->>hoster: request with token (IPv4)
  hoster-->>git: answer, through the proxy
```

GitHub takes a token for git only as Basic auth
(`x-access-token:<token>`), for the API as Bearer; GitLab for git as
Basic auth (`oauth2:<token>`), for the API as Bearer. Without `api`, the APIs answer
what they answer anyone (GitHub: 60 requests an hour per address, shared
with the host).

## A client connects

1. The client runs `ssh -J jump@<host>:2222 box-user@<SANDBOX_HOSTNAME>`.
2. The jump host accepts keys only, has no shell and forwards only to
   port 22; it sees only encrypted data.
3. The sandbox's sshd checks `run/authorized_keys` and shows the host key
   from the `hostkeys` volume.
4. Orca starts its server in the home, which survives rebuilds of the
   image.

## Each component knows only its part

| Component | Runs | Does | Holds | Never sees |
|---|---|---|---|---|
| agent-containers | host, as you | builds images, writes units, creates secrets, clones once | units, `run/` (with the CA key), the driver | the token, except in memory for one check during `box up` |
| systemd + Quadlet | host, user session | turns units into services, starts them at login | units | secrets |
| Secret Service | host, your session | hands out tokens by attributes | the tokens | — |
| Podman secret | host, Podman | refers to the entry through the driver | `service … box … key …` | the value: nothing on disk |
| egress-proxy | container, crun | adds the token per path, TLS with its own CA | the token in its environment, the CA key | your SSH key |
| sandbox | container, gVisor | sshd, coding agent, Orca's server, the clone | home, workspace, the CA's certificate | token, CA key, a container API; your SSH key unless forwarded |
| init | container, gVisor | prepares the home, then exits | nothing | token |
| gateway | container, crun | forwards, masquerades, drops private ranges | its rules | token, the content of TLS connections |
| jump | container, crun | the host's only SSH port | its host key, `authorized_keys` | the content of connections |
