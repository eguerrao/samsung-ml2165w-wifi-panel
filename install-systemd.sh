#!/bin/sh
set -eu

BASE_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
PYTHON="$(command -v python3)"
UNIT_DIR="$HOME/.config/systemd/user"
UNIT_NAME="ml2165w-panel.service"
UNIT_FILE="$UNIT_DIR/$UNIT_NAME"

mkdir -p "$UNIT_DIR" "$BASE_DIR/data"

cat > "$UNIT_FILE" <<UNITEOF
[Unit]
Description=Local web panel for Samsung ML-2165W / ML-2160 Series
After=network-online.target

[Service]
Type=simple
WorkingDirectory=$BASE_DIR
ExecStart=$PYTHON $BASE_DIR/panel.py
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
UNITEOF

if ! command -v systemctl >/dev/null 2>&1; then
  echo "systemd is not available on this system." >&2
  echo "You can run it manually: cd $BASE_DIR && $PYTHON panel.py" >&2
  exit 1
fi

systemctl --user daemon-reload
systemctl --user enable --now "$UNIT_NAME"
loginctl enable-linger "$USER" 2>/dev/null || true

echo "Panel installed and started with systemd --user: $UNIT_NAME"
echo "Unit: $UNIT_FILE"
echo "Local URL: http://127.0.0.1:8088"
echo "Log: journalctl --user -u $UNIT_NAME -f"
