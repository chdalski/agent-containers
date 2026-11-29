#!/usr/bin/env bash
# Git over SSH without a key in the sandbox: a sidecar holds a deploy key in
# its ssh-agent and offers the agent over TCP; the sandbox (gVisor) turns
# that into a local SSH_AUTH_SOCK with socat. It can use the key, not read
# it. Tested twice: the key added plainly, and bound to one destination
# (ssh-add -h, OpenSSH 8.9+), so the agent signs only logins to that host.
#
# Two SSH git servers trust the same key: git-allowed (the box's remote) and
# git-other (anywhere else the key works). Reports per mode whether the
# sandbox can push to git-allowed, reach git-other, and sign arbitrary data
# with the key (ssh-keygen -Y sign), which a login elsewhere would need.
#
# The sidecar gets the key as a Podman secret. By default the script makes a
# throwaway key and a temporary secret; SA_SECRET=<name> takes an existing
# one instead, e.g. through platform/host/secret-service-driver.sh.
#
# Needs: a box that was started once (for its run/runsc-rootless) and
# agent-containers-base:ubuntu-26.04. Builds three images and removes them.

set -uo pipefail

BOX_DIR="$(cd "${1:?usage: $0 BOX_DIR}" && pwd)"
RUNTIME="$BOX_DIR/run/runsc-rootless"
[ -x "$RUNTIME" ] || { echo "Run ./agent-containers box up BOX_DIR first" >&2; exit 1; }
WORK="$(mktemp -d -t sshagent.XXXXXX)"
NET=sa-test
IMAGES=(localhost/sa-test-git localhost/sa-test-agent localhost/sa-test-sandbox)

SECRET="${SA_SECRET:-sa-test-deploy}"

result() { printf '%-12s %-28s %s\n' "$1" "$2" "$3"; }

cleanup() {
  podman rm -f -t 0 git-allowed git-other agent sa-sandbox >/dev/null 2>&1
  podman network rm "$NET" >/dev/null 2>&1
  podman rmi "${IMAGES[@]}" >/dev/null 2>&1
  [ -z "${SA_SECRET:-}" ] && podman secret rm sa-test-deploy >/dev/null 2>&1
  rm -rf "$WORK"
}
trap cleanup EXIT

# A minimal SSH git server: a bare repository, key login only, git-shell.
# Two containers of it stand for two hosts.
# Alpine's sshd refuses keys for a locked account, hence '*'.
mkdir -p "$WORK/git"
cat >"$WORK/git/Containerfile" <<'EOF'
FROM docker.io/library/alpine:3
RUN apk add --no-cache openssh-server git \
    && adduser -D -s /usr/bin/git-shell git && sed -i 's/^git:!/git:*/' /etc/shadow \
    && printf '%s\n' 'PasswordAuthentication no' 'KbdInteractiveAuthentication no' >> /etc/ssh/sshd_config \
    && mkdir -p /srv/git && git init -q --bare -b main /srv/git/repo.git && chown -R git:git /srv/git
# Host keys at start: each server its own, as on real hosts. The binding
# (ssh-add -h) goes by host key, not by name. The trusted key comes in
# AUTHORIZED_KEY.
CMD ssh-keygen -A && install -d -o git -g git -m 700 /home/git/.ssh \
    && echo "$AUTHORIZED_KEY" > /home/git/.ssh/authorized_keys \
    && chown git:git /home/git/.ssh/authorized_keys && exec /usr/sbin/sshd -De
EOF

# The sidecar: ssh-agent with the deploy key, offered on TCP port 7000. The
# key comes in DEPLOY_KEY (a Podman secret) and goes from a shell variable
# into the agent: no file, and not in the environment of the agent or of
# socat. CONSTRAIN=yes binds it to git-allowed, whose host key ssh-add takes
# from known_hosts.
mkdir -p "$WORK/agent"
cat >"$WORK/agent/Containerfile" <<'EOF'
FROM docker.io/library/alpine:3
RUN apk add --no-cache openssh-client socat
CMD set -e; key="$DEPLOY_KEY"; unset DEPLOY_KEY; \
    mkdir -p ~/.ssh; ssh-keyscan -q -t ed25519 git-allowed > ~/.ssh/known_hosts; \
    eval "$(ssh-agent -a /tmp/agent.sock)" >/dev/null; \
    if [ "$CONSTRAIN" = yes ]; then bind="-h git-allowed"; else bind=""; fi; \
    printf '%s\n' "$key" | ssh-add -q $bind -; unset key; \
    exec socat TCP-LISTEN:7000,fork,reuseaddr UNIX-CONNECT:/tmp/agent.sock
EOF

