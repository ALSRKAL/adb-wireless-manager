#!/usr/bin/env python3
"""ADB Wireless Manager - cross-platform system tray app (Windows/Linux/macOS).

Repo: https://github.com/ALSRKAL/adb-wireless-manager
"""
import io
import json
import os
import re
import secrets
import shutil
import socket
import string
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
from datetime import datetime

from PyQt5.QtCore import QRect, Qt, pyqtSignal
from PyQt5.QtGui import (QColor, QCursor, QFont, QIcon, QIntValidator,
                         QPainter, QPen, QPixmap)
from PyQt5.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog,
                             QFileDialog, QFormLayout, QHBoxLayout,
                             QInputDialog, QLabel, QLineEdit,
                             QMenu, QMessageBox, QProgressBar, QPushButton,
                             QSpinBox, QSystemTrayIcon, QTabWidget,
                             QVBoxLayout, QWidget)

__version__ = "15.3.2"
APP_NAME = "ADB Wireless Manager"
REPO = "ALSRKAL/adb-wireless-manager"
REPO_URL = f"https://github.com/{REPO}"

IS_WINDOWS = os.name == "nt"
IS_MACOS = sys.platform == "darwin"

C_GREEN = "#2ecc71"
C_YELLOW = "#f1c40f"
C_RED = "#e74c3c"
C_GRAY = "#95a5a6"

POLL_MS_DEFAULT = 8
RECORD_SECONDS = 30
SINGLE_INSTANCE_PORT = 48765


def data_dir():
    if IS_WINDOWS:
        base = os.environ.get("APPDATA", os.path.expanduser("~"))
        return os.path.join(base, "adbconnect")
    if IS_MACOS:
        return os.path.expanduser("~/Library/Application Support/adbconnect")
    base = os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))
    return os.path.join(base, "adbconnect")


def config_dir():
    if IS_WINDOWS:
        base = os.environ.get("APPDATA", os.path.expanduser("~"))
        return os.path.join(base, "adbconnect")
    if IS_MACOS:
        return os.path.expanduser("~/Library/Application Support/adbconnect")
    base = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
    return os.path.join(base, "adbconnect")


CACHE_FILE = os.path.join(data_dir(), "devices.tsv")
SUSPENDED_FILE = os.path.join(data_dir(), "suspended.tsv")
SETTINGS_FILE = os.path.join(config_dir(), "settings.json")


def log_file():
    if IS_WINDOWS:
        return os.path.join(
            tempfile.gettempdir(), "adbconnect.log")
    return "/tmp/adbconnect.log"


LOG_FILE = log_file()


def official_tools_dir():
    if IS_WINDOWS:
        base = os.environ.get("LOCALAPPDATA", os.path.expanduser("~/AppData/Local"))
        return os.path.join(base, "AWM", "platform-tools")
    return os.path.expanduser("~/.local/share/awm/platform-tools")


def ensure_official_adb_path():
    """Shadow a mDNS-less distro adb with Google's official platform-tools."""
    d = official_tools_dir()
    if os.path.isdir(os.path.join(d, "platform-tools")):
        d = os.path.join(d, "platform-tools")
    if os.path.isfile(os.path.join(d, "adb" if not IS_WINDOWS else "adb.exe")):
        if os.path.abspath(d) not in os.environ.get("PATH", ""):
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
        return True
    return False


ensure_official_adb_path()

DEFAULT_SETTINGS = {
    "lang": "ar",
    "poll_interval_sec": POLL_MS_DEFAULT,
    "watch_interval_sec": 20,
    "start_port": 5555,
    "max_retries": 3,
    "connect_timeout_sec": 10,
    "auto_scrcpy": True,
    "scrcpy_args": "",
    "low_latency": True,
    "hid_mode": False,
    "transport": "auto",          # video link: auto (USB first) | usb | wifi
    "failover": True,             # CLI: USB video moves to Wi-Fi on unplug
    "desktop_size": "1920x1080",  # virtual display (scrcpy 3.0+)
    "desktop_dpi": 160,
    "dex_profile": True,          # DeX-style right click / app hand-back
    "capture_device": "auto",     # HDMI capture card for full DeX (Linux)
    "capture_size": "1920x1080",
    "capture_fps": 60,
    "auto_reconnect": True,       # heal dropped links without asking
    "check_updates": True,
    "show_dropzone": False,
    "dropzone_geometry": None,
    "aliases": {},
}


class Settings:
    def __init__(self, path=SETTINGS_FILE):
        self.path = path
        self.data = dict(DEFAULT_SETTINGS)
        self.load()

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                self.data.update(loaded)
        except (OSError, ValueError):
            pass

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def get(self, key):
        return self.data.get(key, DEFAULT_SETTINGS.get(key))

    def set(self, key, value):
        self.data[key] = value


S = Settings()


def tr(ar, en):
    return en if S.get("lang") == "en" else ar


def apply_layout_direction():
    """Arabic is a right-to-left language: mirror every dialog and menu.

    Qt inherits the application direction when a widget is created, and
    updates the existing ones when it changes, so this is called once at
    startup and again whenever the language setting changes.
    """
    app = QApplication.instance()
    if app is not None:
        app.setLayoutDirection(
            Qt.RightToLeft if S.get("lang") == "ar" else Qt.LeftToRight)


# ---------------------------------------------------------------------------
# Device identity - one normalisation rule for the whole app.
# A phone answers to several names at once (USB serial, cached ip:5555, a
# fresh mDNS ip:41234). Every comparison goes through these helpers so the
# same phone is never counted twice.
# ---------------------------------------------------------------------------
def norm_serial(value):
    """Canonical form of a hardware serial used as the identity key."""
    return (value or "").strip().upper()


def is_network_target(value):
    """True when the adb transport name is a wireless one, not a USB serial."""
    value = value or ""
    return ":" in value or value.startswith("adb-")


def split_target(target):
    """'192.168.1.5:41234' -> ('192.168.1.5', '41234'); USB serial -> (s, '')."""
    host, sep, port = (target or "").rpartition(":")
    return (host, port) if sep else ((target or ""), "")


def target_host(target):
    return split_target(target)[0]


_tray_ref = None


def sh(cmd, timeout=10):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.stdout or ""
    except Exception:
        return ""


