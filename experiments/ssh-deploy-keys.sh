#!/usr/bin/env bash
# Several SSH keys for one host, chosen per repository. The sidecar's
# ssh-agent holds two keys, both bound to github.com (ssh-add -h); ssh offers
# the agent's keys in turn and GitHub takes the first one it knows, whatever
# repository it belongs to. Tested here: whether `core.sshCommand = ssh -o
# IdentitiesOnly=yes -i <public key>` in a clone's .git/config makes ssh offer
# only that key, through the agent in the sidecar, without changing the URL.
#
# The setup is the "own" placement of ssh-proxycommand.sh: the sandbox
# (gVisor) on a network of its own with the sidecar; the sidecar runs the
# ssh-agent (port 7000) and an HTTP CONNECT proxy (tinyproxy, port 22 of
# github.com only) and reaches the internet through dk-egress.
#
# Usage: DK_REPO=<owner/repo> DK_KEY_A=<podman secret> DK_KEY_B=<podman secret> \
#          experiments/ssh-deploy-keys.sh BOX_DIR
#   A: a deploy key of DK_REPO with write access.
#   B: a second key; added to the agent first, so ssh offers it first.
#      Register it as a read-only deploy key of the same repository to see the
#      problem (GitHub accepts B, the push fails); unregistered, GitHub
#      refuses B and ssh goes on to A.
# Per case it reports the key GitHub accepted (fingerprint), and whether a
# clone and a push of a throwaway branch work (the branch is deleted again):
#   none: no core.sshCommand, every key in the agent's order
#   a, b: core.sshCommand with IdentitiesOnly and A's or B's public key
#   c:    the same with the public key of a key the agent does not hold
#
# Needs: a box that was started once (for its run/runsc-rootless),
# agent-containers-base:ubuntu-26.04 and the internet. Builds two images and
# removes them. The secrets stay: Podman's file driver keeps their values on
# disk, so remove them by name afterwards.

set -uo pipefail

BOX_DIR="$(cd "${1:?usage: $0 BOX_DIR}" && pwd)"
REPO="${DK_REPO:?set DK_REPO=<owner/repo>}"
KEY_A="${DK_KEY_A:?set DK_KEY_A=<podman secret>}"
KEY_B="${DK_KEY_B:?set DK_KEY_B=<podman secret>}"
RUNTIME="$BOX_DIR/run/runsc-rootless"
[ -x "$RUNTIME" ] || { echo "Run ./agent-containers box up BOX_DIR first" >&2; exit 1; }
WORK="$(mktemp -d -t sshkeys.XXXXXX)"
NETS=(dk-ssh dk-egress)
IMAGES=(localhost/dk-test-agent localhost/dk-test-sandbox)
CONTAINERS=(dk-agent dk-sandbox)

result() { printf '%-6s %-30s %s\n' "$1" "$2" "$3"; }

cleanup() {
  podman rm -f -t 0 "${CONTAINERS[@]}" >/dev/null 2>&1
  podman network rm "${NETS[@]}" >/dev/null 2>&1
  podman rmi "${IMAGES[@]}" >/dev/null 2>&1
  rm -rf "$WORK"
}
trap cleanup EXIT

# The sidecar: both keys from shell variables into the agent, B first, each
# bound to github.com (host keys from GH_KNOWN); tinyproxy lets CONNECT
# through to port 22 of github.com only.
mkdir -p "$WORK/agent"
cat >"$WORK/agent/Containerfile" <<'EOF'
FROM docker.io/library/alpine:3
RUN apk add --no-cache openssh-client socat tinyproxy
CMD set -e; a="$KEY_A"; b="$KEY_B"; unset KEY_A KEY_B; \
    mkdir -p ~/.ssh; printf '%s\n' "$GH_KNOWN" > ~/.ssh/known_hosts; \
    eval "$(ssh-agent -a /tmp/agent.sock)" >/dev/null; \
    printf '%s\n' "$b" | ssh-add -q -h github.com -; \
    printf '%s\n' "$a" | ssh-add -q -h github.com -; unset a b; \
    printf '%s\n' '^github\.com$' > /tmp/filter; \
    printf '%s\n' 'Port 8888' 'Listen 0.0.0.0' 'Timeout 600' 'LogLevel Info' \
      'ConnectPort 22' 'Filter "/tmp/filter"' 'FilterDefaultDeny Yes' > /tmp/tinyproxy.conf; \
    tinyproxy -d -c /tmp/tinyproxy.conf & \
    exec socat TCP-LISTEN:7000,fork,reuseaddr UNIX-CONNECT:/tmp/agent.sock
EOF

# GitHub's SSH host keys from its API, as known_hosts lines.
GH_KNOWN="$(curl -fsS https://api.github.com/meta | python3 -I -c \
  'import json,sys; print("\n".join("github.com " + k for k in json.load(sys.stdin)["ssh_keys"]))')" \
  || { echo "cannot fetch GitHub's host keys" >&2; exit 1; }

# The sandbox's ssh settings live in /etc/ssh, as the base would ship them:
# ssh reads ~/.ssh from the home in passwd, not from $HOME.
printf '%s\n' "$GH_KNOWN" >"$WORK/ssh_known_hosts"
cat >"$WORK/sidecar.conf" <<'EOF'
Host *
  ProxyCommand socat - PROXY:dk-agent:%h:%p,proxyport=8888
  StrictHostKeyChecking yes
  BatchMode yes
  ConnectTimeout 10
