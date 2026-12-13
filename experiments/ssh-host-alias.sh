#!/usr/bin/env bash
# One key per repository through a host alias, with the real URL kept. The
# sidecar's ssh-agent holds two keys bound to github.com (ssh-add -h): the
# deploy key of a second repository first, then the default key. Without a
# setting ssh offers them in that order and GitHub takes the first one it
# knows, so the first repository fails with "Repository not found".
#
# Tested here: the sandbox ships, in /etc,
#   - ssh_config: `Host github.com-<alias>` (HostName github.com, the second
#     key's public key, IdentitiesOnly) and `Host github.com` (the default
#     key's public key, IdentitiesOnly);
#   - gitconfig: `url."git@github.com-<alias>:<repo 2>".insteadOf` for
#     `git@github.com:<repo 2>` and `ssh://git@github.com/<repo 2>`.
# Questions: which URLs the prefix rewrites (with and without .git, the ssh://
# form, a repository whose name starts with the same text); whether the alias
# passes the sidecar's CONNECT filter (%h is the HostName), the known_hosts
# check and the agent's host binding; whether each repository gets its key;
# whether the rewrite reaches a clone that exists (it is not stored in it).
#
# The setup is the one of ssh-deploy-keys.sh: the sandbox (gVisor) on a
# network of its own with the sidecar (ssh-agent on port 7000, tinyproxy for
# port 22 of github.com only), the sidecar on al-egress as well.
#
# Usage: AL_REPO=<owner/repo> AL_KEY=<podman secret> \
#        AL_REPO_2=<owner/repo> AL_KEY_2=<podman secret> \
#          experiments/ssh-host-alias.sh BOX_DIR
#   AL_KEY:   a deploy key of AL_REPO with write access (the default key)
#   AL_KEY_2: a deploy key of AL_REPO_2 (may be empty); not one of AL_REPO
# Per case it reports the URL after the rewrite, the repository GitHub greets
# the key as, the key it accepted, and whether a clone works. A push of a
# throwaway branch to AL_REPO checks the default key's write access (the
# branch is deleted again).
#
# Needs: a box that was started once (for its run/runsc-rootless),
# agent-containers-base:ubuntu-26.04 and the internet. Builds two images and
# removes them. The secrets stay: Podman's file driver keeps their values on
# disk, so remove them by name afterwards.

set -uo pipefail

BOX_DIR="$(cd "${1:?usage: $0 BOX_DIR}" && pwd)"
REPO="${AL_REPO:?set AL_REPO=<owner/repo>}"
REPO_2="${AL_REPO_2:?set AL_REPO_2=<owner/repo>}"
KEY="${AL_KEY:?set AL_KEY=<podman secret>}"
KEY_2="${AL_KEY_2:?set AL_KEY_2=<podman secret>}"
RUNTIME="$BOX_DIR/run/runsc-rootless"
[ -x "$RUNTIME" ] || { echo "Run ./agent-containers box up BOX_DIR first" >&2; exit 1; }
WORK="$(mktemp -d -t sshalias.XXXXXX)"
NETS=(al-ssh al-egress)
IMAGES=(localhost/al-test-agent localhost/al-test-sandbox)
CONTAINERS=(al-agent al-sandbox)

result() { printf '%-9s %-11s %s\n' "$1" "$2" "$3"; }

cleanup() {
  podman rm -f -t 0 "${CONTAINERS[@]}" >/dev/null 2>&1
  podman network rm "${NETS[@]}" >/dev/null 2>&1
  podman rmi "${IMAGES[@]}" >/dev/null 2>&1
  rm -rf "$WORK"
}
trap cleanup EXIT

# The sidecar: both keys from shell variables into the agent, the second
# repository's key first, each bound to github.com (host keys from GH_KNOWN);
# tinyproxy lets CONNECT through to port 22 of github.com only.
mkdir -p "$WORK/agent"
cat >"$WORK/agent/Containerfile" <<'EOF'
FROM docker.io/library/alpine:3
RUN apk add --no-cache openssh-client socat tinyproxy
CMD set -e; a="$KEY"; b="$KEY_2"; unset KEY KEY_2; \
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

echo "Building test images…"
podman build -q -t localhost/al-test-agent "$WORK/agent" >/dev/null || exit 1

