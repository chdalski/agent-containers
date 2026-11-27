# The dev container image of this box. It is yours: add what the project
# needs. The platform (sshd, user ubuntu with uid 1000, entrypoint,
# ssh-agent link, /workspace) comes from agent-containers-base and is
# updated with the agent-containers repository; do not reinstall or
# replace it here, and keep the ENTRYPOINT.
#
# Install tools system-wide (/usr/local, /opt), not into /home/ubuntu: the
# home is a volume, and once it exists it hides what the image puts there.
FROM localhost/agent-containers-base

# Common tools. Remove what you do not need, add what you do.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       less nano vim ripgrep fd-find make \
    && rm -rf /var/lib/apt/lists/*

# Example: a Rust toolchain for all users.
# ENV RUSTUP_HOME=/opt/rustup CARGO_HOME=/opt/cargo PATH=/opt/cargo/bin:$PATH
# RUN curl -fsSL https://sh.rustup.rs | sh -s -- -y --no-modify-path \
#     && chmod -R a+rwX /opt/rustup /opt/cargo