EOF
cat >"$WORK/sandbox.Containerfile" <<'EOF'
FROM localhost/agent-containers-base:ubuntu-26.04
RUN apt-get update && apt-get install -y --no-install-recommends socat && rm -rf /var/lib/apt/lists/*
COPY ssh_known_hosts /etc/ssh/ssh_known_hosts
COPY sidecar.conf /etc/ssh/ssh_config.d/sidecar.conf
EOF

echo "Building test images…"
podman build -q -t localhost/dk-test-agent "$WORK/agent" >/dev/null || exit 1
podman build -q -t localhost/dk-test-sandbox -f "$WORK/sandbox.Containerfile" "$WORK" >/dev/null || exit 1

# Public keys and fingerprints of A and B, to name them in the results.
for k in A B; do
  secret="KEY_$k"
  # shellcheck disable=SC2016
  podman run --rm --secret "${!secret},type=env,target=KEY" --entrypoint sh \
    localhost/dk-test-agent -c 'printf "%s\n" "$KEY" | ssh-keygen -y -f /dev/stdin' \
    >"$WORK/$k.pub" || { echo "cannot read the key from secret ${!secret}" >&2; exit 1; }
  result "$k" "fingerprint" "$(ssh-keygen -lf "$WORK/$k.pub" | cut -d' ' -f2)"
done

podman network create --internal dk-ssh >/dev/null || exit 1
podman network create dk-egress >/dev/null || exit 1
podman run -d --name dk-agent --network dk-ssh --network dk-egress -e GH_KNOWN="$GH_KNOWN" \
  --secret "$KEY_A,type=env,target=KEY_A" --secret "$KEY_B,type=env,target=KEY_B" \
  localhost/dk-test-agent >/dev/null || exit 1
sleep 3
[ "$(podman inspect -f '{{.State.Running}}' dk-agent)" = true ] \
  || { echo "sidecar stopped: $(podman logs dk-agent 2>&1 | tail -3)" >&2; exit 1; }

# What the sandbox does, as box-user. Single quotes: expanded inside. No
# GIT_SSH_COMMAND: it would win over core.sshCommand.
# shellcheck disable=SC2016
INSIDE='
set -u
export HOME=/tmp
socat UNIX-LISTEN:/tmp/agent.sock,fork TCP:dk-agent:7000 & sleep 1
export SSH_AUTH_SOCK=/tmp/agent.sock
mkdir -p /tmp/keys
printf "%s\n" "$PUB_A" > /tmp/keys/a.pub
printf "%s\n" "$PUB_B" > /tmp/keys/b.pub
ssh-keygen -q -t ed25519 -N "" -C not-in-agent -f /tmp/keys/c && rm /tmp/keys/c
echo "agent: $(ssh-add -l | cut -d" " -f2 | tr "\n" " ")"
git config --global user.email t@example.test; git config --global user.name t
url="git@github.com:$REPO.git"
branch="experiment/deploy-keys-$$"
for case in none a b c; do
  opts=(); [ "$case" = none ] || opts=(-c "core.sshCommand=ssh -o IdentitiesOnly=yes -i /tmp/keys/$case.pub")
  rm -rf "/tmp/r-$case"
  if ! timeout 60 git clone -q "${opts[@]}" "$url" "/tmp/r-$case" 2>/tmp/e; then
    echo "$case clone: failed ($(grep -m1 -v -e "^fatal: Could not read" -e "^Please make sure" -e "^and the repository" /tmp/e))"
    continue
  fi
  cd "/tmp/r-$case"
  echo "$case clone: ok"
  echo "$case sshCommand: $(git config --get core.sshCommand || echo none)"
  ssh -v $(git config --get core.sshCommand | cut -d" " -f2-) -T git@github.com >/tmp/v 2>&1
  echo "$case offered: $(grep "Offering public key" /tmp/v | grep -o "SHA256:[^ ]*" | tr "\n" " ")"
  acc="$(grep -o "Server accepts key: .*SHA256:[^ ]*" /tmp/v | grep -o "SHA256:[^ ]*")"
  echo "$case accepted: ${acc:-none}"
  git commit -q --allow-empty -m probe
  if timeout 60 git push -q origin "HEAD:refs/heads/$branch" 2>/tmp/e; then
    echo "$case push: ok"
    timeout 60 git push -q origin --delete "$branch" 2>/dev/null || echo "$case cleanup: branch $branch left on the remote"
  else
    echo "$case push: failed ($(grep -m1 -i -e "error" -e "denied" -e "read only" /tmp/e))"
  fi
  cd /tmp
done
'

out="$(podman run --name dk-sandbox --rm --network dk-ssh \
  --runtime "$RUNTIME" --security-opt label=disable --user 1000:1000 \
  -e REPO="$REPO" \
  -e PUB_A="$(cat "$WORK/A.pub")" -e PUB_B="$(cat "$WORK/B.pub")" \
  --entrypoint bash localhost/dk-test-sandbox -c "$INSIDE" 2>&1)"
while IFS= read -r line; do
  case "$line" in
    agent:*) result "agent" "keys in offering order" "${line#agent: }" ;;
    "none "*|"a "*|"b "*|"c "*) rest="${line#* }"; result "${line%% *}" "${rest%%: *}" "${rest#*: }" ;;
  esac
done <<<"$out"
