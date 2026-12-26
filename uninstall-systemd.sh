#!/bin/sh
set -eu

UNIT_NAME="ml2165w-panel.service"
UNIT_FILE="$HOME/.config/systemd/user/$UNIT_NAME"

systemctl --user disable --now "$UNIT_NAME" 2>/dev/null || true
rm -f "$UNIT_FILE"
systemctl --user daemon-reload 2>/dev/null || true
echo "Service $UNIT_NAME stopped and removed."
