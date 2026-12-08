# How the components interact

The coding agent works in a gVisor sandbox and sees neither your SSH key
nor a token. Clients reach the sandbox only through the jump host. Git,
`gh` and `glab` reach GitHub and GitLab through the box's egress proxy,
which is the only part that gets the token: at its start, from the host's
Secret Service.

The containers, networks and units in detail are in
[README.md](README.md#containers-and-networks); the egress proxy in
[platform/sidecars/egress-proxy/README.md](../platform/sidecars/egress-proxy/README.md).

## Overview

```mermaid
%%{init: {"theme": "neutral", "flowchart": {"htmlLabels": false, "curve": "step"}}}%%
flowchart LR
  ws["Workstation<br/>Orca, terminal"]
  subgraph host["Host"]
    jump["jump (crun)<br/>forwarding only"]
    subgraph box["Box"]
      sb["sandbox (gVisor)<br/>sshd, coding agent"]
      proxy["egress-proxy (crun)<br/>Caddy, own CA"]
      sec["Podman secret<br/>attributes only"]
      gw["gateway (crun)<br/>nftables"]
    end
    ss["Secret Service<br/>e.g. KeePassXC"]
  end
  hoster["GitHub, GitLab"]
  net["Internet"]
  lan["LAN, host"]

  ws -- "ssh -J" --> jump
  jump -- "port 22" --> sb
  sb -- "HTTPS" --> proxy
  proxy -- "+ token" --> hoster
  sec -- "secret-tool lookup" --> ss
  sec -- "token at start" --> proxy
  sb -. "no token" .-> gw
  gw -. "forwards" .-> net
  gw -- "dropped" --x lan
  linkStyle 3,4,5 stroke:#ff7a1a,stroke-width:3px
```

Arrows point from the caller. Orange marks the token: at the proxy's
start, Podman reads it through the secret's driver from the Secret Service
and hands it to the proxy, which adds it only to requests to the hosters.
The dotted arrows are the sandbox's other way out: through the box's
gateway to the internet, never to private ranges (LAN, host, other
container networks) but what the box's `gateway.toml` allows. How the
units, the init container and the volumes come in is in the flows below.

## Four flows

### `box up`

Runs on the host as you, with your git and your ssh-agent; the full list
is in [README.md](README.md#agent-containers-box-up-box_dir).

1. Clones `REPO_URL` into `workspace/` once, with your SSH key. The host
   never runs git there again.
2. Reads `egress.toml`: writes the Caddyfile, the CA and the sandbox's
   environment, and one Podman secret per hoster that holds only the
   attributes of the Secret Service entry.
3. Checks with `secret-tool lookup` that the token is there; a locked
   Secret Service asks to unlock.
4. Builds the base image, the sandbox image and the gateway's image, and
   writes the gateway's rules from `gateway.toml`.
5. Writes the Quadlet units; systemd restarts gateway, init, proxy and
   sandbox and waits until they pass their health checks.
6. Deletes the Podman secrets of hosters `egress.toml` no longer names,
   checks that the sandbox's only default route is the gateway, then
   tests the login through the jump host.

### Login on the host (autostart)

With `AUTOSTART=yes`, without a command:

1. systemd starts the sandbox unit; `Wants=` pulls in the gateway, init,
   the proxy and the networks.
2. init copies missing home defaults (e.g. `~/.claude/settings.json`) and
   runs new or changed setup scripts, under gVisor.
3. The proxy needs its token. While the Secret Service is not running, its
   start fails and systemd retries every 30 seconds; while it is locked,
   the start waits for the unlock.
4. The sandbox starts after the proxy's start ends: at once when the
   start failed (git over HTTPS then works from the proxy's next try, see
   [findings.md](findings.md#secrets-through-an-egress-proxy)), after the
   unlock when the start waits for it.
5. From then on Podman checks sandbox and proxy every 30 seconds; after
   three failed checks it kills the container and systemd starts it again.

### A `git push` from the box

```mermaid
%%{init: {"theme": "neutral"}}%%
sequenceDiagram
  participant git as git in the sandbox
  participant proxy as egress-proxy
  participant hoster as GitHub
  Note over git: remote git@github.com:owner/repo<br/>insteadOf turns it into https://github.com/…
  git->>proxy: HTTPS to github.com (resolves to the proxy)
  Note over git,proxy: TLS with the proxy's CA,<br/>valid only for the hosters' names
  proxy->>proxy: path in repos? add the token
  proxy->>hoster: request with token (IPv4)
  hoster-->>git: answer, through the proxy
```

With `api = true`, `gh` and `glab` send a placeholder token; the proxy
replaces it on every API request.

### A client connects

1. The client runs `ssh -J jump@<host>:2222 box-user@<SANDBOX_HOSTNAME>`;
   the sandbox publishes no port.
2. The jump host accepts keys only, has no shell and forwards only to
   port 22. SSH is encrypted end to end, so it sees only encrypted data.
3. The sandbox's sshd checks `run/authorized_keys` and shows the host key
   from the `hostkeys` volume.
4. Orca starts its server in the home, a volume that survives rebuilds of
   the image.

## Each component knows only its part

| Component | Runs | Does | Holds | Never sees |
|---|---|---|---|---|
| agent-containers | host, as you | builds images, writes units, creates secrets, clones once | nothing lasting | the token's value; it only checks that one exists |
| systemd + Quadlet | host, user session | turns `.container` and `.network` files into services, starts them at login | units | secrets |
| Secret Service | host, your session | hands out tokens by attributes | the tokens | — |
| Podman secret | host, Podman | refers to the entry, through `secret-service-driver` | `service … box … key …` | the value: nothing on disk |
| egress-proxy | container, crun | Caddy: adds the token per path, TLS with its own CA | the token as environment, the CA key | your SSH key |
| sandbox | container, gVisor | sshd, coding agent, Orca's server, the clone | home, workspace, the CA's certificate | token, CA key, your SSH key, a container API |
| init | container, gVisor | prepares the home, then exits | nothing | token |
| gateway | container, crun | the only way out of sandbox and init: forwards, masquerades, drops private ranges | its rules | token, the content of TLS connections |
| jump | container, crun | the host's only SSH port | its host key, `authorized_keys` | the content of connections |

## Gaps

- **The internet is open:** what does not go through the proxy leaves
  through the gateway, without a token. The gateway keeps the sandbox out
  of the LAN and the host; an allowlist for the internet is not planned:
  the code goes to the model's provider anyway, and any usable list
  (GitHub, registries, the Claude API) is a way out of its own.
- **One token per hoster and box:** all repositories of a hoster share it;
  a GitHub App could give each box a token limited to its repositories.
- **One repository per box:** `REPO_URL` takes one address, cloned on the
  host with your key.
- **SSH-only hosters:** an ssh-agent sidecar is tested
  ([findings.md](findings.md)) but not part of the platform yet.
