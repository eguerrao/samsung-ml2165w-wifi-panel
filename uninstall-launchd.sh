#!/bin/sh
set -eu

LABEL="${PANEL_LABEL:-com.$(id -un | tr -cd 'A-Za-z0-9').ml2165w-panel}"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
UID_NUM="$(id -u)"

launchctl bootout "gui/$UID_NUM/$LABEL" 2>/dev/null || true
rm -f "$PLIST"
echo "Service $LABEL stopped and removed."
