# A self-managed GitLab for tests

A GitLab CE as a rootless Quadlet unit, for tests of the boxes against a
self-managed GitLab: subgroups, deploy keys, project and group access
tokens (gitlab.com's free tier has no access tokens). It lives apart from
the boxes, like a server in the LAN: on the host's address, not on one of
their networks.

```sh
testenv/gitlab/testenv-gitlab up          # start (first start: some minutes)
testenv/gitlab/testenv-gitlab seed        # groups, subgroups, projects
testenv/gitlab/testenv-gitlab box BOX_DIR # keys, a token, repos.toml entries
agent-containers box up BOX_DIR
testenv/gitlab/testenv-gitlab down        # stop; the data stays
testenv/gitlab/testenv-gitlab remove --yes
```

| What | Value |
|---|---|
| Image | `docker.io/gitlab/gitlab-ce`, the tag in `testenv-gitlab` (`IMAGE`) |
| Unit | `~/.config/containers/systemd/agent-containers-testenv/agent-containers-testenv-gitlab.container`, from `gitlab.container` |
| Volumes | `agent-containers-testenv-gitlab-config`, `-logs`, `-data` (doctor does not count them as leftovers) |
| Name in the boxes | `gitlab.169-254-1-2.sslip.io`: public DNS (sslip.io) answers `169.254.1.2`, the host as the containers see it (pasta) |
| Ports | HTTP 8929, SSH 2224, published on the host's address (that of its default route); `up` takes a changed address |
| Web and API from the host | `http://<host address>:8929`; the root user's API token is in `run/root-token` (gitignored) |

`seed` creates `agent-containers/ac-sub1/sub1-project1`,
`ac-sub1/sub1-project2` and `ac-sub2/sub2-project1`, each with a README.
`box` stores, for the box's ID, in the Secret Service:

- a deploy key with write access for `sub1-project1` and `sub2-project1`,
- the host's SSH key, as an SSH key of the root user, for `sub1-project2`,
- a group access token on `agent-containers` (Developer; `api`,
  `read_repository`, `write_repository`) as the host's token, for https.

It writes GitLab's host keys into the box's `ssh_known_hosts` (scanned
from the server it started, so `box up` asks nothing) and adds the
projects to its `repos.toml` with `box repo add`. Run it again to replace
the keys and the token.

Why it runs this way, and what was tested:
[findings](../../docs/findings.md#a-self-managed-gitlab-on-another-ssh-port).
HTTPS through the egress proxy does not reach it yet: the proxy resolves
the hosters through public DNS and checks their certificates against the
public CAs, and this GitLab has plain HTTP.
