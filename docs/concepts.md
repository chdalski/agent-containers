# Concepts

The parts of agent-containers and how they fit together. Read this first;
the other documents build on these terms.

## The idea in one picture

You run a coding agent on a project. It works in a **box** on a **host**
(your laptop, or another machine). You reach the box over SSH from a
**workstation** (often the same machine) with a terminal, an editor or
Orca. The agent can build, test and push, but it cannot reach your files,
your keys, your tokens or your LAN.

```mermaid
%%{init: {"theme": "neutral", "flowchart": {"htmlLabels": false, "curve": "step"}}}%%
flowchart LR
  ws["Workstation<br/>Orca, terminal"]
  subgraph host["Host"]
    jump["jump (crun)<br/>forwarding only"]
    ss["Secret Service<br/>e.g. KeePassXC"]
    subgraph box["Box"]
      sb["sandbox (gVisor)<br/>sshd, coding agent"]
      proxy["egress-proxy (crun)<br/>Caddy, own CA"]
      sshp["ssh-proxy (crun)<br/>sshd, git commands only"]
      sec["Podman secret<br/>attributes only"]
      gw["gateway (crun)<br/>nftables"]
    end
  end
  hoster["GitHub, GitLab"]
  net["Internet"]
  lan["LAN, host"]

  ws -- "ssh -J" --> jump
  jump -- "port 22" --> sb
  sb -- "HTTPS" --> proxy
  proxy -- "+ token" --> hoster
  ss -- "secret-tool lookup" --> sec
  sec -- "token at start" --> proxy
  sb -- "git over SSH" --> sshp
  sshp -- "+ key" --> hoster
  sec -- "key at start" --> sshp
  sb -. "no token" .-> gw
  gw -. "forwards" .-> net
  gw -- "dropped" --x lan
  ws ~~~ ss
  linkStyle 3,4,5,7,8 stroke:#ff7a1a,stroke-width:3px
```

Arrows point from the caller; orange arrows follow the tokens and SSH
keys instead, from where they are kept to where they are used: at a
proxy's start, Podman reads them through the secret's driver from the
Secret Service and hands them to that proxy. The egress proxy adds the
host's one token to HTTPS requests to the hosters, for git only on the
paths of `repos.toml`; the SSH proxy runs git's commands at the hosters
with a key, the host's or a repository's own deploy key, for the
repositories of `repos.toml` only.
The dotted arrows are the sandbox's other way out: through the box's
gateway to the internet, never to private ranges (LAN, host, other
container networks) except what the box's `gateway.toml` allows.

## Host and workstation

- The **host** runs the boxes: rootless Podman starts them as systemd
  units of your user. A host can run many boxes.
- The **workstation** is where your SSH client runs. It can be the host
  itself, or a laptop that reaches boxes on several hosts.

## The jump host

Each host has one **jump host**: a small container that is the host's only
SSH port into its boxes. It accepts your keys, gives no shell and only
forwards to the boxes. Your SSH client goes through it with `ProxyJump`,
so all boxes of a host share one port and one firewall rule.

## A box

A **box** is the environment of one project. It is defined by a **box
directory** outside this repository (e.g. `~/boxes/myproject/`) and
consists of several containers:

- **Sandbox:** where the coding agent works. A container under gVisor with
  sshd, the project's tools, and your SSH client's sessions. You log in
  here as `box-user`.
- **Gateway:** the sandbox's route to the internet. It drops everything
  to private addresses: LAN, host, other boxes.
- **Egress proxy** (optional): holds the GitHub and GitLab tokens, the
  API keys of `box.toml` (for example of an LLM provider) and the tokens
  of a coding agent's subscription login, and adds them to the box's
  requests to those hosts. The sandbox never sees them.
- **SSH proxy** (optional): holds the SSH keys for git, one per
  repository, and runs git's commands at the hosts with them. The sandbox
  never sees them either.
- **Sidecars** (optional): test services such as a database, next to the
  sandbox on an internal network.
- **Init containers:** run before each start of the sandbox, then exit.
  `init-home` prepares its home; `init-workspace` clones the missing
  repositories of `repos.toml`.

Two places hold the box's data:

- **Workspace:** the project's clones, in a Podman volume at
  `/workspace/repos`, cloned by the box itself. Files go in and out with
  `box file`; push what matters, as the volume is not in a backup of
  your files.
- **Home:** `/home/box-user`, a Podman volume: the agent's logins,
  dotfiles, tools it installed, Orca's server. It survives restarts and
  rebuilds.

A box has two names. The **box name** (`name` in `box.toml`) names what
is made again at every start: units, containers, image. The **box ID**
(`.box-id`, written once) names what must last: the volumes and the
box's entries in the Secret Service. A renamed box keeps its data; a copy
of the directory is refused, `box copy` gives the copy its own ID
([how](architecture.md#box-identity)).

The sandbox's container itself is created anew at every start. What is
not in the workspace, the home or the image is gone after a restart.

## Where a box comes from

| Part | What it is | Who owns it |
|---|---|---|
| **Platform** | Everything in this repository a box uses directly: the command line, the base image, the units of sandbox, gateway, proxy and jump host | this repository; a `git pull` reaches every box at its next `box up` |
| **Base** | The image every sandbox starts `FROM`: sshd, `box-user`, the entrypoint | the platform |
| **Template** | The start of a new box (`minimal`, `postgres`, `claude-dev`), copied once by `box new` | after copying: the box |
| **Box directory** | The box's `Dockerfile` (base plus the project's tools), `box.toml` settings, `repos.toml`, sidecars, optional `gateway.toml` | you |

## A day with a box

1. `agent-containers box up` builds the box's image if needed, writes its
   units and starts it. With autostart, the box starts at login instead.
2. You connect: `ssh myproject`, or the box as a target in your editor or
   Orca.
3. The agent works in the workspace, installs what it needs in its home,
   runs tests against its sidecars, and pushes through the egress proxy.
4. `agent-containers update` now and then builds the images with current
   packages; each box takes them at its next start.

Next: [boxes.md](boxes.md), what a box brings in detail.
