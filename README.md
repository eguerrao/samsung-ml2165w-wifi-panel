# Samsung ML-2165W Wi‑Fi setup panel

A self-hosted web panel to configure the Wi‑Fi network of a **Samsung ML-2165W**
(ML‑2160 Series) and monitor it on your LAN. The original goal: Samsung's macOS
driver/application no longer works on recent macOS versions, so this project
reverses the USB configuration protocol and exposes it through a local web UI.

It runs on **macOS** (`launchd` user agent) and **Linux** (`systemd --user`,
ideal for a Raspberry Pi or always-on mini PC) using only the **Python standard
library** — no Flask, no Node, no pip installs. The UI follows the classic
SyncThru Web Service layout (purple header, grey panels, compact tables and
Information Desk sidebar) instead of a generic dashboard theme.

## Features

- Live status over **IPP** and **SNMP**: idle/processing state, messages, alerts.
- Black toner level, capacity, cartridge model/vendor/CRUM serial (via Samsung private MIB), and remaining consumables (fuser, rollers).
- Page count, queued jobs, and printer uptime.
- Model, serial number, firmware, engine, NIC, hostname, and MAC address.
- Network info: IPP URI, raw/JetDirect, mDNS, and supported IPP formats.
- **Test page** over the network (raw QPDL over TCP 9100).
- **Wi‑Fi setup over USB**: scan networks, configure SSID/security/password,
  DHCP or static IP, start/cancel **WPS PBC**, and print a USB test page.
  Requires `libusb-1.0`.
- Persistent event history in `data/events.json` (last 100 entries).
- Quick links to SyncThru and CUPS queues.
- Auto-refresh in the browser every 5 seconds.

## Quick start

Requirements: Python 3.10+ and `libusb-1.0` (needed only for Wi‑Fi
configuration over USB: `brew install libusb` on macOS,
`sudo apt-get install libusb-1.0-0` on Debian/Ubuntu). The installer checks
libusb and offers or tells you how to install it.

```sh
git clone https://github.com/eguerrao/samsung-ml2165w-wifi-panel.git
cd samsung-ml2165w-wifi-panel
./install.sh
```

`install.sh`:

1. Checks Python and libusb.
2. Searches the local LAN for the printer (`python3 panel.py --discover`) and
   asks you to confirm its IP (or enter one manually).
3. Writes `config.json`.
4. Installs the service: `launchd` on macOS, `systemd --user` on Linux.
5. Verifies that the panel responds.

Open:

- Local: **http://localhost:8088**
- From other LAN devices: **http://YOUR-HOST-IP:8088**

Uninstall the service:

```sh
./uninstall-launchd.sh   # macOS
./uninstall-systemd.sh   # Linux
```

Run without installing:

```sh
python3 panel.py --ip 192.168.1.50 --port 8088
python3 panel.py --discover            # search the LAN and print the printer IP
```

The port, printer IP, and SNMP community can be set in `config.json` (see
`config.example.json`) or via environment variables: `PRINTER_IP`,
`PANEL_PORT`, `PANEL_BIND`, `SNMP_COMMUNITY`.

## Wi‑Fi configuration over USB

The **Wi‑Fi over USB** section configures the wireless network when the printer
is connected by USB cable to the same machine running the panel:

1. Connect the ML‑2165W over USB and open the panel.
2. Click **Scan networks** and select a network (or type the SSID manually).
3. Fill in security, encryption, channel, password, and DHCP/static IP settings.
4. Click **Apply Wi‑Fi configuration**. The printer reconnects and the top
   status card shows the new IP.

Alternative: click **Start WPS** and press the router's WPS button within
2 minutes. The Wi‑Fi password is only sent to the printer; it is not stored by
the panel or written to logs.

If the printer IP changes, update `printer_ip` in `config.json` and restart the
service. Reserving a fixed IP in your router is recommended.

## API

- `GET /api/status` — full status as JSON (SNMP + IPP).
- `GET /api/health` — basic service check.
- `POST /api/test-page` — send the QPDL test page over the network.
- `GET /api/wifi/status` — current USB/Wi‑Fi status of the printer.
- `POST /api/wifi/scan` — scan Wi‑Fi networks over USB.
- `POST /api/wifi/configure` — send Wi‑Fi configuration over USB.
- `POST /api/wifi/wps` — `{"action":"start"}` or `{"action":"cancel"}`.
- `POST /api/usb/test-page` — send the QPDL test page over USB.

## Security

- The panel has **no authentication**: it is intended for a trusted local
  network. Do not expose it to the Internet or forward its port.
- Wi‑Fi configuration requires physical USB access to the printer.
- This printer's firmware is old (2013) and SyncThru has no HTTPS; keep it on
  your LAN only.

## Project structure

```text
panel.py                  HTTP server + SNMP/IPP/USB (standard library only)
static/                   Web UI (HTML/CSS/JS)
assets/test_page_qpdl.prn QPDL test page (MIT fixture, see NOTICE.txt)
tests/                    Unit tests (unittest)
install.sh                Cross-platform installer
install-launchd.sh        macOS service (launchd)
install-systemd.sh        Linux service (systemd --user)
config.example.json       Example configuration
```

## Tests

```sh
python3 -m py_compile panel.py
python3 -m unittest discover -s tests -v
```

## Credits and license

Code is licensed under **MIT** (see `LICENSE`).

The QPDL test page comes from
[wjdob/samsung-ml2160-macos-driver](https://github.com/wjdob/samsung-ml2160-macos-driver)
(MIT license); see `assets/NOTICE.txt`.
