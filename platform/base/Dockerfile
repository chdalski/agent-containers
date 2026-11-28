# agent-containers-base: the platform part of every dev container. The
# agent-containers command relies on what is here; boxes build on it with
# their own Dockerfile (FROM agent-containers-base) and must not undo it.
#
# Contract:
#   - sshd on port 22, key login only, user ubuntu (uid 1000) only
#   - entrypoint: host key on its volume, owners fixed after keep-id
#   - ssh-agent link that survives reconnects (ssh-agent-relink)
#   - /workspace for the bind-mounted clone
#   - git, curl, tar: Orca creates worktrees and installs its server here
# Tools that a project may change belong in the box's Dockerfile.
FROM docker.io/library/ubuntu:26.04

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       openssh-server git curl ca-certificates tar gzip jq \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /etc/ssh/ssh_host_*

# GitHub's published SSH host keys, fetched over TLS: the first clone needs
# no trust-on-first-use prompt.
RUN curl -fsSL https://api.github.com/meta \
    | jq -r '.ssh_keys[] | "github.com " + .' > /etc/ssh/ssh_known_hosts

RUN mkdir -p /workspace && chown ubuntu:ubuntu /workspace

COPY sshd/sshd.conf /etc/ssh/sshd_config.d/agent-containers.conf
COPY sshd/entrypoint.sh /usr/local/bin/entrypoint.sh
# Fixed ssh-agent socket path that survives reconnects (see ssh-agent-relink).
COPY --chmod=755 sshd/ssh-agent-relink /usr/local/bin/ssh-agent-relink
COPY sshd/sshrc /etc/ssh/sshrc
COPY profile.d/ssh-agent-sock.sh /etc/profile.d/ssh-agent-sock.sh

EXPOSE 22
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
