#!/bin/sh
# A Podman "shell" secret driver backed by the host's Secret Service. A
# secret holds only the attributes of a Secret Service item; the value stays
# there and is read at each container start. agent-containers creates the
# secrets it needs (box up with tokens in repos.toml); by hand, with the attributes
# on stdin:
#
#   D=$PWD/platform/host/secret-service-driver.sh
#   printf 'service agent-containers id ID secret default key github host github.com' |
#     podman secret create --driver shell \
#       --driver-opts "list=$D list,lookup=$D lookup,store=$D store,delete=$D delete" \
#       agent-containers-BOX-github -
#
# Podman passes SECRET_ID to every command but list.
set -eu
DIR="${XDG_DATA_HOME:-$HOME/.local/share}/agent-containers/secrets"
case "${1:-}" in
  store) mkdir -p "$DIR" && cat >"$DIR/$SECRET_ID" ;;
  lookup)
    # The attributes are words, hence unquoted.
    # shellcheck disable=SC2046
    secret-tool lookup $(cat "$DIR/$SECRET_ID") ;;
  delete) rm -f "$DIR/$SECRET_ID" ;;
  list) ls "$DIR" 2>/dev/null || true ;;
  *) echo "usage: $0 store|lookup|delete|list" >&2; exit 2 ;;
esac
