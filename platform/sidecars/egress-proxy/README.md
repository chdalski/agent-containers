# Egress proxy for GitHub

A sidecar (Caddy, crun) that holds the box's GitHub token and adds it on
the way out: git, and with `api = true` also `gh` and GitHub's MCP server,
work in the sandbox with the real URLs, without a key or token there.
Results in [docs/findings.md](../../../docs/findings.md#secrets-through-an-egress-proxy),
design in [docs/security/secrets.md](../../../docs/security/secrets.md).

## Turning it on

1. **Token:** a fine-grained personal access token for the box's
   repositories (Contents read and write, Metadata read; more for
   `gh pr`, issues …), into the host's Secret Service:

   ```sh
   secret-tool store --label="agent-containers BOX github" \
     service agent-containers box BOX key github
   ```

2. **`BOX_DIR/egress.toml`:**

   ```toml
   [github]
   repos = ["owner/repo"]   # git gets the token for these only
   api = true               # the token for the API and the MCP server too;
                            # default false: git only
   ```

3. **`ForwardAgent no`** for the box in `~/.ssh/config`; else the coding
   agent pushes with your key around the proxy. `box up` warns while it is
   on.
4. `agent-containers box up BOX_DIR`.

GitHub's MCP server for Claude Code in the sandbox, without a header:
`claude mcp add --transport http github https://api.githubcopilot.com/mcp/`.

## What box up does

| Where | What |
|---|---|
| `run/egress-proxy/ca/` | A CA, once per box, valid only for `github.com` (with its subdomains) and `api.githubcopilot.com` (name constraints). The key stays here; only the proxy mounts it. |
| `run/egress-proxy/Caddyfile` | From the `Caddyfile` next to this file: the token for git only on the paths of `repos`; anything else on `github.com` (public clones, release downloads) passes without it. With `api`, the token for every request to `api.github.com` and to `api.githubcopilot.com/mcp`; without, none. |
| `run/egress-proxy/environment` | `NODE_EXTRA_CA_CERTS`, with `api` a placeholder `GH_TOKEN` (gh needs some token to run; the proxy replaces it), and `insteadOf` from `git@github.com:` to `https://github.com/` as `GIT_CONFIG_*` variables, so the box's gitconfig stays as it is |
| Podman secret `agent-containers-BOX-github` | A reference to the Secret Service entry through `platform/host/secret-service-driver.sh`, which `box up` installs to `~/.local/share/agent-containers/`: a secret names its driver by path and needs that path to be deleted again. No value on disk. |
| Units | `egress-proxy.container` next to this file as a sidecar of the box; the sandbox mounts the CA's certificate and the environment file, and its entrypoint trusts the one and adds the other to `/etc/environment` (pam_env). |

`box remove` deletes the Podman secret and `run/`; the token stays in the
Secret Service.

## Behaviour

- While the Secret Service is locked, the proxy's start waits for the
  unlock dialog (`TimeoutStartSec=infinity`); while it is not running, the
  start fails and is retried every 30 seconds (`RestartSec=30`,
  `StartLimitIntervalSec=0`). The sandbox does not wait for it.
- In the sandbox GitHub's names resolve to the proxy (aliases on the
  `services` attachment; `NetworkAlias=` would replace them). Inside the
  proxy too, so it looks the real addresses up from public resolvers.
- Without `api`, the API answers only what it answers anyone, under
  GitHub's limit for anonymous requests (60 an hour per address, shared
  with the host).
- One token per box. GraphQL and the MCP name no repository in the path,
  so with `api` the token's own permissions are the only limit there.
