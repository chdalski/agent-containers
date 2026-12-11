#!/usr/bin/env bash
# Git over SSH to a name that is also an alias of the egress proxy. In a box,
# github.com resolves to the proxy on the services network, so HTTPS lands
# there; an SSH remote to github.com would land there too. Tested here: the
# sandbox (gVisor) sends every SSH connection through a sidecar with
# ProxyCommand (an HTTP CONNECT proxy, tinyproxy, limited to port 22 and to
# named hosts); the sidecar resolves the name itself and connects to the real
# server. The same sidecar holds the key in its ssh-agent, bound to the
# allowed hosts (ssh-add -h), as in ssh-agent-sidecar.sh.
#
# Two placements of the sidecar:
#   shared: on the network where the proxy holds the aliases (like services)
#   own:    on a network of its own with the sandbox, without the aliases
# Each also reaches the internet through pc-egress (not internal, with DNS,
# like the proxy's egress network) and the local git servers (pc-outer,
# internal).
#
# Per placement it reports what the name resolves to in the sandbox and in the
# sidecar, SSH to github.com without and with ProxyCommand (a throwaway key
# is unknown to GitHub: "Permission denied (publickey)" means the real GitHub
# answered and its host key checked out), a push to git-allowed (a local
# server whose name is also a proxy alias), and git-other (not allowed).
# PC_SECRET=<podman secret> PC_REPO=<owner/repo> also runs git ls-remote
# against a repository on GitHub that trusts that key (a deploy key).
#
# Needs: a box that was started once (for its run/runsc-rootless),
# agent-containers-base:ubuntu-26.04 and the internet. Builds three images
# and removes them.

set -uo pipefail

BOX_DIR="$(cd "${1:?usage: $0 BOX_DIR}" && pwd)"
RUNTIME="$BOX_DIR/run/runsc-rootless"
[ -x "$RUNTIME" ] || { echo "Run ./agent-containers box up BOX_DIR first" >&2; exit 1; }
WORK="$(mktemp -d -t sshproxy.XXXXXX)"
NETS=(pc-inner pc-ssh pc-outer pc-egress)
IMAGES=(localhost/pc-test-git localhost/pc-test-agent localhost/pc-test-sandbox)
CONTAINERS=(pc-git-allowed pc-git-other pc-proxy pc-agent pc-sandbox)
SECRET="${PC_SECRET:-pc-test-key}"

result() { printf '%-8s %-34s %s\n' "$1" "$2" "$3"; }

cleanup() {
  podman rm -f -t 0 "${CONTAINERS[@]}" >/dev/null 2>&1
  podman network rm "${NETS[@]}" >/dev/null 2>&1
  podman rmi "${IMAGES[@]}" >/dev/null 2>&1
  [ -z "${PC_SECRET:-}" ] && podman secret rm pc-test-key >/dev/null 2>&1
  rm -rf "$WORK"
}
trap cleanup EXIT

# A minimal SSH git server, as in ssh-agent-sidecar.sh.
mkdir -p "$WORK/git"
cat >"$WORK/git/Containerfile" <<'EOF'
FROM docker.io/library/alpine:3
RUN apk add --no-cache openssh-server git \
    && adduser -D -s /usr/bin/git-shell git && sed -i 's/^git:!/git:*/' /etc/shadow \
    && printf '%s\n' 'PasswordAuthentication no' 'KbdInteractiveAuthentication no' >> /etc/ssh/sshd_config \
    && mkdir -p /srv/git && git init -q --bare -b main /srv/git/repo.git && chown -R git:git /srv/git
CMD ssh-keygen -A && install -d -o git -g git -m 700 /home/git/.ssh \
    && echo "$AUTHORIZED_KEY" > /home/git/.ssh/authorized_keys \
    && chown git:git /home/git/.ssh/authorized_keys && exec /usr/sbin/sshd -De
EOF

