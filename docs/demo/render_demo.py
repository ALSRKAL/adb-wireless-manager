#!/usr/bin/env python3
"""Render the README screenshots from the real tray code, with fake phones.

    QT_QPA_PLATFORM=offscreen python3 docs/demo/render_demo.py

Writes docs/demo/{tray,pairing,settings,about}.png (English) and the same
names with `.ar` before the extension (Arabic, right-to-left).

Nothing real is touched: settings, saved devices and the log live in a
temporary directory, and every `adb` call is answered by a fake that
describes two phones (one on USB and Wi-Fi at once, one on Wi-Fi) and one
saved phone that is offline.
"""
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
TMP = tempfile.mkdtemp(prefix="awm-demo-")
os.environ["XDG_CONFIG_HOME"] = os.path.join(TMP, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(TMP, "data")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(ROOT, "tray"))

import adbtray  # noqa: E402
from PyQt5.QtCore import QPoint, Qt  # noqa: E402
from PyQt5.QtGui import QColor, QPainter, QPixmap  # noqa: E402
from PyQt5.QtWidgets import QApplication, QMenu, QTabWidget  # noqa: E402

# --- the fake world -------------------------------------------------------
PHONES = {  # transport -> (serial, model, battery)
    "R5CX30ABCDE": ("R5CX30ABCDE", "Galaxy S24 Ultra", 82),
    "192.168.1.24:41235": ("R5CX30ABCDE", "Galaxy S24 Ultra", 82),
    "192.168.1.31:37011": ("39071FDJH00ABC", "Pixel 8", 64),
}
SAVED = [("R5CW90XYZ12", "192.168.1.40", "5555", "Galaxy Tab S9")]


def fake_sh(cmd, timeout=10):
    if cmd[:3] == ["adb", "devices", "-l"]:
        lines = ["List of devices attached"]
        for t, (_, model, _) in PHONES.items():
            lines.append(f"{t}\tdevice product:x model:{model.replace(' ', '_')}")
        return "\n".join(lines) + "\n"
    if cmd[:2] == ["adb", "-s"] and len(cmd) > 2 and cmd[2] in PHONES:
        serial, model, battery = PHONES[cmd[2]]
        if adbtray.DEVICE_PROBE_CMD in cmd:
            return (f"AWM_SERIAL={serial}\nAWM_MODEL={model}\nAWM_SDK=35\n"
                    f"AWM_WIFI=1\nAWM_BATTERY={battery}\n")
        if "adb_wifi_enabled" in cmd:
            return "1\n"
    if cmd[:2] == ["adb", "version"]:
        return "Android Debug Bridge version 1.0.41\n"
    if cmd[:2] == ["scrcpy", "--version"]:
        return "scrcpy 3.3.1 <https://github.com/Genymobile/scrcpy>\n"
    if cmd[:2] == ["ffplay", "-version"]:
        return "ffplay version 6.1.1\n"
    return ""


def install_fakes():
    adbtray.sh = fake_sh
    adbtray.notify = lambda *a, **k: None
    adbtray.LOG_FILE = os.path.join(TMP, "demo.log")
    # never publish the path of whoever renders the screenshots
    adbtray.APP_ROOT = "/home/user/adb-wireless-manager"
    adbtray.mdns_entries = lambda: []
    adbtray.system_is_dark = lambda: False
    adbtray.capture_devices = lambda *a, **k: [
        ("/dev/video2", "USB3 HDMI Capture", 0)]
    adbtray.gen_pair_creds = lambda: ("ADB_WIFI_awm-demo", "482913")
    adbtray.Tray._poll_loop = lambda self: None
    os.makedirs(os.path.dirname(adbtray.CACHE_FILE), exist_ok=True)
    with open(adbtray.CACHE_FILE, "w", encoding="utf-8") as f:
        for row in SAVED:
            f.write("\t".join(row) + "\n")


# --- rendering ------------------------------------------------------------
def settle(seconds=0.6):
    end = time.time() + seconds
    while time.time() < end:
        QApplication.processEvents()
        time.sleep(0.02)


def grab_menu(menu):
    # adjustSize() caps a widget at 2/3 of the (800x600 offscreen) screen;
    # the menu's own size hint is its full height
    menu.ensurePolished()
    menu.move(-5000, -5000)
    menu.show()
    menu.resize(menu.sizeHint())
    settle(0.2)
    pm = menu.grab()
    menu.hide()
    return pm


def compose(main, sub, y, rtl):
    """Main menu with one submenu open beside it, on a light backdrop."""
    pad, gap = 14, -4
    w = main.width() + sub.width() + gap + 2 * pad
    h = max(main.height(), y + sub.height()) + 2 * pad
    out = QPixmap(w, h)
    out.fill(QColor("#e9ecef"))
    p = QPainter(out)
    if rtl:
        p.drawPixmap(pad + sub.width() + gap, pad, main)
        p.drawPixmap(pad, pad + y, sub)
    else:
        p.drawPixmap(pad, pad, main)
        p.drawPixmap(pad + main.width() + gap, pad + y, sub)
    p.end()
    return out


def render_tray(tray, rtl):
    # a fresh menu per language: a rebuilt QMenu keeps its old geometry
    tray.menu = QMenu()
    tray.build_static()
    tray._sig = None
    tray.on_state_ready(adbtray.collect_state())
    main = grab_menu(tray.menu)
    first = next(a for a in tray.menu.actions() if a.menu() is not None
                 and a in tray.device_actions)
    y = tray.menu.actionGeometry(first).top() - 4
    sub = grab_menu(first.menu())
    return compose(main, sub, y, rtl)


def render_dialog(dlg, tab=None, wait=1.0):
    if tab is not None:
        dlg.findChild(QTabWidget).setCurrentIndex(tab)
    dlg.show()
    settle(wait)
    pm = dlg.grab()
    dlg._stop_scan = True if hasattr(dlg, "_stop_scan") else None
    dlg.hide()
    return pm


def save(pm, name, lang):
    stem, ext = os.path.splitext(name)
    path = os.path.join(HERE, f"{stem}{'.ar' if lang == 'ar' else ''}{ext}")
    pm.save(path, "PNG")
    print(path, pm.width(), "x", pm.height())


def main():
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    adbtray.ensure_icon_theme()
    install_fakes()
    tray = adbtray.Tray()
    for lang in ("en", "ar"):
        adbtray.S.set("lang", lang)
        adbtray.apply_layout_direction()
        rtl = lang == "ar"
        save(render_tray(tray, rtl), "tray.png", lang)
        save(render_dialog(adbtray.PairDialog(start_tab="scan"), wait=1.5),
             "pairing.png", lang)
        save(render_dialog(adbtray.SettingsDialog(), tab=1),
             "settings.png", lang)
        about = adbtray.AboutDialog()
        # no install path in a published picture, not even a generic one
        about.summary_label.setText(
            f"{adbtray.tr('النسخة', 'Version')}: v{adbtray.__version__}<br>"
            f"{adbtray.tr('طريقة التثبيت', 'Install kind')}: git")
        save(render_dialog(about, wait=1.0), "about.png", lang)
    return 0


if __name__ == "__main__":
    sys.exit(main())
