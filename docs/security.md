# Security

What a box protects, against whom, with which mechanism, and what each
mechanism leaves open. Tests behind the statements are in
[findings.md](findings.md).

## The model

**Not trusted:** everything in the sandbox. The coding agent may follow
instructions planted in a web page, an issue or a dependency, or a
dependency may run code of its own. Assume that anything in the sandbox
does what an attacker wants.

**Trusted:** the host user, the host's Podman and systemd, the box
directory, this repository, the Secret Service, and the workstation's
SSH client.

| Asset | Protected by | What stays open |
|---|---|---|
| The host: its files, other projects, processes | [gVisor, rootless Podman](#sandbox) | A gVisor escape plus a Podman escape |
| Your SSH key | [No key in the sandbox](#ssh-access); `ForwardAgent no` | With `ForwardAgent yes`, every process in the box signs with it while you are connected |
| Tokens for GitHub and GitLab | [Egress proxy](#egress-proxy) | Their use while the box runs, within the token's scope |
| LAN and host services | [Gateway](#gateway) | What `gateway.toml` allows; DNS names through the host's resolver |
| Other boxes | Own networks per box | Every port of other sandboxes on `ssh-access` |
| The workstation | Little | [Clients](#clients) can be steered by what runs in the sandbox |
| The project's code and data | Nothing | The sandbox has it and the internet; it goes to the model's provider anyway |

The internet stays open on purpose. The code goes to the model's
provider anyway, and any list open enough for work (GitHub, package
registries, the model's API) is a way out of its own. The gateway closes
what an open internet does not need: the LAN and the host.

## Sandbox

**Mechanism:** the sandbox and the init containers run under gVisor
(`runsc`), a kernel in user space: system calls of the sandbox reach
gVisor, not the host kernel. Rootless Podman runs them as your user with
user namespaces; `keep-id` maps `box-user` to you, and root in the
container to a subuid without rights on the host. The sandbox has no
container API (no Podman socket), no `sudo`, and no capability
`NET_ADMIN` or `NET_RAW`. `box up` and `doctor` check that the sandbox
runs on runsc and that keep-id is in effect.

**Protects against:** a process in the sandbox that attacks the host
kernel, starts containers outside gVisor, reads files of the host, or
changes routes and firewall rules.

**Leaves open:**

- What is mounted: the home and repos volumes (read-write),
  `run/authorized_keys` and `gitconfig` (read-only), the egress proxy's CA
  certificate and environment (read-only).
- SELinux labels are off for the two gVisor containers
  (`SecurityLabelDisable`): gVisor does not run with them. The boundary
  is gVisor alone.
- Root inside the sandbox: an image may contain setuid programs; there
  is no `sudo`, but nothing stops a box's Dockerfile from adding one.

## Gateway

**Mechanism:** the sandbox and the init containers sit on the box's
`outbound` network. It has no route of its own (`no_default_route`) and
one default route to the box's gateway, an Alpine container with
nftables. The gateway forwards to the internet and masquerades. It drops
traffic to private and reserved ranges ([the list](reference.md#gatewaytoml)), all IPv6, and all
traffic that does not come from the box's subnet. `gateway.toml` allows
single addresses and ports ([reference](reference.md#gatewaytoml)). The
network to the jump host (`ssh-access`) has no default route either.
gVisor refuses route changes and raw sockets without `NET_ADMIN` and
`NET_RAW`, so root in the sandbox cannot go around the gateway. `box up`
and `doctor` check that the gateway is the sandbox's only default route.

**Protects against:** the sandbox reaching the router, printers, NAS and
other machines in the LAN, services on the host (through bridge
addresses or `host.containers.internal`), and other container networks.

**Leaves open:**

- The internet, including uploads of anything the sandbox can read.
- **DNS** does not pass the gateway: the sandbox asks Podman's resolver,
  which asks the host's. The sandbox can resolve LAN names and send data
  out in DNS queries.
- A second way out: the [egress proxy](#egress-proxy), for the hosters'
  names only.
- Addresses outside the private ranges that belong to the LAN, e.g. a
  host on a public address or `198.18.0.0/15`.
- **Other sandboxes:** all sandboxes of a host share `ssh-access`, a
  bridge without filters, so they reach every port of each other there
  (follows from the bridge; not tested).

## Sidecars

A sidecar runs with crun, not gVisor; the sandbox reaches it only over
the internal `services` network, which has no internet. A sidecar on the
`egress` network as well (`${EGRESS_NETWORK}`) leaves the box: whatever
the sandbox can make it do, it then does outside, past the gateway. So
only the platform's own sidecars that go out for the sandbox (gateway,
egress proxy) join `egress`, and each secret mechanism gets its own
sidecar: a hole in one gives away only its secrets.

Passwords of test services (e.g. `POSTGRES_PASSWORD=test`) are in the
unit and known to the sandbox. More than the data is at stake: as
Postgres superuser the sandbox can run programs in the sidecar (`COPY …
FROM PROGRAM`), so it runs code in a crun container, outside gVisor. A
sidecar on `services` only cannot reach the internet or the LAN, but its
container boundary is the weaker one. Give sidecars no mounts of host
files they do not need.

## SSH access

**Mechanism:**

- **Jump host:** the host's only SSH port, bound to `127.0.0.1` unless
  you choose the network. Key login only, user `jump` only, no shell
  (`ForceCommand /sbin/nologin`), no TTY, no agent or X11 forwarding, no
  tunnels; forwarding only to port 22 (`PermitOpen *:22`). `jump up`
  tests that a session is refused.
- **Sandbox:** sshd with key login only, only for `box-user`, no root
  login. The sandbox publishes no port. Its port 22 is reachable from
  the jump host, from other sandboxes on `ssh-access` and from the box's
  sidecars on `services`; a login needs an authorized key in each case.
- **End to end:** the client logs in to the sandbox through the jump
  host; the jump host forwards encrypted data only.
- **Host keys** stay on volumes, so a fingerprint changes only when you
  delete the volume. The sandbox's machine id stays on the same volume, so
  it too changes only then, not with an image build.

**Leaves open:**

- **Authorized keys:** every key in your ssh-agent at `jump up` and `box
  up` may log in to the jump host and to every box. A key removed from
  the agent stays authorized until the next `up`.
- `PermitOpen *:22` lets any authorized key reach port 22 of every
  sandbox on the host.
- `PerSourcePenalties no` on the jump host: behind Podman's port
  forwarding all clients share one address, and OpenSSH's penalties
  locked them all out ([findings](findings.md#ssh)). There is no
  brute-force penalty; with key-only login that costs little.
- **A port open to the network:** with `JUMP_BIND=0.0.0.0` the firewall
  zone decides who reaches it ([usage](usage.md#several-hosts)).
- **Over NetBird** only NetBird's policies filter: it puts its interface
  `wt0` into firewalld's `trusted` zone, where every port of the host is
  open, and enforces its policies itself on each machine
  ([findings](findings.md#remote-access)). A policy changed in the
  dashboard, or a taken-over NetBird account, opens the host's other
  services (its sshd, ports Podman publishes) to the overlay. Protect the
  account with a second factor. A sandbox reaches no machine on the
  overlay: its gateway drops `100.64.0.0/10`.
- **Files over SSH:** the sandbox's sshd offers SFTP (Ubuntu's
  default), which `box file`, `scp`, `sftp` and file managers use; it
  grants nothing a shell login does not. scp and sftp resolve links in
  the box, so a link the coding agent planted reaches only files of the
  box. sshfs differs: a mount lets programs on the host follow such a
  link to a host file unless sshfs refuses it (`contain_symlinks`, the
  default since sshfs 3.7.5) or the box resolves it (`-o
  follow_symlinks`); with `no_contain_symlinks` a write through a link
  overwrote a host file ([findings](findings.md#files-over-ssh-through-the-jump-host)).
  Git on the host in a mounted repository runs the agent's
  `core.fsmonitor` and hooks.
- **Forwarding in the sandbox:** its sshd allows agent and TCP forwarding,
  so `ForwardAgent yes` and port forwards work if the client asks for
  them.
- **`ForwardAgent yes`** gives every process in the box your key while
  you are connected: it can push anywhere with it and log in to other
  hosts. `box up` warns for a box with the egress proxy. Without the egress
  proxy, pushing from the box needs the forwarded agent.

## Egress proxy

**Mechanism:** a sidecar (Caddy, crun) holds the box's GitHub and GitLab
tokens, the API keys of `box.toml` and the tokens of its logins, and adds
them on the way out. In the sandbox the hosters' names
resolve to the proxy, which answers with certificates of a CA of its own.
The CA is valid only for the hosters' names (X.509 name constraints), and
only the sandbox trusts it. The proxy adds the token:

- for git, only on the paths of the box's repositories, with the host's
  one token; public clones and downloads pass without one;
- for the APIs (on GitHub with `uploads.github.com`) and MCP servers
  only with `api = true`; otherwise it removes the sandbox's own token
  headers;
- for `api.githubcopilot.com`, only on `/mcp`; everything else there
  gets 403;
- an API key on every request to its host, in its header, in place of
  the sandbox's own; other headers the sandbox sends pass;
- a login's access token only in place of its placeholder, on the
  login's hosts; its token endpoint answers the proxy itself, which
  keeps the tokens and gives the sandbox placeholders.

The token comes from the host's Secret Service at each start of the
proxy and stays in its memory: a tmpfs only the proxy mounts, not its
environment. `box up` checks that it exists; nothing writes it to disk.

**Protects against:** the token leaving the box. The sandbox can use the
token's permissions while the box runs, but cannot take the token away.

**Leaves open:**

- **Use within scope:** with `api = true`, the token's own permissions
  are the only limit, on every repository it reaches, also outside
  `repos.toml`: GraphQL and the MCP servers name no repository in their
  path, and the MCP server's tool sets (`/mcp/readonly`, `/mcp/x/all`,
  `X-MCP-Toolsets`, `X-MCP-Readonly`) are the sandbox's to choose; a
  read-only tool set stops nothing that REST does with the same token
  ([findings](findings.md#secrets-through-an-egress-proxy)). Hence one
  token per host and box: permissions per repository would hold for git
  only. Give the token only what the box needs
  ([which permissions](usage.md#git-through-the-egress-proxy)).
- **A deploy key next to the token:** an SSH repository with its own
  deploy key that the token reaches as well acts with the key's
  permissions for git and with the token's for the API: a read-only
  deploy key protects git only. Nothing checks which repositories a
  token reaches.
- **An API key:** the sandbox spends it as it likes while the box runs,
  on everything the key reaches (models, credit): its own limits at the
  provider are the only bound.
- **A login:** the sandbox acts with the subscription while the box runs,
  on every host of the login (Claude: the API, claude.ai's connectors
  through `mcp-proxy.anthropic.com`). Remote Control gets a token of its
  own for its session (`sk-ant-si-…`), which stays in the sandbox's
  memory. A login the proxy keeps (a remote MCP server's, by `url`)
  gives the sandbox no way to log in: the proxy logs in, hides the
  server's login, and sets the token itself. An agent's own login (Claude,
  a `token_endpoint` entry) keeps its tokens out of the sandbox only while
  the agent logs in through the proxy: the proxy blocks a server's
  metadata that names a token endpoint or authorization server outside
  the login; not checked is metadata the server places on another host
  (`resource_metadata` in its `401`), which the agent fetches past the
  proxy. The refresh token lies in the Secret Service, readable by every
  process of your user on the host, and in the proxy's tmpfs. A login
  without `logins` keeps its tokens in the home volume, where every
  process of the sandbox can read and send them away
  ([which way](usage.md#subscription-logins-through-the-egress-proxy)).
- **The CA key** lies unencrypted in `<box>/run/egress-proxy/ca/root.key`
  (mode 600), valid for 10 years; it is made again only when the names
  change. Whoever reads it can make certificates for the hosters' names
  that the sandbox trusts.
- **Upstream DNS:** the proxy resolves the hosters through `9.9.9.9` and
  `1.1.1.1` (IPv4), because inside the box their names point to itself. A
  self-managed host ([config.toml](reference.md#host-configuration)) it
  resolves through the host's DNS (pasta's forwarder), so a LAN's or a
  VPN's DNS server decides where its token goes; the host's certificate,
  checked against its `ca` or the public CAs, decides whether it goes
  there. A wrong `ca` (a CA that signs for anyone) lets that DNS server
  take the token.
- **Host descriptions** belong to the host user: `config.toml` and its
  `ca` files, like `repos.toml`. The sandbox cannot change them. A
  description gives no box anything until its `repos.toml` names the host.
- **During `box up`** the CLI reads the token once to check it, in
  memory only.
- A taken-over proxy can pass its tokens out through the sandbox, which
  has its own way out.

## SSH proxy

**Mechanism:** a sidecar (sshd, crun) holds the box's SSH keys. In the
sandbox and init-workspace, ssh sends each git host of an SSH repository
to the proxy, on a port per host. The proxy allows git's three commands
(`git-upload-pack`, `git-receive-pack`, `git-upload-archive`) for the
paths of `repos.toml` only, each with its key (the host's, or with
`deploy_key` the repository's own), and runs them at the git host itself. No shell, no TTY, no
forwarding; a path that is not in `repos.toml`, or one with `..` or other
characters, is refused before anything reaches the host. The git hosts'
keys are confirmed once per machine and kept in
`~/.config/agent-containers/ssh_known_hosts`, for every box; GitHub's
come from its API over TLS, any other host's from `ssh-keyscan` after you
compared the fingerprints.

**Protects against:** a key leaving the box, and a key reaching a
repository it was not named for: nothing the coding agent changes in git
or ssh picks another key. The sandbox holds no key and no agent for git.

**Leaves open:**

- **Use within scope:** the sandbox can fetch and push with each key
  while the box runs. Use deploy keys (`deploy_key = true`), one
  repository each; the host's key, if it is a key of your account, opens
  every repository it reaches, for the paths of `repos.toml`. Read-only
  is the key's own setting at the host. SSH has no API: a key per
  repository changes what git may do, and nothing else.
- **Login without a key:** the proxy lets anyone on `git-ssh` in as `git`
  (an empty password); only the sandbox and init-workspace are on that
  network.
- **LFS over SSH** (`git-lfs-authenticate`) is refused; LFS needs HTTPS
  through the egress proxy.
- **During `box up`** the CLI reads each key once to check it, in memory
  only.
- A taken-over proxy can pass its keys out through the sandbox, or over
  its own way out (`egress`).

## Secrets on the host

The Podman secret of a box holds only the attributes of its Secret
Service entry (`service agent-containers id <box ID> key
<github|gitlab|ssh|deploy_key> host <host>`, a deploy key with `repo
<path>`), in
`~/.local/share/agent-containers/secrets/`; a shell driver
(`platform/host/secret-service-driver.sh`) looks the value up at each
start. The sandbox has no access to the host's D-Bus.

**Leaves open:** any process of the host user can read and delete
Secret Service entries without a prompt while the database is unlocked
(tested with KeePassXC). The host user is trusted.

## Repositories and box directory

- The repositories live in a volume, not in a host directory: no tool on
  the host reads them by accident (`.envrc` for direnv, `mise.toml`,
  editor tasks, build scripts, git's `core.fsmonitor` and hooks, which
  the coding agent can write). Files reach the host only through `box
  file get`, as files you chose.
- The host never runs git on them: init-workspace clones in the box,
  under gVisor, and sets `origin` there.
- **Leaves open:** the volume is not in a backup of your home unless that
  backup includes Podman's storage, and `podman volume prune` deletes it
  while the box is not running. Push what matters; `podman volume export`
  writes the volume into a tar file.
- Box directories live outside this repository and the project's
  repository: their files decide what runs on the host and what is
  mounted, so neither the coding agent nor a change to a project may
  reach them.

## Clients

Orca, VS Code and similar clients install a server into the sandbox's
home, which the coding agent can write. A taken-over sandbox can change
that server, and the client then talks to code the agent controls.
Client–server protocols are no security boundary: Microsoft's Remote-SSH
documentation warns that a compromised remote can run code on the local
machine. Known ways in VS Code: automatic port forwarding to the
client's `localhost`, opening URLs, extensions that run on the client.
Orca is not checked. Terminals can be written to with escape sequences,
e.g. OSC 52 into the clipboard. Nothing in agent-containers limits this.

## Images and updates

- **Updates only on request.** `box up` builds with the cache, so an
  image keeps the packages of its last full build. `agent-containers
  update` builds every image without the cache (the base with
  `apt-get upgrade` and a newer Ubuntu image) and pulls the sidecar
  images; containers switch at their next start
  ([usage](usage.md#update)). Nothing runs it on a schedule: `box status`
  and `doctor` warn once a box's image is 7 days old. A box that runs for
  weeks without a restart keeps its old packages.
- **gVisor:** fixed releases (`platform/gvisor.toml`: the pinned one and
  an optional candidate), checked against the SHA-512 in this repository,
  not against one from the download server. A forged download fails. The
  sums are as trustworthy as the moment they were taken from gVisor's
  server; there are no signatures for these downloads. A box runs a
  candidate only with `gvisor = "candidate"` in its `box.toml`; a
  candidate becomes the pinned release after the conformance tests
  (`conformance/`) passed with it. Only the conformance tests download a
  release without a channel, checked against the sum on gVisor's server,
  and no box runs it.
- **Install scripts:** `claude-dev` runs the install scripts of starship,
  mise and Claude Code (`curl … | sh`) without pinning a version.
- **GitHub's SSH host keys** are fetched over TLS from GitHub's API at
  build time.

## Availability

- The sandbox has no CPU or memory limit: rootless gVisor cannot set up
  cgroups, so it would not see its limits
  ([findings](findings.md#resource-limits)). A box can slow down or
  starve the host.
- A health check restarts a sandbox whose sshd stops listening or whose
  logins hang before authentication ([units](architecture.md#units)).

## The coding agent's own settings

`claude-dev` starts Claude Code in `bypassPermissions` mode: tool calls
run without asking and without auto mode's classifier. The sandbox is the
boundary, not the agent's prompts: what the agent may do in the sandbox
is limited by the mechanisms above, not by asking you.

**Leaves open:** auto mode's classifier would be one more check against
instructions planted in what the agent reads. Without it, nothing in the
box stops such an instruction from uploading the repositories or, with
`api = true`, using the token within its scope (e.g. closing issues,
pushing branches). Keep tokens narrow; for a box where that matters, set
`"defaultMode": "auto"` in its `~/.claude/settings.json`.

To look up details: [reference.md](reference.md); the tests behind these
statements: [findings.md](findings.md).