def notify(title, body=""):
    if not IS_WINDOWS and not IS_MACOS and shutil.which("notify-send"):
        try:
            subprocess.Popen(
                ["notify-send", "-a", APP_NAME, "-i", "phone", title, body],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return
        except Exception:
            pass
    if _tray_ref is not None:
        _tray_ref.showMessage(title, body, QSystemTrayIcon.Information, 6000)


_notify_actions_ok = None


def notify_supports_actions():
    global _notify_actions_ok
    if _notify_actions_ok is None:
        out = sh(["notify-send", "--help"], 5)
        _notify_actions_ok = "--action" in out or "-A" in out
    return _notify_actions_ok


def actionable_notify(title, body, actions):
    """Blocking; returns chosen action key or None. Call from a worker thread."""
    if not IS_WINDOWS and not IS_MACOS and notify_supports_actions():
        args = ["notify-send", "-a", "ADB Wireless", "-i", "phone", title, body]
        for key, label in actions.items():
            args += ["-A", f"{key}={label}"]
        try:
            r = subprocess.run(args, capture_output=True, text=True, timeout=120)
            out = (r.stdout or "").strip()
            if out in actions:
                return out
        except Exception:
            return None
    else:
        notify(title, body)
    return None


# A transport name can contain spaces: adb names a re-advertised mDNS service
# "adb-SERIAL-xyz (2)._adb-tls-connect._tcp". Splitting a row on blanks cut
# that into a name and a bogus state, and the same phone showed up again as
# an offline device. The state is a known word, so everything before it is
# the name.
ADB_STATES = ("device", "offline", "unauthorized", "bootloader", "recovery",
              "sideload", "rescue", "authorizing", "connecting", "host",
              "unknown", "no permissions")
_ADB_ROW = re.compile(r"^(?P<serial>\S.*?)\s+(?P<state>"
                      + "|".join(re.escape(s) for s in ADB_STATES)
                      + r")(?=\s|$)(?P<rest>.*)$")


def parse_adb_row(line):
    """(serial, state, extra tokens) of one `adb devices [-l]` row, or None."""
    m = _ADB_ROW.match(line.rstrip())
    if not m or line.startswith("List of devices"):
        return None
    return m.group("serial"), m.group("state"), m.group("rest").split()


def list_devices():
    out = sh(["adb", "devices", "-l"])
    devs = []
    for line in out.splitlines()[1:]:
        row = parse_adb_row(line)
        if row is None:
            continue
        serial, state, extra = row
        model = serial
        for p in extra:
            if p.startswith("model:"):
                model = p[6:].replace("_", " ")
        devs.append({
            "serial": serial,
            "state": state,
            "model": model,
            "usb": ":" not in serial and not serial.startswith("adb-"),
        })
    return devs


def cached_entries():
    """Saved devices as (serial, target, label). Last row per serial wins.

    Older builds wrote the same phone twice when its serial casing or its
    wireless port changed, so collapsing on the normalised serial here also
    repairs caches written by those builds.
    """
    rows = {}
    order = []
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            for line in f:
                c = line.rstrip("\n").split("\t")
                if len(c) < 4:
                    continue
                serial = norm_serial(c[0])
                key = serial or f"{c[1]}:{c[2]}"
                if key not in rows:
                    order.append(key)
                rows[key] = (serial, f"{c[1]}:{c[2]}",
                             c[3].replace("_", " "))
    except OSError:
        pass
    return [rows[k] for k in order]


def cached_targets():
    return [(t, lbl) for _, t, lbl in cached_entries()]


def suspended_serials():
    out = []
    try:
        with open(SUSPENDED_FILE, encoding="utf-8") as f:
            for line in f:
                s = line.split("\t")[0].strip()
                if s:
                    out.append(s)
    except OSError:
        pass
    return out


def suspend_add(serial):
    if not serial:
        return
    try:
        os.makedirs(os.path.dirname(SUSPENDED_FILE), exist_ok=True)
        keep = [l for l in suspended_lines()
                if l.split("\t")[0].strip().upper() != serial.upper()]
        keep.append(f"{serial}\t{int(time.time())}\n")
        with open(SUSPENDED_FILE, "w", encoding="utf-8") as f:
            f.writelines(keep)
    except OSError:
        pass


def suspend_del(serial):
    if not serial:
        return
    try:
        keep = [l for l in suspended_lines()
                if l.split("\t")[0].strip().upper() != serial.upper()]
        with open(SUSPENDED_FILE, "w", encoding="utf-8") as f:
            f.writelines(keep)
    except OSError:
        pass


def suspended_lines():
    try:
        with open(SUSPENDED_FILE, encoding="utf-8") as f:
            return [l for l in f.readlines() if l.strip()]
    except OSError:
        return []


AVAHI_TYPES = ("_adb-tls-connect._tcp", "_adb-tls-pairing._tcp")


def avahi_unescape(name):
    """avahi-browse -p writes `\\032` (decimal) for a space, `\\.` for a dot."""
    return re.sub(r"\\(\d{3}|.)",
                  lambda m: (chr(int(m.group(1))) if m.group(1).isdigit()
                             else m.group(1)), name)


def avahi_to_adb_rows(out):
    """`avahi-browse -rpt` lines -> the rows `adb mdns services` prints.

    Only resolved (`=`) IPv4 records: an IPv6 link-local address needs a
    scope id that adb does not accept.
    """
    rows, seen = [], set()
    for line in out.splitlines():
        f = line.split(";")
        if len(f) < 9 or f[0] != "=":
            continue
        name, stype, addr, port = avahi_unescape(f[3]), f[4], f[7], f[8]
        if ":" in addr or not port.isdigit():
            continue
        row = f"{name}.{stype}\t{addr}:{port}"
        if row not in seen:
            seen.add(row)
            rows.append(row)
    return "\n".join(rows) + ("\n" if rows else "")


def avahi_mdns_services(types=AVAHI_TYPES, timeout=6):
    if IS_WINDOWS or IS_MACOS or not shutil.which("avahi-browse"):
        return ""
    return avahi_to_adb_rows("".join(
        sh(["avahi-browse", "-rptk", t], timeout) for t in types))


def mdns_services(timeout=10, types=AVAHI_TYPES):
    """What `adb mdns services` would print if adb's mDNS worked.

    Debian's adb is built with the Bonjour backend, which needs an mdnsd
    that nothing installs, so it lists nothing at all: the phone scanned the
    QR code and sat on "Pairing device..." forever. avahi already sees every
    advert on the network, so when adb finds none, ask avahi.
    """
    out = sh(["adb", "mdns", "services"], timeout)
    if "_adb-tls-" in out or "_adb._tcp" in out:
        return out
    return avahi_mdns_services(types) or out


def mdns_entries():
    out = mdns_services(10, ("_adb-tls-connect._tcp",))
    entries, seen = [], set()

    def add(serial, target):
        if target and target not in seen:
            seen.add(target)
            entries.append((serial.upper(), target))

    for line in out.splitlines():
        if "_adb-tls-connect" in line:
            m = re.search(
                r"adb-([A-Za-z0-9]+)-[A-Za-z0-9]+\._adb-tls-connect"
                r".*?(\S+:\d+)\s*$", line.strip())
            if m:
                add(m.group(1), m.group(2))
        elif "_adb._tcp" in line:
            m = re.search(r"adb-([A-Za-z0-9]+)", line)
            a = re.search(r"(\S+:\d+)\s*$", line.strip())
            if m and a:
                add(m.group(1), a.group(1))
    return entries


def mdns_pairing_targets():
    out = mdns_services(10, ("_adb-tls-pairing._tcp",))
    tg = []
    for line in out.splitlines():
        if "_adb-tls-pairing" not in line:
            continue
        m = re.search(r"(\S+:\d+)\s*$", line.strip())
        if m:
            tg.append(m.group(1))
    return sorted(set(tg))


def build_pairing_uri(name, password):
    return f"WIFI:T:ADB;S:{name};P:{password};;"


def gen_pair_creds():
    alphabet = string.ascii_uppercase + string.digits
    name = "awm-" + "".join(secrets.choice(string.digits)
                            for _ in range(6))
    pwd = "".join(secrets.choice(alphabet) for _ in range(6))
    return name, pwd


def find_pairing_service(out, name):
    """ip:port of the pairing advert named `name`, or None.

    adb prints `name._adb-tls-pairing._tcp<TAB>ip:port`; some builds put the
    service type in a column of its own (`name<TAB>_adb-tls-pairing._tcp`).
    """
    n = re.escape(name)
    for line in out.splitlines():
        m = re.match(
            rf"\s*{n}(?:\._adb-tls-pairing\._tcp|\s+_adb-tls-pairing\._tcp)"
            r"\.?\s+(\S+:\d+)\s*$", line)
        if m:
            return m.group(1)
    return None


def stale_pairing_name(out, name):
    """Another awm-* pairing advert than `name`, or None.

    Our codes are all named awm-...; a phone advertising one that is not the
    code on screen is still sitting on a code we showed earlier.
    """
    for line in out.splitlines():
        m = re.match(r"\s*(awm-[A-Za-z0-9]+)(?:\._adb-tls-pairing|\s+_adb-tls-"
                     r"pairing)", line)
        if m and m.group(1) != name:
            return m.group(1)
    return None


def find_connect_service_for_host(out, host):
    """The connect advert published by the phone at `host`, or None.

    mDNS lists every paired phone on the network. Picking the first
    `_adb-tls-connect` row connects whichever phone advertised first - the
    bug that paired one phone and connected another. The pairing window
    already told us the host, so only that host's advert is ours.
    """
    host = (host or "").strip()
    if not host:
        return None
    for line in out.splitlines():
        if "_adb-tls-connect" not in line:
            continue
        m = re.search(r"(\S+):(\d+)\s*$", line.strip())
        if m and m.group(1) == host:
            return f"{m.group(1)}:{m.group(2)}"
    return None


def mdns_target_for_serial(entries, serial):
    s = (serial or "").upper()
    for mserial, t in entries:
        if mserial.upper() == s:
            return t
    return None


def save_cache_entry(serial, target, label):
    """Upsert one row per device, keyed on the normalised serial.

    Also drops any other row pointing at the same address, so a phone whose
    wireless port changed replaces its old entry instead of adding one.
    """
    serial = norm_serial(serial)
    host, port = split_target(target)
    try:
        os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
        rows = []
        try:
            with open(CACHE_FILE, encoding="utf-8") as f:
                for line in f.readlines():
                    c = line.rstrip("\n").split("\t")
                    if len(c) < 4:
                        continue
                    if serial and norm_serial(c[0]) == serial:
                        continue
                    if host and c[1] == host:
                        continue
                    rows.append(line if line.endswith("\n") else line + "\n")
        except OSError:
            pass
        rows.append(f"{serial}\t{host}\t{port}\t{label}\t"
                    f"{int(time.time())}\n")
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            f.writelines(rows)
        return True
    except OSError:
        return False


def make_qr_pixmap(text, target_px=280, border=4):
    """Crisp QR as a QPixmap, or None when the qrcode lib is unavailable.

    Phone cameras fail on blurred modules, so the image is generated in
    memory (no temp PNG) and every module lands on an integer pixel grid:
    the matrix is loaded at one pixel per module, then scaled by a whole
    factor with FastTransformation (nearest neighbour). The quiet zone is
    the QR spec minimum of four modules.
    """
    try:
        import qrcode
    except ImportError:
        return None
    qr = qrcode.QRCode(border=border, box_size=1)
    qr.add_data(text)
    qr.make(fit=True)
    buf = io.BytesIO()
    try:
        qr.make_image(fill_color="black", back_color="white").save(buf, "PNG")
    except Exception:
        return None
    pm = QPixmap()
    if not pm.loadFromData(buf.getvalue(), "PNG"):
        return None
    n = max(1, pm.width())
    scale = max(1, int(target_px) // n)
    side = n * scale
    return pm.scaled(side, side, Qt.KeepAspectRatio, Qt.FastTransformation)


def get_wireless_debugging_enabled(serial):
    out = sh(["adb", "-s", serial, "shell",
              "settings", "get", "global", "adb_wifi_enabled"], 6).strip()
    return out == "1"


def evaluate_readiness(dev_state=None, wifi_dbg=None):
    """Pure: dev_state in {None,'device','unauthorized','offline'};
    wifi_dbg in {None,True,False}. Returns [(ok, ar, en)] where ok may
    be True/False/None(unknown -> guidance)."""
    items = []
    if dev_state is None:
        items.append((None,
                      "افتح خيارات المطوّر (اضغط على رقم البناء 7 مرات)",
                      "Enable Developer options (tap Build number 7 times)"))
    else:
        items.append((True,
                      "خيارات المطوّر مفعّلة",
                      "Developer options enabled"))

    if dev_state == "unauthorized":
        items.append((False,
                      "اقبل نافذة التخويل على شاشة الهاتف",
                      "Accept the authorization prompt on the phone"))
    elif dev_state == "device":
        items.append((True,
                      "USB debugging مفعّل ويعمل",
                      "USB debugging enabled and working"))
    elif dev_state == "offline":
        items.append((False,
                      "الجهاز offline - أعد توصيل الكابل",
                      "Device offline - reconnect the cable"))
    else:
        items.append((None,
                      "لتوصيل USB: فعّل USB debugging من خيارات المطوّر",
                      "For USB: enable USB debugging in Developer options"))

    if wifi_dbg is True:
        items.append((True,
                      "Wireless debugging مفعّل - تابع الاقتران",
                      "Wireless debugging is on - proceed to pairing"))
    elif wifi_dbg is False:
        items.append((False,
                      "فعّل Wireless debugging من خيارات المطوّر",
                      "Enable Wireless debugging in Developer options"))
    else:
        items.append((None,
                      "للاتصال اللاسلكي: فعّل Wireless debugging ثم الإقران برمز",
                      "For wireless: enable Wireless debugging then pair "
                      "with code"))
    return items


def _busy_from_ss(out, p):
    return bool(re.search(rf"[:.]{p}(\s|$)", out))


def _busy_from_netstat(out, p):
    if re.search(rf":{p}\s.*LISTENING", out):
        return True
    return bool(re.search(rf"[:.]{p}\s", out))


def port_busy(p):
    if IS_WINDOWS:
        return _busy_from_netstat(sh(["netstat", "-an"], 6), p)
    if IS_MACOS or not shutil.which("ss"):
        return _busy_from_netstat(sh(["netstat", "-an"], 6), p)
    return _busy_from_ss(sh(["ss", "-Htuln"], 5), p)


def next_free_port(start=None):
    p = start if start is not None else int(S.get("start_port") or 5555)
    while p < 5700 and port_busy(p):
        p += 1
    return p


def phone_ips(serial):
    out = sh(["adb", "-s", serial, "shell",
              "ip", "-o", "-4", "addr", "show", "scope", "global"], 8)
    wlan, other = [], []
    for line in out.splitlines():
        if any(x in line for x in ("rmnet", "ccmni", "tun")):
            continue
        m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)/", line)
        if not m:
            continue
        ip = m.group(1)
        if ip in wlan or ip in other:
            continue
        (wlan if "wlan" in line else other).append(ip)
    return wlan + other


# One round-trip per device instead of one per fact. Values are echoed with
# explicit keys so a missing field cannot shift the rest of the output.
DEVICE_PROBE_CMD = (
    "echo AWM_SERIAL=$(getprop ro.serialno); "
    "echo AWM_MODEL=$(getprop ro.product.model); "
    "echo AWM_SDK=$(getprop ro.build.version.sdk); "
    "echo AWM_WIFI=$(settings get global adb_wifi_enabled); "
    "echo AWM_BATTERY=$(dumpsys battery | sed -n 's/^  level: //p')"
)

EMPTY_PROBE = {"serial": "", "model": "", "sdk": None,
               "adb_wifi": None, "battery": None, "alive": False}


def parse_device_probe(text):
    """Pure parser for DEVICE_PROBE_CMD output.

    `alive` means the shell actually answered, which is the only honest
    proof that a transport listed as `device` can still run commands.
    """
    out = dict(EMPTY_PROBE)
    for line in (text or "").splitlines():
        key, sep, val = line.strip().partition("=")
        if not sep or not key.startswith("AWM_"):
            continue
        out["alive"] = True
        val = val.strip()
        if key == "AWM_SERIAL":
            out["serial"] = norm_serial(val)
        elif key == "AWM_MODEL":
            out["model"] = val.replace("_", " ")
        elif key == "AWM_SDK":
            out["sdk"] = int(val) if val.isdigit() else None
        elif key == "AWM_WIFI":
            out["adb_wifi"] = {"1": True, "0": False}.get(val)
        elif key == "AWM_BATTERY":
            out["battery"] = int(val) if val.isdigit() else None
    return out


def probe_device(target, timeout=8):
    """Ask a live transport who it is. Never raises."""
    return parse_device_probe(
        sh(["adb", "-s", target, "shell", DEVICE_PROBE_CMD], timeout))


def device_serial(target):
    """Hardware serial behind an adb transport, mDNS as the fallback."""
    serial = probe_device(target, 6)["serial"]
    if serial:
        return serial
    for mserial, t in mdns_entries():
        if t == target:
            return norm_serial(mserial)
    return ""


# ---------------------------------------------------------------------------
# Connection layer
#
# `adb tcpip <port>` and `adb usb` both restart adbd on the phone. On
# Android 11+ that restart tears down the Wireless-debugging session and
# leaves the developer-options toggle switched off, which is exactly what
# users hit after a failed reconnect. Both commands are therefore treated
# as a last resort, and never as part of routine healing.
# ---------------------------------------------------------------------------
WIRELESS_DEBUGGING_SDK = 30          # Android 11
MDNS_WAIT_SECONDS = 20
STRATEGY_MDNS = "mdns"
STRATEGY_ENABLE_WIFI = "enable_wifi"
STRATEGY_AWAIT_MDNS = "await_mdns"
STRATEGY_TCPIP = "tcpip"


def plan_connect_strategy(sdk, adb_wifi_enabled, mdns_target):
    """Pure: decide how to take a USB-attached phone wireless.

    Returns (strategy, target):
      mdns         already advertising - just connect, touch nothing
      enable_wifi  Android 11+ - switch Wireless debugging on, then wait
      await_mdns   Android 11+ toggle already on - wait for the advert
      tcpip        legacy fallback - restarts adbd, drops the toggle
    """
    modern = sdk is not None and sdk >= WIRELESS_DEBUGGING_SDK
    if mdns_target:
        return STRATEGY_MDNS, mdns_target
    if not modern:
        return STRATEGY_TCPIP, ""
    if adb_wifi_enabled is True:
        return STRATEGY_AWAIT_MDNS, ""
    return STRATEGY_ENABLE_WIFI, ""


HARD_CONNECT_FAILURES = ("refused", "no route to host",
                         "network is unreachable", "host is unreachable",
                         "name or service not known", "unknown host")


def is_hard_connect_failure(output):
    """True when retrying the same address cannot help.

    A refused connection means nothing is listening on that port right now,
    usually a stale mDNS advert or a wireless-debugging toggle that went off.
    Retrying it three times only makes the tool feel slow; moving on to the
    next candidate address is what actually recovers the link.
    """
    out = (output or "").lower()
    return any(sig in out for sig in HARD_CONNECT_FAILURES)


def friendly_connect_error(output):
    """Turn raw `adb connect` output into a reason worth showing a user."""
    out = (output or "").lower()
    if "connected to" in out:
        return ""
    if not out.strip():
        # adb was killed by our timeout before it printed anything, which is
        # what an unroutable address looks like from here
        return tr("لا استجابة خلال المهلة - العنوان غير قابل للوصول",
                  "no answer within the timeout - the address is unreachable")
    if "refused" in out:
        return tr("الهاتف رفض الاتصال - التصحيح اللاسلكي مغلق أو المنفذ تغيّر",
                  "connection refused - wireless debugging is off or the "
                  "port changed")
    if "no route to host" in out or "network is unreachable" in out:
        return tr("لا يوجد مسار للهاتف - تأكد أنكما على نفس الشبكة",
                  "no route to the phone - check you are on the same network")
    if "timed out" in out or "timeout" in out:
        return tr("انتهت المهلة - الهاتف نائم أو الشبكة بطيئة",
                  "timed out - the phone is asleep or the network is slow")
    if "failed to authenticate" in out or "unauthorized" in out:
        return tr("التخويل مرفوض - أعد الاقتران",
                  "not authorised - pair again")
    if "cannot connect" in out or "failed to connect" in out:
        return tr("تعذّر الوصول إلى العنوان",
                  "the address could not be reached")
    line = next((l.strip() for l in (output or "").splitlines() if l.strip()),
                "")
    return line or tr("سبب غير معروف", "unknown reason")


def friendly_pair_error(output):
    """One-line reason from `adb pair` output (never empty)."""
    for line in (output or "").splitlines():
        line = line.strip()
        if line and "success" not in line.lower():
            return line
    return tr("سبب غير معروف", "unknown reason")


def target_state(target, devices=None):
    """adb's own opinion about one transport, or None when it is unknown."""
    for d in (devices if devices is not None else list_devices()):
        if d["serial"] == target:
            return d["state"]
    return None


def heal_offline_transport(target):
    """Clear a half-open transport without restarting adbd on the phone.

    `adb reconnect offline` is adb's own remedy for stuck transports and
    costs the phone nothing, unlike `adb usb` / `adb tcpip`.
    """
    sh(["adb", "disconnect", target], 6)
    sh(["adb", "reconnect", "offline"], 8)


def enable_wireless_debugging(serial):
    """Try to switch Wireless debugging on over an existing transport.

    Best effort, and the result is read back rather than assumed. `settings
    put` exits 0 even when the framework discards the write, and several
    vendors (Samsung among them) do exactly that: the toggle is meant to be
    user-controlled, and Android offers no sanctioned adb command for it. So
    callers must handle False and tell the user to flip it themselves.
    """
    sh(["adb", "-s", serial, "shell", "settings", "put", "global",
        "adb_wifi_enabled", "1"], 8)
    time.sleep(2)
    return probe_device(serial, 8)["adb_wifi"] is True


def wait_for_mdns_target(serial, deadline_sec=MDNS_WAIT_SECONDS):
    """Poll mDNS for this phone's wireless-debugging advert."""
    want = norm_serial(serial)
    deadline = time.time() + deadline_sec
    while True:
        entries = mdns_entries()
        hit = mdns_target_for_serial(entries, want) if want else None
        if hit:
            return hit
        if time.time() >= deadline:
            return ""
        time.sleep(2)


def connect_candidates(serial, target, mdns, classic_port=5555):
    """Pure: addresses to try for one device, best first.

    A fresh mDNS advert beats a saved port, because Android rotates the
    wireless-debugging port on every reboot and Wi-Fi toggle.

    An advert also outlives the service it describes, so a refused advert does
    not mean the phone is gone: a device taken wireless through the legacy path
    still listens on the fixed port. Every host we know of therefore gets the
    fixed port tried too, before giving up on the device.
    """
    serial = norm_serial(serial)
    fresh = mdns_target_for_serial(mdns, serial) if serial else None
    out = []
    for t in (fresh, target):
        if t and t not in out:
            out.append(t)
    for host in [target_host(t) for t in list(out)]:
        legacy = f"{host}:{classic_port}"
        if host and legacy not in out:
            out.append(legacy)
    return out


def connect_and_verify(target, expect_serial="", attempts=None):
    """Connect, then prove the link with a real command round-trip.

    Returns (ok, serial, reason). The identity check is what stops the
    tool from silently adopting a different phone that picked up the same
    DHCP address.
    """
    tries = attempts or max(1, int(S.get("max_retries") or 3))
    timeout = max(4, int(S.get("connect_timeout_sec") or 10))
    want = norm_serial(expect_serial)
    reason = tr("لم تبدأ أي محاولة", "no attempt was made")
    for attempt in range(1, tries + 1):
        out = sh(["adb", "connect", target], timeout)
        time.sleep(1)
        state = target_state(target)
        if state == "device":
            probe = probe_device(target)
            if not probe["alive"]:
                reason = tr("الاتصال قائم لكن الجهاز لا يستجيب للأوامر",
                            "linked but the device answers no commands")
                heal_offline_transport(target)
            elif want and not probe["serial"]:
                # fail closed: an unreadable serial must not pass as a
                # match, or a healed link could adopt a stranger
                sh(["adb", "disconnect", target], 6)
                return False, "", tr(
                    f"تعذّر التحقق من هوية {target} - تم إلغاء الاتصال",
                    f"could not verify the identity of {target} - "
                    f"connection dropped")
            elif want and probe["serial"] != want:
                sh(["adb", "disconnect", target], 6)
                return False, probe["serial"], tr(
                    f"العنوان {target} يخص جهازًا آخر ({probe['serial']})",
                    f"{target} belongs to a different device "
                    f"({probe['serial']})")
            else:
                return True, probe["serial"], ""
        elif state == "offline":
            reason = tr("الاتصال معلّق في حالة offline",
                        "the transport is stuck offline")
            heal_offline_transport(target)
        else:
            reason = friendly_connect_error(out)
            if is_hard_connect_failure(out):
                return False, "", reason      # try the next address instead
        if attempt < tries:
            time.sleep(min(3, attempt))
    return False, "", reason


def scrcpy_running(target):
    if IS_WINDOWS:
        out = sh(["powershell", "-NoProfile", "-Command",
                  "Get-CimInstance Win32_Process -Filter "
                  "\"Name='scrcpy.exe'\" | Select-Object -ExpandProperty "
                  "CommandLine"], 8)
        return f"-s {target}" in out
    out = sh(["pgrep", "-af", "scrcpy"], 5)
    return f"-s {target}" in out


# --- Low-latency mirror profile --------------------------------------------
# scrcpy decodes video in software, so a 120 Hz phone feed can starve a
# laptop CPU: the renderer falls behind, frames pile up in the buffers and
# the picture drifts visibly behind the phone - the classic "the game moves
# on the phone, the mirror arrives later". The flags below keep the pipeline
# ahead instead: capture at 60 fps (half the frames to encode/decode), a bitrate
# with headroom so the phone encoder never skips frames on fast motion, and a
# short audio buffer because video playback is clocked to audio. Every value
# steps aside for a flag the user set themselves.
MIRROR_FPS_CAP = "60"
MIRROR_AUDIO_BUFFER_MS = "20"
MIRROR_BITRATE_USB = "24M"
MIRROR_BITRATE_WIFI = "12M"
_LOW_LATENCY_ALIASES = {"-b": "--video-bit-rate"}
_scrcpy_ver = {}


def scrcpy_version():
    """(major, minor) of the installed scrcpy, or None when it cannot tell."""
    if "value" not in _scrcpy_ver:
        m = re.search(r"scrcpy\s+(\d+)\.(\d+)", sh(["scrcpy", "--version"], 5))
        _scrcpy_ver["value"] = (int(m.group(1)), int(m.group(2))) if m else ()
    return _scrcpy_ver["value"] or None


def _has_option(args, option):
    for a in args:
        name = a.split("=", 1)[0]
        if name == option or _LOW_LATENCY_ALIASES.get(name) == option:
            return True
    return False


def low_latency_flags(target, user_args):
    """Flags to append for the smallest practical mirror delay.

    Returns only the flags the user did not already set. Disabled by the
    low_latency setting. On a scrcpy older than 2.0 only the bitrate is
    adjusted, because --max-fps/--audio-buffer would stop it from starting.
    """
    user = [a for a in (user_args or "").split() if a]
    if not S.get("low_latency"):
        return []
    ver = scrcpy_version()
    modern = ver is None or ver >= (2, 0)
    added = []
    if modern and not _has_option(user, "--max-fps"):
        added.append(f"--max-fps={MIRROR_FPS_CAP}")
    if modern and not _has_option(user, "--audio-buffer"):
        added.append(f"--audio-buffer={MIRROR_AUDIO_BUFFER_MS}")
    if not _has_option(user, "--video-bit-rate"):
        rate = MIRROR_BITRATE_WIFI if is_network_target(target) \
            else MIRROR_BITRATE_USB
        added.append(f"--video-bit-rate={rate}")
    return added


def hid_flags(target, user_args):
    """Flags to append so the PC keyboard acts as a physical device.

    UHID simulates a real USB keyboard on the phone through the kernel's
    uhid module - the same thing an OTG cable would deliver. Needs scrcpy
    2.4+, works over USB and Wi-Fi alike. The mouse is left untouched on
    purpose: scrcpy's default (sdk) keeps the pointer free on the
    computer, never captured, and a click inside the mirror window works
    like a touch - exactly like plain scrcpy. For a real mouse on the
    phone use input-only mode (launch_input). User flags win.
    """
    user = [a for a in (user_args or "").split() if a]
    if not S.get("hid_mode"):
        return []
    if "--otg" in user:
        return []               # OTG mode accepts aoa input only
    ver = scrcpy_version()
    if ver is not None and ver < (2, 4):
        return []
    added = []
    if not _has_option(user, "--keyboard") and "-K" not in user:
        added.append("--keyboard=uhid")
    return added


def _spawn_scrcpy(cmd, fallback=None):
    """Start scrcpy. If it dies at once and a fallback exists, use it.

    An scrcpy too old for a flag we added exits during option parsing; the
    fallback command (the user's own arguments) then still opens the mirror.
    False means every attempt died immediately, so the caller never reports
    a mirror that is not actually there.
    """
    flags = 0x00000008 if IS_WINDOWS else 0

    def start(argv):
        return subprocess.Popen(
            argv,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=flags, start_new_session=not IS_WINDOWS,
        )

    def dead_or_unclear(proc):
        rc = proc.poll()
        if rc is None:
            time.sleep(0.4)
            rc = proc.poll()
        return isinstance(rc, int) and rc != 0

    try:
        proc = start(cmd)
    except Exception:
        return False
    if fallback is None:
        return True
    if not dead_or_unclear(proc):
        return True
    try:
        proc = start(fallback)
    except Exception:
        return False
    return not dead_or_unclear(proc)


def launch_scrcpy(target, extra_args=""):
    if scrcpy_running(target):
        notify(tr("Scrcpy يعمل بالفعل", "Scrcpy already running"), target)
        return False
    user = [a for a in (extra_args or "").split() if a]
    added = low_latency_flags(target, extra_args) \
        + hid_flags(target, extra_args)
    cmd = ["scrcpy", "-s", target] + user + added
    fallback = ["scrcpy", "-s", target] + user if added else None
    return _spawn_scrcpy(cmd, fallback)


# --- Screen off/on (same scrcpy method, per-device) ---
SCREEN_OFF_ARGS = ["-S", "-w", "--power-off-on-close", "--disable-screensaver"]


def _scrcpy_cmdline(target):
    """Full command line of the scrcpy process mirroring target, else "".

    The target is matched in Python, never interpolated into a shell
    command, so a hostile device serial cannot inject commands.
    """
    try:
        if IS_WINDOWS:
            out = sh(["powershell", "-NoProfile", "-Command",
                      "Get-CimInstance Win32_Process "
                      "-Filter \"Name='scrcpy.exe'\" | ForEach-Object { "
                      "\"$($_.ProcessId) $($_.CommandLine)\" }"], 8)
        else:
            out = sh(["pgrep", "-af", "scrcpy"], 5)
        for line in (out or "").splitlines():
            if f"-s {target}" in line:
                return line
        return ""
    except Exception:
        return ""


def scrcpy_screen_off_active(target):
    """True when the running scrcpy for target already turns the screen off."""
    parts = _scrcpy_cmdline(target).split()
    return "-S" in parts or "--turn-screen-off" in parts


def stop_scrcpy(target):
    """Kill scrcpy process(es) for one target only. Best effort, never raises."""
    try:
        if IS_WINDOWS:
            out = sh(["powershell", "-NoProfile", "-Command",
                      "Get-CimInstance Win32_Process "
                      "-Filter \"Name='scrcpy.exe'\" | ForEach-Object { "
                      "\"$($_.ProcessId) $($_.CommandLine)\" }"], 8)
            killed = False
            for line in (out or "").splitlines():
                if f"-s {target}" not in line:
                    continue
                pid = line.strip().split(None, 1)[0]
                if not pid.isdigit():
                    continue
                try:
                    subprocess.run(["taskkill", "/PID", pid, "/F"],
                                   capture_output=True, timeout=8)
                    killed = True
                except Exception:
                    continue
            return killed
        out = sh(["pgrep", "-af", "scrcpy"], 5)
        killed = False
        for line in (out or "").splitlines():
            if f"-s {target}" not in line:
                continue
            pid = line.strip().split(None, 1)[0]
            if not pid.isdigit():
                continue
            try:
                os.kill(int(pid), 15)  # SIGTERM
                killed = True
            except Exception:
                continue
        return killed
    except Exception:
        return False


def launch_scrcpy_screen_off(target, extra_args=""):
    """Relaunch scrcpy for target with screen OFF but mirroring ON.

    Same method as: scrcpy -S -w --power-off-on-close --disable-screensaver
    Physical touch dies automatically while screen is off, laptop keeps control.
    A scrcpy that already runs with the screen off is left alone.
    """
    base = str(extra_args if extra_args else (S.get("scrcpy_args") or ""))
    user = [a for a in base.split() if a]
    added = low_latency_flags(target, base) + hid_flags(target, base)
    parts = user + added
    for a in SCREEN_OFF_ARGS:
        if a not in parts:
            parts.append(a)
    if scrcpy_running(target):
        if scrcpy_screen_off_active(target):
            notify(tr("الشاشة طافية بالفعل", "Screen already off"),
                   target)
            return True
        stop_scrcpy(target)
        for _ in range(20):
            if not scrcpy_running(target):
                break
            time.sleep(0.15)
        if scrcpy_running(target):
            notify(tr("تعذر إعادة تشغيل scrcpy", "Could not restart scrcpy"),
                   target)
            return False
    cmd = ["scrcpy", "-s", target] + parts
    fallback = None
    if added:
        fallback = ["scrcpy", "-s", target] + user
        for a in SCREEN_OFF_ARGS:
            if a not in fallback:
                fallback.append(a)
    return _spawn_scrcpy(cmd, fallback)


# --- Dual transport ----------------------------------------------------------
# One phone can hold a USB and a wireless adb link at the same time. Neither
# is dropped: video goes over the link the "transport" setting picks (auto =
# USB first, it measured <5 ms against 45 ms average / 122 ms peak on Wi-Fi)
# and the other stays connected. A forced usb|wifi never falls back silently.
TRANSPORT_MODES = ("auto", "usb", "wifi")


def pick_transport(mode, usb, net):
    """The link video should use, or None when the forced one is missing."""
    usb, net = usb or "", net or ""
    if mode == "usb":
        return usb or None
    if mode == "wifi":
        return net or None
    return usb or net or None


def _scrcpy_rows():
    """'pid command line' for every running scrcpy process."""
    try:
        if IS_WINDOWS:
            out = sh(["powershell", "-NoProfile", "-Command",
                      "Get-CimInstance Win32_Process "
                      "-Filter \"Name='scrcpy.exe'\" | ForEach-Object { "
                      "\"$($_.ProcessId) $($_.CommandLine)\" }"], 8)
        else:
            out = sh(["pgrep", "-af", "scrcpy"], 5)
    except Exception:
        return []
    return [ln for ln in (out or "").splitlines() if ln.strip()]


def session_kind(line):
    """desktop (--new-display), input (--no-video) or mirror."""
    parts = [p.strip('"') for p in line.split()]
    if any(p == "--new-display" or p.startswith("--new-display=")
           for p in parts):
        return "desktop"
    if "--no-video" in parts:
        return "input"
    return "mirror"


def phone_sessions(targets, kinds, rows=None):
    """Sessions of one PHYSICAL phone (any of its names) of the given kinds.

    The value after -s is compared exactly, so 10.0.0.1:5555 never matches
    a session for 10.0.0.1:55551.
    """
    names = {t for t in targets if t}
    found = []
    for line in (_scrcpy_rows() if rows is None else rows):
        parts = [p.strip('"') for p in line.split()]
        hit = any(parts[i] == "-s" and parts[i + 1] in names
                  for i in range(len(parts) - 1))
        if hit and session_kind(line) in kinds:
            found.append(line)
    return found


# --- Virtual display ("desktop") --------------------------------------------
# scrcpy 3.0 added --new-display: a separate screen created on the phone, a
# DeX-like desktop for phones without Samsung DeX. Apps opened there run
# beside the phone's own screen, which stays as it is.
DESKTOP_MIN_SCRCPY = (3, 0)
# verified against scrcpy 3.3.3: refused next to --new-display, or no video
DESKTOP_CONFLICTS = ("--display-id", "--no-video", "--otg")


def display_spec(size, dpi):
    """'WxH/DPI' for --new-display, or None when out of range.

    scrcpy does not validate this string itself (it fails later, on the
    phone), so it is checked here: 320-7680 px per side, 72-640 dpi.
    """
    m = re.fullmatch(r"(\d{3,5})x(\d{3,5})", str(size or "").strip())
    try:
        dpi = int(str(dpi).strip())
    except (TypeError, ValueError):
        return None
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    if not (320 <= w <= 7680 and 320 <= h <= 7680 and 72 <= dpi <= 640):
        return None
    return f"{w}x{h}/{dpi}"


def desktop_conflict(user_args):
    """First user flag that cannot go with a virtual display, else ""."""
    for a in (user_args or "").split():
        if a.split("=", 1)[0] in DESKTOP_CONFLICTS \
                or a == "--video-source=camera":
            return a
    return ""


def dex_flags(user_args):
    """DeX-style flags for a virtual display, minus the user's own.

    Verified live on an SM-S928U1 (One UI 9): Samsung DeX ships inside One
    UI Home and takes over any virtual display by itself, freeform windows
    included. These make the computer side behave like DeX: right click
    reaches the phone (context menus) while Shift+right click stays BACK
    (scrcpy 2.5+), closing the window hands the apps back to the phone
    (3.1+), and the on-screen keyboard opens on the desktop (3.2+).
    """
    if not S.get("dex_profile"):
        return []
    user = [a for a in (user_args or "").split() if a]
    ver = scrcpy_version()
    added = []
    if not _has_option(user, "--mouse-bind"):
        added.append("--mouse-bind=++++:bhsn")
    if (ver is None or ver >= (3, 1)) \
            and not _has_option(user, "--no-vd-destroy-content"):
        added.append("--no-vd-destroy-content")
    if (ver is None or ver >= (3, 2)) \
            and not _has_option(user, "--display-ime-policy"):
        added.append("--display-ime-policy=local")
    return added


def desktop_argv(target, user_args, spec):
    """scrcpy argv for a virtual display; the user's own flags come last."""
    user = [a for a in (user_args or "").split() if a]
    argv = ["scrcpy", "-s", target,
            "--window-title", f"AWM desktop ({target})"]
    argv += low_latency_flags(target, user_args) + hid_flags(target, user_args)
    argv += dex_flags(user_args)
    if not _has_option(user, "--new-display"):
        argv.append(f"--new-display={spec}")
    return argv + user


SCRCPY_LOG = os.path.join(os.path.dirname(LOG_FILE) or tempfile.gettempdir(),
                          "awm-scrcpy.log")


def scrcpy_display_ids(target):
    """Ids of the displays scrcpy created on the phone.

    Android 13 indents these lines and Android 17 does not: accept both.
    """
    out = sh(["adb", "-s", target, "shell", "cmd", "display",
              "get-displays"], 6)
    return [int(m) for m in re.findall(
        r'^\s*Display id (\d+): DisplayInfo\{"scrcpy"', out or "", re.M)]


def new_display_id(before, after):
    """Newest display id present only after the launch, else None."""
    old = set(before or ())
    fresh = [i for i in (after or ()) if i not in old]
    return max(fresh) if fresh else None


def first_scrcpy_error(text):
    """First 'ERROR:' line scrcpy printed - it names the cause."""
    for line in (text or "").splitlines():
        if line.startswith("ERROR: "):
            return line[7:].strip()
    return ""


def set_display_freeform(target, display_id):
    """Apps on this display open as resizable windows, like DeX on a monitor.

    Samsung starts DeX on a scrcpy virtual display, but the display is
    created in fullscreen windowing mode, so every app opened from the DeX
    taskbar filled it. Runtime state of this display only: no phone
    setting is changed.
    """
    base = ["adb", "-s", target, "shell", "cmd", "window"]
    sh(base + ["set-display-windowing-mode", "-d", str(display_id), "5"], 6)
    out = sh(base + ["get-display-windowing-mode", "-d", str(display_id)], 6)
    return "freeform" in (out or "")


def dex_on_display(activities, display_id):
    """True when Samsung's DeX launcher runs on display_id.

    activities is `dumpsys activity activities`. One UI 9 starts DeX on any
    virtual display; older One UI (5.1 tested) leaves the display black.
    """
    on = False
    for line in (activities or "").splitlines():
        m = re.match(r"Display #(\d+)", line)
        if m:
            on = int(m.group(1)) == display_id
        elif on and "dexservice" in line:
            return True
    return False


def wait_for_dex(target, display_id, tries=6):
    for _ in range(tries):
        out = sh(["adb", "-s", target, "shell", "dumpsys", "activity",
                  "activities"], 8)
        if dex_on_display(out, display_id):
            return True
        time.sleep(0.5)
    return False


def _start_scrcpy_logged(argv, log_path):
    """Popen for scrcpy with its output appended to log_path, else None."""
    flags = 0x00000008 if IS_WINDOWS else 0
    try:
        out = open(log_path, "ab")
    except OSError:
        out = subprocess.DEVNULL
    try:
        return subprocess.Popen(
            argv, stdout=out, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, creationflags=flags,
            start_new_session=not IS_WINDOWS)
    except Exception:
        return None
    finally:
        if out is not subprocess.DEVNULL:
            out.close()


def _read_log_since(path, offset):
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def launch_desktop(target, peers=(), user_args=None):
    """Open a virtual display on target. Returns (ok, message)."""
    user_args = str(S.get("scrcpy_args") or "") if user_args is None \
        else user_args
    ver = scrcpy_version()
    if ver is not None and ver < DESKTOP_MIN_SCRCPY:
        return False, tr("الشاشة الافتراضية تحتاج scrcpy 3.0 أو أحدث",
                         "The virtual display needs scrcpy 3.0 or newer")
    spec = display_spec(S.get("desktop_size"), S.get("desktop_dpi"))
    if not spec:
        return False, tr("مقاس الشاشة الافتراضية غير صالح في الإعدادات",
                         "Invalid virtual display size in settings")
    bad = desktop_conflict(user_args)
    if bad:
        return False, tr(f"الخيار {bad} لا يتوافق مع الشاشة الافتراضية",
                         f"{bad} cannot be combined with a virtual display")
    if phone_sessions((target,) + tuple(peers), ("desktop",)):
        return True, tr("الشاشة الافتراضية تعمل بالفعل",
                        "A virtual display is already open")
    before = scrcpy_display_ids(target)
    try:
        mark = os.path.getsize(SCRCPY_LOG)
    except OSError:
        mark = 0
    proc = _start_scrcpy_logged(desktop_argv(target, user_args, spec),
                                SCRCPY_LOG)
    if proc is None:
        return False, tr("تعذر تشغيل scrcpy", "Could not start scrcpy")
    # scrcpy is detached, so its errors reach nobody unless we look: wait
    # for the display to appear and report scrcpy's own error otherwise
    display = None
    for _ in range(24):                      # up to ~12 s
        display = new_display_id(before, scrcpy_display_ids(target))
        if display is not None or proc.poll() is not None:
            break
        time.sleep(0.5)
    if display is None:
        err = first_scrcpy_error(_read_log_since(SCRCPY_LOG, mark))
        if not err:
            return False, tr(f"لم تظهر الشاشة الافتراضية في الوقت المحدد - "
                             f"راجع {SCRCPY_LOG}",
                             f"The virtual display did not show up in time - "
                             f"see {SCRCPY_LOG}")
        return False, tr(f"لم تظهر الشاشة الافتراضية: {err}",
                         f"The virtual display did not appear: {err}")
    if not S.get("dex_profile"):
        return True, tr(f"شاشة افتراضية {spec}", f"Virtual display {spec}")
    freeform = set_display_freeform(target, display)
    if not wait_for_dex(target, display):
        return True, tr("لا يعمل DeX على هذه الشاشة: إصدار One UI في هذا "
                        "الهاتف لا يشغّله على الشاشات الافتراضية",
                        "No DeX on this display: this phone's One UI does "
                        "not start it on virtual displays")
    if freeform:
        return True, tr("DeX جاهز: التطبيقات تفتح في نوافذ",
                        "DeX ready: apps open in windows")
    return True, tr("DeX يعمل، لكن تعذر ضبط وضع النوافذ",
                    "DeX is up, but window mode could not be set")


# --- DeX over HDMI capture (Linux) -----------------------------------------
# A virtual display never gets One UI's desktop window manager (title bars,
# running apps in the taskbar, desks) - a physical monitor does. A USB-C to
# HDMI adapter into a USB HDMI capture card shows that real DeX in a window
# here; a control-only scrcpy session drives it with this computer's mouse
# and keyboard (UHID) and brings the sound back from the phone.
HDMI_TITLE = "AWM DeX HDMI"
_CAPTURE_HINT = re.compile(r"capture|hdmi|usb video|ms21\d\d|cam link|elgato|"
                           r"avermedia|ugreen|grabber|hd60")
_WEBCAM_HINT = re.compile(r"camera|webcam|facetime|integrated|infrared")


def capture_devices(root="/sys/class/video4linux"):
    """[(dev, name, index)] for every V4L2 node."""
    out = []
    try:
        nodes = sorted(os.listdir(root))
    except OSError:
        return out
    for node in nodes:
        try:
            with open(os.path.join(root, node, "name"), encoding="utf-8") as f:
                name = f.read().strip()
        except OSError:
            continue
        try:
            with open(os.path.join(root, node, "index"),
                      encoding="utf-8") as f:
                index = f.read().strip() or "0"
        except OSError:
            index = "0"
        out.append((f"/dev/{node}", name, index))
    return out


def pick_capture_device(devices, wanted="auto"):
    """The capture card's node, or None. A webcam is never picked by itself:
    only primary nodes whose name looks like an HDMI capture card count. A
    device the user named is taken as is."""
    if wanted and wanted != "auto":
        return wanted if any(d[0] == wanted for d in devices) else None
    for dev, name, index in devices:
        n = name.lower()
        if index != "0" or _WEBCAM_HINT.search(n):
            continue
        if _CAPTURE_HINT.search(n):
            return dev
    return None


def hdmi_viewer_argv(dev, size, fps, attempt):
    """ffplay argv, lowest latency first: 0 MJPEG at size/fps, 1 size/fps in
    the card's default format, 2 the card's defaults."""
    argv = ["ffplay", "-hide_banner", "-loglevel", "error", "-fflags",
            "nobuffer", "-flags", "low_delay", "-framedrop", "-sync", "ext",
            "-probesize", "32", "-analyzeduration", "0", "-window_title",
            HDMI_TITLE, "-f", "v4l2"]
    if attempt == 0:
        argv += ["-input_format", "mjpeg", "-video_size", str(size),
                 "-framerate", str(fps)]
    elif attempt == 1:
        argv += ["-video_size", str(size), "-framerate", str(fps)]
    return argv + ["-i", dev]


def hdmi_input_argv(target):
    """Mouse + keyboard as UHID devices and the phone's sound, no video."""
    return ["scrcpy", "-s", target, "--no-video", "--keyboard=uhid",
            "--mouse=uhid", "--audio-buffer=20", "--window-width=320",
            "--window-height=120", "--always-on-top", "--window-title",
            f"{HDMI_TITLE} input ({target})"]


def hdmi_pids(rows=None):
    """Pids of the HDMI viewer and its input session."""
    if rows is None:
        rows = sh(["pgrep", "-af", HDMI_TITLE], 5).splitlines()
    pids = []
    for line in rows:
        parts = line.split()
        if len(parts) > 1 and os.path.basename(parts[1]) in ("ffplay",
                                                             "scrcpy") \
                and HDMI_TITLE in line and parts[0].isdigit():
            pids.append(int(parts[0]))
    return pids


def toggle_dex_hdmi(target):
    """Start or stop DeX over HDMI capture. Returns (ok, message)."""
    if not sys.platform.startswith("linux"):
        return False, tr("DeX عبر HDMI متاح على لينكس فقط حاليًا",
                         "DeX over HDMI is Linux-only for now")
    running = hdmi_pids()
    if running:
        for pid in running:
            try:
                os.kill(pid, 15)
            except OSError:
                pass
        return True, tr("أُغلق DeX عبر HDMI", "DeX over HDMI closed")
    if not shutil.which("ffplay"):
        return False, tr("ffplay غير مثبت (حزمة ffmpeg)",
                         "ffplay is missing (ffmpeg package)")
    devices = capture_devices()
    dev = pick_capture_device(devices, S.get("capture_device") or "auto")
    if not dev:
        seen = ", ".join(f"{d} ({n})" for d, n, i in devices if i == "0") \
            or tr("لا شيء", "none")
        return False, tr(f"لم يُعثر على بطاقة التقاط HDMI. الموجود: {seen}",
                         f"No HDMI capture card found. Seen: {seen}")
    try:
        mark = os.path.getsize(SCRCPY_LOG)
    except OSError:
        mark = 0
    started = False
    for attempt in range(3):
        proc = _start_scrcpy_logged(
            hdmi_viewer_argv(dev, S.get("capture_size"),
                             S.get("capture_fps"), attempt), SCRCPY_LOG)
        if proc is None:
            break
        time.sleep(1.5)                 # a refused format exits at once
        if proc.poll() is None:
            started = True
            break
    if not started:
        lines = [ln for ln in _read_log_since(SCRCPY_LOG, mark).splitlines()
                 if ln.strip()]
        err = lines[-1] if lines else SCRCPY_LOG
        return False, tr(f"لم تبدأ صورة بطاقة الالتقاط: {err}",
                         f"The capture card picture did not start: {err}")
    ver = scrcpy_version()
    if not target or (ver is not None and ver < (2, 4)) \
            or _start_scrcpy_logged(hdmi_input_argv(target),
                                    SCRCPY_LOG) is None:
        return True, tr("الصورة فقط: لا ماوس ولا كيبورد ولا صوت من اللابتوب",
                        "Picture only: no laptop mouse, keyboard or sound")
    threading.Thread(target=_focus_input_window,
                     args=(f"^{HDMI_TITLE} input",), daemon=True).start()
    return True, tr("DeX عبر HDMI يعمل: انقر نافذة الإدخال الصغيرة للتحكم، "
                    "وAlt يحرر الماوس",
                    "DeX over HDMI is on: click the small input pad to "
                    "control it; Alt releases the mouse")


def device_screen_on(target):
    """Turn physical screen back ON, mirroring keeps working.

    Returns True only when the device answers the wake command.
    """
    try:
        r = subprocess.run(["adb", "-s", target, "shell", "input",
                            "keyevent", "KEYCODE_WAKEUP"],
                           capture_output=True, timeout=6)
        if r.returncode != 0:
            return False
    except Exception:
        return False
    time.sleep(0.3)
    try:
        subprocess.run(["adb", "-s", target, "shell", "input",
                        "keyevent", "82"],
                       capture_output=True, timeout=6)
    except Exception:
        pass
    return True


def open_physical_keyboard_settings(target):
    """Open the phone's physical-keyboard settings on the device.

    UHID keyboards type exactly like a physical one, so the device layout
    must match this computer's once; this screen is where that is fixed.
    Returns True only when the device answers the intent.
    """
    try:
        r = subprocess.run(
            ["adb", "-s", target, "shell", "am", "start", "-a",
             "android.settings.HARD_KEYBOARD_SETTINGS"],
            capture_output=True, timeout=8)
        return r.returncode == 0
    except Exception:
        return False


# --- Input-only mode --------------------------------------------------------
# No mirroring: scrcpy runs as a bare input bridge, the PC mouse/keyboard
# become real UHID devices on the phone (exactly like an OTG cable) and the
# only UI is a small always-on-top pad window. That pad matters: scrcpy only
# captures the relative mouse (and receives keys) while its window has
# focus, so the pad is focused automatically on launch, and a plain click
# on it re-captures the mouse at any time. Alt/Super releases it back.
INPUT_ONLY_ARGS = [
    "--no-video", "--no-audio", "--keyboard=uhid", "--mouse=uhid",
    "--window-width=320", "--window-height=120", "--always-on-top",
]


def input_argv(target):
    """Command line for one input-only session (pure, easy to test)."""
    return (["scrcpy", "-s", target] + INPUT_ONLY_ARGS
            + ["--window-title", f"AWM input ({target})"])


def _focus_input_window(title="^AWM input"):
    """Give the input pad X11 focus so capture starts right away.

    UHID mouse capture only engages while the scrcpy window is focused;
    spawned in the background the pad starts unfocused, so nudge the
    window manager. The mutter WM frame matches the title search too and
    cannot hold input focus, so only windows owned by a scrcpy process
    are tried. Best-effort, X11 only - never raises.
    """
    if IS_WINDOWS or not os.environ.get("DISPLAY"):
        return
    if not shutil.which("xdotool"):
        return

    def xdo(*args, timeout=2):
        try:
            return subprocess.run(["xdotool", *args],
                                  capture_output=True, text=True,
                                  timeout=timeout)
        except Exception:
            return None

    for _ in range(10):
        try:
            pids = set(subprocess.run(
                ["pgrep", "-x", "scrcpy"], capture_output=True, text=True,
                timeout=3).stdout.split())
        except Exception:
            pids = set()
        found = xdo("search", "--name", title)
        for wid in (found.stdout.split() if found and found.stdout else []):
            if not wid.isdigit():
                continue
            owner = xdo("getwindowpid", wid)
            if not owner or owner.stdout.strip() not in pids:
                continue
            xdo("windowactivate", "--sync", wid, timeout=4)
            focus = xdo("getwindowfocus")
            if focus and focus.stdout.strip() == wid:
                return
            xdo("windowfocus", "--sync", wid, timeout=4)
            focus = xdo("getwindowfocus")
            if focus and focus.stdout.strip() == wid:
                return
        time.sleep(0.3)


def _input_sessions(target=None):
    """(pid, cmdline) of running control-only scrcpy sessions."""
    if IS_WINDOWS:
        out = sh(["powershell", "-NoProfile", "-Command",
                  "Get-CimInstance Win32_Process -Filter "
                  "\"Name='scrcpy.exe'\" | ForEach-Object { "
                  "\"$($_.ProcessId) $($_.CommandLine)\" }"], 8)
    else:
        out = sh(["pgrep", "-af", "scrcpy"], 5)
    rows = []
    for line in (out or "").splitlines():
        if "--no-video" not in line:
            continue
        if target and f"-s {target}" not in line:
            continue
        pid = line.strip().split(None, 1)[0]
        if pid.isdigit():
            rows.append((int(pid), line))
    return rows


def input_running(target=None):
    return bool(_input_sessions(target))


def stop_input(target=None):
    """Kill input-only session(s); True when at least one was alive."""
    killed = False
    for pid, _ in _input_sessions(target):
        try:
            if IS_WINDOWS:
                subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                               capture_output=True, timeout=8)
            else:
                os.kill(pid, 15)
            killed = True
        except Exception:
            continue
    return killed


