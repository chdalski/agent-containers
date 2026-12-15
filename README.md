# Agent containers

Sandboxed dev environments for coding agents, reachable over SSH.

## Why

A coding agent is most useful when it may work on its own: run commands,
install tools, build and test, push a branch, without asking before each
step. On your own machine that means trusting it with everything you can
reach: your files, your SSH keys and tokens, other projects, your LAN.
And an agent can be steered by what it reads: a web page, an issue, a
dependency.

agent-containers gives each project its own **box**, a dev environment in
which the agent can do all of that while the rest stays out of reach:

- **Your machine stays safe.** The agent runs in a container under
  [gVisor](https://gvisor.dev), a kernel in user space, started by
  rootless [Podman](https://podman.io). It sees its project, not your
  home, your keys or your other projects.
- **Secrets stay outside.** git, `gh` and `glab` work in the box, but the
  GitHub and GitLab tokens stay in a sidecar next to it; the agent can
  use them while it runs, never take them away.
- **Your network stays closed.** The box reaches the internet, but not
  your LAN or the host.
- **You work as usual.** Connect with any SSH client: a terminal, an
  editor's remote mode, or [Orca](https://github.com/stablyai/orca). The
  box runs on your machine or on another host, starts at login if you
  want, and survives restarts and rebuilds.
- **Each project gets what it needs.** A Dockerfile per box for its tools,
  test services such as databases next to it, a template to start from.

What exactly is protected and what stays open is in
[docs/security.md](docs/security.md).

## How it is built

- **Sandbox under gVisor:** the coding agent works in a container with
  gVisor's user-space kernel, run by rootless Podman as systemd units
  ([Quadlet](https://docs.podman.io/en/latest/markdown/podman-systemd.unit.5.html)).
- **Sidecars without gVisor:** test services (databases, emulators) run next
  to it. The coding agent reaches them only over the network; it gets no
  container API, so it cannot start containers outside gVisor.
- **One jump host per host:** the only SSH port. Clients such as
  [Orca](https://github.com/stablyai/orca) connect with `ProxyJump`, so many
  boxes share one port and one firewall rule.
- **Gateway per box:** the sandbox reaches the internet, but not your LAN
  or the host.
- **Tokens and keys outside the sandbox:** with an egress proxy, git,
  `gh` and `glab` work in the box while GitHub and GitLab tokens stay in a
  sidecar; with an SSH proxy, git over SSH while the keys stay in one.
- **Repositories in the box:** the repositories of `repos.toml` are cloned
  in the box into a volume at `/workspace/repos`; no tool on the host
  reads the agent's files by accident. Files go in and out with `box
  file`.
- **Platform and boxes:** this repository holds the platform and box
  templates. A box is a directory outside it with its own sandbox image
  (`sandbox/Dockerfile`, `FROM agent-containers-base:ubuntu-26.04`),
  settings and sidecars. The platform is used, not copied: a
  `git pull` reaches every box at its next `box up`.

## Requirements

Linux with systemd and rootless Podman 5 or newer (Quadlet), OpenSSH with
an ssh-agent, Python 3.11 or newer, and a few tools; the full list is in
[docs/reference.md](docs/reference.md#host-requirements). `box up`
installs the gVisor release this repository pins.

## Quick start

In the clone of this repository:

```sh
ln -s "$PWD/agent-containers" ~/.local/bin/   # agent-containers in your PATH
agent-containers jump up        # first run asks: local only or network, port
agent-containers box new ~/boxes/myproject   # asks: hostname, repository, Git identity; --template NAME (list: box templates)
$EDITOR ~/boxes/myproject/sandbox/Dockerfile   # add the project's tools
agent-containers box up ~/boxes/myproject
```

`~/.ssh/config`:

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

Then `ssh myproject`, or add `myproject` as an SSH target in your client.
For git in the box without your key there, give the box an
[egress proxy](docs/usage.md#git-through-the-egress-proxy).

## Documentation

Read in this order; each builds on the one before:

1. [docs/concepts.md](docs/concepts.md): the parts (host, jump host, box,
   sandbox, gateway, egress proxy, platform, template) and how they fit
   together
2. [docs/boxes.md](docs/boxes.md): what every box gets, what the
   templates add, what is optional
3. [docs/usage.md](docs/usage.md): set up a host, create a box, connect,
   use git, update, repair
4. [docs/architecture.md](docs/architecture.md): how the parts work
   inside: units, networks, the steps of `box up`
5. [docs/security.md](docs/security.md): what is protected, against whom,
   and what stays open

To look up:

- [docs/reference.md](docs/reference.md): every command, file, setting
  and name
- [docs/glossary.md](docs/glossary.md): the terms this project defines
- [docs/findings.md](docs/findings.md): what was tested about gVisor,
  Podman, networking and SSH, and what the setup does because of it
- [AGENTS.md](AGENTS.md): for coding agents and contributors: what to read
  before which change, layout, conventions, pitfalls

## Development

Using agent-containers needs only the requirements above. To work on the
CLI or the shell scripts, install the development tools with [mise](https://mise.jdx.dev):

```sh
mise install      # ruff, shellcheck, hk and pytest, pinned in mise.toml
mise run lint     # ruff check, ruff format --check, shellcheck
mise run test     # the CLI's tests (tests/), without containers
mise run conformance  # gVisor and Podman against what the boxes need (real containers)
mise run fix      # fix what ruff can, format
```

[hk](https://hk.jdx.dev) runs the same checks before every `git push`
(`hk.pkl`). Git never takes hooks from a clone, so install them once:

```sh
hk install --global --mise   # once per machine (Git 2.54+): every repo with an hk.pkl
hk install --mise            # or once per clone
```

With `--mise`, the hook starts hk through `mise x`, which installs missing
tools on the first run. A new clone needs `mise trust` first.

## License

MIT, see `LICENSE`.
