# Reference

Every command, file and setting of agent-containers, with its rules. How
to use them is in [usage.md](usage.md); what they do inside is in
[architecture.md](architecture.md).

## Host requirements

- Linux with systemd (a user manager: `systemctl --user`), cgroup v2.
- Rootless Podman 5 or newer with Quadlet (tested with 6.2), and
  subuid/subgid ranges for your user.
- OpenSSH (`ssh`, `ssh-add`) with an ssh-agent that holds your key.
- Python 3.11 or newer (standard library only), `git`, `curl`, `tar`,
  `zstd`, `ip` (iproute2), `journalctl`.
- For a box with tokens (an https repository on GitHub or GitLab in
  `repos.toml`): `openssl` and `secret-tool` (libsecret),
  and a Secret Service such as KeePassXC or GNOME Keyring.
- x86_64 or arm64 (aarch64): `platform/gvisor.toml` pins a gVisor release
  for each.

`doctor` checks `podman`, `git`, `ssh`, `ssh-add`, `curl`, `tar`, `zstd`
and `ip`, Quadlet, the systemd user manager and the subuid/subgid ranges.

## Commands

`agent-containers` runs from the clone of this repository. `BOX_DIR`
defaults to the current directory.

| Command | What it does |
|---|---|
| `jump up` | Builds and starts the jump host, then tests a login. Asks for its settings at the first run. |
| `jump down` | Stops it and removes its units. The host key volume stays. |
| `jump remove [--yes] [--hostkey]` | `down`, then deletes its image, `platform/jump/run/` and the network `agent-containers-ssh-access` once no box uses it. Asks about the host key (default: keep). `platform/jump/.env` stays. |
| `jump autostart on\|off` | Starts the jump host at login, or not. Needs its units (one `jump up`). |
| `host add HOST --type gitlab [--ca FILE] [--port PORT]` | Describes a self-managed git host for every box: a `[hosts."HOST"]` table in the [host configuration](#host-configuration), in place of one it has. Checks the CA file (a PEM certificate) and shows its subject and expiry. Names the boxes whose `repos.toml` names the host. |
| `host list` | The git hosts: the built-in ones and those of `config.toml`, with type, https port, how many SSH host keys are confirmed, and the CA (subject and expiry). |
| `host remove HOST` | Removes the host's table from `config.toml` and its SSH host keys from `~/.config/agent-containers/ssh_known_hosts`, and names the boxes whose `repos.toml` names it. |
| `update` | Builds every image of the host anew without the cache (bases once, every box, gateway, egress proxy, SSH proxy, jump host) and pulls the sidecar images. Restarts nothing; names the containers still on a previous image. Removes the previous images nothing uses. |
| `box new BOX_DIR [--template NAME]` | Creates a box from `templates/box/` (default `minimal`). Asks for hostname, repository and Git identity; without a terminal it takes the defaults. Fails if `BOX_DIR` exists. |
| `box copy SOURCE_DIR BOX_DIR` | Creates a box from the files of another box, without its `run/`, `.box-id` and a former `workspace/`: a new box ID, so empty volumes and its own Secret Service entries; asks for name and hostname (defaults: the directory's name, `<box>-<host>`) and writes them into `box.toml`. Fails if `BOX_DIR` exists. |
| `box templates` | Lists the templates with the first comment line of their Dockerfile. |
| `box up [BOX_DIR]` | Builds, writes the units, restarts the box (whose init-workspace clones missing repositories) and checks it ([steps](architecture.md#box-up)). |
| `box down [BOX_DIR]` | Stops the box, removes its units and networks. Volumes, Podman secrets and `run/` stay. |
| `box remove [BOX_DIR] [--yes] [--hostkey] [--repos]` | `down`, then deletes the home volume, every named volume in the box's sidecar units, the image, `run/`, and its Podman secrets. It asks before it starts. It asks whether to delete the host key and the repos volume (default: keep); `--hostkey` and `--repos` delete them without asking. They belong to the box ID: the next `box up` of the same directory takes them back. Last it asks whether to delete the box directory; without a terminal it never does. Deleting it removes the box ID and the host's record of it, so kept volumes then belong to no box (it names them). A box that was never up has no volumes. `--yes` asks nothing and keeps the host key, the repositories and the directory. |
| `box autostart on\|off [BOX_DIR]` | Starts the box at login, or not. Before the first `box up` it only writes `box.toml`; after it, it writes the units again from the current files. |
| `box file get PATH_IN_BOX LOCAL [BOX_DIR]`, `box file put LOCAL PATH_IN_BOX [BOX_DIR]` | Copies a file or folder from or to a running box with `scp -r`, through the local jump host. `PATH_IN_BOX` is relative to the home unless it starts with `/`. Takes only the host keys `box up` stored in `run/known_hosts`. |
| `box shell [BOX_DIR] [-c COMMAND]` | Opens a login shell as `box-user` in a running box with `ssh -t`, through the local jump host: the same session a client gets, with the egress proxy's CA and variables. `-c` runs `COMMAND` in that shell instead (`-c fish`). Takes only the host keys `box up` stored in `run/known_hosts`. Exits with ssh's exit code. |
| `box attach [BOX_DIR] [-s SESSION]` | Attaches to the tmux session `SESSION` (default `main`) in a running box, or creates it: `tmux new-session -A` in a `box shell`. What runs in it keeps running when the terminal closes or the connection drops; `Ctrl-b d` detaches. Needs tmux in the image (the base has it). Exits with ssh's exit code. |
| `box repo add URL [BOX_DIR] [--name NAME] [--deploy-key]` | Adds a `[[repos]]` entry to `repos.toml` (with `--deploy-key`: `deploy_key = true`, SSH URLs only), before its `[hosts.…]` tables, and names the way and the Secret Service entry it needs. Checks the whole file first: a duplicate URL or directory, or an invalid value, changes nothing. Clones nothing; the next `box up` does. |
| `box repo list [BOX_DIR]` | One line per repository of `repos.toml`: directory, state (cloned, not cloned yet), way (`ssh`, `proxy`, `direct`), URL, `deploy key` where it has one; then the directories in the repos volume that are no longer in `repos.toml`. Reads the volume's names with `podman unshare`, also while the box is down. |
| `box login NAME [BOX_DIR]` | Logs in to a login the egress proxy keeps itself (a login by `url` of `custom_logins`): the proxy's keeper registers a client and prints the URL for the browser; the browser comes back to a port this command opens on `127.0.0.1`; the keeper takes the code and keeps the tokens. Reaches no server itself (`podman exec`). Then the host keeps the refresh token in the Secret Service. Needs the box running and a browser on the same machine. |
| `box token set HOST [BOX_DIR]` | Stores the box's token for a git host (`github`, `gitlab`, by the host's type), or its key for a host of `api_keys`, in the Secret Service under the box ID. Asks for it without echo, or reads stdin; the value never appears in a command line or a file. The egress proxy takes it at its next start (`box up`). |
| `box status [BOX_DIR]` | Reads the state of one box: units, health, init containers, image, gVisor release and channel, autostart, next step. Suggests `update` once the image is 7 days old. |
| `box list` | One line per box: BOX, STATE, AUTOSTART, INIT, HOSTNAME, DIRECTORY, then the jump host. Lists boxes with units, the boxes the host's records name (also after `down`), and with `[boxes] dir` also the boxes there before their first `up`. |
| `doctor [BOX_DIR] [--quick]` | Reads and checks host, jump host and boxes from the bottom up, with the next step per problem. `BOX_DIR`: only that box (without the network and leftover sections). `--quick`: no login tests. Warns when a box's image is 7 days old, and when the CA of a self-managed git host is missing or expires within 30 days. Leftovers: volumes and images with the prefix that no known box uses (not those of the test GitLab, `testenv/`). |

- **Exit codes:** 0 success; 1 a step failed (also `doctor` with a ✗
  line); 2 wrong input (a missing file, a bad name or value); 130 Ctrl-C.
- **Output:** `OK:` lines on stdout; `WARNING:` and `ERROR:` on stderr.
  `doctor` marks lines with ✓ (works), ✗ (broken), ! (warning) and ·
  (note).
- **Read-only:** `host list`, `box status`, `box list`, `box repo list`
  and `doctor` change nothing.
  `doctor` never asks for root, so it does not check the firewall's open
  ports (it reads only the zone of NetBird's interface).

## Box directory

The box name is `name` in [`box.toml`](#boxtoml); the directory is only
where the box lives. The box ID in `.box-id` names its volumes and finds
its Secret Service entries ([how](architecture.md#box-identity)). The units carry the directory's full path as
written, so it may not hold whitespace, control characters or `%` `$` `:`
`'` `"` `\`; `box new`, `box up` and `box autostart` refuse such a path.

| Path | Written by | Content |
|---|---|---|
| `box.toml` | you (`box new`) | [Settings](#boxtoml) |
| `gitconfig` | you (`box new`) | The coding agent's Git identity; read-only as `/etc/gitconfig` |
| `sandbox/Dockerfile` | you (template) | The sandbox image: `FROM localhost/agent-containers-base:<distribution>-<version>` plus the project's tools. Built with `sandbox/` as context. |
| `sandbox/home-defaults/` | you (template), optional | Files copied into the home when missing ([how](architecture.md#preparing-the-home)) |
| `sandbox/home-setup.d/` | you (template), optional | Scripts run in the home when new or changed |
| `sidecars/<name>/<name>.container` | you (template), optional | A [sidecar](boxes.md#sidecars), started when `sidecars` names it |
| `gateway.toml` | you, optional | [LAN exceptions](#gatewaytoml) |
| `repos.toml` | you (`box new`) | [Repositories, tokens and keys](#repostoml) |
| `.box-id` | `box new`, `box copy`, or the first `box up` | The box ID: 12 hexadecimal digits after comment lines. Do not edit it; a copy of it in another directory is refused (use `box copy`). Deleted, the next `box up` writes a new one: a new box with empty volumes |
| `defaults.toml` | template only | Values `box new` puts into `box.toml`; not read after that |
| `run/` | `box up` | Generated; see below |

| `run/` file | Content |
|---|---|
| `authorized_keys` | The public keys of `ssh-add -L` at the last `box up` |
| `runsc-rootless` | The runsc of the box's gVisor release (`bin/gvisor/<release>/runsc`) with `--ignore-cgroups`; the runtime of sandbox and init containers |
| `repos` | For init-workspace: `<name> <way> <url>` per repository of `repos.toml` |
| `known_hosts` | The sandbox's host key, for the login test |
| `gateway/gateway.nft` | The gateway's nftables rules |
| `egress-proxy/ca/` | With the egress proxy: the proxy's CA (`root.crt`, `root.key`, `names`) |
| `egress-proxy/Caddyfile`, `egress-proxy/environment` | With the egress proxy: the proxy's config, the sandbox's environment |
| `ssh-proxy/routes/` | With the SSH proxy: its `hosts`, `repos` and `known_hosts` ([what](architecture.md#ssh-proxy)) |
| `ssh-proxy/ssh_config`, `ssh-proxy/known_hosts` | With the SSH proxy: the sandbox's ssh settings and the proxy's host key |

### `box.toml`

```toml
name = "myproject"
hostname = "myproject"
sidecars = ["postgres"]
autostart = false
```

Other keys and values of another type are errors. Changes take effect at
the next `box up`. No secrets: values end up in unit files.

| Key | Default | Meaning |
|---|---|---|
| `name` | the directory's name; `box new` writes it | The box name, part of the names of its units, containers, networks, image and Podman secrets; not of its volumes or Secret Service entries, which follow the box ID. Letters, digits, `.`, `_` and `-`, starting with a letter or digit; not `jump`. Unique per host: `box new`, `box copy`, `box up` and `box autostart` refuse a name another box has, known from the host's records (also after `down`) or from its units, as long as its directory still exists and still has that name. A changed name keeps the volumes and Secret Service entries: the next `box up` removes the units, networks, image and Podman secrets of the former name. |
| `hostname` | required; `box new` proposes `<box>-<host>` (the box name in hostname characters, and the [host's name](#host-configuration)) | The sandbox's hostname and its name on `agent-containers-ssh-access`, the `HostName` in `ssh_config`. Lowercase letters, digits and inner `-`, at most 63 characters (one DNS label). Unique per host: `box new`, `box up` and `box autostart` refuse a hostname the units of another box use. It should also be unique across hosts. |
| `sidecars` | `[]` | Folder names in `sidecars/`. Not `gateway`; not `egress-proxy` while the box has the egress proxy. |
| `autostart` | `false` | Set with `box autostart`. |
| `gvisor` | `"pinned"` | The gVisor channel of `platform/gvisor.toml`: `"pinned"`, the release every box runs, or `"candidate"`, the next release under test there (the pinned one while there is none). `box status` and `doctor` show each box's release. |
| `logins` | `[]` | Subscription logins of coding agents whose tokens the [egress proxy](architecture.md#logins) keeps: names from `platform/sidecars/egress-proxy/logins.toml` (`"claude"` tested; `"codex"`, `"gemini"` untested) or from `custom_logins`. The agent logs in itself, except to a login by `url` (a remote MCP server, only in `custom_logins`): that one the proxy keeps (`box login`). The sandbox gets placeholders; the host keeps the refresh token in the Secret Service under `service agent-containers id <box ID> key login host <token endpoint's host>`. No name another login, `api_keys` or `repos.toml` serves. [Usage](usage.md#subscription-logins-through-the-egress-proxy) |
| `custom_logins` | none | A table per login, at the end of the file, for one `logins.toml` has not, such as a remote MCP server with a login of its own: `url`, the MCP server's (Streamable HTTP with Dynamic Client Registration; the older SSE transport and servers without it are not supported; another port only for a host of `config.toml`, the one it names): the proxy logs in (`box login`) and sets the token on the server's path, `box up` reads the endpoints from the server's published metadata (kept in `run/egress-proxy/logins/<name>.json`). Or, for a server without metadata, an agent's own login: `token_endpoint = "<host>/<path>"` and `hosts`, where the agent sends the access token, with optional `access`, `refresh`, the placeholders (default `<name>-proxy-managed-access`, `-refresh`). Active only when `logins` names it; no name of `logins.toml`. [Usage](usage.md#remote-mcp-servers-with-a-login) |
| `api_keys` | none | A table per host, at the end of the file: an API key the [egress proxy](architecture.md#egress-proxy) adds to every request to that host. Fields: `header` (default `"Authorization"`), `format` (default `"Bearer {}"`; `{}` is the key, around it only letters, digits, blanks and `_ . : = -`), `env` (optional: a variable the sandbox gets with the placeholder `replaced-by-the-egress-proxy`). The key lives in the Secret Service under `service agent-containers id <box ID> key api_key host <host>`; `box up` names the command that stores it. Not a host of `repos.toml` or one the proxy serves for it (`api.github.com` …). [Hosts and formats](usage.md#api-keys-through-the-egress-proxy) |

A box created before `box.toml` has an `.env` instead (`SANDBOX_HOSTNAME`,
`REPO_URL`, `SIDECARS`, `AUTOSTART`; the box name is the directory's
name). Every command reads it; `box up` and `box autostart` replace it
with a `box.toml` of the same settings. A box from before `repos.toml`
has `repo` in `box.toml` and an `egress.toml`; every command reads them,
and `box up` replaces them with a `repos.toml` (an SSH `repo` the proxy
served becomes its https URL, the way git took through the former
`insteadOf`; init-workspace then sets the clone's `origin` to it).

### `gateway.toml`

```toml
allow = ["192.168.178.10:443", "192.168.178.32/28"]
```

`allow` is the only key. Each entry is `ADDRESS[/PREFIX][:PORT]`: an IPv4
address or network inside a private range, a port from 1 to 65535 that
holds for TCP and UDP. Without a port, every port. The private ranges the
gateway drops unless allowed: `0.0.0.0/8`, `10.0.0.0/8`, `100.64.0.0/10`,
`127.0.0.0/8`, `169.254.0.0/16`, `172.16.0.0/12`, `192.168.0.0/16`,
`224.0.0.0/3`. IPv6 is dropped completely.

### `repos.toml`

```toml
[[repos]]
url = "https://github.com/owner/repo.git"
name = "repo"                # optional; default: the URL's last part

[[repos]]
url = "git@gitlab.com:group/sub/project.git"
deploy_key = true            # optional, default false

[[repos]]
url = "https://git.example.org:8443/group/project.git"   # described in config.toml

[hosts."github.com"]         # only where the defaults do not fit
api = true                   # optional, default false
```

init-workspace clones every repository whose directory in `workspace/` is
missing, in the box ([how](architecture.md#cloning-the-repositories)); it
never deletes one that exists, and sets only its `origin` to the URL
here when they differ. The egress proxy
runs when an https repository is on a host with a type, or a host has
`api = true`; the SSH proxy when there is an SSH repository. Other
top-level keys and unknown keys are errors.

| Key | Rules |
|---|---|
| `url` | `https://host[:port]/path`, `git@host:path` or `ssh://git@host[:port]/path`; no user or query. An https port on a host with a type must be its https port (`port` in [config.toml](#host-configuration); the URL may also leave it out). One SSH port per host, and an SSH port for one host only: the SSH proxy tells the hosts apart by it. GitHub: `owner/repo`; GitLab: `group(/subgroup)*/project`. https on a host with a type goes through the egress proxy with a token, on another host without one; SSH, on any host, through the SSH proxy with a key. |
| `name` | The directory in `/workspace/repos`. Letters, digits, `.`, `_`, `-`; unique in the box, like the repositories. |
| `deploy_key` | `true` or `false`; SSH URLs only. `true`: the repository's own key (a deploy key, which the hoster binds to one repository) instead of the host's. |
| `api` | `true` or `false`. `true`: every API request gets the host's token (GitHub's REST, GraphQL and MCP server; GitLab's `/api/v4/` and `/api/graphql`). `false`: the sandbox's own token headers are removed. Needs a type. |
| `type` | From before the host configuration described the hosts: read as before, and `box up` moves it into `config.toml` (`[hosts."<host>"]`) and removes it here; one that contradicts `config.toml` is an error. |

A host's type, CA and https port are the same for every box: they live in
the [host configuration](#host-configuration). github.com and gitlab.com
are built in; any other host without a description gets no token. A box
uses a described host only through its repositories there or `api`: the
description alone gives a box nothing.

A host has one token per box: git on all its https repositories, and
with `api` the API and MCP, use it. `secret` of earlier versions is an
error that names what replaced it.

A token is the Secret Service entry with the attributes `service
agent-containers id <box ID> key <github|gitlab> host <host>` (`box token set`
stores it, [how](usage.md#git-through-the-egress-proxy)); the host's SSH key
`service agent-containers id <box ID> key ssh host <host>`, a deploy key
`service agent-containers id <box ID> key deploy_key host <host> repo
<path>`, the private key in OpenSSH's format
([how](usage.md#git-over-ssh)). A lookup finds any entry with at least
the attributes asked for; `box up` refuses a token or key that more than
one entry matches, such as an entry of an earlier version with its own
`secret <name>`, and names them. Entries belong to one box: a renamed box
keeps them, a copy needs its own. Their label, `agent-containers <box>
…`, is for people; nothing looks it up.

### `defaults.toml`

In a template only: some keys of `box.toml`, which `box new` puts into the
new box's `box.toml`.

## Host configuration

`~/.config/agent-containers/config.toml` (`$XDG_CONFIG_HOME` is honoured).
Optional; without it every default applies.

```toml
[build.base.ubuntu]              # build arguments of every Ubuntu base
APT_MIRROR = "http://mirror.example/ubuntu"

[build.base."ubuntu-24.04"]      # of one base tag; wins over the table above

[build.sandbox]                  # of every sandbox image

[boxes]
dir = "~/boxes"                  # box list and doctor also find boxes here

[host]
name = "tuxedo"                  # default: the machine's short hostname

[hosts."git.example.org"]        # a self-managed git host, for every box
type = "gitlab"
ca = "~/.config/agent-containers/ca/example.pem"   # optional
port = 8443                      # optional, default 443
```

- `[hosts."<host>"]`: a self-managed git host (`host add` writes it).
  `type`: `gitlab` (GitHub Enterprise is not supported; github.com and
  gitlab.com are built in and cannot be listed). `ca`: the CA of its https
  certificate, a PEM file (`~` and paths relative to this file work);
  without it the public CAs check it. `port`: its https port. The egress
  proxy reaches such a host on that port, looks its name up through the
  host's DNS (names of a DNS server in the LAN or a VPN work, `.local`
  names do not; [why](findings.md#names-of-a-git-host-in-the-lan)) and
  checks its certificate against `ca`. A box's `repos.toml` decides
  whether the box uses it, and with `api` whether the API gets its token.
- `~/.config/agent-containers/ssh_known_hosts`, next to it: the SSH host
  keys of the git hosts the boxes reach over SSH, confirmed once for every
  box ([how](architecture.md#box-up)). Delete a host's lines, or `host
  remove` it, to confirm them again. A box's own `ssh_known_hosts` from
  before is merged into it at its next `box up` and removed; different keys
  for one host stop that `box up`.

- `[host] name`: the second part of the hostname `box new` proposes
  (`<box>-<host>`). Lowercase letters, digits and inner `-`. Without it,
  the machine's hostname up to the first dot, other characters turned
  into `-`.

- Values are strings or numbers; booleans are errors, nested tables are
  skipped. `VERSION` is an error: the box's `FROM` tag sets it.
- A Dockerfile uses an argument only if it declares it with `ARG`. The
  Ubuntu base knows `APT_MIRROR`: a mirror instead of `archive.ubuntu.com`
  and `security.ubuntu.com`, also for every box image on that base.
- A changed base argument rebuilds that base, and then every box on it.
- `[build.sandbox]` does not reach the images of the gateway and the jump
  host.

## Jump host settings

`platform/jump/.env`, gitignored, written by the first `jump up`.

| Key | Default | Meaning |
|---|---|---|
| `JUMP_BIND` | `127.0.0.1` | `127.0.0.1`: this host only. `0.0.0.0`: the network; the firewall decides per zone. |
| `JUMP_PORT` | `2222` | The host port. |
| `AUTOSTART` | `no` | `yes` or `no`. Set with `jump autostart`. |

Edit the file, or delete it and run `jump up` to be asked again.

## Sidecar units

A sidecar unit is a Quadlet `.container` file. agent-containers installs
it as `agent-containers-<box>-<name>.container` and replaces `${NAME}` for
these names; any other text stays as written, so a misspelt placeholder
reaches the unit unchanged.

| Placeholder | Value |
|---|---|
| `${BOX_NAME}` | The box name |
| `${BOX_ID}` | The box ID; name a sidecar's volume `agent-containers-${BOX_ID}-<name>`, so it stays with a renamed box |
| `${BOX_DIR}` | The box directory; use it for files of the sidecar (relative paths would point into the unit directory) |
| `${SERVICES_NETWORK}` | The box's internal network, for `Network=` |
| `${EGRESS_NETWORK}` | The box's network to the internet; only for a sidecar that must leave the box ([why](security.md#sidecars)) |

The other values the box's own units use are filled in too
(`SANDBOX_HOSTNAME`, `OUTBOUND_NETWORK`, `GATEWAY_IP` …); do not rely on
them in a sidecar.

## Names

Everything is named `agent-containers-…`, so nothing hides a system unit
and boxes do not collide:

| Of | Names |
|---|---|
| A box | Units and containers `-<box>-sandbox`, `-<box>-init-home`, `-<box>-init-workspace`, `-<box>-gateway`, `-<box>-egress-proxy`, `-<box>-ssh-proxy`, `-<box>-<sidecar>`; networks `-<box>-outbound`, `-<box>-egress`, `-<box>-services`, `-<box>-git-ssh`; image `-<box>-sandbox`; volumes `-<box ID>-home`, `-<box ID>-repos`, `-<box ID>-hostkeys`, `-<box ID>-ssh-proxy-hostkeys`; Podman secrets `-<box>-github`, `-<box>-gitlab` (a host's token), `-<box>-gitlab-<host>` (a self-managed GitLab's), `-<box>-ssh-<host>[-<name>]` (an SSH key; `<name>`, the repository's directory, for a deploy key), `-<box>-key-<host>` (an API key), labelled `agent-containers.box=<box>`; plain systemd units `-<box>-login-sync.service`, `-<box>-login-sync.timer` (with `logins`) |
| The jump host | Unit and container `agent-containers-jump`, volume `agent-containers-jump-hostkeys`, image `agent-containers-jump` |
| Shared | Network `agent-containers-ssh-access`; images `agent-containers-base:<tag>`, `agent-containers-gateway`, `agent-containers-egress-proxy`, `agent-containers-ssh-proxy` |

## Files on the host

| Path | Content |
|---|---|
| `~/.config/containers/systemd/agent-containers/<box>/`, `…/jump/` | The generated units. Do not edit them; edit their templates. |
| `~/.config/systemd/user/agent-containers-<box>-login-sync.*` | A box's timer for its `logins` (Quadlet has no timers); generated like the units, removed by `down` and `remove` |
| `~/.config/agent-containers/config.toml` | Host configuration, with the self-managed git hosts |
| `~/.config/agent-containers/ssh_known_hosts` | The git hosts' SSH host keys, confirmed once for every box |
| `~/.local/state/agent-containers/boxes/<box ID>` | The host's record of a box: its directory and name at its last `box new`, `box copy`, `up` or `autostart` (JSON); a cache, checked against the directory at every use ([how](architecture.md#box-identity)) |
| `~/.local/share/agent-containers/` | The Secret Service driver and the attribute files of the Podman secrets (no values) |
| `bin/` in this repository | gVisor: `bin/gvisor/<release>/` per release a channel of `platform/gvisor.toml` names or a box's units still use (`box up` removes the others); `bin/runsc` from before the channels until no box uses it; `bin/conformance/<release>/` releases the conformance tests downloaded without a channel; gitignored |
| `platform/jump/.env`, `platform/jump/run/` | Jump host settings, its `authorized_keys` and `known_hosts`; gitignored |
| `<box>/run/` | See [Box directory](#box-directory) |
| In the home volume: `~/.local/state/agent-containers/home-setup/` | Checksums of the home setup scripts that ran |
