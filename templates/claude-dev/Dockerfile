# claude-dev: Claude Code, fish with starship in terminals, mise for project tools.
#
# The dev container image of this box. It is yours: add what the project
# needs. The platform (sshd, user box-user with uid 1000, entrypoint,
# ssh-agent link, /workspace) comes from agent-containers-base and is
# updated with the agent-containers repository; do not reinstall or
# replace it here, and keep the ENTRYPOINT.
#
# Install tools system-wide (/usr/local, /opt), not into /home/box-user: the
# home is a volume, and once it exists it hides what the image puts there.
# Tools that mise installs are the exception: they live in the home volume
# (~/.local/share/mise) and survive rebuilds of the image.
#
# The tag chooses the base: <distribution>-<version>, a folder in
# platform/base/ and its release, e.g. ubuntu-26.04 or ubuntu-24.04.
FROM localhost/agent-containers-base:ubuntu-26.04

# Common tools; unzip and xz-utils unpack what mise downloads.
# build-essential (gcc, g++, make, libc6-dev) and pkg-config: the C compiler
# and linker that cargo, native Node modules and Python extensions need, and
# with which the coding agent builds libraries into ~/.local without root.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       fish less nano vim ripgrep fd-find make unzip xz-utils \
       build-essential pkg-config procps gnupg bind9-dnsutils \
    && rm -rf /var/lib/apt/lists/*

# starship (prompt) and mise (tool versions per project), system-wide.
RUN curl -fsSL https://starship.rs/install.sh | sh -s -- --yes --bin-dir /usr/local/bin \
    && curl -fsSL https://mise.run | MISE_INSTALL_PATH=/usr/local/bin/mise sh

# Claude Code, installed for box-user into its home (~/.local/bin/claude),
# where it updates itself. The home is a volume, and Podman copies the
# image's home into it only when the volume is new: a box gets Claude Code
# from this step on its first start, not after an image change. To add it
# to an existing box, recreate its home (box remove, box up) or run the
# installer in the box.
USER box-user
RUN curl -fsSL https://claude.ai/install.sh | bash
USER root

# fish: starship and mise in every interactive shell, and ~/.local/bin on
# PATH (claude). bash execs fish from /etc/bash.bashrc, which /etc/profile
# reads before /etc/profile.d/ and ~/.profile, so fish gets neither.
RUN mkdir -p /etc/fish/conf.d \
    && printf '%s\n' 'if status is-interactive' '    starship init fish | source' 'end' \
       > /etc/fish/conf.d/starship.fish \
    && printf '%s\n' 'mise activate fish | source' > /etc/fish/conf.d/mise.fish \
    && printf '%s\n' 'fish_add_path -g $HOME/.local/bin' > /etc/fish/conf.d/local-bin.fish

# bash: mise's tools on PATH for login shells, e.g. commands over SSH.
RUN printf '%s\n' 'eval "$(mise activate bash --shims)"' > /etc/profile.d/mise.sh

# Terminals switch to fish; the login shell stays bash, because commands
# over SSH (ssh box 'cmd'), Orca's installer and scripts send sh syntax,
# which fish does not run.
RUN printf '%s\n' '' \
       '# Interactive terminals switch to fish (agent-containers claude-dev).' \
       'if [ -z "${AC_FISH:-}" ] && command -v fish >/dev/null; then' \
       '  export AC_FISH=1' \
       '  exec fish' \
       'fi' >> /etc/bash.bashrc
