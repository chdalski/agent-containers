# The fish version of /etc/profile.d/ssh-agent-sock.sh, which fish does not
# read: use the fixed agent path that ssh-agent-relink maintains, so a
# terminal that outlives its SSH connection reaches the agent of the next
# one. Installed on every base; it does nothing where fish is missing.
ssh-agent-relink
if test -L $HOME/.ssh/agent.sock
    set -gx SSH_AUTH_SOCK $HOME/.ssh/agent.sock
end
