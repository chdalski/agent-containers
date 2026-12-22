# Usage

Tasks, step by step. Every command and setting is in
[reference.md](reference.md).

## Set up a host

1. Check the [requirements](reference.md#host-requirements); `doctor`
   shows what is missing.
2. Optional: put the command into your `PATH`:
   `ln -s "$PWD/agent-containers" ~/.local/bin/` in the clone.
3. Start the jump host once per host:

   ```sh
   agent-containers jump up
   ```

   The first run asks whether the jump host is reachable from this host
   only (`127.0.0.1`, the default) or from the network (`0.0.0.0`), and
   for the port (default `2222`). For the network, see
   [Several hosts](#several-hosts).

## Create a box

```sh
agent-containers box templates                                   # minimal, postgres, claude-dev
agent-containers box new ~/boxes/myproject --template claude-dev # asks: name, hostname, repository, Git identity
cd ~/boxes/myproject
$EDITOR sandbox/Dockerfile                                       # the project's system packages
agent-containers box up
```

- What each template brings and how to write the Dockerfile:
  [boxes.md](boxes.md).
- **Claude Code** (`claude-dev`): run `claude` in the box and log in once;
  the login stays in the home volume.
- `box up` takes some minutes the first time (images, gVisor). It ends
  with `OK:` lines; an `ERROR:` names the step that failed.
- Change `box.toml`, `gitconfig`, `repos.toml`, `gateway.toml` or the
  Dockerfile at any time; they take effect at the next `box up`, which
  restarts the box. Coding agents in it lose their session.

## Connect with SSH and Orca

`~/.ssh/config` on the workstation:

```
Match originalhost devgw
  HostName 127.0.0.1
  Port 2222
  User jump

Host myproject
  HostName myproject
  User box-user
  ProxyJump devgw
  ForwardAgent no
```

`HostName` of the jump host is `127.0.0.1` on the same host, `<host>.local`
or its NetBird name for [another host](#several-hosts); `HostName` of the
box is its `hostname` from `box.toml`. Then `ssh myproject`.

- **ForwardAgent:** keep it `no` and let git go through the
  [egress proxy](#git-through-the-egress-proxy). With `yes`, git in the
  box pushes with your key, and so can everything else in the box
  ([security](security.md#ssh-access)).
- The jump host is a `Match originalhost` block, not a `Host` block:
  OpenSSH treats both alike, but Orca imports only `Host` blocks as
  targets, and the jump host is no target (it has no shell).
- In Orca: **Settings → SSH → Add Target → OpenSSH config**. Orca reads
  the alias at every connect (`ssh -G`), so a changed config needs a
  reconnect, not a restart. Targets with `ProxyJump` use the system
  OpenSSH and its `~/.ssh/known_hosts`.
- The first connect asks for the host key's fingerprint. Orca opens
  several connections at once, so several prompts may appear; confirm
  one.
- A target removed in Orca is not imported again under the same alias:
  use **Restore removed hosts…** or a new alias.
- Orca installs its server in the home volume; the pairing survives a
  new container. It reconnects on its own after the box restarts; the
  terminals of the old server end with it. The sandbox removes the old
  server's lock at its start, which Orca does not do under gVisor
  ([findings](findings.md#orca)).

## A shell on this host

```sh
agent-containers box shell ~/boxes/myproject           # login shell as box-user
agent-containers box shell ~/boxes/myproject -c fish   # or a command, e.g. fish
```

It goes over SSH through the jump host on this host, like a client, so
the box must run. Not `podman exec`: that runs as root and without the
egress proxy's CA ([Podman by hand](#podman-by-hand)).

A coding agent that should go on after the terminal closes runs in tmux:

```sh
agent-containers box attach ~/boxes/myproject          # session "main"
agent-containers box attach ~/boxes/myproject -s review
```

It attaches to the session or creates it. `Ctrl-b d` detaches; closing
the terminal or a dropped connection does the same. The next `box
attach` finds the session again; a restart of the sandbox ends it. Orca
needs no tmux: its server keeps its terminals ([findings](findings.md#orca)).

## Exchange files

```sh
agent-containers box file put report.pdf inbox/ ~/boxes/myproject
agent-containers box file get /workspace/repos/myproject/out ./out ~/boxes/myproject
```

Paths in the box are relative to its home; the repositories are in
`/workspace/repos/<name>`, a volume, not on the host. The box must run; `box file`
goes through the jump host on this host. From another machine, or with a
file manager, use the alias from `~/.ssh/config`: `scp`, `sftp` and SFTP
clients work as they are (`scp myproject:notes.md .`). Links in the box
resolve in the box ([security](security.md#ssh-access)).

## Add or remove a repository

```sh
agent-containers box repo add git@github.com:owner/tool.git ~/boxes/myproject
agent-containers box repo add git@github.com:owner/lib.git --deploy-key
agent-containers box up ~/boxes/myproject     # clones what is missing
agent-containers box repo list ~/boxes/myproject
```

`box repo add` writes the entry into `repos.toml` (you can also edit it
by hand) and names the token or key it needs; the URL's scheme picks the
way: SSH through the [SSH proxy](#git-over-ssh), https through the
[egress proxy](#git-through-the-egress-proxy) on GitHub and GitLab, any
other https directly. `box up` clones it into `/workspace/repos/<name>`.

To remove one, delete its entry from `repos.toml`. Nothing deletes the
clone: `box repo list` shows it as "not in repos.toml" until you, or the
agent, remove it in the box once it is pushed. Without the entry the
proxies no longer let it through.

## Git through the egress proxy

The box gets git, `gh`, `glab` and the hosters' MCP servers without a
token in the sandbox ([how](architecture.md#egress-proxy)).

1. **Create a token** per hoster. It is the box's one token for that
   host: git on every https repository there and, with `api`, `gh`,
   `glab`, the API and MCP act with its permissions, on whatever
   repositories it reaches ([why one](security.md#egress-proxy)). Give it
   only the box's repositories:
   - GitHub: a fine-grained personal access token for the box's
     repositories: Contents read and write, Metadata read; more for
     `gh pr`, issues and so on. Its permissions hold for all its
     repositories alike, and it reaches those of one owner (a user or an
     organisation). A repository that needs other permissions or has
     another owner needs its own box, or SSH with a deploy key
     ([Git over SSH](#git-over-ssh)).
   - GitLab: a project or group access token, role Developer, scopes
     `read_repository` and `write_repository`, `api` for `glab` and the
     API, `mcp` for its MCP server. A personal access token works too, but
     holds for all your projects. gitlab.com's free tier has no project or
     group access tokens.
2. **Store it** in the host's Secret Service, under the box ID; it asks
   for the token without echo (or reads it from stdin):

   ```sh
   agent-containers box token set HOST BOX_DIR   # HOST: github.com, gitlab.com …
   ```

   Each entry belongs to one box: a copy of the box (`box copy`) needs
   its own, a renamed box keeps them.
3. **List the repositories in `<box>/repos.toml`**
   ([keys](reference.md#repostoml)), with https URLs, by hand or with
   `box repo add`:

   ```toml
   [[repos]]
   url = "https://github.com/owner/repo.git"

   [[repos]]
   url = "https://github.com/owner/tool.git"

   [hosts."github.com"]
   api = true
   ```

4. Set `ForwardAgent no` for the box in `~/.ssh/config`.
5. `agent-containers box up`.

`gh` and `glab` come with `claude-dev`; other boxes install them in their
Dockerfile. GitHub's MCP server for Claude Code in the sandbox needs no
header: `claude mcp add --transport http github
https://api.githubcopilot.com/mcp/`. GitLab's
(`https://<host>/api/v4/mcp`) needs `api = true` and a token with the
scope `mcp`; on gitlab.com it answers only once it is turned on for a
group.

### When git fails in the box

- **A push hangs:** git waits at a "Username for https://…" prompt. The
  proxy sent the request without a token, because the repository is not
  in `repos`, and the hoster answered 401. Add it to `repos`, `box up`.
- **403 from the hoster:** the token lacks a permission (e.g. Contents
  write) or does not cover the repository. "denied by the egress proxy"
  is the proxy's own 403: only `/mcp` passes on `api.githubcopilot.com`.
- **An SSH remote fails with "Permission denied (publickey)":** nothing
  rewrites SSH to HTTPS; an SSH remote needs its repository in
  `repos.toml` with an SSH URL and a key ([Git over SSH](#git-over-ssh)),
  or an HTTPS remote.
- **`box up` warns "changed the origin":** init-workspace set the clone's
  `origin` back to the URL in `repos.toml`. Change the URL there, or use
  another remote name for a fork.
- **Certificate errors with `podman exec`:** the CA's environment reaches
  SSH sessions only (pam_env). Test over SSH (`box shell`).
- **The proxy's log:** `journalctl --user -u
  agent-containers-<box>-egress-proxy` shows every request and whether the
  proxy started (a locked or absent Secret Service).

## A self-managed git host

A GitLab of your own or of your company, in the LAN, behind a VPN or on
the internet. Describe it once; every box can then use it.

1. **Describe it**, with the CA of its certificate if that is not a
   public one, and its https port if that is not 443:

   ```sh
   agent-containers host add git.example.org --type gitlab \
     --ca ~/company-ca.pem --port 8443
   ```

   Its name must resolve through DNS on the host: a name of a DNS server
   in the LAN or a VPN works, a `.local` name (mDNS) does not
   ([findings](findings.md#names-of-a-git-host-in-the-lan)).
2. **Per box:** its repositories in `repos.toml`, https or SSH, with the
   ports the host uses, and `api = true` if the box may use its API and
   MCP:

   ```toml
   [[repos]]
   url = "https://git.example.org:8443/group/project.git"

   [[repos]]
   url = "ssh://git@git.example.org:2222/group/other.git"
   deploy_key = true

   [hosts."git.example.org"]
   api = true
   ```

3. The box's token for https (`box token set git.example.org BOX_DIR`)
   and its keys for SSH ([Git over SSH](#git-over-ssh)), then `box up`.
   The first `box up` with SSH asks you to confirm the host's SSH
   fingerprints, once for every box.

`host list` shows the described hosts and their CAs; `doctor` warns
before a CA expires. A box whose `repos.toml` still has `type` for a host
gets it moved into `config.toml` at its next `box up`.

When the Secret Service is locked at `box up` or at login, KeePassXC
asks to unlock it and the proxies wait; when it is not running, they
retry every 30 seconds.

## API keys through the egress proxy

An API that takes a fixed key in a header, such as an LLM provider's,
gets the key from the egress proxy: the sandbox has a placeholder, the
proxy sets the key on every request to that host
([how](architecture.md#egress-proxy)). One key per host and box; its own
permissions and limits are the only bound while the box runs
([what that protects](security.md#egress-proxy)).

1. Name the host in `box.toml`, at the end of the file
   ([fields](reference.md#boxtoml)):

   ```toml
   [api_keys."router.eu.requesty.ai"]
   env = "REQUESTY_API_KEY"
   ```

2. `agent-containers box up`. It stops with the command that stores the
   key; `secret-tool` asks for the value, so it stays out of the shell's
   history.
3. In the box, the tool takes the placeholder from `env` and its usual
   address; set the base URL in the tool's own settings where the host
   is not its default.

| Host | `header` | `format` | `env` | Tested |
|---|---|---|---|---|
| `router.eu.requesty.ai` (Requesty, OpenAI and Anthropic API) | default | default | `REQUESTY_API_KEY` | yes: `curl`, and Claude Code with `ANTHROPIC_BASE_URL=https://router.eu.requesty.ai` and `ANTHROPIC_AUTH_TOKEN=$REQUESTY_API_KEY` |
| `api.anthropic.com` (an API key) | `"x-api-key"` | `"{}"` | `ANTHROPIC_API_KEY` | no; Claude Code sends this header with a placeholder ([findings](findings.md#llm-credentials-through-an-egress-proxy)) |
| `api.anthropic.com` (a subscription's `claude setup-token`) | default | default | `CLAUDE_CODE_OAUTH_TOKEN` | no; the same; such a token cannot start Remote Control or reach claude.ai's connectors |
| `api.openai.com` | default | default | `OPENAI_API_KEY` | no |
| `openrouter.ai` | default | default | `OPENROUTER_API_KEY` | no |
| `api.mistral.ai` | default | default | `MISTRAL_API_KEY` | no |
| `generativelanguage.googleapis.com` (Gemini API) | `"x-goog-api-key"` | `"{}"` | `GEMINI_API_KEY` | no; a client that sends the key in the URL (`?key=`) gets none |

Not this way: logins to a subscription, whose tokens expire and are
renewed; see the next section.

## Subscription logins through the egress proxy

A coding agent that logs in to a subscription (Claude Code's `/login`)
keeps its tokens in the home volume, where every process in the sandbox
can read them. With the login in `box.toml` the egress proxy keeps them
instead: the agent gets placeholders, the proxy sets the real access
token on the agent's requests, and the host keeps the refresh token in
the Secret Service, so a login outlives restarts of the proxy and the box
([how](architecture.md#logins)).

1. In `box.toml` ([field](reference.md#boxtoml)):

   ```toml
   logins = ["claude"]
   ```

2. `agent-containers box up`. Until you log in it says that no login is
   kept yet.
3. In the box, log in as usual once (Claude Code: `/login`, then open the
   URL in your browser and paste the code). Within a minute the host
   keeps the refresh token; from then on `/login` is needed again only
   when the provider ends the login (about every 28 days without use for
   Claude) or you log out.

| Login | Agent | Tested |
|---|---|---|
| `claude` | Claude Code with a Pro, Max, Team or Enterprise plan | yes: login, refresh, a restart of the proxy and of the box, Remote Control, claude.ai's connectors |
| `miro` | Miro's MCP server (`https://mcp.miro.com/`), kept by the proxy (see below) | yes: login with a team's account, refresh, a restart of the proxy |
| `codex` | Codex with a ChatGPT plan | no; from the provider's published flow. `codex login` waits for the browser on `localhost` in the box: forward the port (`ssh -L 1455:localhost:1455`) or use its device login |
| `gemini` | Gemini CLI with a Google account | no; the same |

Not supported: Antigravity, an editor that runs on your machine, not in
the box. An agent that has logged in before the box got the login keeps
its old tokens in the home volume until it logs in again: log out there
first (Claude Code: `/logout`).

### Remote MCP servers with a login

A remote MCP server that wants a browser login (OAuth) would give the
agent tokens of its own. With a login by its URL the egress proxy logs
in instead and sets the token on every request; the agent sees a server
without a login ([how](architecture.md#the-proxys-login)).

1. The login in `box.toml`: one of `logins.toml` (`logins = ["miro"]`),
   or your own by the server's URL ([fields](reference.md#boxtoml)):

   ```toml
   logins = ["claude", "example"]

   [custom_logins.example]
   url = "https://mcp.example.com/mcp"
   ```

2. `agent-containers box up`. It reads the server's published metadata
   (no token) and keeps what it found in `run/egress-proxy/logins/`. When
   the server does not answer, it uses what it found last; if it never
   found it, the proxy answers the server's host with `503` until a
   `box up` finds it.
3. On the host, with a browser on the same machine:

   ```sh
   agent-containers box login example ~/boxes/demo
   ```

   Open the URL it prints and log in; the browser comes back to a port
   on `127.0.0.1`, and the command ends with `logged in`. The server
   needs dynamic client registration (most MCP servers have it).
4. In the box, add the server without a login (Claude Code):

   ```sh
   claude mcp add -s user --transport http example https://mcp.example.com/mcp
   ```

The token goes only to the server's path, the resource it names in its
metadata (GitLab's: `/api/v4/mcp` on `gitlab.com`); the rest of the host
passes without it. So a login shares its host with the https
repositories of `repos.toml` (`gitlab.com`, `github.com`): one site of
the proxy holds both. On a self-managed host (`config.toml`, such as a
GitLab in the LAN) the url names its port if it has another, and the
proxy reaches it like the host's repositories: its port, its CA, the
LAN's DNS; `box up` reads its metadata with that CA. Not supported: a
login by url for a whole host that `repos.toml` also uses (`box up`
refuses it); servers that speak MCP's older SSE transport, whose
second endpoint the proxy does not know; and servers without Dynamic
Client Registration (only Client ID Metadata Documents or a client
registered by hand): the proxy registers its client itself.

The proxy refreshes the token itself and keeps the login across
restarts; `box login` again only when its log says `log in again`
(`journalctl --user -u agent-containers-<box>-egress-proxy`, lines
`keeper: <login>: …`). The same when the server wants rights the login
lacks: the agent gets `403` "needs more rights (…)", and the next `box
login` asks for them too.

For a server without published metadata, name its token endpoint and
hosts (`token_endpoint`, `hosts`) instead of `url`: then the agent logs
in itself, as for Claude (`/mcp`, "Authenticate"), with a fixed port
for the browser's way back (`claude mcp add --callback-port 33418 …`)
forwarded by your SSH connection (`ssh -L 33418:localhost:33418 …`). The
proxy checks the metadata the server shows the agent: if it names a
token endpoint the login does not, it blocks it (`502`), and its log
says what to fix.

## Git over SSH

SSH remotes work without a key in the sandbox: the box's SSH proxy holds
the keys and picks one per repository
([how](architecture.md#ssh-proxy)).

1. **Make a key** per repository, as a deploy key (`deploy_key = true`
   in `repos.toml`): it opens that repository only, read-only or with
   write access, as you register it. Without `deploy_key` a repository
   uses the host's key, which must then open all of them: a key of your
   account opens every repository it reaches, limited by the proxy to
   those of `repos.toml`. The private key goes straight into the host's
   Secret Service; `ID` is the box ID (in `<box>/.box-id`), `HOST` the
   git host, `PATH` the repository's path (`owner/repo`), `BOX` the box
   name for the label (`box up` names the command for a missing one):

   ```sh
   d=$(mktemp -d)
   ssh-keygen -q -t ed25519 -N '' -C BOX -f "$d/key"
   secret-tool store --label="agent-containers BOX deploy_key PATH HOST" \
     service agent-containers id ID key deploy_key host HOST repo PATH < "$d/key"
   cat "$d/key.pub"; rm -rf "$d"
   ```

   The host's key instead: `key ssh host HOST`, without `repo`.
2. **Register the public key** at the host as the repository's deploy
   key: on GitHub under Settings → Deploy keys, on GitLab under Settings →
   Repository → Deploy keys; allow write access for pushes.
3. **List the repositories in `<box>/repos.toml`** with SSH URLs, by
   hand or with `box repo add` (`--deploy-key`):

   ```toml
   [[repos]]
   url = "git@github.com:owner/repo.git"
   deploy_key = true          # its own key

   [[repos]]
   url = "git@github.com:owner/tool.git"
   deploy_key = true
   ```

   A repository with a deploy key that the host's token reaches as well
   (`api = true`) acts with the key's permissions for git and the
   token's for `gh`, the API and MCP. A read-only deploy key protects git
   only: take the repository out of the token if the API may not write
   there either.

4. `agent-containers box up`, in a terminal the first time for a host
   other than GitHub: it shows the host's key fingerprints from
   `ssh-keyscan` (on the URL's port); compare them with the ones the host
   publishes, then confirm. They stay in
   `~/.config/agent-containers/ssh_known_hosts`, for every box.

The git host's name must resolve through DNS: the SSH proxy asks the
host's DNS server, so a name of a DNS server in the LAN or a VPN works,
a `.local` name (mDNS) does not
([findings](findings.md#names-of-a-git-host-in-the-lan)); use its address
or a DNS name then.

A repository that is not in `repos.toml` gets "is not in the box's
repos.toml" from the proxy; add it and `box up`. "Could not resolve
hostname ssh-proxy" means the proxy is not running, mostly because it
started while the Secret Service was not: it tries again every 30
seconds. The proxy's log: `journalctl --user -u
agent-containers-<box>-ssh-proxy`.

## Let a box reach something in the LAN

The gateway drops private addresses. Name the exceptions in
`<box>/gateway.toml` ([rules](reference.md#gatewaytoml)), then `box up`:

```toml
allow = ["192.168.178.10:443"]
```

## Autostart at login

```sh
agent-containers jump autostart on           # or off
agent-containers box autostart on [BOX_DIR]  # or off
```

- Off by default. `on` makes systemd start the unit at login; nothing
  restarts now. After the first `box up`, `box autostart` writes the units
  again from the box's current files, without `box up`'s builds and
  checks: run `box up` after changing them. Clients need the jump host too: a box on autostart warns
  if the jump host is not.
- When you log out, systemd stops the units. A box that runs without a
  login needs `loginctl enable-linger` for your user (not tested), and
  then git through the egress proxy fails until you log in: without a
  login there is no Secret Service, so the proxy gets no token. To keep
  boxes usable from elsewhere, stay logged in and lock the screen (if
  the Secret Service locks with the screen, as KeePassXC can, the proxy
  keeps running; only its next start waits for an unlock).
- KeePassXC need not start at login: the proxies wait for it, and the
  sandbox starts then if a repository still has to be cloned, else at
  once.

## Several hosts

Every host that runs boxes has its own jump host. A workstation reaches
the boxes of all hosts, one alias per jump host.

On a host whose boxes other machines use:

1. Answer "the network" at the first `jump up` (`JUMP_BIND=0.0.0.0` in
   `platform/jump/.env`).
2. Make the host reachable by name. Two ways are tested
   ([findings](findings.md#remote-access)):
   - **mDNS, in the same LAN.** The workstation finds the host as
     `<host>.local`. It fails where the network blocks multicast or the
     two machines are in different subnets (seen in a company Wi-Fi).
   - **NetBird, from any network.** An overlay network: both machines
     join it and reach each other by name, directly or through NetBird's
     relays. Only the overlay's own addresses go through it; other
     traffic, a company VPN included, stays as it was.

   `doctor` checks both when the jump host listens on the network.

### mDNS

1. Open `JUMP_PORT` only in the firewall zone of trusted networks, never
   in the default zone. rootless Podman forwards the port in user space,
   so firewalld's zones apply. With firewalld:

   ```sh
   sudo firewall-cmd --zone=<trusted zone> --add-port=2222/tcp --permanent
   sudo firewall-cmd --reload
   ```

2. Avahi and `nss-mdns` on both machines, the `mdns` service open in the
   trusted zone, and a unique hostname per host.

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
  ForwardAgent no
```

### NetBird

Tested with NetBird's cloud service and its default settings; a
self-hosted NetBird server works the same way, but a machine has to join
it again and gets a new name and address.

1. Install the NetBird client on both machines and log in (`netbird up`).
2. In NetBird's dashboard:
   - put both machines into one group (e.g. `agent-containers`);
   - **Access Control → Policies:** add a policy from that group to that
     group, protocol TCP, port `JUMP_PORT` (2222), and turn off the
     `Default` policy, which allows everything between all machines;
   - **Peers → the host → Login expiration:** off. Otherwise the host
     drops out of the network once its login expires (after 24 hours in
     the tested account) until someone logs in on it again.
3. Nothing to open in firewalld: NetBird puts its interface `wt0` into
   the `trusted` zone and filters it itself, by its policies
   ([security](security.md#ssh-access)).

On the workstation, with the host's name from `netbird status`
(`FQDN:`):

```
Match originalhost devgw-<host>
  HostName <host>.netbird.cloud
  AddressFamily inet
  Port 2222
  User jump
  HostKeyAlias devgw-<host>
```

- `AddressFamily inet`: the name resolves to an IPv6 address as well, on
  which the jump host does not listen.
- `HostKeyAlias` stores the jump host's key under the alias, not under
  `HostName`, so switching between `.local` and the NetBird name keeps
  it. The first connect asks for it once.
- The box's `Host` block stays as for mDNS.

### Both

- Keep `hostname` unique across hosts: OpenSSH stores host keys
  under the name it connects to, and two boxes with one name would clash
  ("host key changed"). `box new` proposes `<box>-<host>`; set a short
  name per host as `[host] name` in
  [`config.toml`](reference.md#host-configuration).
- `jump up` and `box up` authorize the keys in the ssh-agent of the host
  they run on. Add the workstation's key there, or put it into the host's
  agent another way.

## Update

**Packages and images:** run

```sh
agent-containers update
```

It builds every image of the host anew, without the cache: each base once
(with a newer Ubuntu image if there is one, and `apt-get upgrade`), every
box's image, the gateway's, the SSH proxy's (if built) and the jump host's,
and it pulls the sidecars' images. It restarts nothing: coding agents keep
working. Each container
switches to its new image at its next start: `box up`, a login with
autostart, or a restart by its health check. At the end it names the
containers that still run a previous image. It takes some minutes per box.

`box status` and `doctor` remind you once a box's image is 7 days old.

| Other parts | How |
|---|---|
| agent-containers | `git pull` in the clone, then `jump up` and `box up` for each box: units and images change only then |
| gVisor | Comes with agent-containers: `platform/gvisor.toml` pins a tested release, and `box up` installs it into `bin/gvisor/<release>/` and points the box there. Running sandboxes switch at their next start. A new release: see below. |
| Claude Code in `claude-dev` | Updates itself in the home |

`box up` restarts the box; coding agents in it lose their session.

### A new gVisor release

A release becomes the one every box runs in three steps:

1. **Candidate:** add it to `platform/gvisor.toml` as `[candidate]` with
   its SHA-512 for both architectures, from
   `https://storage.googleapis.com/gvisor/releases/release/<release>/<arch>/gvisor.tar.zstd.sha512`.
   No box changes: each stays on its channel.
2. **Test:** `mise run conformance -- --release candidate` (needs the
   jump host). It tests what the boxes need from gVisor and Podman, and
   a throwaway box on the candidate through the jump host. Optionally run
   a real box on it for a while: `gvisor = "candidate"` in its
   `box.toml`, then `box up`; back with `"pinned"` and `box up`.
3. **Pin:** make it the `release` with its sums, remove `[candidate]`,
   update "Tested with" in `docs/findings.md`, commit. Each box switches
   at its next `box up`; `box up` removes releases that no channel and no
   box uses any more.

An `XPASS` in the test summary means the release fixed something the
platform works around (`conformance/test_upstream.py`): update
`docs/findings.md`, then drop the workaround.

## Check and repair

- `agent-containers doctor` checks host, jump host and boxes, and names
  the next step for each problem; start with the first ✗.
- `agent-containers box status` shows one box; `box list` all of them.
- Logs: `journalctl --user -u agent-containers-<box>-sandbox` (or
  `-init-home`, `-init-workspace`, `-gateway`, `-egress-proxy`).
- **Logins hang:** once a login hangs for more than 5 minutes, the health
  check fails, and after five failed checks (about 150 seconds) systemd
  restarts the sandbox. `podman healthcheck run agent-containers-<box>-sandbox` checks
  at once.
- **"default route past the gateway":** a network created before the
  gateway existed. Stop all boxes (`box down` each) and the jump host
  (`jump down`), `podman network rm agent-containers-ssh-access`, then
  `jump up` and `box up` each. Podman keeps an existing network as it was
  created.
- **A box directory is gone but its units are left** (`doctor` says so):
  `box remove` needs the directory, so clean up by hand. Stop each unit by its exact name: a
  pattern such as `agent-containers-foo-*` also matches the box
  `foo-bar`, and `systemctl stop` with one unknown name stops nothing.

  ```sh
  box=<box>
  units=~/.config/containers/systemd/agent-containers/$box
  grep -h '^Volume=agent-containers-' "$units"/*.container   # note the volumes first
  for f in "$units"/*; do
    n=$(basename "$f")
    case $n in
      *.network) systemctl --user stop "${n%.network}-network.service" ;;
      *.container) systemctl --user stop "${n%.container}.service" ;;
    esac
  done
  rm -r "$units"
  systemctl --user daemon-reload
  systemctl --user reset-failed
  podman network rm agent-containers-$box-outbound agent-containers-$box-egress agent-containers-$box-services
  podman volume rm agent-containers-$id-home agent-containers-$id-hostkeys   # $id: the box ID; plus sidecar volumes from the grep
  podman rmi localhost/agent-containers-$box-sandbox
  podman secret rm agent-containers-$box-github agent-containers-$box-gitlab   # those that exist
  ```

### Podman by hand

- Start and stop boxes with agent-containers or `systemctl --user`, not
  `podman start/stop`: systemd owns the containers.
- `podman exec`, `inspect` and `logs` on `agent-containers-<box>-sandbox`
  work. `podman exec` runs as root unless you add `--user box-user`, and
  without the egress proxy's CA and variables (they reach SSH sessions
  only); for work in the box use `box shell`.
- `podman cp` into the sandbox does not work (its file system is inside
  gVisor); use `podman exec -i … sh -c 'cat > …'`.
- `podman update` on the sandbox stores its change and then fails with
  "cgroup cannot be nil": rootless gVisor has no cgroups to update.
- A gVisor container by hand: `podman --runtime <box>/run/runsc-rootless
  run --security-opt label=disable …`.
- **Never `podman volume prune`** (or `podman system prune --volumes`):
  whenever a box is not running, no container uses its volumes, and prune
  deletes its repositories, its home (Orca's server and worktrees) and its
  host key. Remove volumes by name; to keep a copy of the repositories,
  `podman volume export agent-containers-<box ID>-repos -o repos.tar`.

## Remove

```sh
agent-containers box down          # stop; everything stays
agent-containers box remove        # delete home, image, run/; asks about host key, repositories, directory
agent-containers jump remove       # the jump host; asks about its host key
```

A box removed with its host key and repositories kept comes back with
`box up` with a fresh home, the same fingerprint and its repositories as
they were, work that was never pushed included. `box remove --repos`, or
yes to its question, deletes them. Tokens and SSH keys stay in the Secret
Service.

Next: [architecture.md](architecture.md), how the parts work inside.