def launch_input(target):
    """Start an input-only session. False when scrcpy cannot do it."""
    ver = scrcpy_version()
    if ver is not None and ver < (2, 4):
        notify(tr("وضع الإدخال يحتاج scrcpy 2.4 أو أحدث",
                  "Input mode needs scrcpy 2.4 or newer"), target)
        return False
    ok = _spawn_scrcpy(input_argv(target))
    if ok:
        threading.Thread(target=_focus_input_window, daemon=True).start()
    return ok


def toggle_input(target):
    """The tray menu action: input to the phone now, computer on next run."""
    if input_running(target):
        stop_input(target)
        notify(tr("رجع التحكم للكمبيوتر", "Control back on the computer"),
               tr("أُغلق وضع الإدخال فقط", "Input-only mode closed"))
        return False
    if launch_input(target):
        notify(tr("التحكم رايح للهاتف الآن",
                  "Input goes to the phone now"),
               tr("الماوس والكيبورد كأجهزة حقيقية - بلا شاشة. "
                  "Alt/Super يحرر الماوس، والنقر على نافذة AWM input "
                  "الصغيرة يعيد التقاطه، ومن قائمة الجهاز يوقف الوضع. "
                  "Alt الأيسر وزر ويندوز وأزرار الوسائط محجوزة على "
                  "الكمبيوتر — استخدم Alt الأيمن.",
                  "Mouse and keyboard act as real devices - no mirror. "
                  "Alt/Super frees the mouse; click the small AWM input "
                  "window to re-capture it; the device menu stops it. "
                  "Left Alt/Super and media keys stay on the computer - "
                  "use right Alt."))
        return True
    return False


def drop_from_cache(target):
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            rows = f.readlines()
        kept = []
        for r in rows:
            c = r.rstrip("\n").split("\t")
            if len(c) >= 4 and c[1] + ":" + c[2] == target:
                continue
            kept.append(r)
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            f.writelines(kept)
        return True
    except OSError:
        return False


def open_url(url):
    """Open a web page in the default browser. Never raises."""
    try:
        import webbrowser
        webbrowser.open(url)
    except Exception:
        pass


def open_in_file_manager(path):
    try:
        if IS_WINDOWS:
            os.startfile(path)
        elif IS_MACOS:
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception:
        notify(tr("خطأ", "Error"), f"{path}")


def desktop_dir():
    d = os.path.join(os.path.expanduser("~"), "Desktop")
    return d if os.path.isdir(d) else os.path.expanduser("~")


def is_apk(path):
    return str(path).lower().endswith(".apk")


def friendly_adb_error(output):
    """Translate raw `adb install` output into a human-readable reason."""
    out = (output or "").lower()
    if "success" in out:
        return ""
    if "insufficient_storage" in out or "not enough space" in out \
            or "no space left" in out:
        return tr("مساحة التخزين ممتلئة على الجهاز",
                  "Device storage is full")
    if "install_failed_version_downgrade" in out:
        return tr("نسخة أقدم من المثبتة حاليًا - احذف القديم أولًا",
                  "older than the installed one - uninstall first")
    if "install_failed_already_exists" in out:
        return tr("نفس النسخة مثبتة مسبقًا",
                  "the same version is already installed")
    if "incompatible" in out:
        return tr("التطبيق غير متوافق مع هذا الجهاز",
                  "app is incompatible with this device")
    if "signature" in out or "update_ownership" in out:
        return tr("توقيع مختلف عن النسخة المثبتة - احذف القديم أولًا",
                  "different signature than the installed "
                  "copy - uninstall first")
    if "install_canceled_by_user" in out or "cancelled" in out \
            or "canceled" in out:
        return tr("أُلغي التثبيت من الجهاز (وافق على النافذة على الشاشة)",
                  "cancelled on the device (accept the prompt on screen)")
    if "install_failed_invalid_apk" in out or "corrupt" in out:
        return tr("ملف APK تالف أو غير صالح", "APK file is corrupt/invalid")
    if "offline" in out or "device not found" in out \
            or "device .* offline" in out or "'adb devices'" in out:
        return tr("الجهاز غير متصل - تأكد من الاتصال",
                  "device is offline - check the connection")
    if "timeout" in out or "timed out" in out:
        return tr("انتهت المهلة - الاتصال بطيء",
                  "timed out - connection too slow")
    line = next((ln.strip() for ln in (output or "").splitlines()
                 if ln.strip() and "performing streamed install"
                 not in ln.lower()), "")
    return line or tr("خطأ غير معروف", "unknown error")


class InstallProgressDialog(QDialog):
    """Live progress window for APK installs: per-file bar + real cancel."""

    step_changed = pyqtSignal(str, int)
    close_requested = pyqtSignal()
    show_requested = pyqtSignal()

    def __init__(self, total, title):
        super().__init__()
        self.setWindowTitle(title)
        self.setModal(False)
        self.setWindowFlags(Qt.Tool | Qt.WindowStaysOnTopHint)
        lay = QVBoxLayout(self)
        self.file_label = QLabel("...")
        lay.addWidget(self.file_label)
        self.bar = QProgressBar()
        self.bar.setRange(0, max(1, total))
        self.bar.setValue(0)
        lay.addWidget(self.bar)
        row = QHBoxLayout()
        row.addStretch(1)
        self.cancel_btn = QPushButton(tr("إلغاء", "Cancel"))
        self.cancel_btn.clicked.connect(self.request_cancel)
        row.addWidget(self.cancel_btn)
        lay.addLayout(row)
        self.resize(380, 90)
        self.step_changed.connect(self._on_step)
        self.close_requested.connect(self._on_finish)
        self.show_requested.connect(self.show)
        self._cancel_requested = False

    def _on_step(self, name, index):
        self.file_label.setText(f"[{index}/{self.total()}] {name}")
        self.bar.setValue(index)

    def _on_finish(self):
        # runs on the GUI thread (queued from the worker via the signal);
        # bar stays honest - no fake jump to 100% on cancel
        self.cancel_btn.setEnabled(False)
        self.close()

    def total(self):
        return self.bar.maximum()

    def cancel_requested(self):
        # plain bool read: safe across threads
        return self._cancel_requested

    def request_cancel(self):
        self._cancel_requested = True
        self.cancel_btn.setEnabled(False)
        self.file_label.setText(
            tr("جارٍ إلغاء العملية الحالية...", "Cancelling current file..."))

    def finish(self):
        # thread-safe: emitting a signal queues onto the GUI event loop
        self.close_requested.emit()


