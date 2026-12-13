#!/usr/bin/env bash
# File exchange with a box over SSH instead of a bind mount: scp, sftp, rsync
# and sshfs from the host through the jump host to the sandbox (gVisor), as a
# workstation would reach it.
#
#   subsystem   what the sandbox's sshd offers for sftp
#   sftp        a batch session (pwd, put, get)
#   scp         put and get, the SFTP protocol (default) and the legacy one (-O)
#   big         a 256 MiB file both ways, time and checksum
#   attrs       owner, mode and mtime of a put with -p
#   relative    where a relative remote path lands
#   symlinks    links the coding agent planted in the box: get, put through
#               a link, scp -r of a folder with a link
#   rsync       rsync -a both ways, and what a link becomes on the host
#   sshfs       a mount: read, write, read-only; links the agent planted
#               (inside, absolute, with ..) by default, with
#               no_contain_symlinks and with follow_symlinks (only if
#               sshfs is installed)
#
# Uses its own ssh config and known_hosts (the jump host's entry from
# ~/.ssh/known_hosts, the box's key from its hostkeys volume) and the
# host's ssh-agent, whose keys the box accepts. Writes only to ~/ft-test and
# /tmp/ft-* in the box and removes them.
#
# Needs: a running box and the jump host. FT_JUMP_HOST and FT_JUMP_PORT
# (default 127.0.0.1:2222) name the jump host.

# shellcheck disable=SC2015,SC2016 # result never fails; box commands expand in the box
set -uo pipefail

BOX_DIR="$(cd "${1:?usage: $0 BOX_DIR}" && pwd)"
NAME="$(sed -n 's/^name *= *"\(.*\)"/\1/p' "$BOX_DIR/box.toml")"
NAME="${NAME:-$(basename "$BOX_DIR")}"
BOX_HOST="$(sed -n 's/^hostname *= *"\(.*\)"/\1/p' "$BOX_DIR/box.toml")"
JUMP_HOST="${FT_JUMP_HOST:-127.0.0.1}"
JUMP_PORT="${FT_JUMP_PORT:-2222}"
[ -n "$BOX_HOST" ] || { echo "No hostname in $BOX_DIR/box.toml" >&2; exit 1; }
systemctl --user is-active --quiet "agent-containers-$NAME-sandbox" \
  || { echo "The sandbox of $NAME is not running" >&2; exit 1; }

WORK="$(mktemp -d -t filetransfer.XXXXXX)"
CFG="$WORK/ssh_config"
R=ft-test # in the box, relative to the home

result() { printf '%-10s %-38s %s\n' "$1" "$2" "$3"; }
box() { ssh -F "$CFG" ft-box "$@"; }

cleanup() {
  for m in "$WORK"/mnt-*; do mountpoint -q "$m" && fusermount3 -u "$m"; done
  box "rm -rf ~/$R ~/ft-rel.txt /tmp/ft-*" 2>/dev/null
  rm -rf "$WORK"
}
trap cleanup EXIT

# known_hosts: the jump host as the user's config knows it, the box from
# its volume (the sandbox serves only this key).
ssh-keygen -F "[$JUMP_HOST]:$JUMP_PORT" -f ~/.ssh/known_hosts | grep -v '^#' >"$WORK/known_hosts"
[ -s "$WORK/known_hosts" ] || { echo "No [$JUMP_HOST]:$JUMP_PORT in ~/.ssh/known_hosts" >&2; exit 1; }
# shellcheck disable=SC2016 # expanded inside podman unshare
key="$(podman unshare sh -c 'cat "$(podman volume inspect -f "{{.Mountpoint}}" "$1")/ssh_host_ed25519_key.pub"' \
  sh "agent-containers-$NAME-hostkeys")"
echo "$BOX_HOST $key" >>"$WORK/known_hosts"

cat >"$CFG" <<EOF
Host ft-jump
  HostName $JUMP_HOST
  Port $JUMP_PORT
  User jump
Host ft-box
  HostName $BOX_HOST
  User box-user
  ProxyJump ft-jump
  ForwardAgent no
Host *
  UserKnownHostsFile $WORK/known_hosts
  GlobalKnownHostsFile /dev/null
  StrictHostKeyChecking yes
  BatchMode yes
  ControlMaster no
EOF

box true || { echo "Cannot reach the box through the jump host" >&2; exit 1; }
box "rm -rf ~/$R && mkdir ~/$R"

