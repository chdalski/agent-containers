# Secrets for the boxes

Design notes; only case 1 is tested, for GitHub (git, `gh`, its MCP
server) on one box (see
[findings](../findings.md#secrets-through-an-egress-proxy)). Goal: no
secret in the sandbox. What the coding agent can read, it can pass on;
without a secret in the sandbox it can still *use* a permission while it
runs, but not *take it away*.

The needs fall into four cases. Each has its own mechanism; a box enables
only the ones it needs.

## 1. Fixed tokens over HTTP

Git over HTTPS (any hoster), the hosters' APIs and CLIs (`gh`, `glab`),
their MCP servers, other HTTP APIs with an API key.

- **Mechanism:** a proxy sidecar per box (crun) holds the tokens and sets
  the `Authorization` header per rule. In the sandbox the hosters' names
  (`github.com`, `api.github.com`, …) resolve to the sidecar (network
  aliases), which answers with TLS certificates from its own CA; the
  sandbox trusts that CA, which is valid only for these names. So every
  tool works with the real URLs and without its own settings; an
  `insteadOf` turns SSH remotes into HTTPS. A box turns it on with an
  `egress.toml` (`platform/sidecars/egress-proxy/`), one table per hoster
  (`[github]`, `[gitlab]`): its repositories get the token for git;
  `api = true` gives it to the API and the MCP server too.
- **In the sandbox:** nothing.
- **Limits:** the token's own scope, the proxy's rules (only the box's
  remotes), the hoster's rules (protected branches), no forwarded ssh-agent
  (`ForwardAgent no`), or the agent pushes with the user's key around the
  proxy.
- **Tested with GitLab** too (gitlab.com): git and `glab` through the same
  proxy, a `[gitlab]` table in `egress.toml`; its MCP server needs turning
  on per group.
- **Tested** (GitHub, Caddy sidecar): git fetch and push, `gh` (REST and
  GraphQL) and GitHub's hosted MCP server in Claude Code work; the token
  goes to git only for the box's repository, public clones and downloads
  pass without it; the token is nowhere in the sandbox. GitHub takes a
  token for git only as Basic auth (`x-access-token:<token>`), for the
  API as Bearer. `gh` needs some token to run: a placeholder in the
  sandbox, which the proxy replaces.
- **Open:** several repositories with different permissions in one box
  (e.g. one only to read): git and REST can be told apart by path, GraphQL
  and the MCP cannot (see findings).
- **Considered:** plain HTTP to the proxy with `insteadOf` (tested first)
  breaks `gh`, which no longer recognizes the remote; `gh` over a Unix
  socket (`http_unix_socket`) would need `--host-uds=open` in runsc and
  covers only `gh`.

### Git over SSH

For hosters that take git only over SSH, or with deploy keys instead of
tokens: a sidecar holds the key in its `ssh-agent`, bound to the remote's
host (`ssh-add -h`), and offers the agent over the `services` network; the
sandbox reaches it as a local `SSH_AUTH_SOCK` through `socat`. Tested
(see [findings](../findings.md#git-over-ssh-through-an-agent-in-a-sidecar)):
the sandbox pushes to that host and nowhere else, and cannot sign other
data with the key. Deploy keys cover git only, no API.

## 2. OAuth sessions

Remote MCP servers that log in through the browser (e.g. a whiteboard
service's MCP server), and the coding agent's own login.

- **Mechanism, today:** the client stores the OAuth token in the home.
  Accepted like the agent's own login: bound to the user's account,
  revocable at the provider.
- **Mechanism, possible:** an MCP proxy in the sidecar that performs the
  OAuth itself and offers the sandbox an MCP endpoint without login.
- **In the sandbox:** today the token; with the proxy nothing.
- **Researched, untested:** `mcp-remote` does the OAuth login, refreshes
  and stores the tokens, but serves only stdio; `supergateway` in front
  turns that into an HTTP endpoint. With a fixed callback port published
  as `127.0.0.1:PORT`, the host browser's redirect reaches the sidecar.
  Claude Code's `headersHelper` would fetch headers from the sidecar, but
  then the access token is in the sandbox.

## 3. Cloud credentials (AWS)

Short-lived, read-only role credentials for one account, from an SSO
login the user confirms (device code).

- **Mechanism, today possible in the sandbox:** log in, export the role's
  credentials, log out and delete the SSO cache, then run the command with
  only those credentials. Weak spot: during the login the SSO token, which
  can fetch every role of the user, is in the sandbox, and the profile
  file is writable by the agent.
- **Mechanism, better:** a broker in the sidecar. The login happens there;
  the broker fetches only the allowed role and serves it at the container
  credentials address (`AWS_CONTAINER_CREDENTIALS_FULL_URI`), which the AWS
  CLI and SDKs read by themselves.
- **In the sandbox:** the role's credentials until they expire (e.g. 1 h).
- **Researched, untested:** `AWS_CONTAINER_CREDENTIALS_FULL_URI` over
  plain HTTP accepts only loopback and the ECS/EKS addresses (e.g.
  `169.254.170.2`), not a sidecar's name. `credential_process` in an AWS
  profile has no such limit: a command that fetches the role's
  credentials from the sidecar. The profile belongs in the image, not in
  the workspace, where the agent could change it.

## 4. Local test services

Databases and emulators that a box starts as sidecars for its tests (e.g.
SQL Server, LocalStack), with fixed passwords from the project.

- **Mechanism:** none needed. Throwaway data on the box's internal
  `services` network; the values stay in the box's `.env`.
- **In the sandbox:** the password; harmless.
- **Not covered:** passwords of real remote databases. That would need a
  database proxy in the sidecar (it logs in, the sandbox does not) or, as
  the exception, a file with a minimal, short-lived credential.

## One sidecar per mechanism

Every sidecar takes requests from the sandbox, which is not trusted; a
hole in one gives away every secret in it. So a box gets one sidecar per
mechanism, not one for all and not one per hoster:

| Sidecar | Parses from the sandbox | Way out | Secrets |
|---|---|---|---|
| HTTPS proxy (Caddy) | HTTP and TLS | `egress` | tokens of all hosters |
| ssh-agent | the agent protocol only | none | deploy keys |
| OAuth MCP proxy | MCP over HTTP, Node with many dependencies | `egress`, plus a published callback port | OAuth tokens |
| AWS broker | plain HTTP requests | `egress` | role credentials |

- The ssh-agent needs no way out: alone it sits only on the internal
  `services` network, out of reach of a hole in the HTTPS proxy.
- The OAuth proxy is the largest attack surface; it does not sit next to
  the git tokens.
- Each waits for the Secret Service and restarts on its own; a pending
  OAuth login does not hold up git.
- Not one per hoster: two Caddy containers run the same code with the same
  holes, and the tokens belong to the same box anyway.
- A box enables only the sidecars it needs; each costs a unit and a few
  MB of memory.
- The limit: a taken-over sidecar can still pass its secrets out through
  the sandbox, which has its own way out. The separation would be
  complete only if the sandbox reached the outside through the proxies
  alone; that is not planned. An allowlist usable for work (GitHub,
  registries, the Claude API) is a way out of its own, and the code goes
  to the model's provider anyway. Planned instead: a gateway that keeps
  the sandbox out of the LAN (see [architecture.md](../architecture.md#gaps)).

## Where the secrets come from

The host's Secret Service, through a Podman secret with a shell driver
(`platform/host/secret-service-driver.sh`): the Podman secret holds only the
attributes of the Secret Service item, and the value is read at each start
of the sidecar. Nothing reaches the disk; the sandbox gets nothing.

Autostart (tested with KeePassXC): the sidecar's start waits while the
Secret Service is locked, because the lookup asks to unlock and waits for
the answer; while it is not running, the start fails and is retried every
30 seconds until it is. The sandbox does not wait for the sidecar. A
separate unit that watches the `Locked` property is not needed.