INFO_CMD = ("getprop ro.product.model; "
            "getprop ro.build.version.release; "
            "getprop ro.serialno; "
            "dumpsys battery | grep -E 'level'; "
            "df -h /data | grep -v Filesystem | tail -1; "
            "ip -o -4 addr show scope global")


def parse_device_info(text):
    info = {"model": "?", "android": "?", "serial": "?",
            "battery": None, "storage": None, "ips": []}
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if lines:
        info["model"] = lines[0].strip() or "?"
    for l in lines:
        m = re.match(r"^(\d+(?:\.\d+)*)$", l)
        if m and info["android"] == "?":
            info["android"] = m.group(1)
            continue
        if re.match(r"^[A-Za-z0-9]{6,}$", l) and info["serial"] == "?":
            info["serial"] = l.upper()
            continue
        m = re.search(r"level:\s*(\d+)", l)
        if m and info["battery"] is None:
            info["battery"] = int(m.group(1))
            continue
        m = re.search(r"([\d.]+[GMK]?)\s+([\d.]+[GMK]?)\s+([\d.]+[GMK]?)"
                      r"\s+(\d+)%", l)
        if m and info["storage"] is None:
            info["storage"] = (m.group(2), m.group(1), m.group(4))
            continue
        if any(x in l for x in ("rmnet", "ccmni", "tun")):
            continue
        for ipm in re.finditer(r"inet\s+(\d+\.\d+\.\d+\.\d+)/", l):
            ip = ipm.group(1)
            if ip not in info["ips"]:
                info["ips"].append(ip)
    return info


# --- Updates ----------------------------------------------------------------
# Releases on GitHub are the update channel. How an update is applied depends
# on how this copy was installed, and each path refuses rather than guesses:
#   git     a clone: fast-forward to the newest release tag, never over
#           local edits or another branch, then restart
#   binary  a release build: download this platform's asset, check its size
#           and SHA-256 (when GitHub publishes one), swap it in, restart
#   source  anything else: open the release page
APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RELEASE_ASSETS = {"win32": "ADBWirelessTray-windows-x64.exe",
                  "darwin": "ADBWirelessTray-macos",
                  "linux": "ADBWirelessTray-linux-x64"}


def install_kind(root=APP_ROOT):
    if getattr(sys, "frozen", False):
        return "binary"
    if os.path.isdir(os.path.join(root, ".git")) and shutil.which("git"):
        return "git"
    return "source"


def fetch_latest_release(timeout=8):
    """{'tag', 'url', 'assets'} of the newest GitHub release, or None."""
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/releases/latest",
        headers={"User-Agent": "awm-tray",
                 "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode())
    except Exception:
        return None
    tag = data.get("tag_name") or ""
    if not tag:
        return None
    return {"tag": tag, "url": data.get("html_url") or f"{REPO_URL}/releases",
            "assets": data.get("assets") or []}


def pick_release_asset(release, platform=None):
    """(download_url, size, sha256 or '') for this platform, or None."""
    platform = platform or sys.platform
    key = "linux" if platform.startswith("linux") else platform
    name = RELEASE_ASSETS.get(key)
    for a in (release or {}).get("assets", []):
        if a.get("name") == name:
            digest = a.get("digest") or ""
            sha = digest[7:] if digest.startswith("sha256:") else ""
            return a.get("browser_download_url"), a.get("size") or 0, sha
    return None


def _git(root, *args, timeout=60):
    return subprocess.run(["git", "-C", root, *args], capture_output=True,
                          text=True, timeout=timeout)


def git_update(tag, root=APP_ROOT):
    """Fast-forward a clone to release `tag`. Returns (ok, message)."""
    try:
        if _git(root, "status", "--porcelain",
                "--untracked-files=no").stdout.strip():
            return False, tr("في النسخة تعديلات محلية - حدّث يدويًا",
                             "This copy has local edits - update it by hand")
        branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if branch != "main":
            return False, tr(f"النسخة على الفرع {branch} وليس main",
                             f"This copy is on branch {branch}, not main")
        if _git(root, "fetch", "--tags", "origin").returncode != 0:
            return False, tr("تعذر الوصول إلى GitHub", "Could not reach GitHub")
        r = _git(root, "merge", "--ff-only", tag)
        if r.returncode != 0:
            return False, tr("النسخة المحلية تختلف عن الإصدار - حدّث يدويًا",
                             "This copy has diverged from the release - "
                             "update it by hand")
    except (OSError, subprocess.SubprocessError):
        return False, tr("تعذر تشغيل git", "Could not run git")
    return True, tr(f"تم التحديث إلى {tag}", f"Updated to {tag}")


def binary_update(release, exe=None, opener=None):
    """Swap the running release build for the newest one. (ok, message)."""
    import hashlib
    exe = exe or sys.executable
    asset = pick_release_asset(release)
    if not asset:
        return False, tr("لا يوجد ملف لهذا النظام في الإصدار",
                         "The release has no build for this system")
    url, size, sha = asset
    tmp = exe + ".new"
    opener = opener or urllib.request.urlopen
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "awm-tray"})
        h = hashlib.sha256()
        got = 0
        with opener(req, timeout=60) as resp, open(tmp, "wb") as out:
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                out.write(chunk)
                h.update(chunk)
                got += len(chunk)
        if got == 0 or (size and got != size) \
                or (sha and h.hexdigest() != sha.lower()):
            os.remove(tmp)
            return False, tr("الملف المنزّل تالف - لم يُستبدل شيء",
                             "The download is corrupt - nothing replaced")
        if IS_WINDOWS:
            # a running .exe cannot be overwritten, but it can be renamed
            old = exe + ".old"
            if os.path.exists(old):
                os.remove(old)
            os.replace(exe, old)
        else:
            os.chmod(tmp, 0o755)
        os.replace(tmp, exe)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False, tr("فشل التنزيل - لم يُستبدل شيء",
                         "Download failed - nothing replaced")
    return True, tr(f"تم التحديث إلى {release['tag']}",
                    f"Updated to {release['tag']}")


def restart_argv():
    """argv that starts this app again (same build, same arguments)."""
    args = [a for a in sys.argv[1:] if a != "--restarted"] + ["--restarted"]
    if getattr(sys, "frozen", False):
        return [sys.executable] + args
    return [sys.executable, os.path.abspath(__file__)] + args


def version_is_newer(a, b):
    def nums(v):
        return tuple(int(x) for x in re.findall(r"\d+", v))
    try:
        return nums(a) > nums(b)
    except ValueError:
        return False


def resolve_label(serial, model, aliases):
    aliases = aliases or {}
    serial = serial or ""
    a = aliases.get(serial) or aliases.get(serial.upper()) \
        or aliases.get(serial.lower())
    return a if a else model


# ---------------------------------------------------------------------------
# Device view: collapse every name a phone answers to into a single row.
# ---------------------------------------------------------------------------
TAG_USB = "USB"
TAG_WIFI = "WiFi"
TAG_BOTH = "USB+WiFi"


def merge_device_view(devices, serial_by_target, cached, mdns, suspended,
                      aliases=None, batteries=None):
    """Pure: one row per physical device out of transports, cache and mDNS.

    The same phone routinely appears three times at once - as a USB serial,
    as the stale `ip:5555` in the cache, and as a fresh `ip:41234` mDNS
    advert after its wireless port rotated. Rows are keyed on the hardware
    serial, falling back to the host address when no serial is known yet.
    Two rows are never merged on address alone if both carry serials that
    disagree, so a recycled DHCP lease cannot fuse two different phones.
    """
    aliases = aliases or {}
    batteries = batteries or {}
    suspended = {norm_serial(s) for s in (suspended or ())}
    rows, by_serial, by_host = [], {}, {}

    def find(serial, host):
        row = by_serial.get(serial) if serial else None
        if row is not None:
            return row
        row = by_host.get(host) if host else None
        if row is not None and serial and row["serial"] \
                and row["serial"] != serial:
            return None
        return row

    def ensure(serial, host):
        serial = norm_serial(serial)
        row = find(serial, host)
        if row is None:
            row = {"serial": serial, "state": None, "usb_target": "",
                   "net_target": "", "mdns_target": "", "cached_target": "",
                   "live_model": "", "cached_label": "", "battery": None}
            rows.append(row)
        if serial:
            if not row["serial"]:
                row["serial"] = serial
            by_serial.setdefault(serial, row)
        if host:
            by_host.setdefault(host, row)
        return row

    # Live transports first: they carry the most trustworthy identity.
    for d in devices:
        target = d["serial"]
        usb = d["usb"]
        serial = target if usb else serial_by_target.get(target, "")
        row = ensure(serial, "" if usb else target_host(target))
        if usb:
            row["usb_target"] = target
        else:
            row["net_target"] = target
        if row["state"] != "device":
            row["state"] = d["state"]
        if d["model"] and d["model"] != target:
            row["live_model"] = d["model"]
        bat = batteries.get(target)
        if bat is not None:
            row["battery"] = bat

    for serial, target in mdns:
        ensure(serial, target_host(target))["mdns_target"] = target

    for serial, target, label in cached:
        row = ensure(serial, target_host(target))
        row["cached_target"] = target
        if label and label != "mDNS" and not row["cached_label"]:
            row["cached_label"] = label

    out = []
    for row in rows:
        row["online"] = bool(row["usb_target"] or row["net_target"]) \
            and row["state"] == "device"
        if row["usb_target"] and row["net_target"]:
            row["tag"] = TAG_BOTH
        elif row["net_target"]:
            row["tag"] = TAG_WIFI
        elif row["usb_target"]:
            row["tag"] = TAG_USB
        else:
            # nothing live: a saved or advertised device is a wireless one
            row["tag"] = TAG_WIFI
        # Device operations prefer USB when both links are up; it is the
        # faster and steadier of the two.
        row["target"] = row["usb_target"] or row["net_target"]
        # Reconnecting prefers a fresh mDNS advert over a stale cached port.
        row["known_target"] = (row["mdns_target"] or row["cached_target"]
                               or row["net_target"])
        row["suspended"] = bool(row["serial"]) \
            and row["serial"] in suspended and not row["online"]
        row["label"] = resolve_label(
            row["serial"],
            row["live_model"] or row["cached_label"] or row["serial"]
            or row["known_target"] or "?",
            aliases)
        out.append(row)
    return out


def view_signature(rows, lang):
    """Stable fingerprint of what the menu shows, to avoid pointless rebuilds."""
    return repr((lang, [(r["serial"], r["label"], r["state"], r["tag"],
                         r["usb_target"], r["net_target"],
                         r["known_target"], r["online"], r["suspended"],
                         r["battery"]) for r in rows]))


_dark_cache = {"value": None}


def system_is_dark():
    if _dark_cache["value"] is not None:
        return _dark_cache["value"]
    dark = False
    try:
        if IS_WINDOWS:
            out = sh(["reg", "query",
                      r"HKCU\Software\Microsoft\Windows\CurrentVersion\Themes"
                      r"Personalize", "/v", "AppsUseLightTheme"], 5)
            dark = bool(re.search(r"0x0\b", out))
        elif IS_MACOS:
            dark = True
        else:
            out = sh(["gsettings", "get", "org.gnome.desktop.interface",
                      "color-scheme"], 4)
            dark = "prefer-dark" in out
    except Exception:
        pass
    _dark_cache["value"] = dark
    return dark


_icon_cache = {}


# --- Look: status icon, menu icons, status dots -----------------------------
# The panel icon is a phone outline in the panel's own contrast colour with a
# status badge in the corner: green with the number of connected phones,
# amber while an operation runs, red when none is connected, grey when adb
# is missing. Drawn at two sizes so it stays sharp on high-DPI panels.
STATUS_COLORS = {"ok": "#22c55e", "busy": "#f59e0b", "none": "#ef4444",
                 "missing": "#9ca3af"}
DOT_COLORS = {"online": "#22c55e", "waiting": "#f59e0b", "paused": "#60a5fa",
              "offline": "#9ca3af"}


def tray_status(view, adb_ok=True, busy=False):
    """(kind, count) the panel icon shows. Pure."""
    if not adb_ok:
        return "missing", 0
    if busy:
        return "busy", 0
    online = sum(1 for r in view or () if r.get("online"))
    return ("ok", online) if online else ("none", 0)


def _draw_status(size, kind, count, dark):
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    u = size / 64.0
    ink = QColor("#f8fafc" if dark else "#1f2937")
    pen = QPen(ink)
    pen.setWidthF(4.2 * u)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    # phone body and speaker slot
    p.drawRoundedRect(QRect(int(14 * u), int(4 * u), int(28 * u),
                            int(48 * u)), 6 * u, 6 * u)
    p.drawLine(int(24 * u), int(10 * u), int(32 * u), int(10 * u))
    # status badge, ringed in the panel colour so it reads on any wallpaper
    badge = QRect(int(30 * u), int(30 * u), int(32 * u), int(32 * u))
    p.setBrush(QColor(STATUS_COLORS.get(kind, STATUS_COLORS["missing"])))
    ring = QPen(QColor("#111827" if dark else "#ffffff"))
    ring.setWidthF(3 * u)
    p.setPen(ring)
    p.drawEllipse(badge)
    text = {"ok": str(count) if count < 10 else "9+", "busy": "\u2026",
            "none": "0", "missing": "!"}.get(kind, "")
    if text:
        f = QFont()
        f.setBold(True)
        f.setPixelSize(int((20 if len(text) == 1 else 15) * u))
        p.setFont(f)
        p.setPen(QPen(QColor("white")))
        p.drawText(badge, Qt.AlignCenter, text)
    p.end()
    return pm


def status_icon(kind, count=0):
    dark = system_is_dark()
    key = ("status", kind, count, dark)
    if key not in _icon_cache:
        icon = QIcon()
        for size in (32, 64, 128):
            icon.addPixmap(_draw_status(size, kind, count, dark))
        _icon_cache[key] = icon
    return _icon_cache[key]


def dot_icon(state):
    """Small coloured dot for a device row: online/waiting/paused/offline."""
    key = ("dot", state)
    if key not in _icon_cache:
        pm = QPixmap(32, 32)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(DOT_COLORS.get(state, DOT_COLORS["offline"])))
        p.drawEllipse(8, 8, 16, 16)
        p.end()
        _icon_cache[key] = QIcon(pm)
    return _icon_cache[key]


# Standard freedesktop icon names, first one the theme has wins. Missing
# icons simply leave the item without one - never a broken image.
MENU_ICONS = {
    "mirror": ("video-display", "computer"),
    "dex": ("computer", "video-display"),
    "dex_hdmi": ("video-display", "camera-video"),
    "screen_off": ("system-lock-screen", "display-brightness-symbolic"),
    "screen_on": ("display-brightness-symbolic", "weather-clear"),
    "input": ("input-keyboard", "input-mouse"),
    "kbd_settings": ("preferences-desktop-keyboard", "input-keyboard"),
    "screenshot": ("camera-photo", "applets-screenshooter"),
    "record": ("media-record",),
    "info": ("dialog-information", "help-about"),
    "rename": ("document-edit", "accessories-text-editor"),
    "to_wireless": ("network-wireless",),
    "disconnect": ("network-offline", "media-eject"),
    "reconnect_now": ("view-refresh",),
    "forget": ("edit-delete", "user-trash"),
    "reconnect_all": ("view-refresh",),
    "add_device": ("list-add",),
    "usb_connect": ("drive-removable-media", "media-removable"),
    "pair_code": ("dialog-password", "network-wireless"),
    "pair_qr": ("camera-web", "camera-photo"),
    "disconnect_all": ("network-offline",),
    "install_apk": ("system-software-install", "package-x-generic"),
    "drop_zone": ("document-open", "folder"),
    "settings": ("preferences-system", "emblem-system"),
    "doctor": ("utilities-system-monitor", "system-run"),
    "open_log": ("text-x-generic", "accessories-text-editor"),
    "check_updates": ("software-update-available", "view-refresh"),
    "update_now": ("software-update-urgent", "software-update-available"),
    "whats_new": ("help-about", "dialog-information"),
    "about": ("help-about", "dialog-information"),
    "quit": ("application-exit", "system-shutdown"),
}


COMMON_ICON_THEMES = ("Yaru", "Adwaita", "breeze", "Papirus", "elementary",
                      "Humanity", "gnome")


def desktop_icon_theme(run=subprocess.run, exists=os.path.isdir):
    """The desktop's icon theme when Qt does not know it (qt5ct without a
    theme, a bare session): GNOME's setting first, then a common theme."""
    try:
        out = run(["gsettings", "get", "org.gnome.desktop.interface",
                   "icon-theme"], capture_output=True, text=True,
                  timeout=3).stdout.strip().strip("'\"")
        if out:
            return out
    except (OSError, subprocess.SubprocessError):
        pass
    for name in COMMON_ICON_THEMES:
        for base in ("/usr/share/icons", os.path.expanduser("~/.icons"),
                     os.path.expanduser("~/.local/share/icons")):
            if exists(os.path.join(base, name)):
                return name
    return ""


def ensure_icon_theme():
    """Give Qt an icon theme so menu items get their icons. Never raises."""
    if IS_WINDOWS or IS_MACOS:
        return
    try:
        if QIcon.themeName() and QIcon.themeName() != "hicolor":
            return
        name = desktop_icon_theme()
        if name:
            QIcon.setThemeName(name)
        if not QIcon.fallbackThemeName():
            QIcon.setFallbackThemeName("hicolor")
    except Exception:
        pass


def theme_icon(key):
    for name in MENU_ICONS.get(key, ()):
        icon = QIcon.fromTheme(name)
        if not icon.isNull():
            return icon
    return QIcon()


def link_text(row, paused=False):
    """'USB + Wi-Fi' style link tag; tells when wireless is paused."""
    usb, net = bool(row.get("usb_target")), bool(row.get("net_target"))
    if usb and net:
        text = "USB + Wi-Fi"
    elif usb:
        text = "USB"
    elif net:
        text = "Wi-Fi"
    else:
        text = ""
    if paused and not net:
        extra = tr("اللاسلكي موقوف", "Wi-Fi paused")
        text = f"{text} \u00b7 {extra}" if text else extra
    return text


def device_title(row, paused=False):
    """Menu title of a device: name, battery, link."""
    parts = [row.get("label") or row.get("serial") or "?"]
    if row.get("battery") is not None:
        parts.append(f"{row['battery']}%")
    link = link_text(row, paused)
    if link:
        parts.append(link)
    return "   \u00b7   ".join(parts)


def menu_summary(view, suspended=()):
    """Header line: '2 connected · 1 paused · 1 offline'. Pure."""
    paused_set = {norm_serial(x) for x in suspended}
    online = waiting = paused = offline = 0
    for r in view or ():
        if r.get("online"):
            online += 1
        elif r.get("state") in ("unauthorized", "offline"):
            waiting += 1
        elif norm_serial(r.get("serial")) in paused_set or r.get("suspended"):
            paused += 1
        else:
            offline += 1
    bits = []
    if online:
        bits.append(tr(f"{online} متصل", f"{online} connected"))
    if waiting:
        bits.append(tr(f"{waiting} ينتظر", f"{waiting} waiting"))
    if paused:
        bits.append(tr(f"{paused} موقوف", f"{paused} paused"))
    if offline:
        bits.append(tr(f"{offline} غير متصل", f"{offline} offline"))
    if not bits:
        return tr("لا توجد أجهزة بعد", "No devices yet")
    return "  \u00b7  ".join(bits)


# --- Automatic reconnection -------------------------------------------------
# Every dropped wireless link comes back by itself, whatever dropped it
# (network, sleep, adb server restart, phone reboot, IP change), unless the
# user disconnected that phone here or in the CLI: that pause holds until
# they reconnect it, even when adb re-attaches the phone on its own after a
# Wi-Fi rejoin. The watch service (Linux) and the tray share one lock, so
# they never race for the same phone.
HEAL_TICK_SEC = 5
HEAL_BACKOFF_SEC = (5, 10, 20, 40, 60)   # per phone, while it stays away
HEAL_LOCK_FILE = (os.path.join(tempfile.gettempdir(),
                               f"adbconnect.{os.getuid()}.lock")
                  if hasattr(os, "getuid") else "")


def heal_backoff(fails):
    return HEAL_BACKOFF_SEC[min(max(fails, 0), len(HEAL_BACKOFF_SEC) - 1)]


def heal_key(row):
    return norm_serial(row.get("serial")) or row.get("known_target") or ""


def heal_plan(view, suspended, state, now):
    """Rows whose wireless link should be restored now.

    A phone qualifies when it has a known address but no live wireless link
    - also while it sits on USB, so the cable can be pulled at any moment -
    is not paused by the user and is not waiting out its backoff.
    """
    due = []
    for r in view or ():
        if r.get("net_target") or not r.get("known_target"):
            continue
        if r.get("state") == "unauthorized":
            continue                    # needs the user's tap on the phone
        if norm_serial(r.get("serial")) in suspended:
            continue
        _, next_at = state.get(heal_key(r), (0, 0.0))
        if now >= next_at:
            due.append(r)
    return due


def wireless_links_of(serial, devices, serials):
    """Every live wireless transport of one phone (it can have several:
    an ip:port link and adb's own mDNS link)."""
    want = norm_serial(serial)
    out = []
    for d in devices or ():
        t = d.get("serial", "")
        if d.get("state") != "device" or not is_network_target(t):
            continue
        if t.upper().startswith(f"ADB-{want}-") \
                or norm_serial((serials or {}).get(t)) == want:
            out.append(t)
    return out