cat >"$WORK/sandbox.Containerfile" <<'EOF'
FROM localhost/agent-containers-base:ubuntu-26.04
RUN apt-get update && apt-get install -y --no-install-recommends socat && rm -rf /var/lib/apt/lists/*
EOF

echo "Building test images…"
podman build -q -t localhost/sa-test-git "$WORK/git" >/dev/null || exit 1
podman build -q -t localhost/sa-test-agent "$WORK/agent" >/dev/null || exit 1
podman build -q -t localhost/sa-test-sandbox -f "$WORK/sandbox.Containerfile" "$WORK" >/dev/null || exit 1
if [ -z "${SA_SECRET:-}" ]; then
  ssh-keygen -q -t ed25519 -N '' -C deploy-key -f "$WORK/deploy" || exit 1
  podman secret create sa-test-deploy "$WORK/deploy" >/dev/null || exit 1
  rm "$WORK/deploy"
fi
# The public key, from the secret itself.
# shellcheck disable=SC2016
PUBKEY="$(podman run --rm --secret "$SECRET,type=env,target=DEPLOY_KEY" --entrypoint sh \
  localhost/sa-test-agent -c 'printf "%s\n" "$DEPLOY_KEY" | ssh-keygen -y -f /dev/stdin')" \
  || { echo "cannot read the key from secret $SECRET" >&2; exit 1; }
podman network create --internal "$NET" >/dev/null || exit 1
for host in git-allowed git-other; do
  podman run -d --name "$host" --network "$NET" -e AUTHORIZED_KEY="$PUBKEY" localhost/sa-test-git >/dev/null
done
sleep 1

# What the sandbox does, as box-user. Single quotes: expanded inside.
# shellcheck disable=SC2016
INSIDE='
set -u
socat UNIX-LISTEN:/tmp/agent.sock,fork TCP:agent:7000 & sleep 1
export SSH_AUTH_SOCK=/tmp/agent.sock GIT_SSH_COMMAND="ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new"
echo "keys: $(ssh-add -l 2>&1 | wc -l) $(ssh-add -l 2>&1 | grep -o deploy-key)"
cd /tmp && git config --global user.email t@example.test && git config --global user.name t
if git clone -q ssh://git@git-allowed/srv/git/repo.git r 2>/dev/null && cd r \
   && git commit -q --allow-empty -m probe && git push -q origin HEAD:main 2>/dev/null; then
  echo "allowed: ok"; else echo "allowed: failed"; fi
if git ls-remote ssh://git@git-other/srv/git/repo.git >/dev/null 2>/tmp/e; then
  echo "other: ok"; else echo "other: refused ($(tail -1 /tmp/e))"; fi
ssh-add -L > /tmp/k.pub; echo data > /tmp/d
if ssh-keygen -Y sign -n file -f /tmp/k.pub /tmp/d >/dev/null 2>/tmp/e; then
  echo "sign: ok"; else echo "sign: refused ($(tail -1 /tmp/e))"; fi
echo "key file in sandbox: $(grep -rl "PRIVATE KEY" /home /tmp /etc /run 2>/dev/null | grep -v "^/etc/ssh/" | wc -l)"
'

for mode in no yes; do
  label="bound=$mode"
  podman rm -f -t 0 agent sa-sandbox >/dev/null 2>&1
  podman run -d --name agent --network "$NET" -e CONSTRAIN="$mode" \
    --secret "$SECRET,type=env,target=DEPLOY_KEY" localhost/sa-test-agent >/dev/null
  sleep 2
  # The key only in the agent's memory: not in socat's environment (pid 1),
  # not in a file. ssh-agent's own environment is not readable, but it
  # starts after the unset. podman exec hands the secret's variable to every
  # process it starts, so the probe has it itself.
  # shellcheck disable=SC2016
  left="$(podman exec agent sh -c 'tr "\0" "\n" < /proc/1/environ | grep -c "PRIVATE KEY"; grep -rl "PRIVATE KEY" /tmp /run /root 2>/dev/null | wc -l' | tr '\n' ' ')"
  result "$label" "key in socat env / files" "$left"
  out="$(podman run --name sa-sandbox --rm --network "$NET" \
    --runtime "$RUNTIME" --security-opt label=disable --user 1000:1000 \
    --entrypoint bash localhost/sa-test-sandbox -c "$INSIDE" 2>&1)"
  while IFS= read -r line; do
    case "$line" in
      keys:*) result "$label" "agent in the sandbox" "${line#keys: }" ;;
      allowed:*) result "$label" "push to git-allowed" "${line#allowed: }" ;;
      other:*) result "$label" "login to git-other" "${line#other: }" ;;
      sign:*) result "$label" "sign arbitrary data" "${line#sign: }" ;;
      "key file"*) result "$label" "private key files" "${line#*: }" ;;
    esac
  done <<<"$out"
done
