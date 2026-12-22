# Egress proxy for GitHub and GitLab

The platform's sidecar (Caddy, crun) that holds a box's tokens, API
keys and the tokens of its logins, and adds them on the way out. A box
gets it when its `repos.toml` needs a token or its `box.toml` has
`api_keys` or `logins`. `keeper.py` keeps the logins' tokens and logs in to a login by url;
`logins.toml` names the logins a box can have.

- Set it up: [docs/usage.md](../../../docs/usage.md#git-through-the-egress-proxy), [logins](../../../docs/usage.md#subscription-logins-through-the-egress-proxy)
- Keys of `repos.toml`: [docs/reference.md](../../../docs/reference.md#repostoml)
- How it works: [docs/architecture.md](../../../docs/architecture.md#egress-proxy)
- What it protects and what it leaves open: [docs/security.md](../../../docs/security.md#egress-proxy)
- Tests: [docs/findings.md](../../../docs/findings.md#secrets-through-an-egress-proxy)