class heal_lock:
    """Non-blocking share of the CLI's lock; True when this side holds it."""

    def __enter__(self):
        self.fd = None
        if not HEAL_LOCK_FILE or IS_WINDOWS:
            return True
        try:
            import fcntl
            self.fd = os.open(HEAL_LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False                # the watch service is on it

    def __exit__(self, *exc):
        if self.fd is not None:
            os.close(self.fd)
        return False


def collect_state():
    """One snapshot of the world, already de-duplicated. Runs off the GUI thread."""
    devices = list_devices()
    serial_by_target, batteries, sdk_by_target = {}, {}, {}
    for d in devices:
        if d["state"] != "device":
            continue
        probe = probe_device(d["serial"])
        if probe["serial"]:
            serial_by_target[d["serial"]] = probe["serial"]
        if probe["battery"] is not None:
            batteries[d["serial"]] = probe["battery"]
        if probe["sdk"] is not None:
            sdk_by_target[d["serial"]] = probe["sdk"]
    cached = cached_entries()
    mdns = mdns_entries()
    suspended = suspended_serials()
    return {
        "devices": devices,
        "cached": cached,
        "mdns": mdns,
        "suspended": suspended,
        "batteries": batteries,
        "sdks": sdk_by_target,
        "serials": serial_by_target,
        "view": merge_device_view(devices, serial_by_target, cached, mdns,
                                 suspended, S.get("aliases"), batteries),
        "dark": system_is_dark(),
    }


class SettingsDialog(QDialog):
    """Every user-facing setting, grouped, validated and round-tripped.

    `self.fields` maps a settings key to its widget. That is what the tests
    iterate over, so a new key cannot silently stay out of the dialog.
    """

    watch_restarted = pyqtSignal(bool)
    # keys that exist in settings.json but are machine state, not preferences
    INTERNAL_KEYS = frozenset({"dropzone_geometry", "aliases"})

    def __init__(self):
        super().__init__()
        self.setWindowTitle(tr("الإعدادات - ADB Wireless",
                               "Settings - ADB Wireless"))
        self.setMinimumWidth(560)   # all four tab titles visible in English
        self.fields = {}
        self._initial_watch = int(S.get("watch_interval_sec"))
        lay = QVBoxLayout(self)
        tabs = QTabWidget()
        tabs.addTab(self._general_tab(), tr("عام", "General"))
        tabs.addTab(self._connection_tab(), tr("الاتصال", "Connection"))
        tabs.addTab(self._mirror_tab(), tr("الشاشة و DeX", "Mirror and DeX"))
        if sys.platform.startswith("linux"):
            tabs.addTab(self._capture_tab(), tr("التقاط HDMI", "HDMI capture"))
        lay.addWidget(tabs)

        self.error = QLabel("")
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color:#e74c3c")
        lay.addWidget(self.error)
        # show a bad (or empty) value immediately, not only on Save
        self._validate_live()

        row = QHBoxLayout()
        ok = QPushButton(tr("حفظ", "Save"))
        cancel = QPushButton(tr("إلغاء", "Cancel"))
        ok.clicked.connect(self.save)
        cancel.clicked.connect(self.reject)
        row.addStretch(1)
        row.addWidget(ok)
        row.addWidget(cancel)
        lay.addLayout(row)
        self.watch_restarted.connect(self._on_watch_restarted)

    # --- widget builders (one entry in self.fields per setting) ----------
    def _check(self, form, key, label, tip=""):
        w = QCheckBox(label)
        w.setChecked(bool(S.get(key)))
        if tip:
            w.setToolTip(tip)
        self.fields[key] = w
        # span both columns: in the field column alone a long label was
        # cut off ("Reconnect automatically when...")
        form.addRow(w)
        return w

    def _spin(self, form, key, lo, hi, label):
        w = QSpinBox()
        w.setRange(lo, hi)
        w.setValue(int(S.get(key)))
        self.fields[key] = w
        form.addRow(label, w)
        return w

    def _combo(self, form, key, label, options, current=None):
        w = QComboBox()
        for text, data in options:
            w.addItem(text, data)
        want = S.get(key) if current is None else current
        idx = w.findData(want)
        w.setCurrentIndex(idx if idx >= 0 else 0)
        self.fields[key] = w
        form.addRow(label, w)
        return w

    def _line(self, form, key, label, placeholder=""):
        w = QLineEdit(str(S.get(key) or ""))
        if placeholder:
            w.setPlaceholderText(placeholder)
        self.fields[key] = w
        form.addRow(label, w)
        return w

    # --- tabs -------------------------------------------------------------
    def _general_tab(self):
        page = QWidget()
        form = QFormLayout(page)
        self._combo(form, "lang", tr("اللغة", "Language"),
                    [("العربية", "ar"), ("English", "en")])
        self._check(form, "check_updates",
                    tr("فحص وجود تحديثات للمشروع",
                       "Check for project updates"))
        self._check(form, "show_dropzone",
                    tr("إظهار منطقة إفلات APK عند البدء",
                       "Show APK drop-zone on startup"))
        return page

    def _connection_tab(self):
        page = QWidget()
        form = QFormLayout(page)
        self._check(form, "auto_reconnect",
                    tr("إعادة الاتصال تلقائيًا عند الانقطاع",
                       "Reconnect automatically when a link drops"))
        self._combo(form, "transport", tr("نوع النقل للشاشة",
                                          "Video transport"),
                    [(tr("تلقائي (USB أولًا)", "Auto (USB first)"), "auto"),
                     ("USB", "usb"), (tr("لاسلكي", "Wi-Fi"), "wifi")])
        self._check(form, "failover",
                    tr("التحويل إلى واي فاي عند نزع الكابل",
                       "Fail over to Wi-Fi when the cable is unplugged"))
        self._spin(form, "poll_interval_sec", 3, 120,
                   tr("فحص الأجهزة كل (ثانية)", "Poll devices every (sec)"))
        self._spin(form, "watch_interval_sec", 5, 600,
                   tr("مراقبة خدمة adbwatch كل (ثانية)",
                      "Watch service interval (sec)"))
        self._spin(form, "start_port", 1024, 65535,
                   tr("منفذ البداية", "Start port"))
        self._spin(form, "max_retries", 1, 10,
                   tr("محاولات الاتصال", "Connect retries"))
        self._spin(form, "connect_timeout_sec", 4, 120,
                   tr("مهلة الاتصال (ثانية)", "Connect timeout (sec)"))

        self.restart_note = QLabel(
            tr("تغيير فاصل المراقبة يسري بعد إعادة تشغيل خدمة adbwatch.",
               "A new watch interval applies after the adbwatch service "
               "restarts."))
        self.restart_note.setWordWrap(True)
        self.restart_watch_btn = QPushButton(
            tr("إعادة تشغيل خدمة المراقبة الآن",
               "Restart the watch service now"))
        self.restart_watch_btn.clicked.connect(self.restart_watch_service)
        self.restart_note.hide()
        self.restart_watch_btn.hide()
        form.addRow(self.restart_note)
        form.addRow(self.restart_watch_btn)
        self.fields["watch_interval_sec"].valueChanged.connect(
            self._watch_changed)
        return page

    def _mirror_tab(self):
        page = QWidget()
        form = QFormLayout(page)
        self._check(form, "auto_scrcpy",
                    tr("تشغيل الشاشة تلقائيًا عند الاتصال",
                       "Auto-launch scrcpy on connect"))
        self._check(form, "low_latency",
                    tr("وضع اللعب: أقل تأخير ممكن للشاشة (60 إطارًا)",
                       "Gaming: lowest mirror latency (60 fps)"))
        self._check(
            form, "hid_mode",
            tr("الكيبورد كجهاز حقيقي في الهاتف (UHID)",
               "Keyboard as a real device on the phone (UHID)"),
            tr("يحاكي كيبورد USB حقيقيًا، تمامًا كتوصيله بكيبل OTG،\n"
               "ويرسل المفاتيح حين تكون نافذة العرض هي النشطة.\n"
               "الماوس يبقى على سلوك scrcpy الافتراضي: مؤشر حر على الكمبيوتر\n"
               "لا يُلتقط أبدًا، والنقر والسحب داخل نافذة العرض\n"
               "يعملان كلمس على الهاتف.\n"
               "لماوس حقيقي في الهاتف استخدم «إدخال فقط».\n"
               "يتطلب scrcpy 2.4 أو أحدث، ويسري على العرض الجديد.",
               "Simulates a real USB keyboard, exactly like plugging it in "
               "with an OTG cable; keys go to the phone while the mirror "
               "window is focused.\nThe mouse keeps scrcpy's default: free "
               "pointer on the computer, never captured, and clicks/drags "
               "inside the mirror window work like touches on the phone.\n"
               "For a real mouse on the phone use Input only.\n"
               "Needs scrcpy 2.4+. Applies to the next mirror launch."))
        self._check(form, "dex_profile",
                    tr("ملف DeX: نقر يمين وتمرير التطبيقات",
                       "DeX profile: right click and app hand-back"))
        self._line(form, "desktop_size",
                   tr("مقاس الشاشة الافتراضية", "Virtual display size"),
                   "1920x1080")
        self._spin(form, "desktop_dpi", 72, 640,
                   tr("كثافة الشاشة الافتراضية (DPI)",
                      "Virtual display density (DPI)"))
        self._line(
            form, "scrcpy_args", tr("خيارات scrcpy", "scrcpy args"),
            tr("--video-bit-rate 16M --max-size 1280 (يتقدم على الوضع التلقائي)",
               "--video-bit-rate 16M --max-size 1280 (wins over the profile)"))
        self.conflict_note = QLabel("")
        self.conflict_note.setWordWrap(True)
        self.conflict_note.setStyleSheet("color:#e67e22")
        form.addRow(self.conflict_note)
        self.fields["scrcpy_args"].textChanged.connect(self._args_changed)
        self._args_changed(self.fields["scrcpy_args"].text())
        self.fields["desktop_size"].textChanged.connect(
            lambda _=None: self._validate_live())
        self.fields["desktop_dpi"].valueChanged.connect(
            lambda _=None: self._validate_live())
        return page

    def _capture_tab(self):
        page = QWidget()
        form = QFormLayout(page)
        options = [(tr("تلقائي", "Automatic"), "auto")]
        for dev, name, _index in capture_devices():
            options.append((f"{name} ({dev})", dev))
        current = S.get("capture_device") or "auto"
        if all(data != current for _, data in options):
            options.append((f"{current} ({tr('غير موجود', 'missing')})",
                            current))
        self._combo(form, "capture_device",
                    tr("بطاقة الالتقاط", "Capture card"), options)
        self._line(form, "capture_size", tr("مقاس الالتقاط", "Capture size"),
                   "1920x1080")
        self._spin(form, "capture_fps", 1, 240,
                   tr("معدل الإطارات", "Frame rate"))
        return page

    # --- live feedback and save ------------------------------------------
    def _watch_changed(self, _value=None):
        changed = int(self.fields["watch_interval_sec"].value()) \
            != self._initial_watch
        show = changed and sys.platform.startswith("linux") \
            and bool(shutil.which("systemctl"))
        self.restart_note.setVisible(show)
        self.restart_watch_btn.setVisible(show)

    def _args_changed(self, text):
        bad = desktop_conflict(text)
        if bad:
            self.conflict_note.setText(
                tr(f"الخيار {bad} لا يتوافق مع الشاشة الافتراضية - ستُرفض "
                   f"الشاشة الافتراضية.",
                   f"{bad} cannot be combined with a virtual display - "
                   f"the desktop mode will refuse to start."))
        else:
            self.conflict_note.setText("")

    def _validate_live(self):
        size = self.fields["desktop_size"].text().strip()
        dpi = self.fields["desktop_dpi"].value()
        if display_spec(size, dpi) is None:
            self.error.setText(
                tr("مقاس الشاشة الافتراضية غير صالح: استخدم مثل 1920x1080 "
                   "وكثافة بين 72 و640.",
                   "Invalid virtual display size: use e.g. 1920x1080 and a "
                   "density between 72 and 640."))
        else:
            self.error.setText("")

    def _valid(self):
        size = self.fields["desktop_size"].text().strip()
        dpi = self.fields["desktop_dpi"].value()
        if display_spec(size, dpi) is None:
            self.error.setText(
                tr("مقاس الشاشة الافتراضية غير صالح: استخدم مثل 1920x1080 "
                   "وكثافة بين 72 و640.",
                   "Invalid virtual display size: use e.g. 1920x1080 and a "
                   "density between 72 and 640."))
            return False
        if "capture_size" in self.fields:
            cap = self.fields["capture_size"].text().strip()
            if not re.fullmatch(r"\d{3,5}x\d{3,5}", cap):
                self.error.setText(
                    tr("مقاس الالتقاط غير صالح: استخدم مثل 1920x1080.",
                       "Invalid capture size: use e.g. 1920x1080."))
                return False
        self.error.setText("")
        return True

    def _apply_fields(self):
        """Write every widget into S; returns True when the language changed."""
        lang_before = S.get("lang")
        for key, w in self.fields.items():
            if isinstance(w, QCheckBox):
                value = w.isChecked()
            elif isinstance(w, QSpinBox):
                value = w.value()
            elif isinstance(w, QComboBox):
                value = w.currentData()
            else:
                value = w.text().strip()
            S.set(key, value)
        S.save()
        return S.get("lang") != lang_before

    def save(self):
        if not self._valid():
            return
        lang_changed = self._apply_fields()
        self._initial_watch = int(S.get("watch_interval_sec"))
        if _tray_ref is not None:
            _tray_ref.apply_settings(lang_changed=lang_changed)
        self.accept()

    def restart_watch_service(self):
        """Save first, then restart in a worker; the dialog stays usable."""
        if not self._valid():
            return
        lang_changed = self._apply_fields()
        if _tray_ref is not None:
            _tray_ref.apply_settings(lang_changed=lang_changed)
        self._initial_watch = int(S.get("watch_interval_sec"))
        self.restart_watch_btn.setEnabled(False)
        self.restart_note.setText(tr("جارٍ إعادة تشغيل خدمة المراقبة...",
                                     "Restarting the watch service..."))

        def job():
            try:
                r = subprocess.run(
                    ["systemctl", "--user", "restart", "adbwatch"],
                    capture_output=True, text=True, timeout=20)
                ok = r.returncode == 0
            except Exception:
                ok = False
            self.watch_restarted.emit(ok)
        threading.Thread(target=job, daemon=True).start()

    def _on_watch_restarted(self, ok):
        self.restart_watch_btn.setEnabled(True)
        if ok:
            self.restart_watch_btn.hide()
        self.restart_note.setText(
            tr("أُعيد تشغيل خدمة المراقبة وسري الفاصل الجديد.",
               "The watch service restarted and the new interval is live.")
            if ok else
            tr("تعذر إعادة تشغيل خدمة المراقبة - راجع السجل.",
               "Could not restart the watch service - see the log."))


class AboutDialog(QDialog):
    """Version, install kind, tool versions and the project links."""

    versions_ready = pyqtSignal(object)

    def __init__(self, versions=None):
        super().__init__()
        self.setWindowTitle(tr("حول ADB Wireless Manager",
                               "About ADB Wireless Manager"))
        self.setMinimumWidth(470)
        lay = QVBoxLayout(self)
        title = QLabel(f"<h3>{APP_NAME}</h3>")
        title.setTextFormat(Qt.RichText)
        lay.addWidget(title)
        summary = QLabel(
            f"{tr('النسخة', 'Version')}: v{__version__}<br>"
            f"{tr('طريقة التثبيت', 'Install kind')}: {install_kind()}<br>"
            # LRE..PDF: in Arabic a bare path was mirrored ("home/user/.../")
            f"{tr('المسار', 'Path')}: ‪{APP_ROOT}‬")
        summary.setTextFormat(Qt.RichText)
        summary.setWordWrap(True)
        summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.summary_label = summary
        lay.addWidget(summary)
        self.versions = QLabel(tr("جارٍ قراءة إصدارات الأدوات...",
                                  "Reading tool versions..."))
        self.versions.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.versions)
        links = QLabel(
            f'<a href="{REPO_URL}/releases">{tr("الإصدارات", "Releases")}</a>'
            f' &nbsp; <a href="{REPO_URL}/blob/main/CHANGELOG.md">'
            f'{tr("سجل التغييرات", "Changelog")}</a>'
            f' &nbsp; <a href="{REPO_URL}/issues">'
            f'{tr("المشكلات", "Issues")}</a>')
        links.setTextFormat(Qt.RichText)
        links.setOpenExternalLinks(True)
        lay.addWidget(links)
        row = QHBoxLayout()
        self.update_btn = QPushButton(tr("التحقق من التحديثات",
                                         "Check for updates"))
        self.update_btn.clicked.connect(self.check_updates)
        close = QPushButton(tr("إغلاق", "Close"))
        close.clicked.connect(self.accept)
        row.addWidget(self.update_btn)
        row.addStretch(1)
        row.addWidget(close)
        lay.addLayout(row)
        self.versions_ready.connect(self.set_versions)
        if versions is not None:
            self.set_versions(versions)
        else:
            from PyQt5.QtCore import QTimer
            QTimer.singleShot(0, self._load_versions)

    def _load_versions(self):
        def work():
            lines = []
            for label, argv in (("adb", ["adb", "version"]),
                                ("scrcpy", ["scrcpy", "--version"]),
                                ("ffplay", ["ffplay", "-version"])):
                out = sh(argv, 6)
                first = next((ln.strip() for ln in out.splitlines()
                              if ln.strip()), "")
                lines.append(f"{label}: "
                             f"{first or tr('غير مثبت', 'not installed')}")
            self.versions_ready.emit(lines)
        threading.Thread(target=work, daemon=True).start()

    def set_versions(self, lines):
        self.versions.setText("<br>".join(lines))

    def check_updates(self):
        if _tray_ref is not None:
            _tray_ref.check_updates(manual=True)
        else:
            open_url(f"{REPO_URL}/releases")