# GitHub's SSH host keys from its API, as known_hosts lines.
GH_KNOWN="$(curl -fsS https://api.github.com/meta | python3 -I -c \
  'import json,sys; print("\n".join("github.com " + k for k in json.load(sys.stdin)["ssh_keys"]))')" \
  || { echo "cannot fetch GitHub's host keys" >&2; exit 1; }

# Public keys and fingerprints, to name the keys in the results and to put
# into the sandbox's ssh_config.
for k in KEY KEY_2; do
  # shellcheck disable=SC2016
  podman run --rm --secret "${!k},type=env,target=KEY" --entrypoint sh \
    localhost/al-test-agent -c 'printf "%s\n" "$KEY" | ssh-keygen -y -f /dev/stdin' \
    >"$WORK/$k.pub" || { echo "cannot read the key from secret ${!k}" >&2; exit 1; }
  result "${k,,}" fingerprint "$(ssh-keygen -lf "$WORK/$k.pub" | cut -d' ' -f2)"
done

# The sandbox's settings in /etc, as the base would ship them: ssh reads
# ~/.ssh from the home in passwd, not from $HOME. plain.conf is the setup of
# ssh-deploy-keys.sh without any key setting, for the baseline.
printf '%s\n' "$GH_KNOWN" >"$WORK/ssh_known_hosts"
cat >"$WORK/plain.conf" <<'EOF'
Host *
  ProxyCommand socat - PROXY:al-agent:%h:%p,proxyport=8888
  StrictHostKeyChecking yes
  BatchMode yes
  ConnectTimeout 10
