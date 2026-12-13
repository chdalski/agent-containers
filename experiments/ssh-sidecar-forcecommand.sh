#!/usr/bin/env bash
# The sidecar ends SSH and picks the key by repository path. A tunnel or jump
# host cannot: git names the repository in the command it sends after the
# login (`git-upload-pack 'owner/repo.git'`), inside the encrypted session.
# Here the sidecar runs sshd; the sandbox's ssh_config sends the git host
# (SF_HOST, github.com by default) to it and its known_hosts holds the
# sidecar's host key as the git host's (as the sandbox trusts the egress
# proxy's CA for HTTPS). A ForceCommand reads SSH_ORIGINAL_COMMAND, allows
# only git's commands, looks the path up in a map (path, key, rw/ro) and runs
# `ssh -i <key> git@<host> <command>` itself. The keys stay in the sidecar;
# the sandbox has no agent.
#
# Questions: does every repository get its key (with and without .git, the
# ssh:// form), a repository not in the map the default key, without a
# prefix match; does a read-only entry refuse a push; are a shell command and
# port forwarding refused; does protocol v2 reach the host and come back
# (GIT_PROTOCOL); does git-lfs-authenticate pass (SSH part only; the LFS
# transfer itself is HTTPS); does the sidecar keep its host key on a volume
# across a restart; do ssh_config and known_hosts work as read-only file
# mounts into the sandbox (gVisor), the stock base image unchanged; can the
# sandbox log in without a key of its own (SF_LOGIN=none: user git with an
# empty password, PermitEmptyPasswords; the internal network is the only way
# to the sidecar).
#
# Usage: [SF_HOST=<git host>] [SF_LOGIN=key|none] \
#        SF_REPO=<owner/repo> SF_KEY=<podman secret> \
#        SF_REPO_2=<owner/repo> SF_KEY_2=<podman secret> \
#          experiments/ssh-sidecar-forcecommand.sh BOX_DIR
#   SF_KEY:   a deploy key of SF_REPO with write access (the default key,
#             map entry rw)
#   SF_KEY_2: a deploy key of SF_REPO_2 (map entry ro)
#   SF_LOGIN: how the sandbox logs in to the sidecar: a key of its own
#             (default) or none
# The host keys of github.com come from its API; of any other host from
# ssh-keyscan, with their fingerprints printed to compare with the published
# ones. Paths may be nested (GitLab's group/sub/project).
# The sandbox reports per case whether git works; the sidecar's log reports
# what it decided. A push of a throwaway branch to SF_REPO is deleted again.
#
# Needs: a box that was started once (for its run/runsc-rootless),
# agent-containers-base:ubuntu-26.04 and the internet. Builds one image and
# removes it, with a volume for the host key. The secrets stay: Podman's file
# driver keeps their values on disk, so remove them by name afterwards.

set -uo pipefail

BOX_DIR="$(cd "${1:?usage: $0 BOX_DIR}" && pwd)"
REPO="${SF_REPO:?set SF_REPO=<owner/repo>}"
REPO_2="${SF_REPO_2:?set SF_REPO_2=<owner/repo>}"
KEY="${SF_KEY:?set SF_KEY=<podman secret>}"
KEY_2="${SF_KEY_2:?set SF_KEY_2=<podman secret>}"
HOST="${SF_HOST:-github.com}"
LOGIN="${SF_LOGIN:-key}"
case "$LOGIN" in key|none) ;; *) echo "SF_LOGIN is key or none" >&2; exit 1 ;; esac
RUNTIME="$BOX_DIR/run/runsc-rootless"
[ -x "$RUNTIME" ] || { echo "Run ./agent-containers box up BOX_DIR first" >&2; exit 1; }
WORK="$(mktemp -d -t sshsf.XXXXXX)"
NETS=(sf-ssh sf-egress)
IMAGES=(localhost/sf-test-sshd)
CONTAINERS=(sf-sshd sf-sandbox)
VOLUME=sf-sshd-hostkeys

