# Architecture

How agent-containers is built and how its parts work together. Commands
and files are listed in [reference.md](reference.md); why each part is
there for security, in [security.md](security.md); what was tested on
the way, in [findings.md](findings.md).

The parts and how they fit together are introduced in
[concepts.md](concepts.md), with an overview diagram; this page goes into
each of them.

## Containers and networks

```
Host
│  JUMP_BIND:JUMP_PORT ── rootlessport ──► jump (crun): key login for user jump, forwarding only
│
├── network agent-containers-ssh-access (owned by jump, no default route): jump and the sandboxes of all boxes
│     └── ssh -J jump@<host>:<port> box-user@<hostname>
├── network agent-containers-<box>-outbound (default route to the gateway): sandbox, init-home, init-workspace, gateway
├── network agent-containers-<box>-egress (bridge, internet): gateway, egress proxy, SSH proxy
├── network agent-containers-<box>-services (internal, no internet): sandbox, init-workspace, egress proxy, sidecars
└── network agent-containers-<box>-git-ssh (internal, with SSH repositories): sandbox, init-workspace, SSH proxy
```

| Container | Runtime | Role |
|---|---|---|
| `jump` | crun | The host's only SSH port. User `jump`, no shell, forwarding only to port 22. One per host. |
| `sandbox` | runsc (gVisor's own network stack) | sshd, Orca's server, coding agents, the repositories. Named `hostname` (`box.toml`) on `ssh-access`. |
| `init-home` | runsc | Prepares the home before each start of the sandbox, then exits. |
| `init-workspace` | runsc | With repositories in `repos.toml`: clones the missing ones before each start of the sandbox, then exits. |
| `gateway` | crun | The sandbox's and the init containers' route to the internet; drops private ranges. |
| `egress-proxy` | crun | With tokens in `repos.toml` or `api_keys` in `box.toml`: adds them on the way to the hosters and APIs. |
| `ssh-proxy` | crun | With SSH repositories in `repos.toml`: runs git's commands at the git host with the repository's key. |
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
| `agent-containers-<box>-init-home.container` | `platform/box/init-home.container` | The init container init-home: a oneshot with the sandbox's image, as `box-user`, with the home volume |
| `agent-containers-<box>-init-workspace.container` | `platform/box/init-workspace.container` | The init container init-workspace, when `repos.toml` lists a repository: a oneshot with the sandbox's image, as `box-user`, with the workspace, `run/repos` and the proxy's CA for git |
| `agent-containers-<box>-gateway.container` | `platform/gateway/gateway.container` | The gateway: `NET_ADMIN` in its own namespace, forwarding on |
| `agent-containers-<box>-egress-proxy.container` | `platform/sidecars/egress-proxy/egress-proxy.container` | The egress proxy, when `repos.toml` needs a token or `box.toml` has `api_keys` |
| `agent-containers-<box>-ssh-proxy.container`, `-git-ssh.network` | `platform/sidecars/ssh-proxy/ssh-proxy.container`, `platform/box/git-ssh.network` | The SSH proxy and its network, when `repos.toml` has an SSH repository |
| `agent-containers-<box>-<name>.container` | `<box>/sidecars/<name>/<name>.container` | A sidecar named in `sidecars` |
| `agent-containers-<box>-outbound.network`, `-egress.network`, `-services.network` | `platform/box/*.network` | The box's networks |
| `agent-containers-jump.container`, `agent-containers-jump-ssh-access.network` | `platform/jump/` | The jump host and the shared network |

**Order:** the sandbox `Wants=` and starts `After=` the init containers
and every sidecar (gateway and egress proxy included); init-home wants the
gateway, init-workspace the gateway and the egress proxy. `Wants=`, not `Requires=`: a restarting sidecar leaves
the sandbox and its coding agents running, and a failed init does not
block it. With autostart, only the sandbox unit has an `[Install]`
section; it pulls in the rest.

**Health checks:** Podman runs each check in the container. A startup
check runs every 2 seconds until it passes once; after that the check
runs every 30 seconds, and three failures in a row (the sandbox: five,
each with up to 20 seconds) kill the container, which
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
journalctl --user -u agent-containers-<box>-init-home # what init-home did
podman healthcheck run agent-containers-<box>-sandbox
```

**Rendering:** every template sees the same values (`${BOX_NAME}`,
`${BOX_DIR}`, the network names …). Unknown `${…}` and systemd's `%`
specifiers stay as written. Values come from the box directory and the
CLI, never from the environment of the sandbox.

## `box up`

Runs on the host as you, with your ssh-agent. First it checks the box's
[identity](#box-identity): writes `.box-id` if there is none, refuses a
copied directory or a name another box has, records the box, and after a
rename removes what the former name left. Then:

1. Installs the gVisor release of the box's channel (`gvisor` in
   `box.toml`; `platform/gvisor.toml` names the releases) into
   `bin/gvisor/<release>/`, unless it is there, and checks the download
   against the SHA-512 in that file. Releases sit side by side and are
   never replaced in place.
2. Writes `run/runsc-rootless` (that release's runsc with
   `--ignore-cgroups`) and `run/authorized_keys` from `ssh-add -L`.
3. Writes `run/repos`, the list init-workspace clones from ([how](#cloning-the-repositories)). The host runs no git.
4. Chooses the outbound subnet (once per network) and writes the
   gateway's rules from `gateway.toml` into `run/gateway/gateway.nft`.
5. With the egress proxy: writes the CA, the Caddyfile and the sandbox's
   environment, and copies the CAs of the self-managed hosts it uses; checks with `secret-tool lookup` that each token exists (a
   locked Secret Service asks to unlock) and with `secret-tool search`
   that exactly one entry matches; creates one Podman secret per token
   with the attributes only; warns if `ForwardAgent` is on for the box's
   hostname.
6. With the SSH proxy: writes its routes and the sandbox's ssh settings;
   adds a git host missing in `~/.config/agent-containers/ssh_known_hosts`
   (GitHub's keys from its API, any other's by `ssh-keyscan` once you
   confirmed the fingerprints), once for every box; merges a box's own
   `ssh_known_hosts` from before into it;
   checks each key and creates its Podman secret, as for tokens.
7. Builds the base its `FROM` line names, the sandbox image, the
   gateway's image and, with SSH repositories, the SSH proxy's with
   `podman build` (output only on failure), and pulls missing sidecar
   images. Reads the SSH proxy's host key from its volume (made there
   once by its image) for the sandbox's known_hosts.
8. Stops if `agent-containers-ssh-access` is missing (the jump host must
   run first).
9. Writes the units, deletes units of the box it no longer renders, and
   runs `daemon-reload`.
10. Restarts the box's services. systemd starts the networks, the gateway,
    the sidecars and the init containers, then the sandbox; the restart
    returns once the sandbox is healthy.
11. Deletes the box's Podman secrets no token or key of `repos.toml` uses.
12. Checks: the init containers succeeded, the sandbox runs on runsc, its
    only default route is the gateway, keep-id is in effect, and a login
    through the jump host works the way a client logs in.
13. Reports the autostart state.

`box down` stops the services and removes the units and the box's
networks. Volumes, `run/` and the Podman secrets stay; `box up`
brings the box back as it was.

## Login on the host (autostart)

With `autostart = true`, without a command:

1. systemd starts the sandbox unit; `Wants=` pulls in the gateway, the
   init containers, the proxies and the networks.
2. init-home copies missing home defaults and runs new or changed setup
   scripts, under gVisor.
3. The egress proxy needs its tokens, the SSH proxy its keys. While the
   Secret Service is not running, a proxy's start fails and systemd
   retries every 30 seconds; while it is locked, the lookup opens the
   unlock dialog and the start waits.
4. init-workspace starts once the proxies' starts have ended, and the
   sandbox after it:
   - Nothing missing: init-workspace ends at once.
   - A repository through a proxy is missing and that proxy is not
     reachable (no Secret Service): init-workspace waits until a later
     try of the proxy succeeds, clones, and the sandbox starts after it
     ([tested](findings.md#the-ssh-proxy-as-a-boxs-sidecar)).
   - A proxy's start waits for the unlock: everything after it waits
     too.

Nothing checks the box at login (runtime, keep-id, login); the logs are in
the journal. The units and images are those of the last `box up`: a `git
pull` of this repository reaches a box only with its next `box up`.

## Preparing the home

The home is a volume, and Podman copies the image's home into it only when
the volume is new: what an image adds under `/home/box-user` later stays
hidden. So the image never prepares the home itself; init-home does,
before every start of the sandbox, as `box-user` under gVisor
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
init-home is only on `outbound`: setup scripts reach the
internet through the gateway, but not the egress proxy (no token) or the
sidecars.

## Cloning the repositories

init-workspace clones each repository of `repos.toml` whose directory in
`/workspace/repos` (the repos volume) is missing, before every start of the sandbox, as `box-user`
under gVisor (`platform/base/common/workspace-init`). `box up` writes the
list into `run/repos`, one line `<name> <way> <url>` per repository:

- `proxy`: an https URL on a host with a type; through the egress proxy,
  which adds the token. The hosters' names resolve to the proxy on
  `services`; git trusts the proxy's CA through `GIT_SSL_CAINFO`, nothing
  else in the container does. While the proxy is not reachable, it
  waits.
- `direct`: an https URL on another host; over `outbound`, without a
  token.
- `ssh`: an SSH URL; through the SSH proxy, which holds the key. The
  git hosts' names lead there by the ssh settings the box mounts
  ([how](#ssh-proxy)); while the proxy is not reachable, it waits.

A clone goes into a hidden directory first and gets its name when it is
complete. A directory that exists belongs to the coding agent, but for
the URL of its remote `origin`: if its scheme, host or path differ from
`repos.toml`, init-workspace sets it (`git remote set-url`, in the box)
and `box up` shows that as a warning. Another form of the same URL (with
or without `.git`, `git@host:` or `ssh://git@host/`) stays. Nothing
rewrites between HTTPS and SSH otherwise: each remote takes the way of
its scheme. A failure is
reported, the other repositories still run, and the unit ends as failed;
the sandbox starts anyway and `box up` warns. Nothing missing: it ends at
once (0.3 s measured). The host never runs git on the repositories: the
coding agent can write `.git/config` and hooks there.

## Workspace, home and volumes

The repositories live in the repos volume, at `/workspace/repos/<name>`,
outside the home. `/workspace` itself belongs to root (755): a write
outside its mounts fails instead of vanishing with the container, and it
leaves room for other mounts later. The base image has `/workspace/repos`
owned by `box-user`, which a new volume copies on its first mount,
whoever mounts it ([findings](findings.md#the-repositories-in-a-volume-at-workspacerepos)).
There is no `WORKDIR`: a login starts in the home. Files go in and out
with `box file` over SSH ([usage](usage.md#exchange-files)).

The container runs with `keep-id:uid=1000,gid=1000`: the host user,
whatever its own uid, is uid 1000 (`box-user`) inside. The files of the
box directory mounted into it belong to `box-user`; what `box-user`
writes into a volume belongs to you on the host (under
`~/.local/share/containers/storage/volumes/`), what root writes to a
subuid. `podman inspect` shows `UsernsMode=private` even so; `box up`
checks the effect instead: `run/authorized_keys` must belong to uid 1000
inside.

| Volume | Content |
|---|---|
| `agent-containers-<box ID>-home` | `/home/box-user`: Orca's server and worktrees, dotfiles, logins, tools from mise and rustup |
| `agent-containers-<box ID>-repos` | `/workspace/repos`: the repositories of `repos.toml`, cloned by init-workspace, and what the coding agent does in them |
| `agent-containers-<box ID>-hostkeys` | sshd's host key and the sandbox's machine id (written to `/etc/machine-id` at every start, so it outlives image builds), created by the entrypoint once |

Volumes survive `down` and every restart, not `podman volume prune` while
the box is not running. `box remove` deletes the home and asks about the
host key and the repositories (default: keep); the next `box up` of the
same directory takes kept ones back.

## Box identity

A box has a name (`name` in `box.toml`) and a box ID (`.box-id`, 12
random hexadecimal digits). The name names what `box up` makes again
each time: units, containers, networks, image, Podman secrets. The ID
names what must outlive that: the volumes, and the box's entries in the
Secret Service. So a box can be renamed and keeps its home, repositories,
host key and tokens.

The ID lives in the box directory and travels with it, also into a copy
made with `cp -r`, which would then share the volumes. So the host keeps
a record per ID, `~/.local/state/agent-containers/boxes/<box ID>`: the
directory and the name of its last `box up`. `box up` and `box autostart`
check the box against the records first:

| The record of the box's ID names | Then |
|---|---|
| this directory | the box; a different name in it is a rename |
| another directory that still holds the ID | this one is a copy: refused, pointing to `box copy`, which gives a new ID |
| another directory that no longer holds it | the box moved: the record follows it |
| nothing | a new box, or one from before the records: recorded |

A name is taken while a record or a box's units name it and its directory
still exists and still has that name; so the name of a box after `down`
stays taken. After a rename, `box up` removes the units, networks, image
and Podman secrets of the former name, unless another box has taken it
since. The record is only a cache: lost, the next `box up` writes it
again; without `.box-id`, `box up` writes a new ID, and the box starts
with empty volumes (the former ones stay, and `doctor` names them).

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
| `run/egress-proxy/ca/` | A CA valid only for the hosters' names (name constraints): `github.com` with its subdomains, `api.githubcopilot.com`, the GitLab host, the hosts of `api_keys` and `logins`. 10 years; made again when the names change. Only the proxy mounts the key. |
| `run/egress-proxy/upstream-ca/<host>.crt` | The CA of each self-managed host the box uses that has `ca` in [config.toml](reference.md#host-configuration), which the proxy checks the host's certificate against; mounted at `/etc/caddy/upstream-ca/` |
| `run/egress-proxy/Caddyfile` | `platform/sidecars/egress-proxy/Caddyfile` plus one part per hoster (`github.caddy`, `gitlab.caddy`), one site per API key, which sets its header on every request, and the sites of each login |
| `run/egress-proxy/logins.json` | With `logins`: the keeper's settings, from `platform/sidecars/egress-proxy/logins.toml` |
| `~/.config/systemd/user/agent-containers-<box>-login-sync.{service,timer}` | With `logins`: the copy of each refresh token into the Secret Service, every minute while the proxy runs |
| `run/egress-proxy/environment` | For the sandbox: `NODE_EXTRA_CA_CERTS`; with `api`, placeholder tokens `GH_TOKEN`, `GITLAB_TOKEN` (the CLIs need one to run; the proxy replaces it), and `GITLAB_HOST` for a self-managed GitLab (the host without its port: glab takes a repository's project only from a remote on that host, and the proxy serves the host on 443 too); the placeholder of each API key's `env` |
| Podman secrets `agent-containers-<box>-<hoster>`, `…-key-<host>` | Attributes of the Secret Service entry, read by `platform/host/secret-service-driver.sh`, which `box up` installs to `~/.local/share/agent-containers/`. A secret names its driver by path and needs it to be deleted again. |

The sandbox mounts the CA's certificate into
`/usr/local/share/ca-certificates/` and the environment file into
`/etc/agent-containers/environment.d/`, both read-only. Its entrypoint
runs `update-ca-certificates` and adds the environment to
`/etc/environment` (pam_env), so SSH sessions get it.

### Names and the way out

In the sandbox the hosters' names resolve to the proxy: they are aliases
of the proxy on the `services` network. They resolve to the proxy inside
the proxy too, so Caddy looks the real addresses up from `9.9.9.9` and
`1.1.1.1`, IPv4 only (the box's networks have no IPv6).

A self-managed host ([config.toml](reference.md#host-configuration)) may
live in a LAN or behind a VPN, where public DNS does not know it. Caddy
looks its address up from `169.254.1.1`, pasta's DNS forwarder: it answers like the host's DNS server and knows none of the
aliases ([findings](findings.md#names-of-a-git-host-in-the-lan)). It
connects on the host's https port and checks the certificate against the
host's CA (`tls_trust_pool`), or against the public ones without `ca`.
The proxy serves such a host under its name and, with another port, under
`<host>:<port>` too: git and the links the API returns use the port.
The proxy starts
with each host's token as an environment variable (`TOKEN_<n>`). Its
entrypoint writes the `Authorization` values into a tmpfs that only the
proxy mounts (`/run/egress-tokens/`: `basic-<n>` for git, `bearer-<n>` for
the API with `api = true`, `key-<n>` for an API key in its `format`) and unsets the variables before Caddy starts.
Caddy reads the files at each request (`{file.*}`), so a token can be
replaced while the proxy runs: by rename, as an overwrite in place lets a
request read it half written
([findings](findings.md#secrets-through-an-egress-proxy)).
One path matcher per host in the Caddyfile holds the paths of its https
repositories; the API gets the same token.

The proxy's image (`localhost/agent-containers-egress-proxy`) is Caddy
with Python for the keeper of logins; `box up` builds it.

### Logins

A login has two tokens that change: an access token that expires
within hours, and a refresh token that gets it a new one and is often
replaced at each refresh. So the proxy cannot get them once from the host
like the others. Two kinds:

- **The agent's** (`claude`, `codex`, `gemini`, a `custom_logins` entry
  with `token_endpoint`): the agent logs in itself, and the proxy takes
  the tokens out of the login's own exchanges (below).
- **The proxy's** (a login by `url` of `custom_logins`, a remote MCP server such as Miro's):
  the agent never logs in. `box login` has the keeper log in, Caddy sets
  the access token on every request to the server, and the sandbox gets
  no way to the login at all ([below](#the-proxys-login)).

The agent's login:

```mermaid
%%{init: {"theme": "neutral"}}%%
sequenceDiagram
  participant agent as Claude Code in the sandbox
  participant caddy as egress-proxy: Caddy
  participant keeper as egress-proxy: keeper
  participant provider as platform.claude.com
  participant host as host: login-sync
  agent->>caddy: POST /v1/oauth/token (code, or the refresh placeholder)
  caddy->>keeper: the token endpoint goes to the keeper
  keeper->>provider: the same, with the kept refresh token
  provider-->>keeper: access and refresh token
  keeper->>keeper: both into the tmpfs (rename)
  keeper-->>agent: the answer, with placeholders
  host->>keeper: every minute: podman exec cat
  host->>host: a new refresh token into the Secret Service
```

- Each host of a login is a site: its OAuth metadata
  (`/.well-known/oauth-protected-resource*`,
  `oauth-authorization-server*`, `openid-configuration*`) to the keeper,
  which fetches it and blocks it (`502`) if it names an authorization
  server or token endpoint outside the login; the token endpoint's path
  to the keeper; the rest upstream, the placeholder replaced on the
  login's hosts. The keeper reaches each host through a plain listener
  of Caddy (`8091`, …).
- The keeper passes the client's own `Authorization` at the token
  endpoint (its client secret, if it has one) and keeps only the tokens
  of the answer.
- `keeper.py` listens on `127.0.0.1:8090` in the proxy; the provider's
  names resolve to the proxy itself there, hence Caddy's listeners. It logs grant
  types and status, never values.
- On the login's hosts Caddy replaces only the access placeholder
  (`Authorization: Bearer <placeholder>`) with the content of
  `login-<name>-access`; other credentials pass as they are (Remote
  Control's session token).
- A refresh the provider refuses marks the refresh token as `-`: the host
  then keeps that too, and the agent asks for `/login`.
- When the proxy has started (`ExecStartPost=`), `platform/host/login-sync.sh`
  copies the Secret Service's refresh token into the empty tmpfs; while
  it runs, the timer copies a new one out every minute, and the proxy's
  `ExecStop=` once more before the container goes (Quadlet's own stop
  runs after it). A refresh token is so lost only when the proxy ends
  without a stop (a crash, a power cut) within the minute after a
  refresh.

#### The proxy's login

```mermaid
%%{init: {"theme": "neutral"}}%%
sequenceDiagram
  participant cli as box login (host)
  participant keeper as egress-proxy: keeper
  participant server as mcp.miro.com
  participant browser as browser (host)
  cli->>keeper: podman exec: start miro http://127.0.0.1:<port>/callback
  keeper->>server: register a client
  keeper-->>cli: the URL for the browser (PKCE, state)
  browser->>server: log in
  server-->>browser: back to 127.0.0.1:<port>/callback?code=…
  browser->>cli: the code
  cli->>keeper: podman exec: finish miro <code> <state>
  keeper->>server: the code and the verifier
  server-->>keeper: access and refresh token, kept in the tmpfs
```

- `box up` reads the MCP server's protected-resource metadata, then its
  authorization server's (no token). It tries the well-known URLs first;
  without them it sends the server one request without a token and takes
  the metadata URL its `401` names (`WWW-Authenticate: resource_metadata`,
  RFC 9728), on the server's host only. The MCP spec requires one of the
  two. It keeps the token, authorization
  and registration endpoints in `run/egress-proxy/logins/<name>.json`;
  other commands read only that file. When the server does not answer,
  it uses what it found last; never found, the proxy answers the
  server's host with `503`. It refuses, as the MCP spec requires,
  metadata whose `issuer` is not the authorization server named
  character for character (RFC 8414), and an authorization server
  without PKCE (`S256` in `code_challenge_methods_supported`).
- `box login` reaches no server: it opens a port on the host's
  `127.0.0.1` for the browser's way back and runs the keeper with
  `podman exec`. The code alone is of no use: the PKCE verifier stays in
  the proxy (`login-<name>-pending`). Before the code goes to the keeper
  it checks the answer's `iss` (RFC 9207): one that names another issuer
  is refused, its error not shown; none is refused only where the server
  says it sends one (`authorization_response_iss_parameter_supported`).
- On the server's path (the resource of its metadata, and below; the
  whole host when that is `/`) Caddy sets `Authorization` from
  `login-<name>-access`, whatever the sandbox sends, and removes
  `WWW-Authenticate` from the answers; without that file (just after a
  restart, or after a refused refresh) it answers `503`, as a `401` would
  make the agent try to log in itself. On every host of the login it
  answers `403` to the OAuth metadata and to the token, authorization and
  registration endpoints. So the agent sees a server without a login and
  never starts one.
- When the server answers `403` with `insufficient_scope` (step-up),
  Caddy sends its `WWW-Authenticate` to the keeper (`step_up` snippet,
  `forward_auth` to `/step-up/<name>`), which keeps the scope it asks
  for in `login-<name>-step-up` and answers the agent `403` with a
  pointer to `box login`. A user acts in the browser for every step-up,
  so the proxy asks for nothing itself; the next `box login` asks for
  the published scopes, the last login's and the new ones together (the
  MCP spec's union). The scope asked for stays in `login-<name>-refresh`,
  which the Secret Service keeps, so a login after a restart asks for it
  again.
- On a host of a git hoster (`gitlab.com`, `github.com`) these rules go
  into the hoster's site, before its own (Caddy keeps the order of named
  matchers): one site for the name, as Caddy has one per name.
- On a self-managed host (`config.toml`) a login takes the host's way:
  the site on 443 and its port, `upstream_host` with its port and CA, also
  for the keeper's plain listener. The proxy's aliases and the keeper know
  names without ports; the endpoints the sandbox must not reach are
  matched by name.
- The keeper refreshes the access token itself, 5 minutes before it
  expires and at once when it has none (after a restart). Its refresh
  file holds JSON: the refresh token, the registered client, the expiry.
  A refused refresh token: the access token goes too, and the log says
  `log in again: agent-containers box login <box> <name>`.

### A `git push` from the box

```mermaid
%%{init: {"theme": "neutral"}}%%
sequenceDiagram
  participant git as git in the sandbox
  participant proxy as egress-proxy
  participant hoster as GitHub
  Note over git: remote https://github.com/owner/repo
  git->>proxy: HTTPS to github.com (resolves to the proxy)
  Note over git,proxy: TLS with the proxy's CA,<br/>valid only for the hosters' names
  proxy->>proxy: whose path? add that token
  proxy->>hoster: request with token (IPv4)
  hoster-->>git: answer, through the proxy
```

GitHub takes a token for git only as Basic auth
(`x-access-token:<token>`), for the API as Bearer; GitLab for git as
Basic auth (`oauth2:<token>`), for the API as Bearer. Without `api`, the APIs answer
what they answer anyone (GitHub: 60 requests an hour per address, shared
with the host).

## SSH proxy

git over SSH names the repository only in the command it sends after the
login, inside the encrypted session; a tunnel or jump host sees the host
alone. So the SSH proxy ends SSH itself and picks the key by the path
([findings](findings.md#the-sidecar-ends-ssh-and-picks-the-key-by-path)).

### What `box up` writes

| Where | What |
|---|---|
| `run/ssh-proxy/routes/hosts` | `<port> <host> <host's port>`: one port per git host; the port tells the proxy the host. A host whose URLs name a port (`ssh://git@host:2224/…`) gets that port, as git connects to it (`ssh -p`) whatever ssh_config says; the others one from 2200 up |
| `run/ssh-proxy/routes/repos` | `<host> <path> <key>`: each SSH repository of `repos.toml` and its key's number |
| `run/ssh-proxy/routes/known_hosts` | The box's git hosts' keys, from `~/.config/agent-containers/ssh_known_hosts` (`[host]:port` for a port other than 22) |
| `run/ssh-proxy/ssh_config`, `known_hosts` | For the sandbox and init-workspace: each git host keeps its name (`HostName`), and `nc` carries the connection to `ssh-proxy` on its port (`ProxyCommand`); user `git`, no identity, no agent, checked against the proxy's host key (`HostKeyAlias ssh-proxy`). gh and glab take a remote's host from `HostName`: with `ssh-proxy` there they found no project |
| Podman secrets `agent-containers-<box>-ssh-<host>[-<name>]` | As for tokens: the attributes of the Secret Service entry; `<name>`, the repository's directory, for a deploy key |
| Volume `agent-containers-<box ID>-ssh-proxy-hostkeys` | The proxy's host key, made once |

The sandbox mounts its two files into `/etc/ssh/ssh_config.d/` and
`/etc/agent-containers/`, read-only; the base image stays as it is.

### A `git push` over SSH

```mermaid
%%{init: {"theme": "neutral"}}%%
sequenceDiagram
  participant git as git in the sandbox
  participant proxy as ssh-proxy
  participant hoster as GitHub
  Note over git: remote git@github.com:owner/repo<br/>ssh_config: github.com through nc ssh-proxy 2200
  git->>proxy: SSH as git, method none (git-ssh network)
  Note over git,proxy: host key checked as ssh-proxy's
  proxy->>proxy: git-route: git command? path in repos.toml?<br/>port 2200 is github.com, that path's key
  proxy->>hoster: ssh -i key git@github.com 'git-receive-pack …'
  hoster-->>git: answer, through the proxy
```

The proxy starts with each key as an environment variable (`KEY_<n>`);
its entrypoint writes them into files only its user `git` reads. sshd
runs `git-route` for every session (`ForceCommand`): it allows
`git-upload-pack`, `git-receive-pack` and `git-upload-archive`, a path of
`repos.toml` on the host its port stands for, and nothing else: no shell,
no TTY, no forwarding. `GIT_PROTOCOL` passes, so fetches use protocol v2.
The sandbox logs in with ssh's `none` method (user `git` has an empty
password): it needs no key, and only the sandbox and init-workspace are
on `git-ssh`. The proxy reaches the git hosts over `egress`, on their
port, checked against the keys confirmed for the machine.

## A client connects

1. The client runs `ssh -J jump@<host>:2222 box-user@<hostname>`.
2. The jump host accepts keys only, has no shell and forwards only to
   port 22; it sees only encrypted data.
3. The sandbox's sshd checks `run/authorized_keys` and shows the host key
   from the `hostkeys` volume.
4. Orca starts its server in the home, which survives rebuilds of the
   image.

## Each component knows only its part

| Component | Runs | Does | Holds | Never sees |
|---|---|---|---|---|
| agent-containers | host, as you | builds images, writes units, creates secrets | units, `run/` (with the CA key), the driver | the token, except in memory for one check during `box up` |
| systemd + Quadlet | host, user session | turns units into services, starts them at login | units | secrets |
| Secret Service | host, your session | hands out tokens by attributes | the tokens | — |
| Podman secret | host, Podman | refers to the entry through the driver | `service … box … key …` | the value: nothing on disk |
| egress-proxy | container, crun | adds a token per path and an API key per host, TLS with its own CA | the tokens and keys in its tmpfs, the CA key | your SSH key |
| ssh-proxy | container, crun | runs git's commands at the git host with a key per path | the keys as files, its host key | your SSH key, tokens |
| sandbox | container, gVisor | sshd, coding agent, Orca's server, the clones | home, repos volume, the CA's certificate | token, CA key, the SSH proxy's keys, a container API; your SSH key unless forwarded |
| init-home | container, gVisor | prepares the home, then exits | nothing | token |
| init-workspace | container, gVisor | clones missing repositories, then exits | nothing | token, CA key, SSH keys |
| gateway | container, crun | forwards, masquerades, drops private ranges | its rules | token, the content of TLS connections |
| jump | container, crun | the host's only SSH port | its host key, `authorized_keys` | the content of connections |

Next: [security.md](security.md), what is protected and what stays open.
