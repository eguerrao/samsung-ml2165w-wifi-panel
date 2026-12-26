#!/usr/bin/env python3
"""Local web panel for Samsung ML-2165W (ML-2160 Series) over the network.

Uses only the Python standard library:
  - SNMP v1/v2c over UDP (status, toner, supplies, page count)
  - IPP over HTTP (real-time state and queue)
  - Raw JetDirect :9100 (QPDL test page)

Usage:
    python3 panel.py [--host 0.0.0.0] [--port 8088] [--ip 192.168.1.50]
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import ctypes
import ctypes.util
import http.client
import json
import mimetypes
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape as xml_escape

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
ASSETS_DIR = BASE_DIR / "assets"
DATA_DIR = BASE_DIR / "data"
EVENTS_FILE = DATA_DIR / "events.json"
TEST_PAGE_FILE = ASSETS_DIR / "test_page_qpdl.prn"

DEFAULT_CONFIG = {
    "printer_ip": "",
    "bind": "0.0.0.0",
    "port": 8088,
    "community": "public",
    "snmp_timeout": 1.5,
    "ipp_timeout": 2.0,
    "usb_vid": "0x04e8",
    "usb_pid": "0x330f",
}

# ---------------------------------------------------------------------------
# Minimal SNMP v1 (BER), no external dependencies
# ---------------------------------------------------------------------------

SYS_DESCR = "1.3.6.1.2.1.1.1.0"
SYS_UPTIME = "1.3.6.1.2.1.1.3.0"
SYS_CONTACT = "1.3.6.1.2.1.1.4.0"
SYS_NAME = "1.3.6.1.2.1.1.5.0"
SYS_LOCATION = "1.3.6.1.2.1.1.6.0"
HR_PRINTER_STATUS = "1.3.6.1.2.1.25.3.5.1.1.1"
PAGE_COUNT = "1.3.6.1.2.1.43.10.2.1.4.1.1"
MIB_MODEL = "1.3.6.1.2.1.43.5.1.1.16.1"
MIB_SERIAL = "1.3.6.1.2.1.43.5.1.1.17.1"

# Samsung private MIB: toner cartridge details (example: MLT-D101S)
TONER_VENDOR = "1.3.6.1.4.1.236.11.5.11.53.61.5.2.1.5.1.1"
TONER_MODEL = "1.3.6.1.4.1.236.11.5.11.53.61.5.2.1.6.1.1"
TONER_SERIAL = "1.3.6.1.4.1.236.11.5.11.53.61.5.2.1.7.1.1"

SUPPLY_COUNT = 6


def _ber_len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _tlv(tag: int, value: bytes) -> bytes:
    return bytes([tag]) + _ber_len(len(value)) + value


def _ber_int(n: int) -> bytes:
    if n == 0:
        return b"\x00"
    length = max(1, (n.bit_length() + 8) // 8)
    while True:
        try:
            return n.to_bytes(length, "big", signed=True)
        except OverflowError:
            length += 1


def _ber_oid(oid: str) -> bytes:
    parts = [int(x) for x in oid.strip(".").split(".")]
    first = 40 * parts[0] + parts[1]
    out = bytes([first])
    for n in parts[2:]:
        if n < 0x80:
            out += bytes([n])
        else:
            chunks = [n & 0x7F]
            n >>= 7
            while n:
                chunks.append(0x80 | (n & 0x7F))
                n >>= 7
            out += bytes(reversed(chunks))
    return out


def _read_tlv(buf: bytes, pos: int):
    tag = buf[pos]
    pos += 1
    ln = buf[pos]
    pos += 1
    if ln & 0x80:
        k = ln & 0x7F
        ln = int.from_bytes(buf[pos:pos + k], "big")
        pos += k
    return tag, buf[pos:pos + ln], pos + ln


def _decode_oid(data: bytes) -> str:
    if not data:
        return ""
    first = data[0]
    parts = [first // 40, first % 40]
    val = 0
    for b in data[1:]:
        val = (val << 7) | (b & 0x7F)
        if not b & 0x80:
            parts.append(val)
            val = 0
    return ".".join(str(x) for x in parts)


def _decode_value(tag: int, data: bytes):
    if tag == 0x02:  # INTEGER
        return int.from_bytes(data, "big", signed=True) if data else 0
    if tag in (0x41, 0x42, 0x43, 0x46, 0x47):  # counters / gauge / timeticks
        return int.from_bytes(data, "big", signed=False)
    if tag == 0x04:  # OCTET STRING
        return data.decode("utf-8", "replace")
    if tag == 0x06:
        return _decode_oid(data)
    if tag == 0x05:
        return None
    if tag in (0x40, 0x44):
        return data.hex()
    if tag in (0x80, 0x81, 0x82):
        return None  # noSuchObject / noSuchInstance / endOfMibView
    return data


def snmp_get_many(ip: str, oids: list[str], community: str = "public", timeout: float = 1.5):
    """[EN] Single SNMP GET request with multiple OIDs. Returns {oid: value}."""
    request_id = int.from_bytes(os.urandom(3), "big") or 1
    varbinds = b"".join(
        _tlv(0x30, _tlv(0x06, _ber_oid(oid)) + _tlv(0x05, b""))
        for oid in oids
    )
    pdu = _tlv(
        0xA0,
        _tlv(0x02, _ber_int(request_id))
        + _tlv(0x02, _ber_int(0))
        + _tlv(0x02, _ber_int(0))
        + _tlv(0x30, varbinds),
    )
    message = _tlv(
        0x30,
        _tlv(0x02, _ber_int(0)) + _tlv(0x04, community.encode("utf-8")) + pdu,
    )

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(message, (ip, 161))
        raw, _ = sock.recvfrom(65535)
    finally:
        sock.close()

    _, msg, _ = _read_tlv(raw, 0)  # outer sequence
    pos = 0
    tag, _ver, pos = _read_tlv(msg, pos)
    tag, _comm, pos = _read_tlv(msg, pos)
    tag, pdu_data, pos = _read_tlv(msg, pos)
    if tag != 0xA2:
        raise RuntimeError(f"Respuesta SNMP inesperada (tag 0x{tag:02x})")

    p = 0
    _, _, p = _read_tlv(pdu_data, p)  # request-id
    _, err_status, p = _read_tlv(pdu_data, p)
    _, err_index, p = _read_tlv(pdu_data, p)
    status_val = int.from_bytes(err_status, "big", signed=True)
    if status_val != 0:
        raise RuntimeError(f"SNMP error-status={status_val} index={int.from_bytes(err_index, 'big')}")

    _, vb_list, p = _read_tlv(pdu_data, p)
    result = {}
    q = 0
    while q < len(vb_list):
        _, vb, q = _read_tlv(vb_list, q)
        r = 0
        _, oid_bytes, r = _read_tlv(vb, r)
        vtag, vdata, r = _read_tlv(vb, r)
        result[_decode_oid(oid_bytes)] = _decode_value(vtag, vdata)
    return result


# ---------------------------------------------------------------------------
# Minimal IPP (Get-Printer-Attributes)
# ---------------------------------------------------------------------------

def _ipp_attr(tag: int, name: str, value: str | int) -> bytes:
    nb = name.encode("utf-8")
    if isinstance(value, int):
        vb = struct.pack(">i", value)
    else:
        vb = str(value).encode("utf-8")
    return struct.pack(">BH", tag, len(nb)) + nb + struct.pack(">H", len(vb)) + vb


def ipp_get_attributes(ip: str, timeout: float = 2.0) -> dict:
    path = "/ipp/printer"
    req = (
        struct.pack(">BBHI", 1, 1, 0x000B, 1)
        + b"\x01"  # operation-attributes-tag
        + _ipp_attr(0x47, "attributes-charset", "utf-8")
        + _ipp_attr(0x48, "attributes-natural-language", "en")
        + _ipp_attr(0x45, "printer-uri", f"ipp://{ip}{path}")
        + _ipp_attr(0x44, "requested-attributes", "all")
        + b"\x03"
    )
    conn = http.client.HTTPConnection(ip, 631, timeout=timeout)
    try:
        conn.request("POST", path, body=req, headers={"Content-Type": "application/ipp"})
        resp = conn.getresponse()
        body = resp.read()
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}")
    finally:
        conn.close()

    if len(body) < 9:
        raise RuntimeError("Empty IPP response")
    version_major, version_minor, status_code, request_id = struct.unpack(">BBHI", body[:8])
    if status_code > 0x00FF:
        raise RuntimeError(f"IPP status 0x{status_code:04x}")

    attrs: dict[str, list] = {}
    pos = 8
    current_name = None
    while pos < len(body):
        tag = body[pos]
        pos += 1
        if tag in (0x01, 0x02, 0x04, 0x05, 0x06):
            current_name = None
            continue
        if tag == 0x03:
            break
        if pos + 2 > len(body):
            break
        name_len = struct.unpack(">H", body[pos:pos + 2])[0]
        pos += 2
        if name_len:
            current_name = body[pos:pos + name_len].decode("utf-8", "replace")
            pos += name_len
        if pos + 2 > len(body):
            break
        value_len = struct.unpack(">H", body[pos:pos + 2])[0]
        pos += 2
        value_raw = body[pos:pos + value_len]
        pos += value_len
        if current_name is None:
            continue

        if tag in (0x21, 0x23) and value_len == 4:
            value = struct.unpack(">i", value_raw)[0]
        elif tag == 0x22 and value_len == 1:
            value = bool(value_raw[0])
        elif tag in (0x41, 0x42, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49, 0x4A, 0x4B):
            value = value_raw.decode("utf-8", "replace")
        else:
            value = value_raw.decode("utf-8", "replace")

        attrs.setdefault(current_name, []).append(value)
    return attrs


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def _first(attrs: dict, name: str, default=None):
    vals = attrs.get(name)
    return vals[0] if vals else default


def _parse_sys_descr(descr: str) -> dict:
    out = {
        "raw": descr,
        "model": None,
        "firmware": None,
        "firmware_date": None,
        "engine": None,
        "engine_date": None,
        "nic": None,
        "nic_model": None,
        "serial": None,
    }
    if not descr:
        return out
    m = re.search(
        r"^(.*?);\s*(V[^;]*?)\s{2,}([^;]+);\s*Engine\s+(V[^;]*?)\s+([^;]+);\s*NIC\s+(V[^;]*?)\(([^)]*)\);\s*S/N\s+(\S+)",
        descr,
        re.I,
    )
    if m:
        out.update({
            "model": m.group(1).strip(),
            "firmware": m.group(2).strip(),
            "firmware_date": m.group(3).strip(),
            "engine": m.group(4).strip(),
            "engine_date": m.group(5).strip(),
            "nic": m.group(6).strip(),
            "nic_model": m.group(7).strip(),
            "serial": m.group(8).strip(),
        })
        return out
    m = re.search(r"\bS/N\s+(\S+)", descr, re.I)
    if m:
        out["serial"] = m.group(1)
    return out


def _format_uptime(ticks) -> str | None:
    if ticks is None:
        return None
    try:
        seconds = int(ticks) // 100
    except Exception:
        return None
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if days or hours:
        parts.append(f"{hours}h")
    parts.append(f"{minutes}m")
    if not days and not hours:
        parts.append(f"{secs}s")
    return " ".join(parts)


def _ping_latency(ip: str, port: int = 9100, timeout: float = 1.2):
    t0 = time.perf_counter()
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            pass
    except OSError:
        return None
    return round((time.perf_counter() - t0) * 1000, 1)


def _get_mac(ip: str):
    try:
        if sys.platform == "darwin":
            p = subprocess.run(["arp", "-n", ip], capture_output=True, text=True, timeout=2)
            m = re.search(r"at\s+([0-9a-fA-F:]+)", p.stdout)
            if m and m.group(1).lower() not in ("(incomplete)", "ff:ff:ff:ff:ff:ff"):
                mac = m.group(1).lower()
                return ":".join(x.zfill(2) for x in mac.split(":"))
        else:
            p = subprocess.run(["ip", "neigh", "show", ip], capture_output=True, text=True, timeout=2)
            m = re.search(r"lladdr\s+([0-9a-fA-F:]+)", p.stdout)
            if m:
                return m.group(1).lower()
    except Exception:
        pass
    return None


def _snmp_status_text(value) -> str:
    return {
        1: "Other",
        2: "Unknown",
        3: "Idle",
        4: "Printing",
        5: "Warming up",
    }.get(value, f"State {value}" if value is not None else "Unknown")


def _ipp_state_text(state) -> str:
    return {
        3: "Idle",
        4: "Processing",
        5: "Stopped",
    }.get(state, "Unknown")


# ---------------------------------------------------------------------------
# Eventos persistentes
# ---------------------------------------------------------------------------

_events_lock = threading.Lock()
_events: list[dict] = []
_last_snapshot: dict = {}


def _load_events():
    global _events
    try:
        if EVENTS_FILE.exists():
            data = json.loads(EVENTS_FILE.read_text("utf-8"))
            if isinstance(data, list):
                _events = data[-100:]
    except Exception:
        _events = []


def _save_events():
    try:
        DATA_DIR.mkdir(exist_ok=True)
        tmp = EVENTS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_events[-100:], ensure_ascii=False, indent=2), "utf-8")
        tmp.replace(EVENTS_FILE)
    except Exception:
        pass


def record_event(level: str, title: str, detail: str = ""):
    with _events_lock:
        _events.append({
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "level": level,
            "title": title,
            "detail": detail,
        })
        del _events[:-100]
        _save_events()


# ---------------------------------------------------------------------------
# USB: Wi-Fi provisioning through the Samsung protocol (libusb via ctypes)
# ---------------------------------------------------------------------------

USB_CMD_STATUS = 0xF0
USB_CMD_SCAN = 0xF1
USB_CMD_SET_WIFI = 0xF2
USB_CMD_WPS_START = 0xF6
USB_CMD_WPS_CANCEL = 0xF7
USB_EP_OUT = 0x02
USB_EP_IN = 0x81

_USB_LOCK = threading.Lock()
_LIBUSB = None
_LIBUSB_ERR: str | None = None
_USB_ERROR_TEXT = {
    0: "OK",
    -1: "I/O error",
    -2: "invalid parameter",
    -3: "access denied (USB busy)",
    -4: "USB printer disconnected",
    -5: "device not found",
    -6: "USB resource busy",
    -7: "timeout",
    -8: "interrupt received",
    -9: "endpoint halted",
    -10: "out of memory",
    -11: "not supported",
}


class UsbError(RuntimeError):
    def __init__(self, message: str, present: bool = True):
        super().__init__(message)
        self.present = present


def _usb_err_text(code: int) -> str:
    return f"{_USB_ERROR_TEXT.get(code, 'USB error')} ({code})"


def _get_libusb():
    global _LIBUSB, _LIBUSB_ERR
    if _LIBUSB is not None:
        return _LIBUSB
    if _LIBUSB_ERR:
        raise UsbError(_LIBUSB_ERR, present=False)

    candidates = []
    env_path = os.environ.get("LIBUSB1_PATH")
    if env_path:
        candidates.append(env_path)
    found = ctypes.util.find_library("usb-1.0")
    if found:
        candidates.append(found)
    candidates += [
        "/opt/homebrew/lib/libusb-1.0.dylib",
        "/opt/homebrew/lib/libusb-1.0.0.dylib",
        "/usr/local/lib/libusb-1.0.dylib",
        "/usr/local/lib/libusb-1.0.0.dylib",
        "/usr/lib/libusb-1.0.so.0",
        "/usr/lib/aarch64-linux-gnu/libusb-1.0.so.0",
        "/usr/lib/x86_64-linux-gnu/libusb-1.0.so.0",
    ]
    lib = None
    last_err = None
    for path in candidates:
        if not path:
            continue
        try:
            lib = ctypes.CDLL(path)
            break
        except OSError as e:
            last_err = e
    if lib is None:
        _LIBUSB_ERR = (
            "libusb-1.0 was not found. On macOS install it with: brew install libusb "
            f"({last_err})"
        )
        raise UsbError(_LIBUSB_ERR, present=False)

    lib.libusb_init.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
    lib.libusb_init.restype = ctypes.c_int
    lib.libusb_exit.argtypes = [ctypes.c_void_p]
    lib.libusb_exit.restype = None
    lib.libusb_open_device_with_vid_pid.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint16]
    lib.libusb_open_device_with_vid_pid.restype = ctypes.c_void_p
    lib.libusb_close.argtypes = [ctypes.c_void_p]
    lib.libusb_close.restype = None
    lib.libusb_claim_interface.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.libusb_claim_interface.restype = ctypes.c_int
    lib.libusb_release_interface.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.libusb_release_interface.restype = ctypes.c_int
    lib.libusb_bulk_transfer.argtypes = [
        ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_void_p, ctypes.c_int,
        ctypes.POINTER(ctypes.c_int), ctypes.c_uint,
    ]
    lib.libusb_bulk_transfer.restype = ctypes.c_int
    if hasattr(lib, "libusb_set_auto_detach_kernel_driver"):
        lib.libusb_set_auto_detach_kernel_driver.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.libusb_set_auto_detach_kernel_driver.restype = ctypes.c_int
    _LIBUSB = lib
    return lib


class UsbSession:
    """Open the Samsung printer over USB and claim the printer interface."""

    def __init__(self):
        self.lib = None
        self.ctx = None
        self.h = None

    def __enter__(self):
        self.lib = _get_libusb()
        self.ctx = ctypes.c_void_p()
        r = self.lib.libusb_init(ctypes.byref(self.ctx))
        if r < 0:
            raise UsbError(f"libusb_init: {_usb_err_text(r)}", present=False)
        vid = int(str(_config.get("usb_vid", "0x04e8")), 0)
        pid = int(str(_config.get("usb_pid", "0x330f")), 0)
        self.h = self.lib.libusb_open_device_with_vid_pid(self.ctx, vid, pid)
        if not self.h:
            self._cleanup()
            raise UsbError(
                "No USB printer detected. Connect the ML-2165W to this Mac with a USB cable.",
                present=False,
            )
        try:
            self.lib.libusb_set_auto_detach_kernel_driver(self.h, 1)
        except Exception:
            pass
        r = self.lib.libusb_claim_interface(self.h, 0)
        if r < 0:
            self._cleanup()
            raise UsbError(f"Could not claim the USB interface: {_usb_err_text(r)}", present=True)
        return self

    def _cleanup(self):
        try:
            if self.h and self.lib:
                self.lib.libusb_close(self.h)
        except Exception:
            pass
        try:
            if self.ctx and self.lib:
                self.lib.libusb_exit(self.ctx)
        except Exception:
            pass
        self.h = None
        self.ctx = None

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.h and self.lib:
                self.lib.libusb_release_interface(self.h, 0)
        except Exception:
            pass
        self._cleanup()
        return False

    def write(self, data: bytes, timeout_ms: int = 4000):
        if not data:
            return 0
        total = 0
        while total < len(data):
            chunk = data[total:total + 16384]
            buf = (ctypes.c_ubyte * len(chunk)).from_buffer_copy(chunk)
            actual = ctypes.c_int(0)
            r = self.lib.libusb_bulk_transfer(
                self.h, USB_EP_OUT, ctypes.cast(buf, ctypes.c_void_p),
                len(chunk), ctypes.byref(actual), timeout_ms,
            )
            if r < 0:
                raise UsbError(f"Error writing over USB: {_usb_err_text(r)}", present=True)
            if actual.value <= 0:
                raise UsbError("The printer did not accept data over USB", present=True)
            total += actual.value
        return total

    def read(self, length: int, timeout_ms: int = 4000) -> bytes:
        if length <= 0:
            return b""
        chunks = []
        remaining = length
        while remaining > 0:
            take = min(remaining, 4096)
            buf = ctypes.create_string_buffer(take)
            actual = ctypes.c_int(0)
            r = self.lib.libusb_bulk_transfer(
                self.h, USB_EP_IN, ctypes.cast(buf, ctypes.c_void_p),
                take, ctypes.byref(actual), timeout_ms,
            )
            if r < 0:
                raise UsbError(f"Error reading over USB: {_usb_err_text(r)}", present=True)
            got = actual.value
            if got <= 0:
                raise UsbError("The printer did not respond over USB", present=True)
            chunks.append(buf.raw[:got])
            remaining -= got
        return b"".join(chunks)


def _usb_read_command(usb: UsbSession, cmd: int, timeout_ms: int = 4000) -> bytes:
    """F0/F1: two-phase query (8-byte header followed by payload)."""
    usb.write(bytes([0x1b, 0x24, cmd, 0, 0, 0, 0, 0]), timeout_ms)
    resp = usb.read(8, timeout_ms)
    if len(resp) != 8 or resp[0] != 0x1b or resp[1] != 0x24 or resp[2] != cmd:
        raise UsbError(f"Unexpected USB response: {resp.hex()}", present=True)
    length = int.from_bytes(resp[4:8], "big")
    if length > 262144:
        raise UsbError(f"Invalid USB length: {length}", present=True)
    if length == 0:
        return b""
    usb.write(bytes([0x1b, 0x24, cmd, 1, 0, 0, 0, 0]), timeout_ms)
    return usb.read(length, timeout_ms)


def _usb_write_command(usb: UsbSession, cmd: int, payload: bytes = b"",
                       flag: bool = False, timeout_ms: int = 8000) -> bytes:
    """F2/F6/F7: send command + payload and wait for the response header."""
    header = bytearray([0x1b, 0x24, cmd])
    header += len(payload).to_bytes(3, "big")
    if flag:
        header += b"\x00\x00"
    usb.write(bytes(header) + payload, timeout_ms)
    time.sleep(1.0)
    resp = usb.read(8, timeout_ms)
    if len(resp) != 8 or resp[0] != 0x1b or resp[1] != 0x24 or resp[2] != cmd:
        raise UsbError(f"Unexpected USB response: {resp.hex()}", present=True)
    if resp[5] < 2 or resp[7] != 0:
        raise UsbError(f"The printer rejected command 0x{cmd:02X}: {resp.hex()}", present=True)
    return resp


def _parse_status_xml(raw: bytes) -> dict:
    try:
        root = ET.fromstring(raw.decode("utf-8", "replace").strip("\x00 \r\n\t"))
    except ET.ParseError as e:
        raise UsbError(f"Invalid status XML: {e}", present=True)
    info = None
    for cand in root.iter("INFORMATION"):
        if cand.find("LINK_STATUS") is not None:
            info = cand
            break
    if info is None:
        info = next(root.iter("INFORMATION"), None)
    if info is None:
        raise UsbError("Status XML does not contain INFORMATION", present=True)
    out = {}
    for child in info:
        if child.tag == "WIFIDIRECT":
            out["WIFIDIRECT"] = {
                "current": child.attrib.get("current", ""),
                **{sub.tag: sub.attrib.get("current", "") for sub in child},
            }
        else:
            out[child.tag] = child.attrib.get("current", "")
    return out


def _normalize_status(st: dict) -> dict:
    wifi_direct = st.get("WIFIDIRECT") or {}
    return {
        "link_status": st.get("LINK_STATUS"),
        "connected": (st.get("LINK_STATUS") or "").lower() in ("connected",),
        "ssid": st.get("SSID"),
        "opmode": st.get("OPMODE"),
        "link_quality": st.get("LINK_QUALITY"),
        "channel": st.get("CHANNEL"),
        "channel_list": st.get("CHANNEL_LIST"),
        "hostname": st.get("HOST_NAME"),
        "ip": st.get("IPADDRESS"),
        "subnet": st.get("SUBNET"),
        "gateway": st.get("GATEWAY"),
        "ip_mode": st.get("IPSETTINGTYPE"),
        "wps_confirm_needed": st.get("WPS_CONFIRM_NEEDED"),
        "wps_confirm_method": st.get("WPS_CONFIRM_METHOD"),
        "wifi_direct": {
            "enabled": (wifi_direct.get("current") or wifi_direct.get("WIFIDIRECT") or "").upper() == "ON",
            "ssid": wifi_direct.get("WIFI_DIRECT_SSID"),
            "prefix": wifi_direct.get("WIFI_DIRECT_SSID_PREFIX"),
            "security_key": wifi_direct.get("SECURITYKEY"),
        } if wifi_direct else None,
    }


def usb_wifi_status() -> dict:
    try:
        with _USB_LOCK:
            with UsbSession() as usb:
                raw = _usb_read_command(usb, USB_CMD_STATUS, 3000)
        st = _parse_status_xml(raw)
        return {"ok": True, "usb_present": True, "error": None, "status": _normalize_status(st)}
    except UsbError as e:
        return {"ok": False, "usb_present": bool(e.present), "error": str(e), "status": None}
    except Exception as e:
        return {"ok": False, "usb_present": False, "error": f"USB error: {e}", "status": None}


def _parse_scan_xml(raw: bytes) -> list[dict]:
    try:
        root = ET.fromstring(raw.decode("utf-8", "replace").strip("\x00 \r\n\t"))
    except ET.ParseError as e:
        raise UsbError(f"Invalid scan XML: {e}", present=True)
    quality_rank = {
        "excellent": 6, "very good": 5, "good": 4, "fair": 3,
        "low": 2, "very low": 1, "no signal": 0,
    }
    nets = []
    for info in root.iter("INFORMATION"):
        item = {child.tag: child.attrib.get("current", "") for child in info}
        if "SSID" not in item or not item.get("SSID"):
            continue
        quality = item.get("LINK_QUALITY") or ""
        nets.append({
            "ssid": item.get("SSID", ""),
            "opmode": item.get("OPMODE", ""),
            "channel": item.get("CHANNEL", ""),
            "security": item.get("SECURITY", ""),
            "encryption": item.get("ENCRYPTION", ""),
            "wep_key_index": item.get("WEP_KEY_INDEX", ""),
            "link_quality": quality,
            "quality_rank": quality_rank.get(quality.strip().lower(), 0),
        })
    nets.sort(key=lambda n: (-n["quality_rank"], n["ssid"].lower()))
    return nets


def usb_wifi_scan() -> dict:
    try:
        with _USB_LOCK:
            with UsbSession() as usb:
                raw = _usb_read_command(usb, USB_CMD_SCAN, 20000)
        nets = _parse_scan_xml(raw)
        record_event("info", "Wi-Fi scan over USB", f"{len(nets)} networks found")
        return {"ok": True, "usb_present": True, "error": None, "networks": nets}
    except UsbError as e:
        return {"ok": False, "usb_present": bool(e.present), "error": str(e), "networks": []}
    except Exception as e:
        return {"ok": False, "usb_present": False, "error": f"USB error: {e}", "networks": []}


def _xml_attr(value: str) -> str:
    return xml_escape(str(value), {"\"": "&quot;"})


def _tag(name: str, value: str) -> str:
    return f'<{name} current="{_xml_attr(value)}"/>'


def build_wlan_xml(params: dict) -> str:
    ssid = str(params.get("ssid") or "").strip()
    if not ssid:
        raise ValueError("SSID is required")
    if len(ssid.encode("utf-8")) > 32:
        raise ValueError("SSID cannot exceed 32 bytes")

    security_raw = str(params.get("security") or "WPA2").strip()
    sec_l = security_raw.lower()
    if sec_l in ("open", "none", ""):
        security = "None"
        encryption = "None"
    elif sec_l in ("wpa2", "wpa2-psk"):
        security = "WPA2"
        encryption = str(params.get("encryption") or "AES").strip() or "AES"
    elif sec_l in ("wpa", "wpa-psk"):
        security = "WPA"
        encryption = str(params.get("encryption") or "TKIP").strip() or "TKIP"
    elif sec_l == "wep":
        security = "WEP"
        encryption = str(params.get("encryption") or "WEP128").strip() or "WEP128"
    else:
        raise ValueError("Unsupported security type (use WPA2, WPA, WEP or Open)")

    opmode = str(params.get("opmode") or "Infrastructure").strip() or "Infrastructure"
    if opmode.lower() in ("infra", "infrastructure"):
        opmode = "Infrastructure"
    channel = str(params.get("channel") or "").strip()
    if channel.lower() in ("auto", ""):
        channel = ""
    elif not channel.isdigit():
        raise ValueError("Channel must be a number or Auto")

    ip_mode_raw = str(params.get("ip_mode") or "DHCP").strip()
    ip_mode = "Static" if ip_mode_raw.lower() == "static" else "DHCP"
    password = str(params.get("password") or "")
    if security in ("WPA2", "WPA") and not password:
        raise ValueError("The Wi-Fi password is required")
    if len(password) > 64:
        raise ValueError("The password is too long")

    # Same tag order as the original SetWlanData generator (SSID, SELF, OPMODE,
    # CHANNEL, ENCRYPTION, SECURITY, keys, AUTH, IPSETTINGTYPE, IP...).
    tags = [
        _tag("SSID", ssid),
        _tag("SELF", "OFF"),
        _tag("OPMODE", opmode),
    ]
    if channel:
        tags.append(_tag("CHANNEL", channel))
    tags.append(_tag("ENCRYPTION", encryption))
    tags.append(_tag("SECURITY", security))
    if security == "WEP":
        tags.append(_tag("WEP_KEY_INDEX", str(params.get("wep_key_index") or "1")))
        tags.append(_tag("WEP_KEY", password))
        tags.append(_tag("AUTH", str(params.get("auth") or "Open System")))
    elif security in ("WPA", "WPA2"):
        tags.append(_tag("WPA_KEY", password))
    tags.append(_tag("IPSETTINGTYPE", ip_mode))
    if ip_mode == "Static":
        for key, tag in (("ip", "IPADDRESS"), ("subnet", "SUBNET"), ("gateway", "GATEWAY")):
            val = str(params.get(key) or "").strip()
            if not val:
                raise ValueError("IP, netmask and gateway are required in static mode")
            tags.append(_tag(tag, val))
    return (
        "<ROOT><PRINTERSETTINGSINFO><INFORMATION>"
        + "".join(tags)
        + "</INFORMATION></PRINTERSETTINGSINFO></ROOT>"
    )


def usb_wifi_configure(params: dict) -> dict:
    try:
        xml = build_wlan_xml(params)
        payload = xml.encode("utf-8")
        with _USB_LOCK:
            with UsbSession() as usb:
                resp = _usb_write_command(usb, USB_CMD_SET_WIFI, payload, flag=False, timeout_ms=8000)
        ssid = str(params.get("ssid") or "").strip()
        record_event("success", "Wi-Fi configuration sent over USB", f"SSID: {ssid} · {params.get('security') or 'WPA2'}")
        return {"ok": True, "usb_present": True, "error": None, "response": resp.hex(), "xml": xml}
    except ValueError as e:
        return {"ok": False, "usb_present": True, "error": str(e)}
    except UsbError as e:
        return {"ok": False, "usb_present": bool(e.present), "error": str(e)}
    except Exception as e:
        return {"ok": False, "usb_present": False, "error": f"USB error: {e}"}


def usb_wps(action: str) -> dict:
    action = (action or "").lower()
    try:
        with _USB_LOCK:
            with UsbSession() as usb:
                if action == "cancel":
                    resp = _usb_write_command(usb, USB_CMD_WPS_CANCEL, b"", flag=True, timeout_ms=8000)
                    label = "WPS cancelled"
                else:
                    xml = (
                        '<ROOT><PRINTERSETTINGSINFO><INFORMATION>'
                        '<WPS_METHOD current = "PBC"/>'
                        '</INFORMATION></PRINTERSETTINGSINFO></ROOT>'
                    )
                    resp = _usb_write_command(usb, USB_CMD_WPS_START, xml.encode("utf-8"), flag=False, timeout_ms=8000)
                    label = "WPS (PBC) started"
        detail = "Press the router WPS button within the next 2 minutes" if action != "cancel" else ""
        record_event("info", f"{label} over USB", detail)
        return {"ok": True, "usb_present": True, "error": None, "response": resp.hex()}
    except UsbError as e:
        return {"ok": False, "usb_present": bool(e.present), "error": str(e)}
    except Exception as e:
        return {"ok": False, "usb_present": False, "error": f"USB error: {e}"}


def usb_test_page() -> dict:
    if not TEST_PAGE_FILE.exists():
        raise FileNotFoundError(f"Missing {TEST_PAGE_FILE}")
    payload = TEST_PAGE_FILE.read_bytes()
    t0 = time.perf_counter()
    with _USB_LOCK:
        with UsbSession() as usb:
            usb.write(payload, timeout_ms=8000)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    record_event("success", "Test page sent over USB", f"{len(payload)} bytes in {elapsed_ms} ms")
    return {"ok": True, "usb_present": True, "bytes": len(payload), "elapsed_ms": elapsed_ms}


# ---------------------------------------------------------------------------
# Status collection
# ---------------------------------------------------------------------------

_config: dict = {}
_status_lock = threading.Lock()
_status_cache = {"ts": 0.0, "data": None}


def build_status(force: bool = False) -> dict:
    global _status_cache
    now = time.time()
    with _status_lock:
        if not force and _status_cache["data"] and now - _status_cache["ts"] < 1.2:
            return _status_cache["data"]

    ip = _config["printer_ip"]
    community = _config["community"]
    snmp_timeout = _config["snmp_timeout"]
    ipp_timeout = _config["ipp_timeout"]

    snmp_oids = [
        SYS_DESCR, SYS_UPTIME, SYS_CONTACT, SYS_NAME, SYS_LOCATION,
        HR_PRINTER_STATUS, PAGE_COUNT, MIB_MODEL, MIB_SERIAL,
        TONER_VENDOR, TONER_MODEL, TONER_SERIAL,
    ]
    for i in range(1, SUPPLY_COUNT + 1):
        snmp_oids += [
            f"1.3.6.1.2.1.43.11.1.1.6.1.{i}",  # description
            f"1.3.6.1.2.1.43.11.1.1.8.1.{i}",  # max capacity
            f"1.3.6.1.2.1.43.11.1.1.9.1.{i}",  # current level
        ]

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        f_snmp = pool.submit(snmp_get_many, ip, snmp_oids, community, snmp_timeout)
        f_ipp = pool.submit(ipp_get_attributes, ip, ipp_timeout)
        f_ping = pool.submit(_ping_latency, ip)
        try:
            snmp = f_snmp.result(timeout=snmp_timeout + 1.0)
            snmp_error = None
        except Exception as e:
            snmp = {}
            snmp_error = str(e) or e.__class__.__name__
        try:
            ipp = f_ipp.result(timeout=ipp_timeout + 1.0)
            ipp_error = None
        except Exception as e:
            ipp = {}
            ipp_error = str(e) or e.__class__.__name__
        try:
            latency = f_ping.result(timeout=2.0)
        except Exception:
            latency = None

    descr = snmp.get(SYS_DESCR) if isinstance(snmp.get(SYS_DESCR), str) else ""
    parsed = _parse_sys_descr(descr)

    online = (snmp_error is None and bool(snmp)) or (ipp_error is None and bool(ipp))
    model = _first(ipp, "printer-make-and-model") or parsed.get("model") or "Samsung ML-2160 Series"
    serial = parsed.get("serial") or snmp.get(MIB_SERIAL) or _first(ipp, "printer-info") or ""
    if isinstance(serial, str) and serial.startswith("Samsung "):
        serial = parsed.get("serial") or serial

    sys_name = snmp.get(SYS_NAME) if isinstance(snmp.get(SYS_NAME), str) else ""
    mac = _get_mac(ip)

    snmp_state = snmp.get(HR_PRINTER_STATUS)
    ipp_state = _first(ipp, "printer-state")
    state_text = _ipp_state_text(ipp_state) if ipp_state is not None else _snmp_status_text(snmp_state)
    state_message = _first(ipp, "printer-state-message") or ("Printer ready" if online else "Offline")
    reasons = ipp.get("printer-state-reasons") or []

    page_count = snmp.get(PAGE_COUNT)
    if not isinstance(page_count, int):
        page_count = None
    queued_jobs = _first(ipp, "queued-job-count")
    if not isinstance(queued_jobs, int):
        queued_jobs = None
    uptime = _format_uptime(snmp.get(SYS_UPTIME))

    supplies = []
    for i in range(1, SUPPLY_COUNT + 1):
        name = snmp.get(f"1.3.6.1.2.1.43.11.1.1.6.1.{i}")
        if not isinstance(name, str) or not name:
            continue
        level = snmp.get(f"1.3.6.1.2.1.43.11.1.1.9.1.{i}")
        maximum = snmp.get(f"1.3.6.1.2.1.43.11.1.1.8.1.{i}")
        percent = None
        if isinstance(level, int) and isinstance(maximum, int) and maximum > 0 and level >= 0:
            percent = max(0.0, min(100.0, level * 100.0 / maximum))
        is_toner = "toner" in name.lower()
        item = {
            "name": re.sub(r"\s*S/N\s*:.*$", "", name).strip(),
            "level": level if isinstance(level, int) else None,
            "max": maximum if isinstance(maximum, int) else None,
            "percent": round(percent, 1) if percent is not None else None,
            "is_toner": is_toner,
        }
        if is_toner:
            for field, oid in (("model", TONER_MODEL), ("vendor", TONER_VENDOR), ("serial", TONER_SERIAL)):
                val = snmp.get(oid)
                item[field] = val.strip() if isinstance(val, str) and val.strip() else None
        supplies.append(item)

    toner = next((s for s in supplies if s["is_toner"]), None)
    other_supplies = [s for s in supplies if not s["is_toner"]]

    printer_name = snmp.get(MIB_MODEL) if isinstance(snmp.get(MIB_MODEL), str) else ""
    formats = ipp.get("document-format-supported") or []
    more_info = _first(ipp, "printer-more-info") or f"http://{ip}/"
    ipp_uris = ipp.get("printer-uri-supported") or [f"ipp://{ip}/ipp/printer"]

    data = {
        "ok": online,
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "printer": {
            "ip": ip,
            "model": model,
            "hostname": sys_name or printer_name or "",
            "serial": parsed.get("serial") or (serial if isinstance(serial, str) else ""),
            "firmware": parsed.get("firmware"),
            "firmware_date": parsed.get("firmware_date"),
            "engine": parsed.get("engine"),
            "engine_date": parsed.get("engine_date"),
            "nic": parsed.get("nic"),
            "nic_model": parsed.get("nic_model"),
            "sys_descr": descr,
            "mac": mac,
            "state": ipp_state if ipp_state is not None else snmp_state,
            "state_text": state_text,
            "state_message": state_message,
            "state_reasons": [r for r in reasons if r not in ("none", "")],
            "queued_jobs": queued_jobs,
            "page_count": page_count,
            "uptime": uptime,
            "latency_ms": latency,
            "formats": formats[:8],
            "snmp_error": snmp_error,
            "ipp_error": ipp_error,
        },
        "supplies": supplies,
        "toner": toner,
        "other_supplies": other_supplies,
        "network": {
            "ip": ip,
            "mdns": f"{sys_name.lower()}.local" if sys_name else None,
            "ipp_uri": ipp_uris[0] if ipp_uris else f"ipp://{ip}/ipp/printer",
            "raw_uri": f"socket://{ip}:9100",
            "sync_thru": f"http://{ip}/sws/index.html",
            "more_info": more_info,
            "ports": {"http": 80, "ipp": 631, "raw": 9100},
        },
        "events": list(_events[-20:])[::-1],
    }

    _update_event_snapshot(data)

    with _status_lock:
        _status_cache = {"ts": time.time(), "data": data}
    return data


def _update_event_snapshot(data: dict):
    global _last_snapshot
    p = data["printer"]
    toner = data["toner"]
    snapshot = {
        "online": data["ok"],
        "state": p.get("state_text"),
        "page_count": p.get("page_count"),
        "toner_pct": round(toner["percent"]) if toner and toner.get("percent") is not None else None,
    }
    with _events_lock:
        prev = dict(_last_snapshot)
        _last_snapshot = snapshot
    if not prev:
        if data["ok"]:
            record_event("info", "Panel connected to printer", f"{p['model']} · {data['network']['ip']}")
        else:
            record_event("error", "Could not reach the printer", p.get("snmp_error") or p.get("ipp_error") or "")
        return
    if prev.get("online") != snapshot["online"]:
        if snapshot["online"]:
            record_event("success", "Printer online", f"{data['network']['ip']}")
        else:
            record_event("error", "Printer offline", "Not responding over SNMP/IPP")
    if prev.get("state") != snapshot["state"] and snapshot["state"]:
        record_event("info", f"State: {snapshot['state']}", p.get("state_message") or "")
    if (prev.get("page_count") is not None and snapshot["page_count"] is not None
            and prev["page_count"] != snapshot["page_count"]):
        diff = snapshot["page_count"] - prev["page_count"]
        record_event("info", "Page count updated", f"{prev['page_count']} → {snapshot['page_count']} (+{diff})")
    tp, pct = prev.get("toner_pct"), snapshot.get("toner_pct")
    if tp is not None and pct is not None and tp != pct:
        level = "warning" if pct <= 20 else "info"
        record_event(level, f"Toner: {pct}%", f"Before {tp}%")


def do_test_print() -> dict:
    ip = _config["printer_ip"]
    if not TEST_PAGE_FILE.exists():
        raise FileNotFoundError(f"Missing {TEST_PAGE_FILE}")
    payload = TEST_PAGE_FILE.read_bytes()
    t0 = time.perf_counter()
    with socket.create_connection((ip, 9100), timeout=4.0) as sock:
        sock.settimeout(4.0)
        sock.sendall(payload)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    record_event("success", "Test page sent", f"{len(payload)} bytes to {ip}:9100 in {elapsed_ms} ms")
    return {"ok": True, "bytes": len(payload), "elapsed_ms": elapsed_ms, "ip": ip}


# ---------------------------------------------------------------------------
# Servidor HTTP
# ---------------------------------------------------------------------------

class PanelHandler(BaseHTTPRequestHandler):
    server_version = "ML2165WPanel/1.0"

    def log_message(self, fmt, *args):
        sys.stdout.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), fmt % args))
        sys.stdout.flush()

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def _static(self, rel_path: str):
        rel_path = rel_path.lstrip("/")
        path = (STATIC_DIR / rel_path).resolve()
        if STATIC_DIR.resolve() not in path.parents and path != STATIC_DIR.resolve():
            self._send(403, b"Forbidden", "text/plain; charset=utf-8")
            return
        if not path.is_file():
            self._send(404, b"Not found", "text/plain; charset=utf-8")
            return
        data = path.read_bytes()
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send(200, data, ctype)

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._static("index.html")
            return
        if path.startswith("/static/"):
            self._static(path[len("/static/"):])
            return
        if path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        if path == "/api/status":
            try:
                data = build_status(force=True)
                self._json(data)
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 500)
            return
        if path == "/api/wifi/status":
            self._json(usb_wifi_status())
            return
        if path == "/api/health":
            self._json({"ok": True, "service": "ml2165w-panel", "time": time.time()})
            return
        self._send(404, b"Not found", "text/plain; charset=utf-8")

    def do_POST(self):
        path = urlparse(self.path).path
        cl = int(self.headers.get("Content-Length") or 0)
        raw_body = b""
        if cl:
            try:
                raw_body = self.rfile.read(min(cl, 65536))
            except Exception:
                raw_body = b""
        if path == "/api/test-page":
            try:
                result = do_test_print()
                self._json(result)
            except Exception as e:
                record_event("error", "Failed to send test page", str(e))
                self._json({"ok": False, "error": str(e)}, 502)
            return
        if path == "/api/usb/test-page":
            try:
                result = usb_test_page()
                self._json(result)
            except Exception as e:
                record_event("error", "Failed to send test page over USB", str(e))
                self._json({"ok": False, "usb_present": True, "error": str(e)})
            return
        if path == "/api/wifi/scan":
            self._json(usb_wifi_scan())
            return
        if path in ("/api/wifi/configure", "/api/wifi/wps"):
            try:
                params = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                if not isinstance(params, dict):
                    raise ValueError("Expected a JSON object")
            except Exception as e:
                self._json({"ok": False, "error": f"Invalid JSON: {e}"}, 400)
                return
            if path == "/api/wifi/configure":
                self._json(usb_wifi_configure(params))
            else:
                self._json(usb_wps(str(params.get("action") or "start")))
            return
        self._json({"ok": False, "error": "Route not found"}, 404)


def _local_ipv4() -> str | None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(1.0)
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


def discover_printer_ip(timeout: float = 0.35) -> str | None:
    """Find a Samsung printer on the current /24 LAN via 9100/631 + SNMP."""
    local_ip = _local_ipv4()
    if not local_ip or local_ip.startswith("127."):
        return None
    prefix = local_ip.rsplit(".", 1)[0]

    def probe(last_octet: int):
        host = f"{prefix}.{last_octet}"
        reachable = False
        for port in (9100, 631):
            try:
                with socket.create_connection((host, port), timeout=timeout):
                    reachable = True
                    break
            except OSError:
                pass
        if not reachable:
            return None
        try:
            values = snmp_get_many(host, [SYS_DESCR], "public", 0.7)
            descr = values.get(SYS_DESCR)
            if isinstance(descr, str) and ("samsung" in descr.lower() or "ml-2160" in descr.lower()):
                return host
        except Exception:
            pass
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as pool:
        futures = [pool.submit(probe, i) for i in range(1, 255)]
        try:
            for fut in concurrent.futures.as_completed(futures, timeout=8.0):
                try:
                    found = fut.result()
                except Exception:
                    found = None
                if found:
                    for f in futures:
                        f.cancel()
                    return found
        except concurrent.futures.TimeoutError:
            pass
    return None


def load_config(args) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    cfg_file = BASE_DIR / "config.json"
    if cfg_file.exists():
        try:
            cfg.update(json.loads(cfg_file.read_text("utf-8")))
        except Exception as e:
            print(f"Warning: invalid config.json: {e}")
    env_map = {
        "PRINTER_IP": "printer_ip",
        "PANEL_PORT": "port",
        "PANEL_BIND": "bind",
        "SNMP_COMMUNITY": "community",
    }
    for env, key in env_map.items():
        if os.environ.get(env):
            val = os.environ[env]
            if key == "port":
                val = int(val)
            cfg[key] = val
    if args.ip:
        cfg["printer_ip"] = args.ip
    if args.port:
        cfg["port"] = args.port
    if args.host:
        cfg["bind"] = args.host
    return cfg


def main():
    parser = argparse.ArgumentParser(description="Web panel for Samsung ML-2165W / ML-2160 Series")
    parser.add_argument("--ip", default=None, help="Printer IP address")
    parser.add_argument("--port", type=int, default=None, help="Panel HTTP port (default 8088)")
    parser.add_argument("--host", default=None, help="Listen interface (default 0.0.0.0)")
    parser.add_argument("--discover", action="store_true", help="Discover the printer on the LAN and exit")
    args = parser.parse_args()

    if args.discover:
        found = discover_printer_ip()
        if found:
            print(found)
            return 0
        print("No Samsung printer was found on the local network.", file=sys.stderr)
        return 1

    global _config
    _config = load_config(args)
    if not _config.get("printer_ip"):
        found = discover_printer_ip()
        if found:
            _config["printer_ip"] = found
            print(f"Printer auto-discovered: {found}")
        else:
            parser.error("Specify the printer IP with --ip, config.json (printer_ip) or the PRINTER_IP environment variable; or use --discover")
    DATA_DIR.mkdir(exist_ok=True)
    _load_events()
    record_event("info", "Panel started", f"Printer {_config['printer_ip']} · port {_config['port']}")

    class ReusableThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = ReusableThreadingHTTPServer((_config["bind"], int(_config["port"])), PanelHandler)
    print(f"Printer panel at http://127.0.0.1:{_config['port']}  (LAN: http://<this-Mac-IP>:{_config['port']})")
    print(f"Configured printer: {_config['printer_ip']}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nCerrando panel...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
