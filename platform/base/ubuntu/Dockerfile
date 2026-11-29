# agent-containers-base:ubuntu-<VERSION>: the platform part of every
# sandbox on Ubuntu. agent-containers relies on what is here; boxes build
# on it with their own Dockerfile (FROM agent-containers-base:ubuntu-26.04)
# and must not undo it. The contract is in platform/README.md.
#
# Built by agent-containers with platform/base/ as context, so the files in
# common/ are shared by every base. VERSION is the Ubuntu release; it comes
# from the tag in the box's FROM line.
ARG VERSION=26.04
FROM docker.io/library/ubuntu:${VERSION}

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       openssh-server git curl ca-certificates tar gzip jq \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /etc/ssh/ssh_host_*

# GitHub's published SSH host keys, fetched over TLS: the first clone needs
# no trust-on-first-use prompt.
RUN curl -fsSL https://api.github.com/meta \
    | jq -r '.ssh_keys[] | "github.com " + .' > /etc/ssh/ssh_known_hosts

# The box user, uid 1000, the same on every base. Ubuntu images since 23.04
# ship the user ubuntu with that uid; remove it to free the uid.
RUN (userdel -r ubuntu 2>/dev/null || true) \
    && useradd -m -u 1000 -U -s /bin/bash box-user \
    && mkdir -p /workspace && chown box-user:box-user /workspace

COPY common/sshd/sshd.conf /etc/ssh/sshd_config.d/agent-containers.conf
COPY common/sshd/entrypoint.sh /usr/local/bin/entrypoint.sh
# Fixed ssh-agent socket path that survives reconnects (see ssh-agent-relink).
COPY --chmod=755 common/sshd/ssh-agent-relink /usr/local/bin/ssh-agent-relink
COPY common/sshd/sshrc /etc/ssh/sshrc
COPY common/profile.d/ssh-agent-sock.sh /etc/profile.d/ssh-agent-sock.sh
COPY common/fish/ssh-agent-sock.fish /etc/fish/conf.d/agent-containers-ssh-agent.fish
# The init container's script and the places templates and boxes fill with
# home defaults and home setup scripts (see common/home-init).
COPY --chmod=755 common/home-init /usr/local/bin/agent-containers-home-init
RUN mkdir -p /etc/agent-containers/home /etc/agent-containers/home-setup.d

EXPOSE 22
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