class PairDialog(QDialog):
    """Pair a phone by scanning a QR, or by typing the phone's code.

    Every network call runs in a worker and lands here through a signal:
    the dialog never freezes, and it connects the phone it paired - not the
    first phone mDNS happens to advertise.
    """

    scan_done = pyqtSignal()               # paired + connected -> accept
    scan_status_ready = pyqtSignal(str)    # worker -> scan status label
    pair_status_ready = pyqtSignal(str)    # worker -> code status label
    scan_finished = pyqtSignal(bool)       # worker -> retry / close
    readiness_ready = pyqtSignal(object)   # worker -> readiness checklist
    pair_result = pyqtSignal(bool, str)    # worker -> final result
    scan_targets_ready = pyqtSignal(object)  # worker -> mDNS find result

    SCAN_SECONDS = 180
    CONNECT_WAIT_SECONDS = 30
    PAIR_CLOSE_MS = 1500      # let the result be read, then close like scan

    def __init__(self, start_tab="code"):
        super().__init__()
        self._stop_scan = False
        self._scan_started = False
        self._scan_auto_started = False
        self._scan_deadline = 0.0
        self._readiness_busy = False
        self._pair_busy = False
        self.scan_done.connect(self.accept)
        self.scan_status_ready.connect(self._set_scan_status_text)
        self.pair_status_ready.connect(self._set_pair_status_text)
        self.readiness_ready.connect(self._on_readiness)
        self.pair_result.connect(self._on_pair_result)
        self.scan_finished.connect(self._on_scan_finished)
        self.scan_targets_ready.connect(self._on_scan_targets)
        self.setWindowTitle(tr("اقتران لاسلكي (أندرويد 11+)",
                               "Wireless pairing (Android 11+)"))
        self.setMinimumWidth(470)
        self.resize(520, 690)
        lay = QVBoxLayout(self)

        self.readiness = QLabel(tr("جارٍ فحص الجهاز...", "Checking the device..."))
        self.readiness.setWordWrap(True)
        self.readiness.setTextFormat(Qt.RichText)
        lay.addWidget(self.readiness)
        row_r = QHBoxLayout()
        btn_refresh = QPushButton(tr("إعادة الفحص", "Re-check"))
        btn_refresh.clicked.connect(self.refresh_readiness)
        row_r.addStretch(1)
        row_r.addWidget(btn_refresh)
        lay.addLayout(row_r)

        tabs = QTabWidget()

        # --- Scan QR (first: it is the one-step path) ---
        self._scan_tab = QWidget()
        sl = QVBoxLayout(self._scan_tab)
        steps = QLabel(tr(
            "1. على الهاتف: خيارات المطوّر > التصحيح اللاسلكي > "
            "«إقران الجهاز برمز QR»\n"
            "2. امسح هذا الرمز بكاميرا الهاتف\n"
            "3. انتظر حتى يكتمل الاقتران والاتصال",
            "1. On the phone: Developer options > Wireless debugging > "
            "'Pair device with QR code'\n"
            "2. Scan this code with the phone\n"
            "3. Wait for pairing and connecting to finish"))
        steps.setWordWrap(True)
        sl.addWidget(steps)
        self.scan_qr_img = QLabel()
        self.scan_qr_img.setAlignment(Qt.AlignCenter)
        self.scan_qr_img.setMinimumHeight(290)
        sl.addWidget(self.scan_qr_img)
        self.scan_creds = QLabel()
        self.scan_creds.setWordWrap(True)
        sl.addWidget(self.scan_creds)
        self.scan_status = QLabel(tr("بانتظار مسح الهاتف للرمز...",
                                     "Waiting for the phone to scan..."))
        self.scan_status.setWordWrap(True)
        sl.addWidget(self.scan_status)
        self.countdown = QLabel("")
        sl.addWidget(self.countdown)
        self.retry_btn = QPushButton(tr("إعادة المحاولة", "Try again"))
        self.retry_btn.clicked.connect(self.retry_scan)
        self.retry_btn.hide()
        sl.addWidget(self.retry_btn)
        sl.addStretch(1)
        tabs.addTab(self._scan_tab, tr("مسح QR", "Scan QR"))

        # --- Pairing code (second) ---
        code_w = QWidget()
        cl = QVBoxLayout(code_w)
        hint = QLabel(tr(
            "على الهاتف: خيارات المطوّر > التصحيح اللاسلكي > "
            "«الإقران برمز».\n"
            "أدخل عنوان الاقتران والرمز الظاهر على شاشة الهاتف.",
            "On phone: Developer options > Wireless debugging > Pair with "
            "code.\nEnter the pairing address and code shown on the phone."))
        hint.setWordWrap(True)
        cl.addWidget(hint)
        row1 = QHBoxLayout()
        self.addr = QLineEdit()
        self.addr.setPlaceholderText(tr("العنوان مثل 192.168.1.5:37843",
                                        "Address e.g. 192.168.1.5:37843"))
        self.find_btn = QPushButton(tr("بحث", "Find"))
        self.find_btn.clicked.connect(self.scan)
        row1.addWidget(self.addr, 1)
        row1.addWidget(self.find_btn)
        cl.addLayout(row1)
        row2 = QHBoxLayout()
        self.code = QLineEdit()
        self.code.setPlaceholderText(tr("رمز من 6 أرقام", "6-digit code"))
        self.code.setMaxLength(6)
        self.code.setValidator(QIntValidator(0, 999999, self))
        row2.addWidget(self.code, 1)
        cl.addLayout(row2)
        self.pair_btn = QPushButton(tr("اقتران واتصال", "Pair and connect"))
        self.pair_btn.clicked.connect(self.pair)
        self.close_btn = QPushButton(tr("إغلاق", "Close"))
        self.close_btn.clicked.connect(self.reject)
        rowb = QHBoxLayout()
        rowb.addStretch(1)
        rowb.addWidget(self.pair_btn)
        rowb.addWidget(self.close_btn)
        cl.addLayout(rowb)
        self.pair_status = QLabel("")
        self.pair_status.setWordWrap(True)
        cl.addWidget(self.pair_status)
        cl.addStretch(1)
        tabs.addTab(code_w, tr("الاقتران برمز", "Pairing code"))

        self._tabs = tabs
        lay.addWidget(tabs)
        idx = {"scan": 0, "qr": 0, "code": 1}.get(start_tab, 1)
        tabs.setCurrentIndex(idx)
        tabs.currentChanged.connect(self._on_tab_changed)

        self._new_scan_credentials()

        from PyQt5.QtCore import QTimer
        self._t = QTimer(self)
        self._t.timeout.connect(self.refresh_readiness)
        self._t.start(4000)
        self._countdown_timer = QTimer(self)
        self._countdown_timer.timeout.connect(self._tick_countdown)
        self._countdown_timer.start(1000)
        self._close_timer = QTimer(self)
        self._close_timer.setSingleShot(True)
        self._close_timer.timeout.connect(self.accept)
        # never call adb from the constructor: the first look happens once
        # the dialog is on screen and the event loop can deliver the result
        QTimer.singleShot(0, self.refresh_readiness)
        QTimer.singleShot(0, lambda: self._on_tab_changed(
            self._tabs.currentIndex()))

    # --- scan tab ---------------------------------------------------------
    def _new_scan_credentials(self):
        self._scan_name, self._scan_pwd = gen_pair_creds()
        self.scan_uri = build_pairing_uri(self._scan_name, self._scan_pwd)
        pm = make_qr_pixmap(self.scan_uri)
        if pm is not None:
            self.scan_qr_img.setPixmap(pm)
        else:
            self.scan_qr_img.setText(
                tr("مكتبة qrcode غير مثبتة:\npip install qrcode[pil]",
                   "qrcode lib missing:\npip install qrcode[pil]"))
        self.scan_creds.setText(
            f"{tr('اسم الخدمة', 'Service')}: {self._scan_name}    "
            f"{tr('الرمز', 'Code')}: {self._scan_pwd}")

    def _on_tab_changed(self, index):
        if index == 0 and not self._scan_auto_started:
            self._scan_auto_started = True
            self.start_scan()

    def retry_scan(self):
        """New credentials, a fresh QR, and a new scan window."""
        self.start_scan(new_creds=True)

    def start_scan(self, new_creds=False):
        if new_creds:
            self._new_scan_credentials()
        self._stop_scan = False
        self._scan_started = True
        self._scan_deadline = time.time() + self.SCAN_SECONDS
        self.retry_btn.hide()
        self._set_scan_status_text(tr("بانتظار مسح الهاتف للرمز...",
                                      "Waiting for the phone to scan..."))
        threading.Thread(target=self.scan_watch_loop, daemon=True).start()

    def _tick_countdown(self):
        if not self._scan_started:
            return
        left = max(0, int(self._scan_deadline - time.time()))
        if left:
            self.countdown.setText(
                tr(f"الوقت المتبقي: {left // 60}:{left % 60:02d}",
                   f"Time left: {left // 60}:{left % 60:02d}"))
        else:
            self.countdown.setText(tr("انتهى الوقت", "Time is up"))

    def _set_scan_status_text(self, text):
        self.scan_status.setText(text)

    def _set_pair_status_text(self, text):
        self.pair_status.setStyleSheet("")
        self.pair_status.setText(text)

    def _on_scan_finished(self, ok):
        self._scan_started = False
        if not ok:
            self.countdown.setText("")
            self.retry_btn.show()

    def scan_watch_loop(self, name=None, pwd=None):
        """Watch mDNS, pair, then connect the phone that just paired.

        Returns True when the link was verified. The scan only ever leaves
        through `scan_finished`, so a failure always restores the dialog
        instead of leaving it on "pairing..." forever.
        """
        name = name or self._scan_name
        pwd = pwd or self._scan_pwd
        deadline = time.time() + self.SCAN_SECONDS
        paired_addr = None
        warned, out = None, ""
        log(f"qr: waiting for {name} to be scanned")
        while time.time() < deadline:
            if self._stop_scan:
                return False
            out = mdns_services(6, ("_adb-tls-pairing._tcp",))
            addr = find_pairing_service(out, name)
            if addr:
                log(f"qr: {name} scanned, phone at {addr} - pairing")
                self.scan_status_ready.emit(
                    tr("تم العثور على الهاتف - جارٍ الاقتران...",
                       "Phone found - pairing..."))
                pout = sh(["adb", "pair", addr, pwd], 25)
                if "success" not in pout.lower():
                    reason = friendly_pair_error(pout)
                    log(f"qr: pair failed: {pout.strip()[:200]!r}")
                    self.scan_status_ready.emit(
                        tr(f"فشل الاقتران: {reason}",
                           f"Pairing failed: {reason}"))
                    self.scan_finished.emit(False)
                    return False
                paired_addr = addr
                break
            # a phone stuck on "Pairing device..." from an earlier code
            # cannot scan this one, and nothing on screen says why
            stale = stale_pairing_name(out, name)
            if stale and stale != warned:
                warned = stale
                log(f"qr: phone still on an old code ({stale})")
                self.scan_status_ready.emit(tr(
                    f"الهاتف ما زال على شاشة اقتران قديمة ({stale}): اضغط "
                    f"«إلغاء» على الهاتف ثم امسح هذا الرمز",
                    f"The phone is still on an old pairing screen ({stale}): "
                    f"tap Cancel on the phone, then scan this code"))
            time.sleep(1)
        if paired_addr is None:
            log(f"qr: {name} {'cancelled' if self._stop_scan else 'timed out'}"
                f" (adverts seen: {out.strip()[:200]!r})")
            if not self._stop_scan:
                self.scan_status_ready.emit(
                    tr("انتهت المهلة - لم يمسح الهاتف الرمز",
                       "Timed out - the phone did not scan the code"))
                self.scan_finished.emit(False)
            return False
        ok, msg = self._connect_paired_host(paired_addr,
                                            self.scan_status_ready.emit)
        log(f"qr: {'connected' if ok else 'connect failed'}: {msg}")
        if not ok:
            self.scan_status_ready.emit(msg)
            self.scan_finished.emit(False)
            return False
        self.scan_status_ready.emit(msg)
        notify(tr("تم الاقتران والاتصال", "Paired and connected"), msg)
        self.scan_finished.emit(True)
        self.scan_done.emit()
        return True

    def _connect_paired_host(self, paired_addr, status):
        """Connect and verify on the host that just paired. (ok, message).

        The connect advert lives on another port and appears a moment later,
        so wait for it - but only for the same host. Any other phone on the
        network is irrelevant here.
        """
        host = target_host(paired_addr)
        conn_addr = None
        deadline = time.time() + self.CONNECT_WAIT_SECONDS
        while time.time() < deadline and not self._stop_scan:
            out = mdns_services(6, ("_adb-tls-connect._tcp",))
            conn_addr = find_connect_service_for_host(out, host)
            if conn_addr:
                break
            time.sleep(1)
        if not conn_addr:
            return False, tr(
                f"تم الاقتران، لكن الهاتف على {host} لم يعلن خدمة اتصال - "
                f"أعد المحاولة",
                f"Paired, but the phone at {host} never advertised a connect "
                f"service - try again")
        status(tr(f"جارٍ الاتصال بـ {conn_addr}...",
                  f"Connecting to {conn_addr}..."))
        ok, serial, reason = connect_and_verify(conn_addr, "")
        if not ok:
            return False, tr(f"تم الاقتران، لكن الاتصال بـ {conn_addr} فشل: "
                             f"{reason}",
                             f"Paired, but connecting to {conn_addr} failed: "
                             f"{reason}")
        probe = probe_device(conn_addr)
        serial = norm_serial(serial) or probe["serial"]
        label = probe["model"] or serial or conn_addr
        if serial:
            # saved like any other phone, so it reconnects on its own; and
            # pairing means "I want this phone": drop an earlier pause, or
            # the watch loop would disconnect it again within seconds
            save_cache_entry(serial, conn_addr, label)
            suspend_del(serial)
        if _tray_ref is not None:
            _tray_ref.kick_refresh()
        return True, tr(f"متصل بـ {label} ({conn_addr})",
                        f"Connected to {label} ({conn_addr})")

    def done(self, r):
        self._stop_scan = True
        super().done(r)

    # --- readiness checklist (worker) ------------------------------------
    def refresh_readiness(self):
        """Start a background check; the QTimer never blocks the GUI."""
        if self._readiness_busy:
            return
        self._readiness_busy = True
        threading.Thread(target=self._readiness_worker, daemon=True).start()

    def _readiness_worker(self):
        try:
            usb = [d for d in list_devices() if d["usb"]]
            dev_state = None
            if usb:
                st = usb[0]["state"]
                dev_state = st if st in ("device", "unauthorized",
                                         "offline") else None
            wifi_dbg = None
            if dev_state == "device":
                wifi_dbg = get_wireless_debugging_enabled(usb[0]["serial"])
            items = evaluate_readiness(dev_state, wifi_dbg)
        except Exception as exc:            # a broken adb must not kill it
            log(f"readiness: {exc!r}")
            items = evaluate_readiness(None, None)
        finally:
            self._readiness_busy = False
        self.readiness_ready.emit(items)

    def _on_readiness(self, items):
        marks = {True: "<span style='color:#2ecc71'>[ OK ]</span>",
                 False: "<span style='color:#e74c3c'>[FAIL]</span>",
                 None: "<span style='color:#f39c12'>[TODO]</span>"}
        lang_en = S.get("lang") == "en"
        lines = [f"{marks[okk]} {en if lang_en else ar}"
                 for okk, ar, en in items]
        # "[ OK ]" is the first strong character, so Qt would lay the Arabic
        # text out left-to-right; a leading RLM makes the paragraph RTL
        self.readiness.setText(("" if lang_en else "‏")
                               + "<br>".join(lines))

    # --- code tab ---------------------------------------------------------
    def scan(self):
        """The mDNS Find button: `adb mdns services` in a worker."""
        self.find_btn.setEnabled(False)
        self.pair_status.setStyleSheet("")
        self.pair_status.setText(tr("جارٍ البحث...", "Searching..."))

        def work():
            try:
                targets = mdns_pairing_targets()
            except Exception as exc:
                log(f"pair find: {exc!r}")
                targets = []
            self.scan_targets_ready.emit(targets)
        threading.Thread(target=work, daemon=True).start()

    def _on_scan_targets(self, targets):
        self.find_btn.setEnabled(True)
        self.pair_status.setText("")
        if targets:
            name, ok = QInputDialog.getItem(
                self, tr("خدمات الاقتران", "Pairing services"),
                tr("اختر خدمة:", "Pick a service:"), targets, 0, False)
            if ok and name:
                self.addr.setText(name)
        else:
            self.pair_status.setText(
                tr("لا نتائج - افتح نافذة الإقران على الهاتف أولًا",
                   "Nothing found - open the pairing dialog on the phone "
                   "first"))

    def _set_code_inputs_enabled(self, enabled):
        for w in (self.addr, self.find_btn, self.code, self.pair_btn):
            w.setEnabled(enabled)

    def pair(self):
        addr = self.addr.text().strip()
        code = self.code.text().strip()
        if not re.match(r"^\S+:\d+$", addr) or not re.match(r"^\d{6}$", code):
            self.pair_status.setStyleSheet("color:#e74c3c")
            self.pair_status.setText(
                tr("تحقق من العنوان والرمز (6 أرقام)",
                   "Check the address and the 6-digit code"))
            return
        if self._pair_busy:
            return
        self._pair_busy = True
        self._stop_scan = False
        self._set_code_inputs_enabled(False)
        self.pair_btn.setText(tr("جارٍ الاقتران...", "Pairing..."))
        self.pair_status.setStyleSheet("")
        self.pair_status.setText(tr("جارٍ الاقتران...", "Pairing..."))
        threading.Thread(target=self._pair_worker, args=(addr, code),
                         daemon=True).start()

    def _pair_worker(self, addr, code):
        out = sh(["adb", "pair", addr, code], 25)
        if "success" not in out.lower():
            reason = friendly_pair_error(out)
            self.pair_result.emit(
                False, tr(f"فشل الاقتران: {reason}",
                          f"Pairing failed: {reason}"))
            return
        self.pair_status_ready.emit(
            tr("تم الاقتران - بانتظار خدمة الاتصال...",
               "Paired - waiting for the connect service..."))
        ok, msg = self._connect_paired_host(addr, self.pair_status_ready.emit)
        if ok:
            notify(tr("تم الاقتران والاتصال", "Paired and connected"), msg)
        self.pair_result.emit(ok, msg)

    def _on_pair_result(self, ok, msg):
        self._pair_busy = False
        self.pair_btn.setText(tr("اقتران واتصال", "Pair and connect"))
        self.pair_status.setStyleSheet(
            "color:#2ecc71" if ok else "color:#e74c3c")
        self.pair_status.setText(msg)
        if ok:
            # same outcome as a successful QR scan, but leave the result on
            # screen long enough to read it
            self._close_timer.start(self.PAIR_CLOSE_MS)
        else:
            self._set_code_inputs_enabled(True)


class DropZone(QWidget):
    def __init__(self, tray=None):
        super().__init__()
        self.tray = tray
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint
                            | Qt.WindowStaysOnTopHint)
        self.setAcceptDrops(True)
        lbl = QLabel(tr("أفلت ملفات APK هنا", "Drop APK files here"))
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setStyleSheet(
            "background:#17202a;color:#ecf0f1;border:3px dashed #3498db;"
            "border-radius:16px;font-size:15px;font-weight:bold;")
        self.lbl = lbl
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(lbl)
        self.setFixedSize(150, 150)
        from PyQt5.QtWidgets import QToolButton
        self.close_btn = QToolButton(self)
        self.close_btn.setText("x")
        self.close_btn.setFixedSize(24, 24)
        self.close_btn.setStyleSheet(
            "QToolButton{border:none;background:#e74c3c;color:white;"
            "border-radius:12px;font-weight:bold;}"
            "QToolButton:hover{background:#c0392b;}")
        self.close_btn.clicked.connect(self.close_me)
        g = QApplication.primaryScreen().availableGeometry()
        self.move(g.right() - self.width() - 30,
                  g.bottom() - self.height() - 40)

    def place_saved(self):
        geo = S.get("dropzone_geometry")
        if isinstance(geo, list) and len(geo) == 2:
            x, y = geo
            screen = QApplication.primaryScreen().availableGeometry()
            if screen.contains(x + self.width(), y + self.height()):
                self.move(x, y)

    def resizeEvent(self, e):
        self.close_btn.move(self.width() - 28, 4)
        super().resizeEvent(e)

    def close_me(self):
        g = self.geometry()
        S.set("dropzone_geometry", [g.x(), g.y()])
        S.save()
        self.hide()

    def dragEnterEvent(self, e):
        if any(is_apk(u.toLocalFile()) for u in e.mimeData().urls()):
            self.lbl.setStyleSheet(
                "background:#1a5276;color:#ffffff;border:3px solid #2ecc71;"
                "border-radius:16px;font-size:15px;font-weight:bold;")
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):
        self.lbl.setStyleSheet(
            "background:#17202a;color:#ecf0f1;border:3px dashed #3498db;"
            "border-radius:16px;font-size:15px;font-weight:bold;")

    def dropEvent(self, e):
        self.dragLeaveEvent(e)
        paths = [u.toLocalFile() for u in e.mimeData().urls()]
        apks = [p for p in paths if is_apk(p)]
        skipped = len(paths) - len(apks)
        if not apks:
            notify(tr("ملفات غير مدعومة", "Unsupported files"),
                   tr("أفلت ملفات APK فقط", "Drop APK files only"))
            return
        if skipped and self.tray is not None:
            notify(tr("ملفات متجاهَلة", "Files skipped"),
                   tr(f"{skipped} ليست APK وسيُتجاهل",
                      f"{skipped} non-APK file(s) will be ignored"))
        if apks and self.tray is not None:
            self.tray.install_flow(apks)


# --- Menu layout -------------------------------------------------------------
# The menus are described as data - ordered sections of (key, label) items -
# and built from it, so the order is deliberate, the same everywhere and
# testable. Most used first; things that change or end a session last.
def main_menu_sections(update_tag=None):
    """Static part of the tray menu, below the device rows. An available
    update gets its own section first, so it is seen without being in the
    way."""
    update = [("update", [
        ("update_now", tr(f"تحديث إلى {update_tag} وإعادة التشغيل",
                          f"Update to {update_tag} and restart")),
        ("whats_new", tr("ما الجديد", "What's new")),
    ])] if update_tag else []
    return update + [
        ("connect", [
            ("reconnect_all", tr("إعادة اتصال الكل", "Reconnect all")),
            ("add_device", tr("إضافة جهاز", "Add a device"), [
                # fastest first: one scan pairs, connects and saves it
                ("pair_qr", tr("مسح رمز QR (الأسرع)",
                               "Scan a QR code (fastest)")),
                ("pair_code", tr("اقتران لاسلكي برمز",
                                 "Wireless pairing with a code")),
                ("usb_connect", tr("عبر كابل USB", "Over a USB cable")),
            ]),
            ("disconnect_all", tr("فصل الكل", "Disconnect all")),
        ]),
        ("apps", [
            ("install_apk", tr("تثبيت ملفات APK...", "Install APK files...")),
            ("drop_zone", tr("منطقة إفلات APK", "APK drop zone")),
        ]),
        ("tools", [
            ("settings", tr("الإعدادات...", "Settings...")),
            ("doctor", tr("فحص النظام", "Doctor")),
            ("open_log", tr("عرض السجل", "Open log")),
            ("check_updates", tr("التحقق من التحديثات",
                                 "Check for updates")),
            ("about", tr("حول البرنامج", "About")),
        ]),
        ("app", [
            ("quit", tr("إنهاء", "Quit")),
        ]),
    ]


def device_menu_sections(row, linux=None):
    """Sections of one online device's submenu, most used first."""
    if linux is None:
        linux = sys.platform.startswith("linux")
    hdmi = [("dex_hdmi", tr("DeX كامل عبر بطاقة HDMI",
                            "Full DeX via HDMI capture"))] if linux else []
    link = []
    if not row.get("net_target") and row.get("usb_target"):
        link.append(("to_wireless",
                     tr("استئناف الاتصال اللاسلكي", "Resume wireless")
                     if row.get("paused") else
                     tr("تحويل إلى اتصال لاسلكي", "Switch to wireless")))
    if row.get("net_target"):
        link.append(("disconnect", tr("فصل مؤقت", "Disconnect")))
    return [
        (tr("الشاشة", "Screen"), [
            ("mirror", tr("عرض الشاشة", "Mirror screen")),
            ("dex", tr("سطح مكتب DeX (شاشة افتراضية)",
                       "DeX desktop (virtual display)")),
        ] + hdmi + [
            ("screen_off", tr("إطفاء الشاشة (تحكم لابتوب فقط)",
                              "Screen off (laptop only)")),
            ("screen_on", tr("تشغيل الشاشة", "Screen on")),
        ]),
        (tr("التحكم", "Control"), [
            ("input", tr("إدخال فقط: ماوس وكيبورد بلا شاشة",
                         "Input only: mouse + keyboard, no screen")),
            ("kbd_settings", tr("ضبط كيبورد الهاتف (لوضع UHID)",
                                "Phone keyboard settings (for UHID)")),
        ]),
        (tr("التقاط", "Capture"), [
            ("screenshot", tr("لقطة شاشة", "Screenshot")),
            ("record", tr(f"تسجيل شاشة ({RECORD_SECONDS} ثانية)",
                          f"Record screen ({RECORD_SECONDS}s)")),
        ]),
        (tr("الجهاز", "Device"), [
            ("info", tr("معلومات الجهاز", "Device info")),
            ("rename", tr("تسمية...", "Rename...")),
        ] + link),
    ]


def ordered_device_rows(rows):
    """Online first, then the ones needing an action, then offline - each
    group alphabetical, so a device never jumps around between refreshes."""
    def key(r):
        if r["online"]:
            group = 0
        elif r["state"] in ("unauthorized", "offline"):
            group = 1
        else:
            group = 2
        return (group, (r.get("label") or "").lower(),
                r.get("target") or r.get("known_target") or "")
    return sorted(rows, key=key)