EOF
{
  printf '%s\n' 'Host github.com-repo2' '  HostName github.com' \
    '  IdentityFile /etc/ssh/keys/repo2.pub' '  IdentitiesOnly yes'
  printf '%s\n' 'Host github.com' \
    '  IdentityFile /etc/ssh/keys/default.pub' '  IdentitiesOnly yes'
  cat "$WORK/plain.conf"
} >"$WORK/sidecar.conf"
cat >"$WORK/sandbox.Containerfile" <<'EOF'
FROM localhost/agent-containers-base:ubuntu-26.04
ARG REPO_2
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends socat && rm -rf /var/lib/apt/lists/*
COPY ssh_known_hosts /etc/ssh/ssh_known_hosts
COPY sidecar.conf /etc/ssh/ssh_config.d/sidecar.conf
COPY plain.conf /etc/ssh/plain.conf
COPY KEY.pub /etc/ssh/keys/default.pub
COPY KEY_2.pub /etc/ssh/keys/repo2.pub
RUN git config --system "url.git@github.com-repo2:$REPO_2.insteadOf" "git@github.com:$REPO_2" \
 && git config --system --add "url.git@github.com-repo2:$REPO_2.insteadOf" "ssh://git@github.com/$REPO_2"
EOF
podman build -q -t localhost/al-test-sandbox --build-arg REPO_2="$REPO_2" \
  -f "$WORK/sandbox.Containerfile" "$WORK" >/dev/null || exit 1

podman network create --internal al-ssh >/dev/null || exit 1
podman network create al-egress >/dev/null || exit 1
podman run -d --name al-agent --network al-ssh --network al-egress -e GH_KNOWN="$GH_KNOWN" \
  --secret "$KEY,type=env,target=KEY" --secret "$KEY_2,type=env,target=KEY_2" \
  localhost/al-test-agent >/dev/null || exit 1
sleep 3
[ "$(podman inspect -f '{{.State.Running}}' al-agent)" = true ] \
  || { echo "sidecar stopped: $(podman logs al-agent 2>&1 | tail -3)" >&2; exit 1; }

# What the sandbox does, as box-user. Single quotes: expanded inside.
# Mode plain: neither the ssh_config nor the gitconfig of /etc.
# shellcheck disable=SC2016
INSIDE='
set -u
export HOME=/tmp
socat UNIX-LISTEN:/tmp/agent.sock,fork TCP:al-agent:7000 & sleep 1
export SSH_AUTH_SOCK=/tmp/agent.sock
echo "agent order: $(ssh-add -l | cut -d" " -f2 | tr "\n" " ")"
git config --global user.email t@example.test; git config --global user.name t

for u in "git@github.com:$REPO_2.git" "git@github.com:$REPO_2" \
         "ssh://git@github.com/$REPO_2.git" "git@github.com:$REPO_2-other.git" \
         "git@github.com:$REPO.git" "https://github.com/$REPO_2.git"; do
  echo "rewrite $u: $(git ls-remote --get-url "$u")"
done

err() { grep -m1 -i -e "error" -e "denied" -e "not found" -e "refused" /tmp/e || tail -1 /tmp/e; }

try() { # label mode url [push]
  local label=$1 mode=$2 url=$3 push=${4:-} env=() ssh=(ssh)
  if [ "$mode" = plain ]; then
    env=(GIT_CONFIG_NOSYSTEM=1 "GIT_SSH_COMMAND=ssh -F /etc/ssh/plain.conf")
    ssh=(ssh -F /etc/ssh/plain.conf)
  fi
  local real host acc
  real="$(env "${env[@]}" git ls-remote --get-url "$url")"
  host="${real#*@}"; host="${host%%[:/]*}"
  echo "$label url: $real"
  "${ssh[@]}" -v -T "git@$host" >/tmp/v 2>&1
  acc="$(grep -o "Server accepts key: .*SHA256:[^ ]*" /tmp/v | grep -o "SHA256:[^ ]*")"
  echo "$label accepted: ${acc:-none}"
  echo "$label greeting: $(grep -m1 -o -e "Hi [^!]*" -e "agent refused.*" -e "Permission denied.*" -e "Host key verification failed" /tmp/v || echo "none ($(tail -1 /tmp/v))")"
  rm -rf "/tmp/r-$label"
  if ! env "${env[@]}" timeout 60 git clone -q "$url" "/tmp/r-$label" 2>/tmp/e; then
    echo "$label clone: failed ($(err))"; return
  fi
  echo "$label clone: ok"
  [ -n "$push" ] || return
  cd "/tmp/r-$label" || return
  git commit -q --allow-empty -m probe
  local branch="experiment/host-alias-$$"
  if timeout 60 git push -q origin "HEAD:refs/heads/$branch" 2>/tmp/e; then
    echo "$label push: ok"
    timeout 60 git push -q origin --delete "$branch" 2>/dev/null || echo "$label cleanup: branch $branch left on the remote"
  else
    echo "$label push: failed ($(err))"
  fi
  cd /tmp
}

try base-1 plain "git@github.com:$REPO.git"
try base-2 plain "git@github.com:$REPO_2.git"
try repo-1 alias "git@github.com:$REPO.git" push
try repo-2 alias "git@github.com:$REPO_2.git"
try no-git alias "git@github.com:$REPO_2"
try ssh-url alias "ssh://git@github.com/$REPO_2.git"

# A clone that exists: .git/config keeps the real URL (git remote get-url
# shows it rewritten), the rewrite comes from /etc/gitconfig at every fetch.
cd /tmp/r-repo-2 2>/dev/null && {
  echo "existing stored: $(git config --get remote.origin.url)"
  echo "existing get-url: $(git remote get-url origin)"
  if GIT_CONFIG_NOSYSTEM=1 timeout 60 git fetch -q 2>/tmp/e; then
    echo "existing fetch-without: ok"; else echo "existing fetch-without: failed ($(err))"; fi
  if timeout 60 git fetch -q 2>/tmp/e; then
    echo "existing fetch-with: ok"; else echo "existing fetch-with: failed ($(err))"; fi
}
'

out="$(podman run --name al-sandbox --rm --network al-ssh \
  --runtime "$RUNTIME" --security-opt label=disable --user 1000:1000 \
  -e REPO="$REPO" -e REPO_2="$REPO_2" \
  --entrypoint bash localhost/al-test-sandbox -c "$INSIDE" 2>&1)"
while IFS= read -r line; do
  case "$line" in
    "agent order: "*) result agent order "${line#agent order: }" ;;
    "rewrite "*) rest="${line#rewrite }"; result rewrite "${rest%%: *}" "→ ${rest#*: }" ;;
    base-*|repo-*|no-git*|ssh-url*|existing*)
      rest="${line#* }"; result "${line%% *}" "${rest%%: *}" "${rest#*: }" ;;
    *) result "?" "" "$line" ;;
  esac
done <<<"$out"