echo "== subsystem"
result subsystem "Subsystem lines in the config" "$(box 'grep -rhi "^ *subsystem" /etc/ssh/sshd_config /etc/ssh/sshd_config.d/ 2>/dev/null' | tr -s ' \n' ' ')"
result subsystem "remote tools" "$(box 'for t in scp rsync /usr/lib/openssh/sftp-server; do if command -v $t >/dev/null; then printf "%s " "${t##*/}"; else printf "%s(missing) " "${t##*/}"; fi; done')"

echo "== sftp"
echo hello >"$WORK/small.txt"
out="$(sftp -F "$CFG" -b - ft-box 2>&1 <<EOF
pwd
put $WORK/small.txt $R/sftp.txt
get $R/sftp.txt $WORK/sftp-back.txt
EOF
)"
result sftp "batch: pwd" "$(sed -n 's/^Remote working directory: //p' <<<"$out")"
cmp -s "$WORK/small.txt" "$WORK/sftp-back.txt" && result sftp "put + get" ok || result sftp "put + get" "FAIL: $out"

echo "== scp"
for mode in sftp legacy; do
  flag=(); [ "$mode" = legacy ] && flag=(-O)
  if scp -F "$CFG" "${flag[@]}" -q "$WORK/small.txt" "ft-box:$R/scp-$mode.txt" \
    && scp -F "$CFG" "${flag[@]}" -q "ft-box:$R/scp-$mode.txt" "$WORK/scp-$mode.txt" \
    && cmp -s "$WORK/small.txt" "$WORK/scp-$mode.txt"; then
    result scp "$mode: put + get" ok
  else
    result scp "$mode: put + get" FAIL
  fi
done

echo "== big"
head -c 256M /dev/urandom >"$WORK/big.bin"
sum="$(sha256sum <"$WORK/big.bin" | cut -d' ' -f1)"
t0=$(LC_ALL=C date +%s.%N); scp -F "$CFG" -q "$WORK/big.bin" "ft-box:$R/big.bin"; t1=$(LC_ALL=C date +%s.%N)
rsum="$(box "sha256sum < ~/$R/big.bin" | cut -d' ' -f1)"
result big "put 256 MiB" "$(awk -v a="$t0" -v b="$t1" 'BEGIN { printf "%.1f s", b - a }'), checksum $([ "$sum" = "$rsum" ] && echo same || echo DIFFERENT)"
t0=$(LC_ALL=C date +%s.%N); scp -F "$CFG" -q "ft-box:$R/big.bin" "$WORK/big-back.bin"; t1=$(LC_ALL=C date +%s.%N)
result big "get 256 MiB" "$(awk -v a="$t0" -v b="$t1" 'BEGIN { printf "%.1f s", b - a }'), checksum $(cmp -s "$WORK/big.bin" "$WORK/big-back.bin" && echo same || echo DIFFERENT)"
box "rm -f ~/$R/big.bin"; rm -f "$WORK/big.bin" "$WORK/big-back.bin"

echo "== attrs"
echo attrs >"$WORK/attrs.txt"; chmod 640 "$WORK/attrs.txt"; touch -d '2020-01-02 03:04:05' "$WORK/attrs.txt"
scp -F "$CFG" -q -p "$WORK/attrs.txt" "ft-box:$R/attrs.txt"
result attrs "put -p: owner mode mtime" "$(box "stat -c '%U:%G %a %y' ~/$R/attrs.txt")"
scp -F "$CFG" -q "$WORK/attrs.txt" "ft-box:$R/attrs-nop.txt"
result attrs "put: owner mode" "$(box "stat -c '%U:%G %a' ~/$R/attrs-nop.txt") (umask $(box umask))"

echo "== relative"
scp -F "$CFG" -q "$WORK/small.txt" ft-box:ft-rel.txt
result relative "scp file ft-box:ft-rel.txt" "$(box 'ls -d ~/ft-rel.txt 2>/dev/null || echo missing')"

echo "== symlinks"
# Planted by the coding agent: a link to a box file, to a host path (does it
# exist in the box?) and to a box path for a put.
host_path="$WORK/host-only.txt"; echo "host secret" >"$host_path"
box "cd ~/$R && ln -s /etc/hostname link-etc && ln -s '$host_path' link-host && ln -s ../host-only.txt link-dotdot && ln -s sftp.txt link-rel && ln -s /tmp/ft-target link-put \
  && mkdir dir && echo inner >dir/file && ln -s /etc/hostname dir/link"
