# Egress proxy for GitHub

A sidecar (Caddy, crun) that holds the box's GitHub token and adds it on
the way out: git, `gh` and GitHub's MCP server in the sandbox work with
the real URLs, without a key or token in the sandbox. Tested on one box;
results in [docs/findings.md](../../../docs/findings.md#secrets-through-an-egress-proxy),
design in [docs/security/secrets.md](../../../docs/security/secrets.md).

In the sandbox `github.com`, `api.github.com` and `api.githubcopilot.com`
resolve to the proxy (network aliases). It answers with certificates from
its own CA, valid only for these names (name constraints); the sandbox
trusts that CA. The token goes to git only for the box's repository;
anything else on `github.com` (public clones, release downloads) passes
without it. The API has no paths to filter by (GraphQL): there the token's
own permissions are the limit.

Not done by `agent-containers` yet: every step below is by hand, per box.

## Setup

`BOX` is the box name, `BOX_DIR` its directory, `OWNER/REPO` its
repository on GitHub.

1. **Copy** this folder to `BOX_DIR/sidecars/egress-proxy/` and add
   `egress-proxy` to `SIDECARS` in `BOX_DIR/.env`.
2. **Rule:** in the copied `Caddyfile`, replace `OWNER/REPO` with the
   box's repository; more repositories, more paths in `@repo`.
3. **Token:** a fine-grained personal access token for that repository
   (Contents read and write, Metadata read; more for `gh pr`, issues …),
   into the Secret Service:

   ```sh
   secret-tool store --label="agent-containers BOX github" \
     service agent-containers box BOX key github
   ```

4. **Podman secret:** a reference to that entry, no value on disk:

   ```sh
   D=REPO_DIR/experiments/secret-service-driver.sh
   printf 'service agent-containers box BOX key github' |
     podman secret create --driver shell \
       --driver-opts "list=$D list,lookup=$D lookup,store=$D store,delete=$D delete" \
       agent-containers-BOX-github -
   ```

5. **CA:** in `BOX_DIR/sidecars/egress-proxy/`, then the certificate (not
   the key) for the sandbox image:

   ```sh
   mkdir -m 700 ca && (umask 077 && openssl req -x509 -newkey ec \
     -pkeyopt ec_paramgen_curve:P-256 -nodes -days 3650 \
     -keyout ca/root.key -out ca/root.crt \
     -subj "/CN=agent-containers BOX egress proxy" \
     -addext "basicConstraints=critical,CA:TRUE" \
     -addext "keyUsage=critical,keyCertSign,cRLSign" \
     -addext "nameConstraints=critical,permitted;DNS:github.com,permitted;DNS:api.githubcopilot.com")
   cp ca/root.crt ../../sandbox/egress-proxy-ca.crt
   ```

   `DNS:github.com` covers its subdomains, `api.github.com` included.

6. **Sandbox image:** at the end of `BOX_DIR/sandbox/Dockerfile`:

   ```dockerfile
   # The egress proxy answers for github.com, api.github.com and
   # api.githubcopilot.com with certificates from its own CA; the system
   # store trusts it, Node and Bun (Claude Code) through NODE_EXTRA_CA_CERTS.
   # gh needs some token to run: the proxy replaces this placeholder.
   # /etc/environment reaches every SSH session through pam_env.
   COPY --chmod=644 egress-proxy-ca.crt /usr/local/share/ca-certificates/egress-proxy-ca.crt
   RUN update-ca-certificates \
       && printf '%s\n' \
          'NODE_EXTRA_CA_CERTS=/usr/local/share/ca-certificates/egress-proxy-ca.crt' \
          'GH_TOKEN=replaced-by-the-egress-proxy' >> /etc/environment
   ```

   Without `--chmod=644` the certificate is readable by root only, and
   Claude Code ignores it.

7. **Git:** SSH remotes over HTTPS, in `BOX_DIR/gitconfig`:

   ```ini
   [url "https://github.com/"]
   	insteadOf = git@github.com:
   ```

8. **SSH config:** `ForwardAgent no` for the box in `~/.ssh/config`; else
   the agent pushes with your key around the proxy.
9. `agent-containers box up BOX_DIR`.

GitHub's MCP server for Claude Code in the sandbox, without a header:
`claude mcp add --transport http github https://api.githubcopilot.com/mcp/`.

## Behaviour

- While the Secret Service is locked, the sidecar's start waits for the
  unlock dialog (`TimeoutStartSec=infinity`); while it is not running, the
  start fails and is retried every 30 seconds (`RestartSec=30`,
  `StartLimitIntervalSec=0`). The sandbox does not wait for it.
- The proxy resolves GitHub's names from public resolvers (`dynamic a` in
  the `Caddyfile`): the network aliases make them point to the proxy
  itself, also inside the proxy.
- The aliases sit on the `services` attachment: `NetworkAlias=` would
  replace them.
