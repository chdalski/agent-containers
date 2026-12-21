# A self-managed GitLab for tests

A GitLab CE as a rootless Quadlet unit, for tests of the boxes against a
self-managed GitLab: subgroups, deploy keys, project and group access
tokens (gitlab.com's free tier has none), https with a CA of its own, its
MCP server. It lives apart from the boxes, like a server in the LAN: on
the host's address, not on one of their networks.

```sh
testenv/gitlab/testenv-gitlab up          # start (first start: some minutes), host add
testenv/gitlab/testenv-gitlab seed        # groups, subgroups, projects
testenv/gitlab/testenv-gitlab box BOX_DIR # keys, a token, repos.toml entries
agent-containers box up BOX_DIR
testenv/gitlab/testenv-gitlab down        # stop; the data stays
testenv/gitlab/testenv-gitlab remove --yes   # also host remove
```

| What | Value |
|---|---|
| Image | `docker.io/gitlab/gitlab-ce`, the tag in `testenv-gitlab` (`IMAGE`) |
| Unit | `~/.config/containers/systemd/agent-containers-testenv/agent-containers-testenv-gitlab.container`, from `gitlab.container` |
| Volumes | `agent-containers-testenv-gitlab-config`, `-logs`, `-data` (doctor does not count them as leftovers) |
| Name in the boxes | `gitlab.169-254-1-2.sslip.io`: public DNS (sslip.io) answers `169.254.1.2`, the host as the containers see it (pasta) |
| Ports | https 8443, SSH 2224, published on the host's address (that of its default route); `up` takes a changed address |
| TLS | `run/tls/`: a CA (`ca.crt`) and GitLab's certificate for its name, made once (gitignored); `up` describes the host with that CA (`host add --ca … --port 8443`) |
| Web and API from the host | `https://<host address>:8443` (the certificate names the host's name, not the address); the root user's API token is in `run/root-token` (gitignored) |

`seed` creates `agent-containers/ac-sub1/sub1-project1`,
`ac-sub1/sub1-project2`, `ac-sub2/sub2-project1` and
`ac-sub2/sub2-project2`, each with a README. `box` gives a box:

- a deploy key with write access for `sub1-project1` and `sub2-project1`,
- the host's SSH key, as an SSH key of the root user, for `sub1-project2`,
- a group access token on `agent-containers` (Developer; `api`,
  `read_repository`, `write_repository`, `mcp`), stored with `box token
  set`, for `sub2-project2` over https, the API and MCP,
- GitLab's SSH host keys in `~/.config/agent-containers/ssh_known_hosts`
  (scanned from the server it started, so `box up` asks nothing),
- the four projects in its `repos.toml` (`box repo add`) and
  `[hosts."gitlab.169-254-1-2.sslip.io"] api = true`.

Run `box` again to replace the keys and the token. A Developer may not
push to the protected `main`: push a branch.

Why it runs this way, and what was tested:
[findings](../../docs/findings.md#a-self-managed-gitlab-on-another-ssh-port),
[over https](../../docs/findings.md#a-self-managed-gitlab-over-https-with-its-own-ca).
