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
- **Workspace on the host:** the coding agent's clone lives in a host
  directory, mounted with `keep-id`. It is in your backup and safe from
  `podman volume prune`.
- **Platform and boxes:** this repository holds the platform and box
  templates. A box is a directory outside it with its own sandbox image
  (`sandbox/Dockerfile`, `FROM agent-containers-base:ubuntu-26.04`),
  settings, sidecars and workspace. The
  platform is used, not copied, so `git pull` updates every box.

## Requirements

Linux with systemd and rootless Podman 5 or newer (cgroup v2, Quadlet),
OpenSSH with an ssh-agent, Python 3.11 or newer, `git`, `curl`, `zstd`.
gVisor is downloaded on first start.

## Quick start

In the clone of this repository:

```sh
ln -s "$PWD/agent-containers" ~/.local/bin/   # agent-containers in your PATH
agent-containers jump up        # first run asks: local only or network, port
agent-containers box new ~/boxes/myproject   # asks: hostname, repository, Git identity; --template, see box templates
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
  HostName myproject          # SANDBOX_HOSTNAME
  User box-user
  ProxyJump devgw
  ForwardAgent yes
```

Then `ssh myproject`, or add `myproject` as an SSH target in your client.
To use the boxes of one host from another machine, see "Several hosts" in
[docs/README.md](docs/README.md#several-hosts).

## Documentation

- [docs/README.md](docs/README.md): building blocks, usage (boxes, SSH,
  Orca, several hosts), how it works, known limitations.
- [docs/architecture.md](docs/architecture.md): how host, box, jump host,
  egress proxy and Secret Service interact, with diagrams.
- [docs/findings.md](docs/findings.md): what we tested about gVisor,
  rootless Podman, networking and SSH, and what the setup does because of it.
- [docs/glossary.md](docs/glossary.md): the terms this project defines (box,
  sandbox, sidecar, init container, jump host, …).
- [platform/README.md](platform/README.md): the contract of the base image.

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
