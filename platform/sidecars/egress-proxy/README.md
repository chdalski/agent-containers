# Egress proxy for GitHub and GitLab

A sidecar (Caddy, crun) that holds the box's tokens and adds them on the
way out: git, and with `api = true` also `gh`, `glab` and the hosters' MCP
servers, work in the sandbox with the real URLs, without a key or token
there. Results in [docs/findings.md](../../../docs/findings.md#secrets-through-an-egress-proxy),
design in [docs/security/secrets.md](../../../docs/security/secrets.md).

## Turning it on

1. **Tokens,** one per hoster, into the host's Secret Service, `KEY`
   being `github` or `gitlab` and `NAME` the box's name (its directory's),
   or the name `tokens` in `egress.toml` gives:

   ```sh
   secret-tool store --label="agent-containers NAME KEY" \
     service agent-containers box NAME key KEY
   ```

   With `tokens`, the boxes of one project on several hosts find the same
   entry, e.g. in a KeePassXC database that both hosts use; each host
   still needs it in its own Secret Service.

   - GitHub: a fine-grained personal access token for the box's
     repositories (Contents read and write, Metadata read; more for
     `gh pr`, issues …).
   - GitLab: a project access token (role Developer; `read_repository`,
     `write_repository`, and `api` for `glab`), on gitlab.com also in the
     free tier. A personal access token works too but holds for all your
     projects.

2. **`BOX_DIR/egress.toml`,** one table per hoster:

   ```toml
   tokens = "myproject"         # optional: the NAME above; default: the
                                # box's name

   [github]
   repos = ["owner/repo"]       # git gets the token for these only
   api = true                   # the token for the API and the MCP server
                                # too; default false: git only

   [gitlab]
   host = "gitlab.com"          # the default; a self-managed GitLab's name
   repos = ["group/project"]    # subgroups allowed: group/sub/project
   api = true
   ```

3. **`ForwardAgent no`** for the box in `~/.ssh/config`; else the coding
   agent pushes with your key around the proxy. `box up` warns while it is
   on.
4. `agent-containers box up BOX_DIR`.

`gh` and `glab` come with `claude-dev`; other boxes install them in their
`sandbox/Dockerfile`. GitHub's MCP
server for Claude Code in the sandbox, without a header:
`claude mcp add --transport http github https://api.githubcopilot.com/mcp/`.
GitLab's (`https://gitlab.com/api/v4/mcp`) answers only once it is turned
on for a group.

## What box up does

| Where | What |
|---|---|
| `run/egress-proxy/ca/` | A CA valid only for the hosters' names (name constraints): `github.com` (with its subdomains) and `api.githubcopilot.com`, the GitLab host. Made again when the names change. The key stays here; only the proxy mounts it. |
| `run/egress-proxy/Caddyfile` | `Caddyfile` next to this file plus one part per hoster (`github.caddy`, `gitlab.caddy`): the token for git only on the paths of `repos`; anything else (public clones, downloads, web pages) passes without it. With `api`, the token for every API request (`api.github.com` and GitHub's MCP server; GitLab's `/api/v4/` and `/api/graphql`); without, none, and the sandbox's own token headers are removed. |
| `run/egress-proxy/environment` | `NODE_EXTRA_CA_CERTS`; with `api` placeholders `GH_TOKEN`, `GITLAB_TOKEN` (the CLIs need some token to run; the proxy replaces it), `GITLAB_HOST` for a self-managed GitLab; `insteadOf` from `git@<host>:` to `https://<host>/` as `GIT_CONFIG_*` variables, so the box's gitconfig stays as it is |
| Podman secrets `agent-containers-BOX-KEY` | References to the Secret Service entries through `platform/host/secret-service-driver.sh`, which `box up` installs to `~/.local/share/agent-containers/`: a secret names its driver by path and needs that path to be deleted again. No value on disk. Those of hosters `egress.toml` no longer names are deleted after the restart. |
| Units | `egress-proxy.container` next to this file as a sidecar of the box; the sandbox mounts the CA's certificate and the environment file, and its entrypoint trusts the one and adds the other to `/etc/environment` (pam_env). |

`box remove` deletes the Podman secrets and `run/`; the tokens stay in the
Secret Service.

## Behaviour

- While the Secret Service is locked, the proxy's start waits for the
  unlock dialog (`TimeoutStartSec=infinity`); while it is not running, the
  start fails and is retried every 30 seconds (`RestartSec=30`,
  `StartLimitIntervalSec=0`). The sandbox does not wait for it.
- In the sandbox the hosters' names resolve to the proxy (aliases on the
  `services` attachment; `NetworkAlias=` would replace them). Inside the
  proxy too, so it looks the real addresses up from public resolvers,
  IPv4 only: the box's networks have no IPv6.
- Without `api`, the API answers only what it answers anyone, under the
  hosters' limits for anonymous requests (GitHub: 60 an hour per address,
  shared with the host).
- One token per hoster and box. GraphQL and the MCP servers name no
  repository in the path, so with `api` the token's own permissions are
  the only limit there.
