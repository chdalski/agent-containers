#!/bin/sh
# Claude Code for box-user, in the home (~/.local/bin/claude), where it
# updates itself. Runs once per home and again when this file changes.
set -e
if [ -x "$HOME/.local/bin/claude" ]; then
  echo "Claude Code is installed; it updates itself."
  exit 0
fi
curl -fsSL https://claude.ai/install.sh | bash