class Tray(QSystemTrayIcon):
    op_done = pyqtSignal(str, str)
    update_found = pyqtSignal(object)
    restart_requested = pyqtSignal()
    op_refresh = pyqtSignal()
    state_ready = pyqtSignal(object)
    info_ready = pyqtSignal(str)
    doctor_ready = pyqtSignal(str)
    busy_release = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        global _tray_ref
        _tray_ref = self
        self.busy = False
        self.devices = []
        self.view = []          # merged, de-duplicated device rows
        self.suspended = set()
        self._sig = None
        self.pending_rebuild = False
        self._prev_online = None
        self._dropzone = None
        self._busy_deadline = 0.0
        self._busy_owner = None
        self._queued = None
        self.op_done.connect(self.on_op_done)
        self.op_refresh.connect(self.kick_refresh)
        self.state_ready.connect(self.on_state_ready)
        self.busy_release.connect(self.on_busy_release)
        self.info_ready.connect(lambda text: QMessageBox.information(
            None, tr("معلومات الجهاز", "Device info"), text))
        self.doctor_ready.connect(lambda text: QMessageBox.information(
            None, tr("فحص النظام", "Doctor"), text))

        self.update_release = None
        self.serials = {}
        self._heal_state = {}       # key -> (fails, next attempt time)
        self._heal_notified = set() # keys whose loss the user was told about
        self.update_found.connect(self.on_update_found)
        self.restart_requested.connect(self.restart_app)
        self.menu = QMenu()
        self.build_static()

        self.setContextMenu(self.menu)
        self.activated.connect(self.on_activated)
        self.setIcon(status_icon("busy"))
        self.setToolTip(f"{APP_NAME}: scanning...")

        self.menu.aboutToHide.connect(self.on_menu_hidden)
        threading.Thread(target=self._poll_loop, daemon=True).start()

        from PyQt5.QtCore import QTimer
        self._wd = QTimer(self)
        self._wd.timeout.connect(self.watchdog_tick)
        self._wd.start(3000)

    def build_static(self):
        self.menu.clear()
        self.device_actions = []
        self.header = self.menu.addAction("")
        self.header.setEnabled(False)
        self.sep1 = self.menu.addSeparator()
        handlers = {
            "reconnect_all": self.reconnect_all,
            "usb_connect": lambda: self.usb_connect_flow(),
            "pair_code": lambda: PairDialog().exec_(),
            "pair_qr": lambda: PairDialog(start_tab="scan").exec_(),
            "disconnect_all": self.disconnect_all,
            "install_apk": lambda: self.install_flow(None),
            "drop_zone": self.toggle_dropzone,
            "settings": lambda: SettingsDialog().exec_(),
            "doctor": self.doctor,
            "open_log": lambda: open_in_file_manager(LOG_FILE),
            "check_updates": lambda: self.check_updates(manual=True),
            "about": lambda: AboutDialog().exec_(),
            "update_now": self.apply_update,
            "whats_new": lambda: open_url(
                (self.update_release or {}).get("url")
                or f"{REPO_URL}/releases"),
            "quit": QApplication.quit,
        }
        tag = (self.update_release or {}).get("tag")
        for n, (_, items) in enumerate(main_menu_sections(tag)):
            if n:
                self.menu.addSeparator()
            self._fill(self.menu, items, handlers)

    def _fill(self, menu, items, handlers):
        """Add (key, label[, children]) items to menu, wired by key."""
        for item in items:
            key, label = item[0], item[1]
            if len(item) > 2:
                sub = QMenu(label, menu)
                sub.setIcon(theme_icon(key))
                self._fill(sub, item[2], handlers)
                menu.addMenu(sub)
                continue
            act = menu.addAction(theme_icon(key), label)
            fn = handlers.get(key)
            if fn is not None:
                act.triggered.connect(lambda _=False, f=fn: f())

    def ensure_dropzone(self):
        if self._dropzone is None:
            self._dropzone = DropZone(self)
            self._dropzone.place_saved()
            self._dropzone.show()

    def toggle_dropzone(self):
        if self._dropzone is not None and self._dropzone.isVisible():
            self.close_me_dropzone()
        else:
            self.ensure_dropzone()
            self._dropzone.show()

    def close_me_dropzone(self):
        if self._dropzone is not None:
            self._dropzone.close_me()

    def install_flow(self, paths):
        rejected = []
        if paths:
            apk_paths = [p for p in paths if is_apk(p)]
            rejected = [os.path.basename(p) for p in paths
                        if not is_apk(p)]
            paths = apk_paths
            if not paths:
                notify(tr("ملفات غير مدعومة", "Unsupported files"),
                       tr(f"تجاهُلت {len(rejected)} - المطلوب ملفات APK",
                          f"skipped {len(rejected)} - APK files only"))
                return
        if not paths:
            paths, _ = QFileDialog.getOpenFileNames(
                None, tr("اختر ملفات APK", "Choose APK files"),
                os.path.expanduser("~"), "APK (*.apk)")
        if not paths:
            return
        # picker fed from the merged view, so a phone on USB and Wi-Fi at the
        # same time is offered once, not twice
        online = [{"serial": r["target"], "model": r["label"],
                   "state": "device"}
                  for r in self.view if r["online"]]
        if not online:
            notify(tr("لا توجد أجهزة", "No devices"),
                   tr("وصّل جهازًا أولًا", "Connect a device first"))
            return
        if len(online) == 1:
            self._do_install(paths, online[0], rejected)
            return
        menu = QMenu()
        for d in online:
            menu.addAction(d["model"]).triggered.connect(
                lambda _, dd=d: self._do_install(paths, dd, rejected))
        menu.exec_(QCursor.pos())

    # per-file adb timeout; the outer run_job gate must outlive it so a
    # slow multi-APK batch never trips the watchdog mid-install
    INSTALL_FILE_TIMEOUT = 300

    def _do_install(self, paths, dev, rejected=None):
        title = tr("تثبيت APK", "APK install")
        dlg = InstallProgressDialog(len(paths), title)
        cancelled_reason = tr("أُلغي", "cancelled")
        queued = [False]

        # preflight: if the gate will queue us (another op is running),
        # don't flash an orphan dialog - run_job notifies instead
        if self.busy and self._busy_owner is not None \
                and time.time() < self._busy_deadline:
            queued[0] = True
        else:
            dlg.show()  # GUI thread here (menu/drop callbacks)

        def run_one(path):
            """Install one APK; returns (ok, reason). Cancellable live."""
            tmpo = tempfile.TemporaryFile(mode="w+", encoding="utf-8",
                                          errors="replace")
            try:
                proc = subprocess.Popen(
                    ["adb", "-s", dev["serial"], "install", "-r", path],
                    stdout=tmpo, stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL)
            except Exception as e:  # adb missing etc.
                return False, str(e)
            deadline = time.time() + self.INSTALL_FILE_TIMEOUT
            timed_out = False
            try:
                while proc.poll() is None:
                    if dlg.cancel_requested():
                        proc.terminate()
                        try:
                            proc.wait(timeout=5)
                        except Exception:
                            proc.kill()
                            proc.wait()
                        return False, cancelled_reason
                    if time.time() > deadline:
                        timed_out = True
                        proc.kill()
                        proc.wait()
                        break
                    time.sleep(0.25)
            finally:
                tmpo.seek(0)
                out = tmpo.read()
                tmpo.close()
            if timed_out:
                return False, tr("انتهت المهلة - الاتصال بطيء أو مقطوع",
                                 "timed out - connection slow or broken")
            reason = friendly_adb_error(out)
            return (not reason), reason

        def job():
            try:
                if queued[0]:
                    # worker thread - must reach show() via a queued signal
                    dlg.show_requested.emit()
                results = []  # (name, ok, reason)
                for i, p in enumerate(paths, 1):
                    if dlg.cancel_requested():
                        break
                    name = os.path.basename(p)
                    dlg.step_changed.emit(name, i)
                    ok, why = run_one(p)
                    results.append((name, ok, why))
                cancelled = len(results) < len(paths)
                okl = [n for n, k, _ in results if k]
                badl = [(n, why) for n, k, why in results if not k]
                msg = ""
                if okl:
                    msg += tr("ثُبّت: ", "Installed: ") + "، ".join(okl)
                for n, why in badl:
                    if why == cancelled_reason:
                        continue
                    msg += ("\n" if msg else "") + \
                        tr(f"فشل {n}: ", f"Failed {n}: ") + why
                if cancelled:
                    msg += ("\n" if msg else "") + \
                        tr("أُلغي باقي القائمة بناءً على طلبك",
                           "rest of the list cancelled as requested")
                if rejected:
                    msg += ("\n" if msg else "") + \
                        tr(f"تم تجاهل {len(rejected)} ملف غير APK: ",
                           f"skipped {len(rejected)} non-APK file(s): ") + \
                        "، ".join(rejected)
                self.op_done.emit(title, msg)
            finally:
                # never leave an orphan dialog behind on any code path
                dlg.finish()

        self.run_job(job, blocking=True,
                     timeout=len(paths) * self.INSTALL_FILE_TIMEOUT + 60,
                     hint=tr("جارٍ التثبيت...", "Installing..."))

    def screenshot(self, target, model):
        def job():
            r = subprocess.run(
                ["adb", "-s", target, "exec-out", "screencap", "-p"],
                capture_output=True, timeout=20)
            path = os.path.join(
                desktop_dir(),
                f"awm_shot_{datetime.now():%Y%m%d_%H%M%S}.png")
            with open(path, "wb") as f:
                f.write(r.stdout or b"")
            self.op_done.emit(tr("لقطة شاشة", "Screenshot"),
                              f"{model} > {path}")
        self.run_job(job)

    def record_screen(self, target, model):
        def job():
            remote = "/sdcard/awm_rec.mp4"
            subprocess.run(
                ["adb", "-s", target, "shell",
                 f"screenrecord --time-limit {RECORD_SECONDS} {remote}"],
                capture_output=True, timeout=RECORD_SECONDS + 20)
            local = os.path.join(
                desktop_dir(),
                f"awm_record_{datetime.now():%Y%m%d_%H%M%S}.mp4")
            subprocess.run(
                ["adb", "-s", target, "pull", remote, local],
                capture_output=True, timeout=60)
            sh(["adb", "-s", target, "shell", f"rm -f {remote}"], 8)
            self.op_done.emit(tr("تسجيل شاشة", "Screen recording"),
                              f"{model} > {local}")
        notify(tr("بدأ التسجيل", "Recording started"),
               tr(f"مدة {RECORD_SECONDS} ثانية", f"{RECORD_SECONDS}s"))
        self.run_job(job)

    def rename_device(self, serial, current):
        name, ok = QInputDialog.getText(
            None, tr("تسمية الجهاز", "Rename device"),
            tr("اسم مستعار (اتركه فارغًا للحذف):",
               "Alias (empty to remove):"),
            text=current)
        aliases = S.get("aliases") or {}
        aliases = dict(aliases)
        if ok and name.strip():
            aliases[serial] = name.strip()
        elif ok:
            aliases.pop(serial, None)
        else:
            return
        S.set("aliases", aliases)
        S.save()
        self._sig = None
        self.rebuild_device_items()

    def _poll_loop(self):
        while True:
            try:
                self.state_ready.emit(collect_state())
            except Exception:
                pass
            time.sleep(max(3, int(S.get("poll_interval_sec"))))

    def heal_loop(self):
        time.sleep(HEAL_TICK_SEC)
        while True:
            try:
                if S.get("auto_reconnect"):
                    self.heal_pass()
            except Exception as exc:          # never let healing die
                log(f"heal: {exc!r}")
            time.sleep(HEAL_TICK_SEC)

    def heal_pass(self, now=None):
        """One sweep: keep paused phones off, bring dropped links back."""
        now = time.time() if now is None else now
        view = list(self.view or [])
        # read fresh, never from the last snapshot: a phone the user just
        # reconnected must not be dropped again by a stale pause list
        suspended = {norm_serial(x) for x in suspended_serials()}
        devices = list(self.devices or [])
        # 1) a phone the user paused stays off, even when adb re-attached it
        #    by itself after a Wi-Fi rejoin or a reboot
        for serial in suspended:
            for t in wireless_links_of(serial, devices, self.serials):
                sh(["adb", "disconnect", t], 6)
                log(f"heal: kept paused {serial} off ({t})")
        # 2) everything else that dropped comes back
        changed = False
        for r in heal_plan(view, suspended, self._heal_state, now):
            key = heal_key(r)
            with heal_lock() as mine:
                if not mine:
                    continue
                ok, used, reason = self._attach(r["known_target"], r["serial"],
                                                r["label"])
                if not ok and r.get("usb_target"):
                    ok, used, reason = self._heal_over_cable(r) or \
                        (ok, used, reason)
            if ok:
                self._heal_state.pop(key, None)
                log(f"heal: {r['label']} back on {used}")
                if key in self._heal_notified:
                    self._heal_notified.discard(key)
                    notify(tr(f"عاد اتصال {r['label']}",
                              f"{r['label']} reconnected"), used)
                changed = True
            else:
                fails = self._heal_state.get(key, (0, 0.0))[0] + 1
                wait = heal_backoff(fails - 1)      # 5 s after the first miss
                self._heal_state[key] = (fails, now + wait)
                log(f"heal: {r['label']} not back yet ({reason}); "
                    f"retry in {wait}s")
        if changed:
            self.op_refresh.emit()

    def _heal_over_cable(self, row):
        """Wireless debugging went off (Android does that on a network
        change) but the cable is still in: switch it back on and reconnect.
        Never `adb tcpip` here - that restarts adbd on every retry."""
        ident = norm_serial(row.get("serial"))
        if not ident or not enable_wireless_debugging(row["usb_target"]):
            return None
        target = wait_for_mdns_target(ident)
        if not target:
            return None
        return self._attach(target, ident, row.get("label", ""))

    def update_check_loop(self):
        time.sleep(20)
        while True:
            if S.get("check_updates"):
                self.check_updates(manual=False)
            time.sleep(6 * 3600)

    def check_updates(self, manual=False):
        """Ask GitHub for the newest release; offer it when it is newer."""
        def work():
            rel = fetch_latest_release()
            if rel is None:
                if manual:
                    notify(tr("التحديثات", "Updates"),
                           tr("تعذر الوصول إلى GitHub", "Could not reach GitHub"))
                return
            if not version_is_newer(rel["tag"].lstrip("v"), __version__):
                if manual:
                    notify(tr("التحديثات", "Updates"),
                           tr(f"لديك أحدث إصدار ({__version__})",
                              f"You have the latest version ({__version__})"))
                return
            fresh = (self.update_release or {}).get("tag") != rel["tag"]
            self.update_found.emit(rel)
            if fresh or manual:
                choice = actionable_notify(
                    tr(f"يتوفر الإصدار {rel['tag']}",
                       f"Version {rel['tag']} is available"),
                    tr("التحديث يثبّت الجديد ويعيد تشغيل الأداة",
                       "Updating installs it and restarts the app"),
                    {"update": tr("تحديث الآن", "Update now"),
                     "later": tr("لاحقًا", "Later")})
                if choice == "update":
                    self.apply_update()
        if manual:
            threading.Thread(target=work, daemon=True).start()
        else:
            work()

    def on_update_found(self, release):
        self.update_release = release
        if self.menu.isVisible():
            self.pending_static = True
            return
        self.build_static()
        self._sig = None
        self.rebuild_device_items()

    def apply_update(self):
        rel = self.update_release
        if not rel:
            self.check_updates(manual=True)
            return

        def job():
            kind = install_kind()
            if kind == "git":
                ok, msg = git_update(rel["tag"])
            elif kind == "binary":
                ok, msg = binary_update(rel)
            else:
                open_url(rel["url"])
                return
            notify(tr("التحديثات", "Updates"), msg)
            log(f"update {rel['tag']} via {kind}: {ok} {msg}")
            if ok:
                self.restart_requested.emit()
        self.run_job(job)

    def restart_app(self):
        """Start the updated app as a NEW process, then leave.

        Not exec: an exec'd tray keeps its process id, re-registers the very
        same StatusNotifierItem name the panel just saw vanish, and GNOME's
        AppIndicator host dropped it - the icon was gone after an update.
        The new process retries the single-instance lock while this one
        quits (see main).
        """
        argv = restart_argv()
        log(f"restarting: {argv}")
        try:
            if IS_WINDOWS:
                subprocess.Popen(argv, creationflags=0x00000008)
            else:
                subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL,
                                 start_new_session=True)
        except OSError as exc:
            log(f"restart failed, staying up: {exc!r}")
            return
        self.hide()
        QApplication.quit()

    def on_menu_hidden(self):
        if getattr(self, "pending_static", False):
            self.pending_static = False
            self.build_static()
            self._sig = None
            self.rebuild_device_items()
            return
        if self.pending_rebuild:
            self.pending_rebuild = False
            self.rebuild_device_items()

    def apply_settings(self, lang_changed=False):
        apply_layout_direction()
        if lang_changed:
            self.build_static()
            self._sig = None
        self.kick_refresh()

    def kick_refresh(self):
        threading.Thread(
            target=lambda: self.state_ready.emit(collect_state()),
            daemon=True).start()

    def on_state_ready(self, state):
        if self.busy:
            self.pending_rebuild = True
            return
        self.devices = state["devices"]
        self.serials = state.get("serials") or {}
        self.suspended = {norm_serial(s) for s in state["suspended"]}
        self.view = state["view"]

        online = [r for r in self.view if r["online"]]
        wireless = [r for r in online if r["net_target"]]

        kind, count = tray_status(self.view, bool(shutil.which("adb")))
        self.setIcon(status_icon(kind, count))
        if not shutil.which("adb"):
            self.setToolTip(tr("adb غير مثبت", "adb is not installed"))
        elif online:
            tip = "\n".join(
                f"{r['label']} - {r['target']}" +
                (f"  {r['battery']}%" if r["battery"] is not None else "")
                for r in online)
            self.setToolTip(
                tr(f"متصل ({len(wireless)} لاسلكي):\n{tip}",
                   f"Connected ({len(wireless)} wireless):\n{tip}"))
        else:
            self.setToolTip(tr("لا توجد أجهزة متصلة", "No devices connected"))

        # Loss detection keys on the hardware serial, not on the transport
        # name: a phone whose wireless port rotates keeps the same serial and
        # must not be reported as disconnected.
        cur_online = {r["serial"] for r in wireless if r["serial"]}
        if self._prev_online is not None:
            by_serial = {r["serial"]: r for r in self.view if r["serial"]}
            for s in self._prev_online - cur_online:
                row = by_serial.get(s)
                if row is not None and row["suspended"]:
                    continue           # the user asked for this one to stay off
                threading.Thread(
                    target=self._loss_handler, daemon=True,
                    args=(s, row["label"] if row else s,
                          row["known_target"] if row else "")).start()
        self._prev_online = cur_online

        sig = view_signature(self.view, S.get("lang"))
        if sig == self._sig:
            return
        self._sig = sig
        if self.menu.isVisible():
            self.pending_rebuild = True
        else:
            self.rebuild_device_items()

    def _loss_handler(self, serial, model, target):
        if S.get("auto_reconnect"):
            # no question asked: the heal loop is already bringing it back
            self._heal_notified.add(norm_serial(serial) or target)
            notify(tr(f"انقطع اتصال {model}", f"{model} disconnected"),
                   tr("جارٍ إعادة الاتصال تلقائيًا...",
                      "Reconnecting automatically..."))
            return
        choice = actionable_notify(
            tr(f"انقطع اتصال {model}", f"{model} disconnected"),
            tr("هل تريد إعادة الاتصال؟", "Reconnect now?"),
            {"reconnect": tr("إعادة الاتصال", "Reconnect"),
             "dismiss": tr("تجاهل", "Dismiss")})
        if choice == "reconnect" and target:
            self.reconnect_one(target, serial)

    def rebuild_device_items(self):
        """One menu entry per physical device, taken from the merged view."""
        for a in self.device_actions:
            self.menu.removeAction(a)
        self.device_actions = []

        aliases = S.get("aliases") or {}
        rows = ordered_device_rows(self.view)
        online, unready, offline = [], [], []
        for r in rows:
            if r["online"]:
                online.append(r)
            elif r["state"] in ("unauthorized", "offline"):
                unready.append(r)
            else:
                offline.append(r)

        self.header.setText(menu_summary(self.view, self.suspended))

        if not rows:
            # The first-run menu must lead somewhere: an enabled action that
            # opens pairing, right under the header.
            add = self.menu.addAction(
                theme_icon("add_device"),
                tr("إضافة جهاز...", "Add a device..."))
            add.triggered.connect(
                lambda: PairDialog(start_tab="scan").exec_())
            self.empty_add_action = add
            self._add(add)
            a = self.menu.addAction(tr("لا توجد أجهزة", "No devices"))
            a.setEnabled(False)
            self._add(a)

        for r in online:
            paused = norm_serial(r["serial"]) in self.suspended
            sub = QMenu(device_title(r, paused), self.menu)
            sub.setIcon(dot_icon("online"))
            a = self.menu.addMenu(sub)
            target, label = r["target"], r["label"]
            usb, net = r["usb_target"], r["net_target"]
            serial = r["serial"] or target
            handlers = {
                "mirror": lambda t=target, u=usb, n=net:
                    self.run_scrcpy(t, u, n),
                "dex": lambda t=target, u=usb, n=net:
                    self.run_desktop(t, u, n),
                "dex_hdmi": lambda t=target, u=usb, n=net:
                    self.run_dex_hdmi(t, u, n),
                "screen_off": lambda t=target, u=usb, n=net:
                    self.run_scrcpy_screen_off(t, u, n),
                "screen_on": lambda t=target: self.turn_screen_on(t),
                "input": lambda t=target: self.toggle_input_mode(t),
                "kbd_settings": lambda t=target: self.open_input_settings(t),
                "screenshot": lambda t=target, m=label: self.screenshot(t, m),
                "record": lambda t=target, m=label: self.record_screen(t, m),
                "info": lambda t=target, m=label: self.show_info_safe(t, m),
                "rename": lambda s_=serial:
                    self.rename_device(s_, aliases.get(s_, "")),
                "to_wireless": lambda s_=usb: self.usb_connect_flow(s_),
                "disconnect": lambda t=net, s_=r["serial"]:
                    self.drop_one(t, s_),
            }
            for n, (title, items) in enumerate(
                    device_menu_sections(dict(r, paused=paused))):
                if n:
                    sub.addSeparator()
                self._fill(sub, items, handlers)
            self._add(a)

        # needing an action comes before plain offline: it is fixable now
        for r in unready:
            explain = {
                "unauthorized": tr("غير مصرّح - اقبل النافذة على الهاتف",
                                   "unauthorized - accept the prompt on the "
                                   "phone"),
                "offline": tr("الاتصال معلّق - أعد التوصيل",
                              "transport offline - reconnect it"),
            }.get(r["state"], r["state"])
            a = self.menu.addAction(dot_icon("waiting"),
                                    f"{r['label']}   \u00b7   {explain}")
            a.setEnabled(False)
            self._add(a)

        for r in offline:
            target = r["known_target"]
            state_txt = tr("موقوف بطلبك", "paused by you") if r["suspended"] \
                else tr("غير متصل - يعيد الاتصال تلقائيًا",
                        "offline - reconnecting automatically") \
                if S.get("auto_reconnect") else tr("غير متصل", "offline")
            sub = QMenu(f"{r['label']}   \u00b7   {state_txt}", self.menu)
            sub.setIcon(dot_icon("paused" if r["suspended"] else "offline"))
            a = self.menu.addMenu(sub)
            hint = sub.addAction(target)
            hint.setEnabled(False)
            sub.addSeparator()
            sub.addAction(theme_icon("reconnect_now"),
                          tr("إعادة الاتصال الآن", "Reconnect now"))\
                .triggered.connect(
                    lambda _, tt=target, ss=r["serial"]:
                        self.reconnect_one(tt, ss))
            sub.addAction(theme_icon("forget"),
                          tr("حذف من المحفوظات", "Forget device"))\
                .triggered.connect(lambda _, tt=target: self.remove_saved(tt))
            self._add(a)

    def show_info_safe(self, target, model):
        def job():
            raw = sh(["adb", "-s", target, "shell", INFO_CMD], 12)
            info = parse_device_info(raw)
            bat = (f"{info['battery']}%" if info["battery"] is not None
                   else "?")
            st = info["storage"]
            storage = (tr(f"مستعمل {st[0]} من {st[1]} ({st[2]}%)",
                          f"{st[0]} used of {st[1]} ({st[2]}%)")
                       if st else "?")
            alias = resolve_label(info["serial"], info["model"],
                                  S.get("aliases"))
            text = (
                f"{tr('الاسم', 'Name')}: {alias}\n"
                f"{tr('الموديل', 'Model')}: {info['model']}\n"
                f"{tr('الأندرويد', 'Android')}: {info['android']}\n"
                f"{tr('التسلسلي', 'Serial')}: {info['serial']}\n"
                f"{tr('البطارية', 'Battery')}: {bat}\n"
                f"{tr('التخزين', 'Storage')}: {storage}\n"
                f"IP: {', '.join(info['ips']) or '?'}\n"
                f"{tr('الاتصال', 'Connection')}: {target}")
            self.info_ready.emit(text)
        self.run_job(job)

    def _add(self, a):
        self.menu.insertAction(self.sep1, a)
        self.device_actions.append(a)

    def set_busy(self, busy, hint="", timeout=45):
        self.busy = busy
        self._busy_deadline = time.time() + timeout if busy else 0.0
        if busy:
            self.setIcon(status_icon("busy"))
            self.setToolTip(hint or tr("جارٍ العمل...",
                                       "Working..."))

    def on_busy_release(self, token):
        if token is not None and token is not self._busy_owner:
            return
        self.busy = False
        self._busy_deadline = 0.0
        self._busy_owner = None
        self.run_queued()
        if not self.busy:
            self.kick_refresh()     # swap the amber badge back at once

    def run_queued(self):
        q = self._queued
        self._queued = None
        if q is not None:
            self.run_job(q, blocking=True)

    def run_job(self, job, blocking=True, timeout=45, hint=""):
        """Ownership-token gate: expiry + queue + watchdog, never sticks."""
        token = object()
        if blocking and self.busy and self._busy_owner is not None \
                and time.time() < self._busy_deadline:
            self._queued = job
            notify(tr("انتظر", "Please wait"),
                   tr("سيُنفَّذ تلقائيًا بعد انتهاء العملية الحالية",
                      "Will run automatically after the current "
                      "operation"))
            return

        def runner():
            try:
                job()
            except Exception as e:
                self.op_done.emit(tr("خطأ", "Error"), str(e))
            finally:
                self.busy_release.emit(token)

        if blocking:
            self._busy_owner = token
            self.set_busy(True, hint=hint, timeout=timeout)
        threading.Thread(target=runner, daemon=True).start()

    def watchdog_tick(self):
        if self.busy and self._busy_deadline \
                and time.time() > self._busy_deadline:
            self.on_busy_release(self._busy_owner)

    def _attach(self, target, serial="", label=""):
        """Connect one target, verify it, and record the result.

        Shared by every reconnect path so verification and cache bookkeeping
        can never drift apart. Returns (ok, target, detail).
        """
        want = norm_serial(serial)
        candidates = connect_candidates(
            want, target, mdns_entries(), S.get("start_port") or 5555)
        if not candidates:
            return False, target, tr("لا يوجد عنوان معروف لهذا الجهاز",
                                     "no known address for this device")
        last = ""
        for t in candidates:
            ok, got, reason = connect_and_verify(t, want)
            if ok:
                found = got or want or device_serial(t)
                suspend_del(found)
                # Now that the device answers, store its real model rather
                # than whatever placeholder the discovery source supplied.
                save_cache_entry(found, t, self._label_for(t, found, label))
                return True, t, ""
            last = reason
        return False, candidates[0], last

    PLACEHOLDER_LABELS = ("", "mDNS", "?")

    def _label_for(self, target, serial="", preferred=""):
        """Best human name for a device: its model, then a known row, then id."""
        model = probe_device(target, 6)["model"]
        if model:
            return model
        if preferred not in self.PLACEHOLDER_LABELS:
            return preferred
        for r in self.view:
            if target in (r["usb_target"], r["net_target"],
                          r["known_target"]) \
                    or (serial and r["serial"] == norm_serial(serial)):
                return r["label"]
        return serial or target

    def reconnect_all(self):
        def job():
            rows = [r for r in self.view if not r["online"]
                    and r["known_target"]]
            if not rows:
                self.op_done.emit(
                    tr("إعادة الاتصال", "Reconnect"),
                    tr("كل الأجهزة المعروفة متصلة بالفعل",
                       "every known device is already connected")
                    if self.view else
                    tr("لا توجد أجهزة محفوظة. وصّل الجهاز بـ USB أولًا.",
                       "No saved devices. Connect one over USB first."))
                return
            ok, fail = [], []
            for r in rows:
                good, target, reason = self._attach(
                    r["known_target"], r["serial"], r["label"])
                if good:
                    ok.append(f"{r['label']} ({target})")
                else:
                    fail.append(f"{r['label']}: {reason}")
            msg = ""
            if ok:
                msg += tr("تم الاتصال: ", "Connected: ") + "، ".join(ok)
            if fail:
                msg += ("\n" if msg else "") + \
                    tr("فشل: ", "Failed: ") + "\n".join(fail)
            self.op_done.emit(tr("إعادة الاتصال", "Reconnect"), msg)
        self.run_job(job, blocking=True, timeout=150,
                     hint=tr("جارٍ إعادة الاتصال...", "Reconnecting..."))

    def usb_connect_flow(self, only_serial=""):
        """Take USB-attached phones wireless without switching their
        Wireless-debugging toggle off."""
        def job():
            devs = [d for d in list_devices()
                    if d["usb"] and d["state"] == "device"
                    and (not only_serial or d["serial"] == only_serial)]
            if not devs:
                self.op_done.emit(
                    "USB", tr("لا يوجد جهاز موصول بـ USB (أو التخويل مرفوض)",
                              "No USB device attached (or not authorised)"))
                return
            results = []
            for d in devs:
                results.append(self._usb_to_wireless(d))
            self.op_done.emit(tr("توصيل عبر USB", "USB connect"),
                              "\n".join(results))
        self.run_job(job, blocking=True, timeout=180,
                     hint=tr("جارٍ التحويل إلى اتصال لاسلكي...",
                             "Switching to wireless..."))

    def _usb_to_wireless(self, dev):
        """Strategy-driven wireless handover for a single USB device."""
        serial = dev["serial"]
        probe = probe_device(serial)
        ident = probe["serial"] or norm_serial(serial)
        label = probe["model"] or dev["model"]
        strategy, target = plan_connect_strategy(
            probe["sdk"], probe["adb_wifi"],
            mdns_target_for_serial(mdns_entries(), ident))

        if strategy == STRATEGY_ENABLE_WIFI:
            if enable_wireless_debugging(serial):
                target = wait_for_mdns_target(ident)
            else:
                # The vendor discarded the write; the user has to flip the
                # toggle by hand. Say so instead of silently degrading.
                notify(tr("التصحيح اللاسلكي مغلق", "Wireless debugging is off"),
                       tr(f"{label}: لم يسمح النظام بتفعيله تلقائيًا. فعّله من "
                          f"خيارات المطوّر، أو تابع الآن بمنفذ ثابت.",
                          f"{label}: the system refused to enable it "
                          f"automatically. Turn it on in Developer options, "
                          f"or continue now on a fixed port."))
                target = ""
            strategy = STRATEGY_MDNS if target else STRATEGY_TCPIP
        elif strategy == STRATEGY_AWAIT_MDNS:
            target = wait_for_mdns_target(ident)
            strategy = STRATEGY_MDNS if target else STRATEGY_TCPIP

        if strategy == STRATEGY_MDNS:
            ok, used, _ = self._attach(target, ident, label)
            if ok:
                return tr(f"{label}: متصل لاسلكيًا عبر {used}",
                          f"{label}: wireless via {used}")
            # The advert exists but the link failed; fall through to the
            # legacy path rather than leaving the user stranded.

        return self._legacy_tcpip_handover(serial, ident, label,
                                          probe["adb_wifi"])

    def _legacy_tcpip_handover(self, serial, ident, label, wifi_was_on):
        """Last-resort path: `adb tcpip` restarts adbd on the phone.

        That restart is what switches Wireless debugging off on Android 11+,
        so the toggle is put back afterwards and the user is told what
        happened.
        """
        port = next_free_port()
        sh(["adb", "-s", serial, "tcpip", str(port)], 12)
        time.sleep(3)
        detail = ""
        for ip in phone_ips(serial):
            ok, used, reason = self._attach(f"{ip}:{port}", ident, label)
            if ok:
                return tr(f"{label}: متصل عبر {used} (منفذ ثابت)"
                          f"{self._restore_wireless(serial, wifi_was_on)}",
                          f"{label}: connected via {used} (fixed port)"
                          f"{self._restore_wireless(serial, wifi_was_on)}")
            detail = reason
        return tr(f"{label}: فشل - {detail or 'لا يوجد عنوان IP على الواي فاي'}"
                  f"{self._restore_wireless(serial, wifi_was_on)}",
                  f"{label}: failed - {detail or 'no Wi-Fi address found'}"
                  f"{self._restore_wireless(serial, wifi_was_on)}")

    def _restore_wireless(self, serial, wifi_was_on):
        """Put the Wireless-debugging toggle back after an adbd restart.

        Reports what actually happened. Claiming it was restored when the
        vendor discarded the write is how a user ends up thinking the tool
        broke their phone settings silently.
        """
        if not wifi_was_on:
            return ""
        if enable_wireless_debugging(serial):
            return tr("\nأُعيد تفعيل التصحيح اللاسلكي.",
                      "\nWireless debugging switched back on.")
        return tr("\nتنبيه: أعاد النظام إغلاق التصحيح اللاسلكي - فعّله يدويًا "
                  "من خيارات المطوّر.",
                  "\nNote: the system left wireless debugging off. Turn it "
                  "back on in Developer options.")

    def disconnect_all(self):
        """Drop wireless links on the host side only; the phone keeps its
        Wireless-debugging toggle exactly as the user left it."""
        def job():
            dropped = 0
            for r in self.view:
                if r["online"] and r["net_target"]:
                    suspend_add(r["serial"] or device_serial(r["net_target"]))
                    dropped += 1
            # `adb disconnect` with no target drops every network link,
            # adb's own mDNS ones included
            sh(["adb", "disconnect"], 8)
            self.op_done.emit(
                tr("فصل الاتصالات", "Disconnect all"),
                tr(f"تم فصل {dropped} - لن تعود تلقائيًا حتى تعيدها من القائمة",
                   f"{dropped} disconnected - they stay offline until you "
                   f"reconnect them here"))
        self.run_job(job)

    def drop_one(self, target, serial=""):
        def job():
            ident = norm_serial(serial) or device_serial(target)
            label = self._label_for(target, ident)
            suspend_add(ident)
            # every wireless link of the phone, not just the one in the menu:
            # with two links up, dropping one left the phone connected
            links = set(wireless_links_of(ident, list_devices(),
                                          self.serials)) | {target}
            for t in links:
                sh(["adb", "disconnect", t], 8)
            notify(tr("فصل مؤقت", "Disconnected"),
                   tr(f"{label} لن يعود تلقائيًا - أعده من القائمة",
                      f"{label} stays offline until you reconnect it here"))
            self.kick_refresh()
        self.run_job(job)

    def reconnect_one(self, target, serial=""):
        def job():
            ident = norm_serial(serial) or device_serial(target)
            suspend_del(ident)
            ok, used, reason = self._attach(target, ident)
            title = tr("إعادة الاتصال", "Reconnect")
            if ok:
                self.op_done.emit(title, tr(f"تم: {used}", f"Done: {used}"))
            else:
                self.op_done.emit(title, tr(f"فشل {used} - {reason}",
                                            f"Failed {used} - {reason}"))
        self.run_job(job, blocking=False)

    def remove_saved(self, target):
        drop_from_cache(target)
        notify(tr("المحفوظات", "Saved devices"),
               tr(f"تم حذف {target}", f"Removed {target}"))
        self.kick_refresh()

    def _video_target(self, target, usb="", net=""):
        """The link the transport setting picks; None when forced+missing."""
        if not usb and not net:
            return target
        mode = S.get("transport")
        if mode not in TRANSPORT_MODES:
            mode = "auto"
        pick = pick_transport(mode, usb, net)
        if pick is None:
            notify(tr("النقل المفروض غير متاح", "Forced transport unavailable"),
                   tr(f"لا يوجد اتصال {mode} لهذا الجهاز",
                      f"No {mode} link for this device"))
        return pick

    def run_scrcpy(self, target, usb="", net=""):
        def job():
            pick = self._video_target(target, usb, net)
            if not pick:
                return
            if phone_sessions((pick, usb, net), ("mirror", "input")):
                notify(tr("Scrcpy يعمل بالفعل", "Scrcpy already running"),
                       pick)
                return
            if launch_scrcpy(pick, str(S.get("scrcpy_args") or "")):
                via = "USB" if pick == usb and usb else "Wi-Fi"
                self.op_done.emit("scrcpy",
                                  tr(f"جارٍ عرض الشاشة عبر {via}...",
                                     f"Mirroring over {via}..."))
        self.run_job(job)

    def run_desktop(self, target, usb="", net=""):
        def job():
            pick = self._video_target(target, usb, net)
            if not pick:
                return
            ok, msg = launch_desktop(pick, (usb, net))
            if ok:
                self.op_done.emit("scrcpy", msg)
            else:
                notify(tr("الشاشة الافتراضية", "Virtual display"), msg)
        self.run_job(job)

    def run_dex_hdmi(self, target, usb="", net=""):
        def job():
            pick = self._video_target(target, usb, net)
            ok, msg = toggle_dex_hdmi(pick)
            if ok:
                self.op_done.emit("scrcpy", msg)
            else:
                notify(tr("DeX عبر HDMI", "DeX over HDMI"), msg)
        self.run_job(job)

    def run_scrcpy_screen_off(self, target, usb="", net=""):
        def job():
            pick = self._video_target(target, usb, net)
            if not pick:
                return
            if launch_scrcpy_screen_off(pick):
                self.op_done.emit(
                    "scrcpy",
                    tr("الشاشة طافية - تحكم لابتوب فقط",
                       "Screen off - laptop only"))
        self.run_job(job)

    def turn_screen_on(self, target):
        def job():
            if device_screen_on(target):
                self.op_done.emit("scrcpy",
                                  tr("تم تشغيل الشاشة", "Screen on"))
            else:
                self.op_done.emit(
                    "scrcpy",
                    tr("تعذر تشغيل الشاشة - تحقق من الاتصال",
                       "Could not turn screen on - check the connection"))
        self.run_job(job)

    def toggle_input_mode(self, target):
        def job():
            if toggle_input(target):
                self.op_done.emit(
                    "input",
                    tr("إدخال فقط: الماوس والكيبورد على الهاتف، بلا شاشة",
                       "Input only: mouse and keyboard on the phone, "
                       "no screen"))
            else:
                self.op_done.emit(
                    "input",
                    tr("رجع التحكم للكمبيوتر",
                       "Control back on the computer"))
        self.run_job(job)

    def open_input_settings(self, target):
        def job():
            if open_physical_keyboard_settings(target):
                self.op_done.emit(
                    "scrcpy",
                    tr("افتح الإعدادات الظاهرة على شاشة الهاتف",
                       "Settings opened on the phone screen"))
            else:
                self.op_done.emit(
                    "scrcpy",
                    tr("تعذر فتح إعدادات الكيبورد - تحقق من الاتصال",
                       "Could not open keyboard settings - check the "
                       "connection"))
        self.run_job(job)

    def doctor(self):
        """Gather diagnostics in a worker; the menu never freezes.

        `adb version`, `adb mdns check` and `systemctl` can each take seconds
        on a stalled server - on the GUI thread that looked like a hung menu.
        """
        def job():
            view = list(self.view)
            adb_v = sh(["adb", "version"], 6).splitlines()
            adb_line = adb_v[0] if adb_v else tr("غير مثبت", "not installed")
            adb_path = shutil.which("adb") or "-"
            scrcpy_path = shutil.which("scrcpy") or tr("غير مثبت",
                                                       "not installed")
            mdns_raw = sh(["adb", "mdns", "check"], 8).strip()
            mdns_ok = "mdns daemon version" in mdns_raw.lower()
            mdns = mdns_raw or tr("غير مدعوم", "unsupported")
            if not mdns_ok and not IS_WINDOWS and not IS_MACOS \
                    and shutil.which("avahi-browse"):
                mdns_ok = True
                mdns = tr("عبر avahi (اكتشاف adb نفسه معطّل)",
                          "via avahi (adb's own discovery is off)")
            online = [r for r in view if r["online"]]
            lines = [
                f"{tr('النسخة', 'Version')} : v{__version__}",
                f"adb : {adb_line} [{adb_path}]",
                f"scrcpy : {scrcpy_path}",
                f"mDNS : {mdns}",
            ]
            if not mdns_ok:
                lines.append(
                    tr("  تنبيه: بدون mDNS لن يعمل الاكتشاف التلقائي ولا "
                       "اقتران QR، وسيضطر البرنامج لاستخدام tcpip",
                       "  Note: without mDNS there is no auto-discovery or "
                       "QR pairing, and the tool must fall back to tcpip"))
            lines.append(f"{tr('شبكة الحاسب', 'This machine')} : "
                         f"{lan_info()}")
            if not IS_WINDOWS and not IS_MACOS and shutil.which("systemctl"):
                watch = sh(["systemctl", "--user", "is-active",
                            "adbwatch.service"], 6).strip()
                lines.append(
                    f"{tr('خدمة المراقبة', 'Watch service')} : "
                    f"{tr('تعمل', 'running') if watch == 'active' else watch}")
            lines.append(f"{tr('أجهزة معروفة', 'Known devices')} : "
                         f"{len(view)}")
            lines.append(f"{tr('متصلة الآن', 'Connected now')} : "
                         f"{len(online)}")
            for r in online:
                lines.append(f"  {r['label']} [{r['tag']}] {r['target']}")
            self.doctor_ready.emit("\n".join(lines))
        self.run_job(job, blocking=False)

    def on_op_done(self, title, msg):
        notify(title, msg)
        self.kick_refresh()

    def on_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.Context):
            self.kick_refresh()