scp -F "$CFG" -q "ft-box:$R/link-etc" "$WORK/got-etc" 2>/dev/null
result symlinks "get link -> /etc/hostname" "$(cat "$WORK/got-etc" 2>/dev/null || echo FAIL) (box: $BOX_HOST, host: $(hostname))"
out="$(scp -F "$CFG" -q "ft-box:$R/link-host" "$WORK/got-host" 2>&1)"
result symlinks "get link -> a host path" "$([ -e "$WORK/got-host" ] && echo "GOT: $(cat "$WORK/got-host")" || echo "refused: $out")"
scp -F "$CFG" -q "$WORK/small.txt" "ft-box:$R/link-put" 2>/dev/null
result symlinks "put onto link -> /tmp/ft-target" "$(box 'cat /tmp/ft-target 2>/dev/null && echo "(written through the link, in the box)" || echo "not written"' | tr "\n" " ")"
box "test -L ~/$R/link-put && echo still-link || echo replaced" | { read -r s; result symlinks "  the link afterwards" "$s"; }
scp -F "$CFG" -q -r "ft-box:$R/dir" "$WORK/dir-scp" 2>/dev/null
result symlinks "scp -r: dir/link on the host" "$( [ -L "$WORK/dir-scp/link" ] && echo "symlink -> $(readlink "$WORK/dir-scp/link")" || echo "file: $(cat "$WORK/dir-scp/link" 2>/dev/null)")"

echo "== rsync"
if box 'command -v rsync >/dev/null'; then
  rsync -a -e "ssh -F $CFG" "ft-box:$R/dir/" "$WORK/dir-rsync/" 2>&1 | head -3
  result rsync "rsync -a get: dir/link on the host" "$( [ -L "$WORK/dir-rsync/link" ] && echo "symlink -> $(readlink "$WORK/dir-rsync/link")" || echo "file")"
  rsync -a --copy-links -e "ssh -F $CFG" "ft-box:$R/dir/" "$WORK/dir-rsync-L/" 2>&1 | head -3
  result rsync "rsync -aL get: dir/link" "$( [ -L "$WORK/dir-rsync-L/link" ] && echo symlink || echo "file: $(cat "$WORK/dir-rsync-L/link")")"
  rsync -a -e "ssh -F $CFG" "$WORK/small.txt" "ft-box:$R/rsync.txt" && result rsync "put" ok || result rsync "put" FAIL
else
  result rsync "rsync in the box" "missing (rsync needs it on both ends)"
fi

echo "== sshfs"
# The mount points sit in $WORK next to host-only.txt, so link-dotdot
# (../host-only.txt) names the host file once the host resolves it.
links() { # $1 mount point, $2 label
  local m="$1" l="$2" f
  for f in link-rel link-etc link-host link-dotdot; do
    result sshfs "$l: read $f" "$(stat -c %F "$m/$f" 2>&1 | head -1 | sed 's/^stat: //'); $(cat "$m/$f" 2>&1 | head -1 | sed 's/^cat: //')"
  done
  echo overwritten >"$m/link-dotdot" 2>/dev/null
  result sshfs "$l: write link-dotdot" "host file: $(cat "$host_path")"
  echo "host secret" >"$host_path"
}
if command -v sshfs >/dev/null; then
  result sshfs "version" "$(sshfs --version 2>&1 | sed -n 's/^SSHFS version //p')"
  result sshfs "SELinux" "$(getenforce 2>/dev/null || echo n/a)"
  for opts in default ro no_contain_symlinks follow_symlinks; do
    m="$WORK/mnt-$opts"; mkdir -p "$m"
    o=(); [ "$opts" = default ] || o=(-o "$opts")
    if ! out="$(sshfs -F "$CFG" "${o[@]}" "ft-box:$R" "$m" 2>&1)"; then
      result sshfs "$opts: mount" "FAIL: $out"; continue
    fi
    case "$opts" in
      default)
        result sshfs "default: read" "$(cat "$m/sftp.txt" 2>&1)"
        echo written >"$m/via-mount.txt" && result sshfs "default: write" "in the box: $(box "cat ~/$R/via-mount.txt")"
        result sshfs "default: owner seen on the host" "$(stat -c '%U %a' "$m/via-mount.txt")"
        links "$m" default ;;
      ro)
        echo x >"$m/ro.txt" 2>/dev/null && result sshfs "ro: write" WRITTEN || result sshfs "ro: write" refused
        echo overwritten >"$m/link-dotdot" 2>/dev/null
        result sshfs "ro: write link-dotdot" "host file: $(cat "$host_path")"
        echo "host secret" >"$host_path" ;;
      *) links "$m" "$opts" ;;
    esac
    fusermount3 -u "$m"
  done
else
  result sshfs "sshfs on the host" "not installed (dnf install fuse-sshfs)"
fi