# The sidecar: tinyproxy on 8888 (CONNECT to port 22 of github.com and
# git-allowed only), the ssh-agent on 7000. The key comes in KEY (a Podman
# secret) and goes from a shell variable into the agent, bound to the
# allowed hosts; ssh-add takes their host keys from known_hosts (GitHub's
# from GH_KNOWN, git-allowed's by ssh-keyscan from here).
mkdir -p "$WORK/agent"
cat >"$WORK/agent/Containerfile" <<'EOF'
FROM docker.io/library/alpine:3
RUN apk add --no-cache openssh-client socat tinyproxy
CMD set -e; key="$KEY"; unset KEY; \
    mkdir -p ~/.ssh; printf '%s\n' "$GH_KNOWN" > ~/.ssh/known_hosts; \
    ssh-keyscan -q -t ed25519 git-allowed >> ~/.ssh/known_hosts; \
    eval "$(ssh-agent -a /tmp/agent.sock)" >/dev/null; \
    printf '%s\n' "$key" | ssh-add -q -h github.com -h git-allowed -; unset key; \
    printf '%s\n' '^github\.com$' '^git-allowed$' > /tmp/filter; \
    printf '%s\n' 'Port 8888' 'Listen 0.0.0.0' 'Timeout 600' 'LogLevel Info' \
      'ConnectPort 22' 'Filter "/tmp/filter"' 'FilterDefaultDeny Yes' > /tmp/tinyproxy.conf; \
    tinyproxy -d -c /tmp/tinyproxy.conf & \
    exec socat TCP-LISTEN:7000,fork,reuseaddr UNIX-CONNECT:/tmp/agent.sock
EOF

