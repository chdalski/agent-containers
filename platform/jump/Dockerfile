# Jump host: the only SSH port on the host. Forwards connections to the
# dev containers' sshd over the agent-containers-ssh-access network; no shell, no agent.
FROM docker.io/library/alpine:3

# `*` as password: the account has no usable password but is not locked.
# Alpine's sshd has no PAM, and a locked account ("!") would refuse even
# key logins.
RUN apk add --no-cache openssh-server \
    && adduser -D -s /sbin/nologin jump \
    && echo 'jump:*' | chpasswd -e \
    && rm -f /etc/ssh/ssh_host_*

COPY sshd_config /etc/ssh/sshd_config
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

EXPOSE 22
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
