# shellcheck shell=sh
# Shells use the fixed agent path that ssh-agent-relink maintains, so a
# terminal that outlives its SSH connection reaches the agent of the next
# one. Orca's bash terminals read /etc/profile, which sources this file.
ssh-agent-relink
if [ -L "$HOME/.ssh/agent.sock" ]; then
  export SSH_AUTH_SOCK="$HOME/.ssh/agent.sock"
fi
