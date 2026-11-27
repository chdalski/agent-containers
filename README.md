# Agent containers

Sandboxed dev environments for coding agents, reachable over SSH.

- **Dev container under gVisor:** the coding agent works in a container with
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
- **Platform and boxes:** this repository holds the platform and a box
  template. A box is a directory outside it with its own Dockerfile
  (`FROM agent-containers-base`), settings, sidecars and workspace. The
  platform is used, not copied, so `git pull` updates every box.

## Requirements

Linux with rootless Podman (cgroup v2), Docker Compose v2 as the Compose
provider, OpenSSH with an ssh-agent, `git`, `jq`, `curl`, `zstd`. gVisor is
downloaded on first start.

## Quick start

In the clone of this repository:

```sh
ln -s "$PWD/agent-containers" ~/.local/bin/   # agent-containers in your PATH
platform/jump/run-jump.sh       # first run asks: local only or network, port
cp -r template/box ~/boxes/myproject
cd ~/boxes/myproject
mv .env.example .env            # set DEV_HOSTNAME and REPO_URL
mv gitconfig.example gitconfig  # set the coding agent's Git identity
                                # edit Dockerfile: add the project's tools
agent-containers up
```

`~/.ssh/config`:

```
Match originalhost devgw
  HostName 127.0.0.1
  Port 2222
  User jump

Host myproject
  HostName myproject          # DEV_HOSTNAME
  User ubuntu
  ProxyJump devgw
  ForwardAgent yes
```

Then `ssh myproject`, or add `myproject` as an SSH target in your client.
To use the boxes of one host from another machine, see "Several hosts" in
[docs/README.md](docs/README.md#several-hosts).

## Documentation

- [docs/README.md](docs/README.md): building blocks, usage (boxes, SSH,
  Orca, several hosts), how it works, known limitations.
- [docs/findings.md](docs/findings.md): what we tested about gVisor,
  rootless Podman, networking and SSH, and what the setup does because of it.
- [platform/README.md](platform/README.md): the contract of the base image.

## License

MIT, see `LICENSE`.
