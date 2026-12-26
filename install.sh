#!/bin/sh
# Installer for the Samsung ML-2165W / ML-2160 Series printer panel.
# macOS: launchd user agent · Linux: systemd --user
set -eu

BASE_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$BASE_DIR"

OS_NAME="$(uname -s)"
PYTHON="${PYTHON:-$(command -v python3 || true)}"
if [ -z "$PYTHON" ]; then
  echo "ERROR: python3 is missing. Install Python 3.10+ and run ./install.sh again." >&2
  exit 1
fi

check_libusb() {
  "$PYTHON" - <<'PYEOF'
import ctypes, ctypes.util, os, sys
candidates = [os.environ.get("LIBUSB1_PATH"), ctypes.util.find_library("usb-1.0")]
candidates += [
    "/opt/homebrew/lib/libusb-1.0.dylib",
    "/opt/homebrew/lib/libusb-1.0.0.dylib",
    "/usr/local/lib/libusb-1.0.dylib",
    "/usr/lib/libusb-1.0.so.0",
    "/usr/lib/aarch64-linux-gnu/libusb-1.0.so.0",
    "/usr/lib/x86_64-linux-gnu/libusb-1.0.so.0",
]
for p in candidates:
    if not p:
        continue
    try:
        ctypes.CDLL(p)
        sys.exit(0)
    except OSError:
        pass
sys.exit(1)
PYEOF
}

if ! check_libusb; then
  echo "libusb-1.0 is not installed (only required for Wi-Fi provisioning over USB)."
  if [ "$OS_NAME" = "Darwin" ]; then
    if command -v brew >/dev/null 2>&1; then
      printf "Install libusb with Homebrew now? [Y/n]: "
      read -r ANSWER
      case "${ANSWER:-Y}" in
        [Yy]*|"") brew install libusb ;;
        *) echo "You can install it later with: brew install libusb" ;;
      esac
    else
      echo "Install Homebrew and then run: brew install libusb"
    fi
  elif command -v apt-get >/dev/null 2>&1; then
    echo "Install it with: sudo apt-get install libusb-1.0-0"
  elif command -v dnf >/dev/null 2>&1; then
    echo "Install it with: sudo dnf install libusb1"
  elif command -v pacman >/dev/null 2>&1; then
    echo "Install it with: sudo pacman -S libusb"
  else
    echo "Install libusb-1.0 with your system package manager."
  fi
fi

if [ ! -f config.json ]; then
  echo "Initial panel configuration"
  echo "Searching for the printer on the local network…"
  FOUND="$("$PYTHON" panel.py --discover 2>/dev/null || true)"
  if [ -n "$FOUND" ]; then
    echo "Printer auto-discovered: $FOUND"
  fi
  DEFAULT_IP="${FOUND:-}"
  printf "Printer IP%s: " "${FOUND:+ [$FOUND]}"
  read -r INPUT_IP
  PRINTER_IP="${INPUT_IP:-$DEFAULT_IP}"
  if [ -z "$PRINTER_IP" ]; then
    echo "ERROR: a printer IP address is required." >&2
    exit 1
  fi
  printf "Panel HTTP port [8088]: "
  read -r INPUT_PORT
  PANEL_PORT="${INPUT_PORT:-8088}"
  "$PYTHON" - "$PRINTER_IP" "$PANEL_PORT" <<'PYEOF'
import json, sys
ip, port = sys.argv[1], int(sys.argv[2])
with open("config.json", "w", encoding="utf-8") as f:
    json.dump({
        "printer_ip": ip,
        "bind": "0.0.0.0",
        "port": port,
        "community": "public",
        "snmp_timeout": 1.5,
        "ipp_timeout": 2.0,
    }, f, indent=2)
    f.write("\n")
PYEOF
  echo "config.json created."
fi

if [ "$OS_NAME" = "Darwin" ]; then
  ./install-launchd.sh
else
  ./install-systemd.sh
fi

PORT="$("$PYTHON" -c "import json; print(json.load(open('config.json')).get('port', 8088))" 2>/dev/null || echo 8088)"
sleep 2
if command -v curl >/dev/null 2>&1; then
  if curl -fsS --max-time 4 "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
    echo "✓ Panel responding at http://127.0.0.1:${PORT}"
  else
    echo "Warning: the panel is not responding yet; check the log: $BASE_DIR/data/panel.log"
  fi
fi
MAIN_IP="$("$PYTHON" - <<'PYEOF'
import socket
try:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.connect(("8.8.8.8", 80))
    print(s.getsockname()[0])
    s.close()
except Exception:
    print("YOUR-LAN-IP")
PYEOF
)"
echo "Done. Open http://localhost:${PORT} or http://${MAIN_IP}:${PORT} from your LAN."
echo "Config: $BASE_DIR/config.json · Logs: $BASE_DIR/data/panel.log"