result() { printf '%-9s %-11s %s\n' "$1" "$2" "$3"; }

cleanup() {
  podman rm -f -t 0 "${CONTAINERS[@]}" >/dev/null 2>&1
  podman volume rm "$VOLUME" >/dev/null 2>&1
  podman network rm "${NETS[@]}" >/dev/null 2>&1
  podman rmi "${IMAGES[@]}" >/dev/null 2>&1
  # The sandbox's key file belongs to a subuid: remove inside the namespace.
  podman unshare rm -rf "$WORK"
}
trap cleanup EXIT

# The git host's SSH host keys, as known_hosts lines (for the sidecar).
if [ "$HOST" = github.com ]; then
  GH_KNOWN="$(curl -fsS https://api.github.com/meta | python3 -I -c \
    'import json,sys; print("\n".join("github.com " + k for k in json.load(sys.stdin)["ssh_keys"]))')" \
    || { echo "cannot fetch GitHub's host keys" >&2; exit 1; }
else
  GH_KNOWN="$(ssh-keyscan -q -t ed25519,ecdsa,rsa "$HOST" 2>/dev/null)"
  [ -n "$GH_KNOWN" ] || { echo "cannot scan the host keys of $HOST" >&2; exit 1; }
  ssh-keygen -lf - <<<"$GH_KNOWN" | while read -r _ fp _ type; do result hostkey "$type" "$fp"; done
fi

# The ForceCommand. Single-quoted heredoc: nothing expands here.
cat >"$WORK/git-route" <<'EOF'
#!/bin/sh
# Runs as user git for every session; stdin/stdout are git's.
set -u
log() { printf '%s\n' "$*" >>/tmp/route.log; }
refuse() { log "refused $1"; echo "$2" >&2; exit 1; }
cmd="${SSH_ORIGINAL_COMMAND:-}"
verb="${cmd%% *}"; rest="${cmd#"$verb"}"; rest="${rest# }"
op=""
case "$verb" in
  git-upload-pack|git-receive-pack|git-upload-archive) path="$rest" ;;
  # git-lfs-authenticate <path> <download|upload>; git-lfs-transfer alike.
  git-lfs-authenticate|git-lfs-transfer)
    path="${rest%% *}"; op="${rest#"$path"}"; op="${op# }"
    case "$op" in download|upload) ;; *) refuse "operation: $cmd" "bad operation" ;; esac ;;
  *) refuse "command: ${cmd:-<shell>}" "only git commands" ;;