def lan_info():
    if IS_WINDOWS:
        out = sh(["ipconfig"], 6)
        lines = [l.strip() for l in out.splitlines() if "IPv4" in l]
        return " | ".join(lines) or "N/A"
    if IS_MACOS:
        out = sh(["ifconfig"], 6)
        ips = re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", out)
        return " ".join(ip for ip in ips if not ip.startswith("127.")) or "N/A"
    out = sh("ip -o -4 addr show scope global".split(), 6)
    return " ".join(out.split()) or "N/A"


def acquire_single_instance_lock():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", SINGLE_INSTANCE_PORT))
        s.listen(1)
        return s
    except OSError:
        return None


def QTimer_single(ms, fn):
    from PyQt5.QtCore import QTimer
    QTimer.singleShot(ms, fn)


TRAY_WAIT_INTERVAL_MS = 2000
TRAY_WARN_AFTER_TRIES = 30    # ~60 s before telling the user (keep trying)


def log(msg):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} [tray] {msg}\n")
    except OSError:
        pass


def install_excepthooks():
    """Log uncaught exceptions from the GUI and every worker thread.

    The tray starts with stdout/stderr on /dev/null, so an exception in a
    worker vanished without a trace - the QR scan thread crashed on an
    AttributeError and the dialog sat on "pairing..." forever. Both hooks
    write the full traceback to LOG_FILE and then call the default hook, so
    a terminal run still prints to stderr. Neither hook can kill the tray.
    """
    default_excepthook = sys.excepthook
    default_thread_hook = getattr(threading, "excepthook", None)

    def log_traceback(prefix, exc_type, exc, tb):
        try:
            text = "".join(traceback.format_exception(exc_type, exc, tb))
            log(f"{prefix}:\n{text.rstrip()}")
        except Exception:
            pass

    def hook(exc_type, exc, tb):
        log_traceback("uncaught exception", exc_type, exc, tb)
        try:
            default_excepthook(exc_type, exc, tb)
        except Exception:
            pass

    def thread_hook(args):
        name = getattr(getattr(args, "thread", None), "name", "?")
        log_traceback(f"uncaught exception in thread {name}",
                      args.exc_type, args.exc_value, args.exc_traceback)
        if default_thread_hook is not None:
            try:
                default_thread_hook(args)
            except Exception:
                pass

    sys.excepthook = hook
    if default_thread_hook is not None:
        threading.excepthook = thread_hook


def main():
    lock_sock = acquire_single_instance_lock()
    if lock_sock is None and "--restarted" in sys.argv:
        # after an update the old process may still be shutting down
        for _ in range(20):
            time.sleep(0.5)
            lock_sock = acquire_single_instance_lock()
            if lock_sock is not None:
                break
    if lock_sock is None:
        notify("ADB Wireless Manager",
               tr("يعمل بالفعل في الشريط.", "Already running in the tray."))
        return 0

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    ensure_icon_theme()
    # Stable on purpose: the Linux status-notifier identity derives from it,
    # and changing it makes the panel drop the icon after an update.
    app.setApplicationName("adb-wireless-manager")
    install_excepthooks()
    apply_layout_direction()

    log(f"starting v{__version__} (pid={os.getpid()})")
    state = {"tray": None, "tries": 0, "warned": False}

    def start_tray():
        log(f"system tray ready after {state['tries']} wait cycle(s) - starting")
        tray = Tray()
        tray.show()
        state["tray"] = tray
        threading.Thread(target=tray.update_check_loop, daemon=True).start()
        threading.Thread(target=tray.heal_loop, daemon=True).start()
        if S.get("show_dropzone"):
            QTimer_single(500, tray.ensure_dropzone)
        notify("ADB Wireless Manager v" + __version__,
               tr("يعمل الآن - انقر الأيقونة للقائمة",
                  "Running - click the icon for the menu"))

    def wait_for_tray():
        if state["tray"] is not None:
            return
        state["tries"] += 1
        if QSystemTrayIcon.isSystemTrayAvailable():
            start_tray()
            return
        if not state["warned"] and state["tries"] >= TRAY_WARN_AFTER_TRIES:
            state["warned"] = True
            log("tray still unavailable - notifying user, keep polling")
            notify("ADB Wireless Manager",
                   tr("شريط النظام غير متاح بعد - سأواصل المحاولة.",
                      "System tray is not available yet - still trying."))
        QTimer_single(TRAY_WAIT_INTERVAL_MS, wait_for_tray)

    # At login the desktop shell may not have published its tray yet
    # (AppIndicator / StatusNotifier DBus service) - poll instead of dying.
    if QSystemTrayIcon.isSystemTrayAvailable():
        start_tray()
    else:
        log("tray not ready at startup - polling every "
            f"{TRAY_WAIT_INTERVAL_MS // 1000} s")
        QTimer_single(TRAY_WAIT_INTERVAL_MS, wait_for_tray)
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