cat >"$WORK/sandbox.Containerfile" <<'EOF'
FROM localhost/agent-containers-base:ubuntu-26.04
RUN apt-get update && apt-get install -y --no-install-recommends socat && rm -rf /var/lib/apt/lists/*
EOF

# GitHub's SSH host keys from its API, as known_hosts lines.
GH_KNOWN="$(curl -fsS https://api.github.com/meta | python3 -I -c \
  'import json,sys; print("\n".join("github.com " + k for k in json.load(sys.stdin)["ssh_keys"]))')" \
  || { echo "cannot fetch GitHub's host keys" >&2; exit 1; }

echo "Building test images…"
podman build -q -t localhost/pc-test-git "$WORK/git" >/dev/null || exit 1
podman build -q -t localhost/pc-test-agent "$WORK/agent" >/dev/null || exit 1
podman build -q -t localhost/pc-test-sandbox -f "$WORK/sandbox.Containerfile" "$WORK" >/dev/null || exit 1
if [ -z "${PC_SECRET:-}" ]; then
  ssh-keygen -q -t ed25519 -N '' -C pc-test-key -f "$WORK/key" || exit 1
  podman secret create pc-test-key "$WORK/key" >/dev/null || exit 1
  rm "$WORK/key"
fi
# shellcheck disable=SC2016
PUBKEY="$(podman run --rm --secret "$SECRET,type=env,target=KEY" --entrypoint sh \
  localhost/pc-test-agent -c 'printf "%s\n" "$KEY" | ssh-keygen -y -f /dev/stdin')" \
  || { echo "cannot read the key from secret $SECRET" >&2; exit 1; }

podman network create --internal pc-inner >/dev/null || exit 1
podman network create --internal pc-ssh >/dev/null || exit 1
podman network create --internal pc-outer >/dev/null || exit 1
podman network create pc-egress >/dev/null || exit 1
podman run -d --name pc-git-allowed --network pc-outer:alias=git-allowed \
  -e AUTHORIZED_KEY="$PUBKEY" localhost/pc-test-git >/dev/null
podman run -d --name pc-git-other --network pc-outer:alias=git-other \
  -e AUTHORIZED_KEY="$PUBKEY" localhost/pc-test-git >/dev/null
# The egress proxy's stand-in: holds the names on pc-inner, no port 22.
podman run -d --name pc-proxy --network pc-inner:alias=github.com,alias=git-allowed \
  docker.io/library/alpine:3 sleep infinity >/dev/null
sleep 1

# What the sandbox does, as box-user. Single quotes: expanded inside.
# shellcheck disable=SC2016
INSIDE='
set -u
export HOME=/tmp
socat UNIX-LISTEN:/tmp/agent.sock,fork TCP:pc-agent:7000 & sleep 1
export SSH_AUTH_SOCK=/tmp/agent.sock
printf "%s\n" "$GH_KNOWN" > /tmp/known_hosts
printf "%s\n" "$ALLOWED_KNOWN" >> /tmp/known_hosts
cat > /tmp/ssh_config <<EOF
Host *
  ProxyCommand socat - PROXY:pc-agent:%h:%p,proxyport=8888
  UserKnownHostsFile /tmp/known_hosts
  StrictHostKeyChecking yes
  BatchMode yes
  ConnectTimeout 10
EOF
export GIT_SSH_COMMAND="ssh -F /tmp/ssh_config"
echo "dns: $(getent hosts github.com | cut -d" " -f1)"
out="$(timeout 15 ssh -F /dev/null -o BatchMode=yes -o ConnectTimeout=5 -o UserKnownHostsFile=/tmp/known_hosts -T git@github.com 2>&1 | tail -1)"
echo "direct: $out"
out="$(timeout 30 ssh -F /tmp/ssh_config -T git@github.com 2>&1 | tail -1)"
echo "github: $out"
cd /tmp && git config --global user.email t@example.test && git config --global user.name t
if git clone -q ssh://git@git-allowed/srv/git/repo.git r 2>/tmp/e && cd r \
   && git commit -q --allow-empty -m probe && git push -q origin HEAD:main 2>>/tmp/e; then
  echo "allowed: ok"; else echo "allowed: failed ($(grep -v -e "^fatal: Could not read" -e "^Please make sure" -e "^and the repository" /tmp/e | tail -1))"; fi
cd /tmp
if git ls-remote ssh://git@git-other/srv/git/repo.git >/dev/null 2>/tmp/e; then
  echo "other: ok"; else echo "other: refused ($(head -1 /tmp/e))"; fi
if [ -n "$REPO" ]; then
  if git ls-remote "git@github.com:$REPO.git" >/dev/null 2>/tmp/e; then
    echo "repo: ok"; else echo "repo: failed ($(grep -v -e "^fatal: Could not read" -e "^Please make sure" -e "^and the repository" /tmp/e | tail -1))"; fi
fi
'

for placement in shared own; do
  podman rm -f -t 0 pc-agent pc-sandbox >/dev/null 2>&1
  if [ "$placement" = shared ]; then
    agent_net=pc-inner; sandbox_nets=(--network pc-inner)
  else
    agent_net=pc-ssh; sandbox_nets=(--network pc-inner --network pc-ssh)
  fi
  podman run -d --name pc-agent --network "$agent_net" --network pc-outer --network pc-egress \
    -e GH_KNOWN="$GH_KNOWN" --secret "$SECRET,type=env,target=KEY" \
    localhost/pc-test-agent >/dev/null
  sleep 3
  [ "$(podman inspect -f '{{.State.Running}}' pc-agent)" = true ] \
    || result "$placement" "sidecar stopped" "$(podman logs pc-agent 2>&1 | tail -3 | tr '\n' ' ')"
  result "$placement" "resolv.conf of the sidecar" \
    "$(podman run --rm --network "$agent_net" --network pc-outer --network pc-egress \
       docker.io/library/alpine:3 grep nameserver /etc/resolv.conf | tr '\n' ' ')"
  # Names as the sidecar's networks resolve them; a helper container on the
  # same networks, so it works even when the sidecar stopped.
  for name in github.com git-allowed; do
    result "$placement" "$name for the sidecar" \
      "$(podman run --rm --network "$agent_net" --network pc-outer --network pc-egress \
         docker.io/library/alpine:3 getent hosts "$name" | cut -d' ' -f1 | tr '\n' ' ')"
  done
  allowed_known="$(podman exec pc-agent grep '^git-allowed' /root/.ssh/known_hosts 2>/dev/null)"
  out="$(podman run --name pc-sandbox --rm "${sandbox_nets[@]}" \
    --runtime "$RUNTIME" --security-opt label=disable --user 1000:1000 \
    -e GH_KNOWN="$GH_KNOWN" -e ALLOWED_KNOWN="$allowed_known" -e REPO="${PC_REPO:-}" \
    --entrypoint bash localhost/pc-test-sandbox -c "$INSIDE" 2>&1)"
  while IFS= read -r line; do
    case "$line" in
      dns:*) result "$placement" "github.com in the sandbox" "${line#dns: }" ;;
      direct:*) result "$placement" "ssh github.com, no ProxyCommand" "${line#direct: }" ;;
      github:*) result "$placement" "ssh github.com via the sidecar" "${line#github: }" ;;
      allowed:*) result "$placement" "push to git-allowed" "${line#allowed: }" ;;
      other:*) result "$placement" "git-other (not allowed)" "${line#other: }" ;;
      repo:*) result "$placement" "ls-remote $PC_REPO" "${line#repo: }" ;;
    esac
  done <<<"$out"
  result "$placement" "tinyproxy on git-other" \
    "$(podman logs pc-agent 2>&1 | grep -i -m1 'git-other' | sed 's/^.*: //')"
done
