# agent-containers-base:ubuntu-<VERSION>: the platform part of every
# sandbox on Ubuntu. agent-containers relies on what is here; boxes build
# on it with their own Dockerfile (FROM agent-containers-base:ubuntu-26.04)
# and must not undo it. The contract is in platform/README.md.
#
# Built by agent-containers with platform/base/ as context, so the files in
# common/ are shared by every base. Build arguments:
#   VERSION     the Ubuntu release, from the tag in the box's FROM line; no
#               default, so the FROM line is its only source
#   APT_MIRROR  optional, from [build.base.ubuntu] in the host's
#               ~/.config/agent-containers/config.toml: an Ubuntu mirror
#               used instead of archive.ubuntu.com and security.ubuntu.com,
#               also by every box image built on this base
ARG VERSION
FROM docker.io/library/ubuntu:${VERSION}

ARG APT_MIRROR=
RUN if [ -n "$APT_MIRROR" ]; then \
      sed -i -e "s|http://archive.ubuntu.com/ubuntu/|${APT_MIRROR%/}/|" \
             -e "s|http://security.ubuntu.com/ubuntu/|${APT_MIRROR%/}/|" \
             /etc/apt/sources.list.d/ubuntu.sources; \
    fi

# netcat-openbsd: the ssh_config of the SSH proxy reaches it with nc
# (ProxyCommand).
# apt-get upgrade: the Ubuntu image carries the updates up to its own
# build; this takes those since then. It runs again whenever this layer is
# built again, not at every build (the layer is cached).
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
       openssh-server git curl ca-certificates tar gzip jq tmux \
       netcat-openbsd \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /etc/ssh/ssh_host_*

# GitHub's published SSH host keys, fetched over TLS: the first clone needs
# no trust-on-first-use prompt.
RUN curl -fsSL https://api.github.com/meta \
    | jq -r '.ssh_keys[] | "github.com " + .' > /etc/ssh/ssh_known_hosts

# The box user, uid 1000, the same on every base. Ubuntu images since 23.04
# ship the user ubuntu with that uid; remove it to free the uid.
# /workspace belongs to root, so a write outside its mounts fails instead of
# vanishing with the container; /workspace/repos, where the box's repos
# volume is mounted, belongs to the box user, which a new volume copies on
# its first mount, whoever mounts it (docs/findings.md, "The repositories
# in a volume at /workspace/repos").
RUN (userdel -r ubuntu 2>/dev/null || true) \
    && useradd -m -u 1000 -U -s /bin/bash box-user \
    && install -d -o root -g root -m 755 /workspace \
    && install -d -o box-user -g box-user /workspace/repos

COPY common/sshd/sshd.conf /etc/ssh/sshd_config.d/agent-containers.conf
COPY common/sshd/entrypoint.sh /usr/local/bin/entrypoint.sh
# Fixed ssh-agent socket path that survives reconnects (see ssh-agent-relink).
COPY --chmod=755 common/sshd/ssh-agent-relink /usr/local/bin/ssh-agent-relink
COPY common/sshd/sshrc /etc/ssh/sshrc
# The sandbox unit's health check (HealthCmd=): sshd listens, no login hangs.
COPY --chmod=755 common/sshd/healthcheck /usr/local/bin/agent-containers-healthcheck
COPY --chmod=755 common/sshd/orca-stale-lock /usr/local/bin/agent-containers-orca-stale-lock
COPY common/profile.d/ssh-agent-sock.sh /etc/profile.d/ssh-agent-sock.sh
COPY common/fish/ssh-agent-sock.fish /etc/fish/conf.d/agent-containers-ssh-agent.fish
# init-home's script and the places templates and boxes fill with
# home defaults and home setup scripts (see common/home-init).
COPY --chmod=755 common/home-init /usr/local/bin/agent-containers-home-init
RUN mkdir -p /etc/agent-containers/home-defaults /etc/agent-containers/home-setup.d
# The script of init-workspace, which clones the box's repositories (see
# common/workspace-init).
COPY --chmod=755 common/workspace-init /usr/local/bin/agent-containers-workspace-init

EXPOSE 22
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
