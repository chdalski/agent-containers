# SSH proxy for git

The platform's sidecar (sshd, crun) that holds a box's SSH keys and runs
git's commands at the git host with them. A box gets it when its
`repos.toml` has an SSH repository.

- Set it up: [docs/usage.md](../../../docs/usage.md#git-over-ssh)
- Keys of `repos.toml`: [docs/reference.md](../../../docs/reference.md#repostoml)
- How it works: [docs/architecture.md](../../../docs/architecture.md#ssh-proxy)
- What it protects and what it leaves open: [docs/security.md](../../../docs/security.md#ssh-proxy)
- Tests: [docs/findings.md](../../../docs/findings.md#the-sidecar-ends-ssh-and-picks-the-key-by-path)
