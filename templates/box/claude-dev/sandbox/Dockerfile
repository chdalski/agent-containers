# claude-dev: Claude Code, fish with starship in terminals, mise for project tools,
# gh and glab, and libraries for headless Electron apps (xvfb).
#
# The sandbox image of this box. It is yours: add what the project
# needs. The platform (sshd, user box-user with uid 1000, entrypoint,
# ssh-agent link, ~/workspace) comes from agent-containers-base and is
# updated with the agent-containers repository; do not reinstall or
# replace it here, and keep the ENTRYPOINT.
#
# Install tools system-wide (/usr/local, /opt), not into /home/box-user: the
# home is a volume, and once it exists it hides what the image puts there.
# For the home, put files into home-defaults/ (copied into the home if missing) and
# scripts into home-setup.d/ (run as box-user when new or changed); the
# box's init container applies both before every start. Tools that mise and
# rustup install live in the home volume and survive rebuilds of the image.
#
# The tag chooses the base: <distribution>-<version>, a folder in
# platform/base/ and its release, e.g. ubuntu-26.04 or ubuntu-24.04.
FROM localhost/agent-containers-base:ubuntu-26.04

# Common tools; unzip and xz-utils unpack what mise downloads.
# build-essential (gcc, g++, make, libc6-dev) and pkg-config: the C compiler
# and linker that cargo, native Node modules and Python extensions need, and
# with which the coding agent builds libraries into ~/.local without root.
# rustup: cargo and rustc in /usr/bin, toolchains in the home (~/.rustup),
# chosen per project by rust-toolchain.toml. mold: the linker that
# home/.cargo/config.toml selects.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       fish less nano vim ripgrep fd-find make unzip xz-utils \
       build-essential pkg-config procps gnupg bind9-dnsutils \
       rustup mold \
    && rm -rf /var/lib/apt/lists/*

# starship (prompt) and mise (tool versions per project), system-wide.
RUN curl -fsSL https://starship.rs/install.sh | sh -s -- --yes --bin-dir /usr/local/bin \
    && curl -fsSL https://mise.run | MISE_INSTALL_PATH=/usr/local/bin/mise sh

# Home defaults and setup scripts for the init container: the cargo config
# for mold, Claude Code's user settings, and Claude Code's installer (Claude
# Code lives in the home, where it updates itself).
COPY home-defaults/ /etc/agent-containers/home-defaults/
COPY home-setup.d/ /etc/agent-containers/home-setup.d/

# fish: starship and mise in every interactive shell, ~/.local/bin (claude)
# and ~/.cargo/bin (cargo install) on PATH. bash execs fish from
# /etc/bash.bashrc, which /etc/profile reads before /etc/profile.d/ and
# ~/.profile, so fish gets neither.
RUN mkdir -p /etc/fish/conf.d \
    && printf '%s\n' 'if status is-interactive' '    starship init fish | source' 'end' \
       > /etc/fish/conf.d/starship.fish \
    && printf '%s\n' 'mise activate fish | source' > /etc/fish/conf.d/mise.fish \
    && printf '%s\n' 'fish_add_path -g $HOME/.local/bin $HOME/.cargo/bin' \
       > /etc/fish/conf.d/local-bin.fish

# bash: mise's tools and ~/.cargo/bin on PATH for login shells (~/.profile
# adds ~/.local/bin).
RUN printf '%s\n' 'eval "$(mise activate bash --shims)"' > /etc/profile.d/mise.sh \
    && printf '%s\n' 'case ":$PATH:" in *":$HOME/.cargo/bin:"*) ;; *) PATH="$HOME/.cargo/bin:$PATH" ;; esac' \
       > /etc/profile.d/cargo-bin.sh

# Terminals switch to fish; the login shell stays bash, because commands
# over SSH (ssh box 'cmd'), Orca's installer and scripts send sh syntax,
# which fish does not run.
RUN printf '%s\n' '' \
       '# Interactive terminals switch to fish (agent-containers claude-dev).' \
       'if [ -z "${AC_FISH:-}" ] && command -v fish >/dev/null; then' \
       '  export AC_FISH=1' \
       '  exec fish' \
       'fi' >> /etc/bash.bashrc

# Libraries for Electron apps run headless under xvfb, e.g. the integration
# tests of VS Code extensions. System libraries need root, so they belong
# here; a project's own tools come from its repository (mise.toml).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       xvfb libgtk-3-0t64 libgbm1 libnss3 libatk-bridge2.0-0t64 libdrm2 \
       libxkbcommon0 libatspi2.0-0t64 libxcomposite1 libxdamage1 libxfixes3 \
       libxrandr2 libcups2t64 libpango-1.0-0 libcairo2 libdbus-1-3 \
       libasound2t64 \
    && rm -rf /var/lib/apt/lists/*

# gh and glab, the GitHub and GitLab CLIs. Their tokens come from the box's
# egress proxy (egress.toml), not from the sandbox.
RUN apt-get update \
    && apt-get install -y --no-install-recommends gh glab \
    && rm -rf /var/lib/apt/lists/*
