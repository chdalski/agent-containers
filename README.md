# Agent containers

Sandboxed dev environments for coding agents, reachable over SSH.

- **Sandbox under gVisor:** the coding agent works in a container with
  gVisor's user-space kernel, run by rootless Podman.
- **Sidecars without gVisor:** test services (databases, emulators) run next
  to it. The coding agent reaches them only over the network; it gets no
  container API, so it cannot start containers outside gVisor.
- **One jump host per host:** the only SSH port. Clients such as
  [Orca](https://github.com/stablyai/orca) connect with `ProxyJump`, so many
  boxes share one port and one firewall rule.
- **Gateway per box:** the sandbox reaches the internet, but not your LAN
  or the host.
- **Tokens outside the sandbox:** with an egress proxy, git, `gh` and
  `glab` work in the box while GitHub and GitLab tokens stay in a sidecar.
- **Workspace on the host:** the coding agent's clone lives in a host
  directory, mounted with `keep-id`. It is in your backup and safe from
  `podman volume prune`.
- **Platform and boxes:** this repository holds the platform and box
  templates. A box is a directory outside it with its own sandbox image
  (`sandbox/Dockerfile`, `FROM agent-containers-base:ubuntu-26.04`),
  settings, sidecars and workspace. The platform is used, not copied: a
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

| Document | Answers |
|---|---|
| [docs/usage.md](docs/usage.md) | How do I set up a host, create a box, connect, use git, update, repair? |
| [docs/boxes.md](docs/boxes.md) | What does every box get, what do the templates add, what is optional? |
| [docs/architecture.md](docs/architecture.md) | How are the parts built and how do they work together? |
| [docs/security.md](docs/security.md) | What is protected, against whom, and what stays open? |
| [docs/reference.md](docs/reference.md) | Every command, file, setting and name |
| [docs/findings.md](docs/findings.md) | What was tested about gVisor, Podman, networking and SSH, and what the setup does because of it |
| [docs/glossary.md](docs/glossary.md) | The terms this project defines |
| [CLAUDE.md](CLAUDE.md) | How to change this repository: layout, conventions, pitfalls |

## Development

Using agent-containers needs only the requirements above. To work on the
CLI or the shell scripts, install the development tools with [mise](https://mise.jdx.dev):

```sh
mise install      # ruff, shellcheck, hk and pytest, pinned in mise.toml
mise run lint     # ruff check, ruff format --check, shellcheck
mise run test     # the CLI's tests (tests/), without containers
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
