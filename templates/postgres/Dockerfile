# postgres: minimal plus a Postgres sidecar, an example of a test service.
#
# The dev container image of this box. It is yours: add what the project
# needs. The platform (sshd, user box-user with uid 1000, entrypoint,
# ssh-agent link, /workspace) comes from agent-containers-base and is
# updated with the agent-containers repository; do not reinstall or
# replace it here, and keep the ENTRYPOINT.
#
# Install tools system-wide (/usr/local, /opt), not into /home/box-user: the
# home is a volume, and once it exists it hides what the image puts there.
#
# The tag chooses the base: <distribution>-<version>, a folder in
# platform/base/ and its release, e.g. ubuntu-26.04 or ubuntu-24.04.
FROM localhost/agent-containers-base:ubuntu-26.04

# Common tools. Remove what you do not need, add what you do.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       less nano vim ripgrep fd-find make \
    && rm -rf /var/lib/apt/lists/*

# Example: a Rust toolchain for all users.
# ENV RUSTUP_HOME=/opt/rustup CARGO_HOME=/opt/cargo PATH=/opt/cargo/bin:$PATH
# RUN curl -fsSL https://sh.rustup.rs | sh -s -- -y --no-modify-path \
#     && chmod -R a+rwX /opt/rustup /opt/cargo