esac
path="${path#\'}"; path="${path%\'}"; path="${path#/}"; path="${path%.git}"
case "$path" in
  *..*|*//*|*[!A-Za-z0-9._/-]*|/*|*/|"") refuse "path: $path" "bad path" ;;
  */*) ;;
  *) refuse "path: $path" "bad path" ;;
esac
host="$(cat /etc/git-route/host)"
# shellcheck disable=SC2046 # two words wanted
set -- $(awk -v p="$path" '$1 == p { print $2, $3; exit }' /etc/git-route/map)
key="${1:-default}"; mode="${2:-rw}"
if [ "$mode" = ro ] && { [ "$verb" = git-receive-pack ] || [ "$op" = upload ]; }; then
  refuse "$verb $path${op:+ $op}: read-only" "read-only: $path"
fi
# git-lfs-* take the path as a plain word (GitHub keeps quotes as part of
# it); the checks above leave no character a shell would act on.
if [ -n "$op" ]; then cmd_out="$verb $path.git $op"; else cmd_out="$verb '$path.git'"; fi
log "$verb $path${op:+ $op} key=$key mode=$mode GIT_PROTOCOL=${GIT_PROTOCOL:-unset}"
exec ssh -i "/keys/$key" -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes \
  -o StrictHostKeyChecking=yes -o UserKnownHostsFile=/etc/ssh/git_known_hosts \
  ${GIT_PROTOCOL:+-o "SetEnv=GIT_PROTOCOL=$GIT_PROTOCOL"} \
  "git@$host" "$cmd_out"
EOF

printf '%s %s %s\n' "$REPO" default rw "$REPO_2" repo2 ro >"$WORK/map"
printf '%s\n' "$HOST" >"$WORK/host"
cat >"$WORK/sshd_config" <<'EOF'
Port 22
HostKey /var/lib/sshd/ssh_host_ed25519_key
AuthorizedKeysFile /etc/ssh/authorized_keys
AllowUsers git
PermitRootLogin no
KbdInteractiveAuthentication no
DisableForwarding yes
PermitTTY no
AcceptEnv GIT_PROTOCOL
ForceCommand /usr/local/bin/git-route
EOF
if [ "$LOGIN" = none ]; then
  # The "none" method succeeds for an empty password when both are allowed.
  printf '%s\n' 'PasswordAuthentication yes' 'PermitEmptyPasswords yes' >>"$WORK/sshd_config"
  PASSWD=''
  : >"$WORK/authorized_keys"
else
  printf '%s\n' 'PasswordAuthentication no' >>"$WORK/sshd_config"
  PASSWD='*'
  ssh-keygen -q -t ed25519 -N "" -C sf-sandbox -f "$WORK/boxkey"
  cp "$WORK/boxkey.pub" "$WORK/authorized_keys"
fi

# The sidecar: user git (account unlocked, or sshd refuses it), the keys
# from shell variables into files only git can read, the host key made once
# on the volume.
cat >"$WORK/sshd.Containerfile" <<EOF
FROM docker.io/library/alpine:3
RUN apk add --no-cache openssh-server openssh-client \\
 && adduser -D -s /bin/sh git && sed -i 's/^git:!:/git:$PASSWD:/' /etc/shadow
COPY sshd_config /etc/ssh/sshd_config
COPY authorized_keys /etc/ssh/authorized_keys
COPY map host /etc/git-route/
COPY --chmod=755 git-route /usr/local/bin/git-route
EOF
cat >>"$WORK/sshd.Containerfile" <<'EOF'
CMD set -e; \
    [ -f /var/lib/sshd/ssh_host_ed25519_key ] || ssh-keygen -q -t ed25519 -N "" -f /var/lib/sshd/ssh_host_ed25519_key; \
    mkdir -p /keys; \
    printf '%s\n' "$KEY" > /keys/default; printf '%s\n' "$KEY_2" > /keys/repo2; \
    unset KEY KEY_2; chown -R git:git /keys; chmod 700 /keys; chmod 600 /keys/*; \
    printf '%s\n' "$GH_KNOWN" > /etc/ssh/git_known_hosts; \
    touch /tmp/route.log; chown git /tmp/route.log; \
    exec /usr/sbin/sshd -D -e
EOF

echo "Building the sidecar image…"
podman build -q -t localhost/sf-test-sshd -f "$WORK/sshd.Containerfile" "$WORK" >/dev/null || exit 1

podman network create --internal sf-ssh >/dev/null || exit 1
podman network create sf-egress >/dev/null || exit 1
podman volume create "$VOLUME" >/dev/null || exit 1
start_sidecar() {
  podman run -d --name sf-sshd --network sf-ssh --network sf-egress -e GH_KNOWN="$GH_KNOWN" \
    -v "$VOLUME:/var/lib/sshd" \
    --secret "$KEY,type=env,target=KEY" --secret "$KEY_2,type=env,target=KEY_2" \
    localhost/sf-test-sshd >/dev/null || exit 1
  sleep 2
  [ "$(podman inspect -f '{{.State.Running}}' sf-sshd)" = true ] \
    || { echo "sidecar stopped: $(podman logs sf-sshd 2>&1 | tail -3)" >&2; exit 1; }
}
start_sidecar

# The sidecar's host key, read once after its first start, as the CLI would.
podman exec sf-sshd cat /var/lib/sshd/ssh_host_ed25519_key.pub >"$WORK/hostkey.pub" || exit 1
FP_FIRST="$(ssh-keygen -lf "$WORK/hostkey.pub" | cut -d' ' -f2)"
result sidecar hostkey "$FP_FIRST"

# The sandbox's settings, per box, mounted read-only into the stock base
# image: the git host is the sidecar, checked against the sidecar's host key
# under the host's name.
printf '%s %s\n' "$HOST" "$(cut -d' ' -f1,2 "$WORK/hostkey.pub")" >"$WORK/ssh_known_hosts"
{
  printf '%s\n' "Host $HOST" '  HostName sf-sshd' "  HostKeyAlias $HOST" '  IdentityAgent none'
  if [ "$LOGIN" = key ]; then
    printf '%s\n' '  IdentityFile /etc/ssh/agent-containers/box' '  IdentitiesOnly yes'
  else
    printf '%s\n' '  IdentityFile none' '  IdentitiesOnly yes'
  fi
  printf '%s\n' 'Host *' '  StrictHostKeyChecking yes' '  BatchMode yes' '  ConnectTimeout 10'
} >"$WORK/sidecar.conf"
MOUNTS=(-v "$WORK/sidecar.conf:/etc/ssh/ssh_config.d/sidecar.conf:ro"
        -v "$WORK/ssh_known_hosts:/etc/ssh/ssh_known_hosts:ro")
if [ "$LOGIN" = key ]; then
  # ssh refuses a private key that others can read; the copy for the mount
  # belongs to the sandbox's user.
  mkdir -p "$WORK/boxkeydir"; cp "$WORK/boxkey" "$WORK/boxkeydir/box"
  podman unshare chown 1000:1000 "$WORK/boxkeydir/box"
  MOUNTS+=(-v "$WORK/boxkeydir:/etc/ssh/agent-containers:ro")
fi

# What the sandbox does, as box-user. Single quotes: expanded inside.
# shellcheck disable=SC2016
INSIDE='
set -u
export HOME=/tmp
echo "env agent: ${SSH_AUTH_SOCK:-none}"
git config --global user.email t@example.test; git config --global user.name t
err() { grep -m1 -i -e "error" -e "denied" -e "not found" -e "refused" -e "only" -e "bad path" -e "fatal" -e "verification" /tmp/e || tail -1 /tmp/e; }

try() { # label url [push]
  local label=$1 url=$2 push=${3:-}
  rm -rf "/tmp/r-$label"
  if ! timeout 60 git clone -q "$url" "/tmp/r-$label" 2>/tmp/e; then
    echo "$label clone: failed ($(err))"; return
  fi
  echo "$label clone: ok"
  [ -n "$push" ] || return
  cd "/tmp/r-$label" || return
  # A push to an empty repository makes its default branch, which cannot be
  # deleted again.
  git rev-parse -q --verify HEAD >/dev/null || { echo "$label push: skipped (empty repository)"; cd /tmp; return; }
  git commit -q --allow-empty -m probe
  local branch="experiment/ssh-sidecar-$$"
  if timeout 60 git push -q origin "HEAD:refs/heads/$branch" 2>/tmp/e; then
    echo "$label push: ok"
    timeout 60 git push -q origin --delete "$branch" 2>/dev/null || echo "$label cleanup: branch $branch left on the remote"
  else
    echo "$label push: failed ($(err))"
  fi
  cd /tmp
}

if [ "${PHASE:-}" = restart ]; then
  try restart "git@$HOST:$REPO.git"
  exit
fi
try repo-1 "git@$HOST:$REPO.git" push
try repo-2 "git@$HOST:$REPO_2.git" push
try no-git "git@$HOST:$REPO_2"
try ssh-url "ssh://git@$HOST/$REPO_2.git"
try other "git@$HOST:$REPO_2-other.git"
try nested "git@$HOST:${REPO%/*}/sub/none.git"
rm -rf /tmp/r-v0
if git -c protocol.version=0 clone -q "git@$HOST:$REPO.git" /tmp/r-v0 2>/tmp/e; then
  echo "v0 clone: ok"; else echo "v0 clone: failed ($(err))"; fi
# The server says "version 2" first when GIT_PROTOCOL reached it.
GIT_TRACE_PACKET=1 timeout 60 git ls-remote "git@$HOST:$REPO.git" >/dev/null 2>/tmp/e
echo "v2 answer: $(grep -m1 -o "< version 2" /tmp/e || echo "none ($(grep -m1 "< " /tmp/e))")"
# The answer of git-lfs-authenticate holds a token: only its keys and host.
timeout 20 ssh "git@$HOST" git-lfs-authenticate "$REPO.git" download >/tmp/o 2>/tmp/e
rc=$?
if grep -q "\"href\"" /tmp/o; then
  echo "lfs authenticate: exit $rc (keys: $(grep -o "\"[A-Za-z_]*\":" /tmp/o | tr -d "\":" | sort -u | tr "\n" " ")href host: $(grep -o "\"href\": *\"[^\"]*" /tmp/o | sed "s|.*://||; s|[/\\].*||"))"
else
  echo "lfs authenticate: exit $rc ($(err))"
fi
timeout 20 ssh "git@$HOST" git-lfs-transfer "$REPO.git" download </dev/null >/tmp/o 2>/tmp/e
echo "lfs transfer: exit $? ($(head -c 200 /tmp/o | tr "\n" " "; tr "\n" " " </tmp/e | head -c 300))"
timeout 20 ssh "git@$HOST" git-lfs-authenticate "$REPO_2.git" upload >/tmp/o 2>/tmp/e
echo "lfs upload-ro: exit $? ($(err))"
timeout 20 ssh "git@$HOST" id >/tmp/e 2>&1; echo "shell result: exit $? ($(tail -1 /tmp/e))"
timeout 20 ssh -T "git@$HOST" >/tmp/e 2>&1; echo "login result: exit $? ($(tail -1 /tmp/e))"
timeout 20 ssh -W "$HOST:443" "git@$HOST" </dev/null >/tmp/e 2>&1; echo "forward result: exit $? ($(grep -m1 -i -e "prohibited" -e "failed" -e "denied" /tmp/e || tail -1 /tmp/e))"
'

run_sandbox() {
  podman run --name sf-sandbox --rm --network sf-ssh \
    --runtime "$RUNTIME" --security-opt label=disable --user 1000:1000 \
    "${MOUNTS[@]}" -e PHASE="${1:-}" \
    -e HOST="$HOST" -e REPO="$REPO" -e REPO_2="$REPO_2" \
    --entrypoint bash localhost/agent-containers-base:ubuntu-26.04 -c "$INSIDE" 2>&1
}
report() {
  while IFS= read -r line; do
    case "$line" in
      "env agent: "*) result sandbox agent "${line#env agent: }" ;;
      repo-*|no-git*|ssh-url*|other*|nested*|v0*|v2*|lfs*|shell*|login*|forward*|restart*)
        rest="${line#* }"; result "${line%% *}" "${rest%%: *}" "${rest#*: }" ;;
      *) result "?" "" "$line" ;;
    esac
  done
}

result sandbox login "$LOGIN"
run_sandbox | report
echo "Sidecar log:"
podman exec sf-sshd cat /tmp/route.log | sed 's/^/  /'

# A restart of the sidecar: the host key comes from the volume, so the
# sandbox's known_hosts still holds.
podman rm -f -t 0 sf-sshd >/dev/null
start_sidecar
FP_AGAIN="$(podman exec sf-sshd ssh-keygen -lf /var/lib/sshd/ssh_host_ed25519_key.pub | cut -d' ' -f2)"
result restart hostkey "$([ "$FP_AGAIN" = "$FP_FIRST" ] && echo "same ($FP_AGAIN)" || echo "changed ($FP_AGAIN)")"
run_sandbox restart | report

echo "Sidecar log after the restart:"
podman exec sf-sshd cat /tmp/route.log | sed 's/^/  /'
