#!/usr/bin/env python3
"""Unit tests for ADB Wireless Manager core logic (no GUI / no device needed)."""
import io
import os
import re
import importlib.util
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tray"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import adbtray  # noqa: E402

# mocked runs write log lines too; they must never land in the user's log
adbtray.LOG_FILE = os.path.join(tempfile.mkdtemp(prefix="awm-test-"),
                                "adbconnect.log")


_qt_app = None


def ensure_qt_app():
    global _qt_app
    from PyQt5.QtWidgets import QApplication
    app = QApplication.instance()
    if app is None:
        _qt_app = QApplication([])
        app = _qt_app
    return app


ADB_DEVICES_MIXED = """List of devices attached
R5CX15D4P7P             device usb:3-1 product:e3q model:SM_S928U1 device:e3q
192.168.100.65:5555     device product:c2s model:SM_N986B device:c2s
emulator-5554           offline
ABC123XYZ               unauthorized
"""

MDNS_SAMPLE = """List of discovered mdns services
	adb-R5CX15D4P7P-abc123._adb-tls-connect._tcp	192.168.100.100:37123
	adb-RZCN8017T9E-xyz789._adb-tls-connect._tcp	192.168.100.65:44115
	adb-RZCN8017T9E-xyz789._adb-tls-connect._tcp	192.168.100.65:44115
	adb-something._adb-tls-pairing._tcp	192.168.100.99:39999
"""

PHONE_IP_SAMPLE = """2: wlan0    inet 192.168.100.100/24 brd 192.168.100.255 scope global wlan0
5: rmnet0    inet 10.44.12.9/30 scope global rmnet0
7: tun0      inet 192.0.0.4/32 scope global tun0
8: eth0      inet 192.168.55.2/24 scope global eth0
"""

SS_BUSY_SAMPLE = """Netid State  Recv-Q Send-Q Local Address:Port Peer Address:Port
udp   UNCONN 0      0      0.0.0.0:5555       0.0.0.0:*
tcp   LISTEN 0      5      0.0.0.0:5556       0.0.0.0:*
"""


class ListDevicesTests(unittest.TestCase):
    def test_parses_wifi_usb_and_models(self):
        with mock.patch.object(adbtray, "sh",
                               return_value=ADB_DEVICES_MIXED):
            devs = adbtray.list_devices()
        self.assertEqual(len(devs), 4)
        by_serial = {d["serial"]: d for d in devs}
        self.assertEqual(by_serial["R5CX15D4P7P"]["model"], "SM S928U1")
        self.assertTrue(by_serial["R5CX15D4P7P"]["usb"])
        self.assertEqual(by_serial["192.168.100.65:5555"]["model"],
                         "SM N986B")
        self.assertFalse(by_serial["192.168.100.65:5555"]["usb"])

    def test_states_are_preserved(self):
        with mock.patch.object(adbtray, "sh",
                               return_value=ADB_DEVICES_MIXED):
            devs = adbtray.list_devices()
        states = {d["serial"]: d["state"] for d in devs}
        self.assertEqual(states["R5CX15D4P7P"], "device")
        self.assertEqual(states["emulator-5554"], "offline")
        self.assertEqual(states["ABC123XYZ"], "unauthorized")

    def test_adb_failure_returns_empty(self):
        with mock.patch.object(adbtray, "sh", return_value=""):
            self.assertEqual(adbtray.list_devices(), [])


class CacheTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".tsv")
        os.close(fd)
        self._orig = adbtray.CACHE_FILE
        adbtray.CACHE_FILE = self.path

    def tearDown(self):
        adbtray.CACHE_FILE = self._orig
        os.unlink(self.path)

    def _write(self, text):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)

    def test_cached_targets_parse(self):
        self._write("SER\t1.2.3.4\t5555\tPixel_6\t1700000000\n")
        rows = adbtray.cached_targets()
        self.assertEqual(rows, [("1.2.3.4:5555", "Pixel 6")])

    def test_missing_file_yields_empty(self):
        adbtray.CACHE_FILE = "/nonexistent/nope.tsv"
        self.assertEqual(adbtray.cached_targets(), [])

    def test_drop_from_cache_removes_only_target_row(self):
        self._write("A\t1.1.1.1\t5555\tDev_A\t1\n"
                    "B\t2.2.2.2\t5556\tDev_B\t2\n")
        self.assertTrue(adbtray.drop_from_cache("1.1.1.1:5555"))
        rows = adbtray.cached_targets()
        self.assertEqual(rows, [("2.2.2.2:5556", "Dev B")])

    def test_drop_from_cache_no_match_keeps_all(self):
        self._write("A\t1.1.1.1\t5555\tDev_A\t1\n")
        self.assertTrue(adbtray.drop_from_cache("9.9.9.9:9999"))
        self.assertEqual(len(adbtray.cached_targets()), 1)


class MdnsTests(unittest.TestCase):
    def test_parses_connect_targets_only_and_dedupes(self):
        with mock.patch.object(adbtray, "sh", return_value=MDNS_SAMPLE):
            targets = [t for _serial, t in adbtray.mdns_entries()]
        self.assertEqual(targets,
                         ["192.168.100.100:37123", "192.168.100.65:44115"])

    def test_empty_output(self):
        with mock.patch.object(adbtray, "sh", return_value=""):
            self.assertEqual(adbtray.mdns_entries(), [])


class PhoneIpsTests(unittest.TestCase):
    def test_wlan_first_mobile_and_vpn_skipped(self):
        with mock.patch.object(adbtray, "sh", return_value=PHONE_IP_SAMPLE):
            ips = adbtray.phone_ips("ANY")
        self.assertEqual(ips[0], "192.168.100.100")
        self.assertIn("192.168.55.2", ips)
        self.assertNotIn("10.44.12.9", ips)
        self.assertNotIn("192.0.0.4", ips)


WIN_NETSTAT_SAMPLE = """
  TCP    0.0.0.0:5555           0.0.0.0:0              LISTENING
  TCP    [::]:445               [::]:0                 LISTENING
"""


class PortTests(unittest.TestCase):
    def test_ss_parser(self):
        self.assertTrue(adbtray._busy_from_ss(SS_BUSY_SAMPLE, 5555))
        self.assertTrue(adbtray._busy_from_ss(SS_BUSY_SAMPLE, 5556))
        self.assertFalse(adbtray._busy_from_ss(SS_BUSY_SAMPLE, 5557))

    def test_netstat_windows_parser(self):
        self.assertTrue(adbtray._busy_from_netstat(WIN_NETSTAT_SAMPLE, 5555))
        self.assertFalse(adbtray._busy_from_netstat(WIN_NETSTAT_SAMPLE, 5599))

    def test_next_free_port_skips_busy(self):
        busy = {5555, 5556}
        with mock.patch.object(adbtray, "port_busy",
                               side_effect=lambda p: p in busy):
            self.assertEqual(adbtray.next_free_port(), 5557)
        with mock.patch.object(adbtray, "port_busy", return_value=False):
            self.assertEqual(adbtray.next_free_port(5555), 5555)


class SuspendTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".tsv")
        os.close(fd)
        self._orig = adbtray.SUSPENDED_FILE
        adbtray.SUSPENDED_FILE = self.path

    def tearDown(self):
        adbtray.SUSPENDED_FILE = self._orig
        if os.path.exists(self.path):
            os.unlink(self.path)

    def test_add_list_clear_roundtrip(self):
        self.assertEqual(adbtray.suspended_serials(), [])
        adbtray.suspend_add("R5CX15D4P7P")
        self.assertEqual(adbtray.suspended_serials(), ["R5CX15D4P7P"])
        adbtray.suspend_add("RZCN8017T9E")
        self.assertEqual(len(adbtray.suspended_serials()), 2)
        adbtray.suspend_del("R5CX15D4P7P")
        self.assertEqual(adbtray.suspended_serials(), ["RZCN8017T9E"])

    def test_add_same_serial_no_duplicates(self):
        adbtray.suspend_add("SER1")
        adbtray.suspend_add("SER1")
        self.assertEqual(adbtray.suspended_serials(), ["SER1"])

    def test_case_insensitive_matching(self):
        # callers normalise both sides; the tray and the heal loop compare
        # norm_serial(stored) with the device serial
        adbtray.suspend_add("serial1")
        stored = {adbtray.norm_serial(s)
                  for s in adbtray.suspended_serials()}
        self.assertIn(adbtray.norm_serial("SERIAL1"), stored)

    def test_empty_serial_is_ignored(self):
        adbtray.suspend_add("")
        self.assertEqual(adbtray.suspended_serials(), [])


class MdnsEntryTests(unittest.TestCase):
    def test_entries_include_serial_and_target(self):
        with mock.patch.object(adbtray, "sh", return_value=MDNS_SAMPLE):
            entries = adbtray.mdns_entries()
        pairs = {t: s for s, t in entries}
        self.assertEqual(pairs["192.168.100.100:37123"], "R5CX15D4P7P")
        self.assertEqual(pairs["192.168.100.65:44115"], "RZCN8017T9E")

    def test_cached_entries_include_serial(self):
        """Serials are normalised on read so casing can never split a device."""
        fd, path = tempfile.mkstemp(suffix=".tsv")
        os.close(fd)
        orig = adbtray.CACHE_FILE
        adbtray.CACHE_FILE = path
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("my serial\t10.0.0.9\t5555\tNexus\t123\n")
            rows = adbtray.cached_entries()
            self.assertEqual(rows[0][0], "MY SERIAL")
            self.assertEqual(rows[0][1], "10.0.0.9:5555")
            self.assertEqual(rows[0][2], "Nexus")
        finally:
            adbtray.CACHE_FILE = orig
            os.unlink(path)


class PlatformTests(unittest.TestCase):
    def test_data_dir_contains_app_folder(self):
        self.assertTrue(adbtray.data_dir().endswith("adbconnect"))

    def test_paths_are_absolute(self):
        self.assertTrue(os.path.isabs(adbtray.CACHE_FILE))
        self.assertTrue(os.path.isabs(adbtray.LOG_FILE))

    def test_version_defined(self):
        self.assertGreaterEqual(int(adbtray.__version__.split(".")[0]), 12)


class V13FeatureTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        self._orig = adbtray.SETTINGS_FILE
        self._sdata = dict(adbtray.S.data)

    def tearDown(self):
        adbtray.S = adbtray.Settings(self._orig)
        if os.path.exists(self.path):
            os.unlink(self.path)

    def test_settings_roundtrip(self):
        s = adbtray.Settings(self.path)
        s.set("poll_interval_sec", 42)
        s.set("aliases", {"ABC123": "هاتفي"})
        s.save()
        s2 = adbtray.Settings(self.path)
        self.assertEqual(s2.get("poll_interval_sec"), 42)
        self.assertEqual(s2.get("aliases")["ABC123"], "هاتفي")

    def test_settings_defaults_on_missing_file(self):
        s = adbtray.Settings("/nonexistent/x.json")
        self.assertEqual(s.get("poll_interval_sec"),
                         adbtray.DEFAULT_SETTINGS["poll_interval_sec"])

    def test_version_is_newer(self):
        self.assertTrue(adbtray.version_is_newer("13.1.0", "13.0.0"))
        self.assertTrue(adbtray.version_is_newer("14", "13.9.9"))
        self.assertFalse(adbtray.version_is_newer("13.0.0", "13.0.0"))
        self.assertFalse(adbtray.version_is_newer("12.9", "13.0"))

    def test_resolve_label_alias_priority(self):
        aliases = {"SER1": "Work phone"}
        self.assertEqual(
            adbtray.resolve_label("SER1", "Pixel 7", aliases), "Work phone")
        self.assertEqual(
            adbtray.resolve_label("OTHER", "Pixel 7", aliases), "Pixel 7")

    def test_parse_device_info_full_sample(self):
        sample = ("SM S928U1\n"
                  "15\n"
                  "R5CX15D4P7P\n"
                  "  level: 73\n"
                  "109G   38G   71G  35%  /data\n"
                  "2: wlan0    inet 192.168.100.100/24 brd scope global wlan0\n"
                  "6: rmnet0    inet 10.0.0.5/30 scope global rmnet0\n")
        info = adbtray.parse_device_info(sample)
        self.assertEqual(info["model"], "SM S928U1")
        self.assertEqual(info["android"], "15")
        self.assertEqual(info["serial"], "R5CX15D4P7P")
        self.assertEqual(info["battery"], 73)
        self.assertEqual(info["storage"][2], "35")
        self.assertIn("192.168.100.100", info["ips"])
        self.assertNotIn("10.0.0.5", info["ips"])

    def test_battery_regex_from_dumpsys(self):
        raw = "  AC powered: false\n  level: 58\n  Charge counter: 1\n"
        m = re.search(r"level:\s*(\d+)", raw)
        self.assertEqual(int(m.group(1)), 58)

    def test_is_apk_filter(self):
        self.assertTrue(adbtray.is_apk("app.APK"))
        self.assertFalse(adbtray.is_apk("photo.png"))

    def test_tr_respects_language(self):
        original = adbtray.S.get("lang")
        try:
            adbtray.S.set("lang", "en")
            self.assertEqual(adbtray.tr("مرحبا", "Hello"), "Hello")
            adbtray.S.set("lang", "ar")
            self.assertEqual(adbtray.tr("مرحبا", "Hello"), "مرحبا")
        finally:
            adbtray.S.set("lang", original)

    def test_mdns_pairing_targets_parse(self):
        sample = ("List of mdns services\n"
                  "\tadb-x._adb-tls-pairing._tcp\t192.168.1.9:39999\n"
                  "\tadb-y._adb-tls-connect._tcp\t192.168.1.8:44444\n")
        with mock.patch.object(adbtray, "sh", return_value=sample):
            tg = adbtray.mdns_pairing_targets()
        self.assertEqual(tg, ["192.168.1.9:39999"])

    def test_config_dir_shape(self):
        d = adbtray.config_dir()
        self.assertTrue(d.endswith("adbconnect"))


class V1301Tests(unittest.TestCase):
    def test_build_pairing_uri_format(self):
        uri = adbtray.build_pairing_uri("awm-192-168-1-5", "123456@192.168.1.5:37843")
        self.assertEqual(uri,
                         "WIFI:T:ADB;S:awm-192-168-1-5;"
                         "P:123456@192.168.1.5:37843;;")

    def test_readiness_unknown_state_gives_guidance(self):
        items = adbtray.evaluate_readiness(None, None)
        self.assertEqual(len(items), 3)
        self.assertTrue(all(ok is None for ok, _, _ in items))

    def test_readiness_authorized_wireless_on(self):
        items = adbtray.evaluate_readiness("device", True)
        flags = [ok for ok, _, _ in items]
        self.assertEqual(flags, [True, True, True])

    def test_readiness_unauthorized_flags_fix(self):
        items = adbtray.evaluate_readiness("unauthorized", False)
        flags = [ok for ok, _, _ in items]
        self.assertEqual(flags, [True, False, False])

    @unittest.skipUnless(importlib.util.find_spec("qrcode"),
                         "qrcode not installed")
    def test_qr_png_generated_and_decodable_size(self):
        ensure_qt_app()
        pm = adbtray.make_qr_pixmap(
            adbtray.build_pairing_uri("test", "123456@1.2.3.4:5555"))
        self.assertIsNotNone(pm)
        self.assertGreater(pm.width(), 50)

    def test_version_patch_compare_for_release_flow(self):
        self.assertTrue(adbtray.version_is_newer("13.0.1", "13.0.0"))
        self.assertFalse(adbtray.version_is_newer("13.0.1", "13.0.1"))


class GuiSmokeTests(unittest.TestCase):
    """Headless construction tests — catch silent slot crashes."""

    def test_pair_dialog_builds(self):
        ensure_qt_app()
        d = adbtray.PairDialog()
        self.assertTrue(d.readiness.text())
        self.assertEqual(d._tabs.currentIndex(), 1)

    def test_pair_dialog_tab_order_scan_first(self):
        ensure_qt_app()
        d = adbtray.PairDialog(start_tab="scan")
        self.assertEqual(d._tabs.currentIndex(), 0)
        self.assertTrue(d.scan_uri.startswith("WIFI:T:ADB;"))

    @unittest.skipUnless(importlib.util.find_spec("qrcode"),
                         "qrcode not installed")
    def test_pair_dialog_tabs_actually_visible(self):
        ensure_qt_app()
        d = adbtray.PairDialog(start_tab="scan")
        d.resize(500, 660)
        d.show()
        try:
            self.assertTrue(d._tabs.isVisible(),
                            "tabs must be added to the dialog layout")
            self.assertTrue(d.scan_qr_img.pixmap() is not None
                            and not d.scan_qr_img.pixmap().isNull(),
                            "scan tab must show a QR pixmap")
        finally:
            d.hide()

    def test_pair_dialog_qr_start_tab(self):
        ensure_qt_app()
        d = adbtray.PairDialog(start_tab="qr")
        self.assertEqual(d._tabs.currentIndex(), 0)

    def test_pair_dialog_has_no_manual_qr_tab(self):
        ensure_qt_app()
        d = adbtray.PairDialog()
        self.assertEqual(d._tabs.count(), 2)
        self.assertIs(d._tabs.widget(0), d._scan_tab)
        texts = [d._tabs.tabText(i) for i in range(2)]
        self.assertNotIn("Manual QR", texts)
        self.assertNotIn("QR يدوي", texts)

    def test_mdns_target_for_serial(self):
        entries = [("R5CX15D4P7P", "192.168.1.5:1234"),
                   ("RZCN8017T9E", "192.168.1.6:5678")]
        self.assertEqual(
            adbtray.mdns_target_for_serial(entries, "r5cx15d4p7p"),
            "192.168.1.5:1234")
        self.assertIsNone(adbtray.mdns_target_for_serial(entries, "NOPE"))

    def test_dropzone_has_close_button(self):
        ensure_qt_app()
        z = adbtray.DropZone(tray=None)
        self.assertTrue(hasattr(z, "close_btn"))
        self.assertTrue(z.close_btn.isVisibleTo(z))

    def test_dropzone_close_hides_and_saves(self):
        ensure_qt_app()
        z = adbtray.DropZone(tray=None)
        orig = adbtray.S.get("dropzone_geometry")
        try:
            z.show()
            z.close_me()
            self.assertFalse(z.isVisible())
        finally:
            adbtray.S.set("dropzone_geometry", orig)
            adbtray.S.save()


class V1303Tests(unittest.TestCase):
    def test_gen_pair_creds_format(self):
        name, pwd = adbtray.gen_pair_creds()
        self.assertTrue(re.match(r"^awm-\d{6}$", name))
        self.assertEqual(len(pwd), 6)
        self.assertTrue(re.match(r"^[A-Z0-9]{6}$", pwd))

    def test_find_pairing_service_matches_exact_name(self):
        out = ("\tawm-123456._adb-tls-pairing._tcp\t192.168.1.9:39999\n"
               "\tother._adb-tls-pairing._tcp\t10.0.0.1:11111\n")
        self.assertEqual(adbtray.find_pairing_service(out, "awm-123456"),
                         "192.168.1.9:39999")
        self.assertIsNone(adbtray.find_pairing_service(out, "nope"))

    def test_find_connect_service_by_host(self):
        out = ("\tadb-old._adb-tls-connect._tcp\t192.168.0.4:46337\n"
               "\tadb-new._adb-tls-connect._tcp\t192.168.0.50:37555\n")
        self.assertEqual(
            adbtray.find_connect_service_for_host(out, "192.168.0.50"),
            "192.168.0.50:37555")
        self.assertIsNone(
            adbtray.find_connect_service_for_host(out, "192.168.0.5"))
        self.assertIsNone(
            adbtray.find_connect_service_for_host("nothing here", "1.2.3.4"))

    def test_mdns_entries_include_classic_adb_tcp(self):
        out = ("List of discovered mdns services\n"
               "\tadb-R5CX15D4P7P\t_adb._tcp\t192.168.100.100:5555\n"
               "\tadb-R5CX15D4P7P-abc123._adb-tls-connect._tcp"
               "\t192.168.100.100:37123\n")
        with mock.patch.object(adbtray, "sh", return_value=out):
            entries = adbtray.mdns_entries()
        self.assertIn(("R5CX15D4P7P", "192.168.100.100:5555"), entries)
        self.assertIn(("R5CX15D4P7P", "192.168.100.100:37123"), entries)

    def test_save_cache_entry_inserts_and_updates(self):
        fd, path = tempfile.mkstemp(suffix=".tsv")
        os.close(fd)
        orig = adbtray.CACHE_FILE
        adbtray.CACHE_FILE = path
        try:
            adbtray.save_cache_entry("S1", "10.0.0.5:5555", "Dev A")
            adbtray.save_cache_entry("S2", "10.0.0.6:5556", "Dev B")
            rows = dict((s, (t, l)) for s, t, l in
                        [(c[0], c[1], c[2]) for c in adbtray.cached_entries()])
            self.assertEqual(rows["S1"], ("10.0.0.5:5555", "Dev A"))
            adbtray.save_cache_entry("S1", "172.16.0.9:4444", "Dev A")
            entries = {c[0]: c[1] for c in adbtray.cached_entries()}
            self.assertEqual(entries["S1"], "172.16.0.9:4444")
            self.assertEqual(len(entries), 2)
        finally:
            adbtray.CACHE_FILE = orig
            os.unlink(path)

    def test_scan_uri_uses_generated_creds(self):
        name, pwd = adbtray.gen_pair_creds()
        uri = adbtray.build_pairing_uri(name, pwd)
        self.assertIn(f"S:{name};", uri)
        self.assertIn(f"P:{pwd};;", uri)


    def test_ensure_official_adb_path_prepends(self):
        fd_dir = tempfile.mkdtemp()
        try:
            open(os.path.join(fd_dir, "adb" if os.name != "nt"
                              else "adb.exe"), "w").close()
            saved = os.environ.get("PATH", "")
            orig = adbtray.official_tools_dir
            adbtray.official_tools_dir = lambda: fd_dir
            try:
                res = adbtray.ensure_official_adb_path()
                self.assertTrue(res)
                self.assertTrue(os.environ["PATH"].startswith(fd_dir))
            finally:
                adbtray.official_tools_dir = orig
                os.environ["PATH"] = saved
        finally:
            import shutil as _sh
            _sh.rmtree(fd_dir, ignore_errors=True)


class OpGateTests(unittest.TestCase):
    """The operation gate must never stick: expiry, queue, watchdog."""

    def test_gate_expiry_runs_immediately(self):
        ensure_qt_app()
        t = adbtray.Tray()
        ran = []
        t.set_busy(True, timeout=0.15)
        time.sleep(0.2)
        t.run_job(lambda: ran.append(1), blocking=True, timeout=30)
        self.assertEqual(ran, [1])
        self.assertTrue(t.busy)
        t.on_busy_release(t._busy_owner)
        self.assertFalse(t.busy)

    def test_gate_queues_while_busy_then_releases(self):
        ensure_qt_app()
        t = adbtray.Tray()
        ran = []

        def first():
            time.sleep(1.2)
            ran.append("first")

        t.run_job(first, blocking=True, timeout=30)
        deadline = time.time() + 2
        while not ran and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(ran, ["first"])
        t.run_job(lambda: ran.append("q"), blocking=True)
        self.assertEqual(ran, ["first"])
        self.assertIsNotNone(t._queued)
        t.on_busy_release(t._busy_owner)
        deadline = time.time() + 2
        while len(ran) < 2 and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(ran, ["first", "q"])
        t.on_busy_release(t._busy_owner)
        self.assertFalse(t.busy)

    def test_watchdog_clears_expired_busy(self):
        ensure_qt_app()
        t = adbtray.Tray()
        t.set_busy(True, timeout=0.1)
        time.sleep(0.2)
        t.watchdog_tick()
        self.assertFalse(t.busy)

    def test_reconnect_one_job_runs_without_unbound(self):
        ensure_qt_app()
        t = adbtray.Tray()
        msgs = []
        t.op_done.connect(lambda title, msg: msgs.append(msg))
        with mock.patch.object(adbtray, "sh", return_value=""), \
             mock.patch.object(adbtray, "list_devices", return_value=[]), \
             mock.patch.object(adbtray, "mdns_entries", return_value=[]), \
             mock.patch.object(adbtray, "device_serial",
                               return_value="TESTSER"):
            t.reconnect_one("1.2.3.4:5555", "")
            from PyQt5.QtWidgets import QApplication
            # the verified-connect path retries with backoff before giving up
            deadline = time.time() + 40
            while not msgs and time.time() < deadline:
                QApplication.processEvents()
                time.sleep(0.02)
        self.assertTrue(msgs, "operation must report a result")
        joined = " ".join(msgs)
        self.assertNotIn("cannot access local variable", joined)
        self.assertIn("1.2.3.4", joined)

    def test_foreign_release_ignored(self):
        ensure_qt_app()
        t = adbtray.Tray()
        t.set_busy(True, timeout=30)
        t.on_busy_release(object())
        self.assertTrue(t.busy)
        t.on_busy_release(None)
        self.assertFalse(t.busy)


class V13013Tests(unittest.TestCase):
    """APK install UX: error mapping, drop filtering, progress dialog."""

    def test_friendly_error_success_is_empty(self):
        self.assertEqual(adbtray.friendly_adb_error("Success"), "")
        self.assertEqual(
            adbtray.friendly_adb_error("Performing Streamed Install\nSuccess"),
            "")

    def test_friendly_error_storage_full(self):
        msg = adbtray.friendly_adb_error(
            "INSTALL_FAILED_INSUFFICIENT_STORAGE")
        self.assertTrue(msg)

    def test_friendly_error_signature(self):
        out = "INSTALL_FAILED_UPDATE_INCOMPATIBLE: package signatures"
        msg = adbtray.friendly_adb_error(out)
        self.assertTrue(msg)
        self.assertNotIn("unknown", msg.lower())

    def test_friendly_error_downgrade(self):
        self.assertTrue(
            adbtray.friendly_adb_error("INSTALL_FAILED_VERSION_DOWNGRADE"))

    def test_friendly_error_cancelled_on_device(self):
        self.assertTrue(
            adbtray.friendly_adb_error("Install canceled by user"))

    def test_friendly_error_invalid_apk(self):
        self.assertTrue(
            adbtray.friendly_adb_error("INSTALL_FAILED_INVALID_APK"))

    def test_friendly_error_offline(self):
        self.assertTrue(adbtray.friendly_adb_error("error: device offline"))

    def test_friendly_error_device_not_found(self):
        out = "adb: error: failed to get feature set: " \
              "device 'R5CX15D4P7P' not found"
        self.assertTrue(adbtray.friendly_adb_error(out))

    def test_friendly_error_unknown_keeps_raw_line(self):
        out = "adb: some totally novel failure"
        msg = adbtray.friendly_adb_error(out)
        self.assertIn("some totally novel failure", msg)

    def test_friendly_error_missing_file(self):
        out = "adb: failed to stat /path/with spaces/app.apk: " \
              "No such file or directory"
        msg = adbtray.friendly_adb_error(out)
        self.assertIn("app.apk", msg)

    def test_run_one_missing_file_reports_error(self):
        """A vanished/moved APK must fail gracefully, not crash."""
        ensure_qt_app()
        t = adbtray.Tray()
        msgs = []
        t.op_done.connect(lambda title, msg: msgs.append(msg))
        fake_dev = {"serial": "SERX", "model": "m", "state": "device"}
        missing = "/tmp/definitely_gone_%d.apk" % time.time_ns()
        with mock.patch.object(adbtray.subprocess, "Popen",
                               side_effect=FileNotFoundError("adb")):
            t._do_install([missing], fake_dev)
            from PyQt5.QtWidgets import QApplication
            deadline = time.time() + 5
            while not msgs and time.time() < deadline:
                QApplication.processEvents()
                time.sleep(0.02)
        self.assertTrue(msgs, "must report even when the file is gone")
        self.assertIn(os.path.basename(missing), "\n".join(msgs))

    def test_install_progress_dialog_flow(self):
        ensure_qt_app()
        from PyQt5.QtWidgets import QApplication
        dlg = adbtray.InstallProgressDialog(3, "t")
        dlg.show()
        self.assertFalse(dlg.cancel_requested())
        dlg.step_changed.emit("app.apk", 1)
        QApplication.processEvents()
        self.assertEqual(dlg.bar.value(), 1)
        self.assertIn("app.apk", dlg.file_label.text())
        dlg.request_cancel()
        self.assertTrue(dlg.cancel_requested())
        self.assertFalse(dlg.cancel_btn.isEnabled())
        # finish must close via the queued signal, not fake the bar
        bar_before = dlg.bar.value()
        dlg.finish()
        QApplication.processEvents()
        self.assertEqual(dlg.bar.value(), bar_before)

    def test_do_install_reports_reasons_and_skips(self):
        ensure_qt_app()
        from PyQt5.QtWidgets import QApplication
        t = adbtray.Tray()
        msgs = []
        t.op_done.connect(lambda title, msg: msgs.append(msg))
        fake_dev = {"serial": "SERX", "model": "m", "state": "device"}

        class FakeProc:
            def __init__(self, out):
                self._out = out

            def poll(self):
                return 0

            def terminate(self):
                pass

            def kill(self):
                pass

            def wait(self, timeout=None):
                return 0

        good = FakeProc("Success\n")
        bad = FakeProc("INSTALL_FAILED_INSUFFICIENT_STORAGE\n")

        def fake_popen(cmd, stdout=None, stderr=None, stdin=None):
            return bad if "bad.apk" in cmd else good

        with mock.patch.object(adbtray.subprocess, "Popen",
                               side_effect=fake_popen):
            t._do_install(["/tmp/good.apk", "/tmp/bad.apk"], fake_dev,
                          rejected=["notes.txt"])
            deadline = time.time() + 5
            while not msgs and time.time() < deadline:
                QApplication.processEvents()
                time.sleep(0.02)
        self.assertTrue(msgs, "install must report a result")
        joined = "\n".join(msgs)
        self.assertIn("good.apk", joined)
        self.assertIn("bad.apk", joined)

    def test_do_install_while_busy_never_orphans_dialog(self):
        """Queued install must not flash a dialog before it runs."""
        ensure_qt_app()
        from PyQt5.QtWidgets import QApplication
        t = adbtray.Tray()
        release = []

        def holder():  # occupies the gate like a real running operation
            time.sleep(1.0)
            release.append(1)

        t.run_job(holder, blocking=True, timeout=30)
        fake_dev = {"serial": "SERX", "model": "m", "state": "device"}
        install_calls = []

        def counting(*args, **kwargs):
            cmd = list(args[0])
            if len(cmd) >= 5 and cmd[3] == "install":
                install_calls.append(cmd)
            proc = mock.MagicMock()
            proc.poll.return_value = 0
            proc.wait.return_value = 0
            return proc

        with mock.patch.object(adbtray.subprocess, "Popen",
                               side_effect=counting):
            t._do_install(["/tmp/x.apk"], fake_dev)
            QApplication.processEvents()
            # run_job queued it (busy) — preflight must have skipped show()
            self.assertIsNotNone(t._queued)
            deadline = time.time() + 8
            while not release and time.time() < deadline:
                QApplication.processEvents()
                time.sleep(0.02)
            # after the holder finishes, queued install runs for real
            deadline = time.time() + 8
            while not install_calls and time.time() < deadline:
                QApplication.processEvents()
                time.sleep(0.02)
            # pump a little longer to catch any double execution
            t0 = time.time()
            while time.time() - t0 < 1.0:
                QApplication.processEvents()
                time.sleep(0.02)
        self.assertEqual(len(install_calls), 1,
                         f"queued install must execute exactly once, "
                         f"got {len(install_calls)}")


PROBE_SAMPLE = """AWM_SERIAL=r5cx15d4p7p
AWM_MODEL=SM_S928U1
AWM_SDK=34
AWM_WIFI=1
AWM_BATTERY=73
"""


class IdentityTests(unittest.TestCase):
    """Serial normalisation is the anchor for every de-duplication rule."""

    def test_norm_serial_trims_and_uppercases(self):
        self.assertEqual(adbtray.norm_serial("  r5cx15d4p7p\n"), "R5CX15D4P7P")
        self.assertEqual(adbtray.norm_serial(None), "")
        self.assertEqual(adbtray.norm_serial(""), "")

    def test_split_target_handles_usb_serial(self):
        self.assertEqual(adbtray.split_target("192.168.1.5:41234"),
                         ("192.168.1.5", "41234"))
        self.assertEqual(adbtray.split_target("R5CX15D4P7P"),
                         ("R5CX15D4P7P", ""))
        self.assertEqual(adbtray.target_host("10.0.0.9:5555"), "10.0.0.9")

    def test_is_network_target(self):
        self.assertTrue(adbtray.is_network_target("10.0.0.9:5555"))
        self.assertTrue(adbtray.is_network_target("adb-XYZ-abc._tcp"))
        self.assertFalse(adbtray.is_network_target("R5CX15D4P7P"))


class DeviceProbeTests(unittest.TestCase):
    def test_parses_every_field(self):
        p = adbtray.parse_device_probe(PROBE_SAMPLE)
        self.assertEqual(p["serial"], "R5CX15D4P7P")
        self.assertEqual(p["model"], "SM S928U1")
        self.assertEqual(p["sdk"], 34)
        self.assertIs(p["adb_wifi"], True)
        self.assertEqual(p["battery"], 73)
        self.assertTrue(p["alive"])

    def test_missing_fields_do_not_shift_others(self):
        p = adbtray.parse_device_probe(
            "AWM_SERIAL=ABC\nAWM_MODEL=\nAWM_SDK=\nAWM_WIFI=null\n"
            "AWM_BATTERY=\n")
        self.assertEqual(p["serial"], "ABC")
        self.assertEqual(p["model"], "")
        self.assertIsNone(p["sdk"])
        self.assertIsNone(p["adb_wifi"])
        self.assertIsNone(p["battery"])

    def test_no_answer_is_not_alive(self):
        p = adbtray.parse_device_probe("")
        self.assertFalse(p["alive"])
        self.assertEqual(p["serial"], "")

    def test_garbage_output_is_not_alive(self):
        p = adbtray.parse_device_probe("error: device offline\n")
        self.assertFalse(p["alive"])

    def test_wifi_off_is_false_not_none(self):
        self.assertIs(adbtray.parse_device_probe("AWM_WIFI=0")["adb_wifi"],
                      False)


class ConnectStrategyTests(unittest.TestCase):
    """`adb tcpip` restarts adbd and switches Wireless debugging off, so it
    must be the last option, never the first."""

    def test_existing_mdns_advert_wins(self):
        self.assertEqual(
            adbtray.plan_connect_strategy(34, True, "10.0.0.9:41234"),
            (adbtray.STRATEGY_MDNS, "10.0.0.9:41234"))

    def test_mdns_advert_wins_even_on_legacy_android(self):
        self.assertEqual(
            adbtray.plan_connect_strategy(28, None, "10.0.0.9:5555"),
            (adbtray.STRATEGY_MDNS, "10.0.0.9:5555"))

    def test_modern_without_advert_enables_wireless_debugging(self):
        self.assertEqual(adbtray.plan_connect_strategy(30, False, ""),
                         (adbtray.STRATEGY_ENABLE_WIFI, ""))
        self.assertEqual(adbtray.plan_connect_strategy(34, None, ""),
                         (adbtray.STRATEGY_ENABLE_WIFI, ""))

    def test_modern_with_toggle_on_waits_instead_of_restarting_adbd(self):
        self.assertEqual(adbtray.plan_connect_strategy(33, True, ""),
                         (adbtray.STRATEGY_AWAIT_MDNS, ""))

    def test_legacy_android_uses_tcpip(self):
        self.assertEqual(adbtray.plan_connect_strategy(29, None, ""),
                         (adbtray.STRATEGY_TCPIP, ""))

    def test_unknown_sdk_uses_tcpip(self):
        self.assertEqual(adbtray.plan_connect_strategy(None, None, ""),
                         (adbtray.STRATEGY_TCPIP, ""))

    def test_boundary_is_android_11(self):
        self.assertEqual(adbtray.WIRELESS_DEBUGGING_SDK, 30)
        self.assertEqual(adbtray.plan_connect_strategy(30, None, "")[0],
                         adbtray.STRATEGY_ENABLE_WIFI)
        self.assertEqual(adbtray.plan_connect_strategy(29, None, "")[0],
                         adbtray.STRATEGY_TCPIP)


class NoAdbdRestartOnHealingTests(unittest.TestCase):
    """Source guard for the reported bug: disconnecting or healing a link must
    never restart adbd, because that is what switches the phone's
    Wireless-debugging toggle off."""

    ROOT = os.path.join(os.path.dirname(__file__), "..")

    def _read(self, rel):
        with open(os.path.join(self.ROOT, rel), encoding="utf-8") as f:
            return f.read()

    # invocation shapes only, so the field name `"usb"` and prose mentioning
    # the command in comments do not trip the guard
    ADB_USB_CALLS = (
        r'\[\s*"adb"[^\]]*"usb"',          # python:  ["adb", "-s", s, "usb"]
        r'\badbq?\s+-s\s+"?\$\{?\w+\}?"?\s+usb\b',   # bash:  adb -s "$s" usb
        r'\badb\s+-s\s+\$\w+\s+usb\b',     # powershell: adb -s $s usb
    )

    def test_no_source_invokes_adb_usb(self):
        for rel in ("tray/adbtray.py", "scripts/adbconnect.sh",
                    "scripts/adbconnect.ps1"):
            text = self._read(rel)
            for pattern in self.ADB_USB_CALLS:
                self.assertIsNone(
                    re.search(pattern, text),
                    f"{rel} must not run `adb usb`: it drops the wireless "
                    f"listener and turns the toggle off")

    def test_healing_uses_adb_reconnect_offline(self):
        self.assertIn("reconnect", adbtray.heal_offline_transport.__doc__ or "")
        for rel in ("tray/adbtray.py", "scripts/adbconnect.sh",
                    "scripts/adbconnect.ps1"):
            self.assertIn("reconnect", self._read(rel))

    def test_tcpip_paths_restore_the_wireless_toggle(self):
        tray = self._read("tray/adbtray.py")
        self.assertIn("adb_wifi_enabled", tray)
        self.assertIn("enable_wireless_debugging", tray)
        sh_src = self._read("scripts/adbconnect.sh")
        self.assertIn("enable_wireless_debugging", sh_src)
        self.assertIn("adb_wifi_enabled", sh_src)

    def test_tool_output_carries_no_emoji(self):
        """No emoji anywhere in the shipped tools."""
        for rel in ("tray/adbtray.py", "scripts/adbconnect.sh",
                    "scripts/adbconnect.ps1", "install.sh", "install.ps1",
                    "uninstall.sh", "tests/run_tests.sh",
                    "README.md", "README.ar.md"):
            for ch in self._read(rel):
                o = ord(ch)
                self.assertFalse(
                    0x1F000 <= o <= 0x1FAFF or 0x2600 <= o <= 0x27BF
                    or o in (0x2B50, 0xFE0F, 0x2705, 0x274C, 0x23F3, 0x23FA),
                    f"{rel} contains the decorative glyph {ch!r}")


class ConnectCandidateTests(unittest.TestCase):
    """A refused mDNS advert must not end the search: adverts outlive the
    service they describe, and a phone taken wireless the legacy way is still
    listening on the fixed port."""

    SER = "R5CX15D4P7P"

    def test_fresh_advert_comes_first_then_saved_then_classic(self):
        got = adbtray.connect_candidates(
            self.SER, "10.17.111.145:5555",
            [(self.SER, "10.17.111.145:36947")], 5555)
        self.assertEqual(got, ["10.17.111.145:36947", "10.17.111.145:5555"])

    def test_classic_port_is_added_for_an_advert_only_device(self):
        got = adbtray.connect_candidates(
            self.SER, "", [(self.SER, "10.17.111.145:36947")], 5555)
        self.assertEqual(got, ["10.17.111.145:36947", "10.17.111.145:5555"])

    def test_second_host_also_gets_the_classic_port(self):
        got = adbtray.connect_candidates(
            self.SER, "192.168.1.9:41111",
            [(self.SER, "10.0.0.5:36947")], 5555)
        self.assertEqual(got, ["10.0.0.5:36947", "192.168.1.9:41111",
                               "10.0.0.5:5555", "192.168.1.9:5555"])

    def test_no_duplicates_when_saved_port_is_the_classic_one(self):
        got = adbtray.connect_candidates(self.SER, "10.0.0.5:5555", [], 5555)
        self.assertEqual(got, ["10.0.0.5:5555"])

    def test_custom_classic_port_is_honoured(self):
        got = adbtray.connect_candidates(self.SER, "10.0.0.5:41000", [], 5599)
        self.assertEqual(got, ["10.0.0.5:41000", "10.0.0.5:5599"])

    def test_advert_for_another_serial_is_ignored(self):
        got = adbtray.connect_candidates(
            self.SER, "10.0.0.5:5555", [("OTHER", "10.0.0.9:36947")], 5555)
        self.assertEqual(got, ["10.0.0.5:5555"])

    def test_nothing_known_yields_nothing(self):
        self.assertEqual(adbtray.connect_candidates("", "", [], 5555), [])

    def test_serial_casing_still_matches_the_advert(self):
        got = adbtray.connect_candidates(
            "r5cx15d4p7p", "", [(self.SER, "10.0.0.5:36947")], 5555)
        self.assertEqual(got[0], "10.0.0.5:36947")


class FriendlyConnectErrorTests(unittest.TestCase):
    def test_success_has_no_reason(self):
        self.assertEqual(
            adbtray.friendly_connect_error("connected to 10.0.0.9:5555"), "")

    def test_refused_explains_the_toggle(self):
        msg = adbtray.friendly_connect_error(
            "failed to connect to '10.0.0.9:5555': Connection refused")
        self.assertTrue(msg)
        self.assertNotIn("unknown", msg.lower())

    def test_unreachable_and_timeout_are_distinct(self):
        a = adbtray.friendly_connect_error("No route to host")
        b = adbtray.friendly_connect_error("Operation timed out")
        self.assertTrue(a and b)
        self.assertNotEqual(a, b)

    def test_unknown_output_keeps_the_raw_line(self):
        self.assertIn("something odd",
                      adbtray.friendly_connect_error("something odd"))


class MergeDeviceViewTests(unittest.TestCase):
    """The duplicate-row bug: one phone answers to a USB serial, a stale
    cached ip:5555 and a fresh mDNS ip:41234 at the same time."""

    SER = "R5CX15D4P7P"

    def test_stale_cache_and_fresh_mdns_collapse_into_one_row(self):
        rows = adbtray.merge_device_view(
            devices=[{"serial": "192.168.1.5:41234", "state": "device",
                      "model": "SM S928U1", "usb": False}],
            serial_by_target={"192.168.1.5:41234": self.SER},
            cached=[(self.SER, "192.168.1.5:5555", "SM S928U1")],
            mdns=[(self.SER, "192.168.1.5:41234")],
            suspended=[])
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["online"])
        self.assertEqual(rows[0]["net_target"], "192.168.1.5:41234")
        self.assertEqual(rows[0]["tag"], adbtray.TAG_WIFI)

    def test_usb_and_wireless_link_are_the_same_device(self):
        rows = adbtray.merge_device_view(
            devices=[{"serial": self.SER, "state": "device",
                      "model": "SM S928U1", "usb": True},
                     {"serial": "192.168.1.5:41234", "state": "device",
                      "model": "SM S928U1", "usb": False}],
            serial_by_target={self.SER: self.SER,
                              "192.168.1.5:41234": self.SER},
            cached=[(self.SER, "192.168.1.5:41234", "SM S928U1")],
            mdns=[],
            suspended=[])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["tag"], adbtray.TAG_BOTH)
        # device operations prefer the steadier USB link
        self.assertEqual(rows[0]["target"], self.SER)

    def test_serial_casing_never_splits_a_device(self):
        rows = adbtray.merge_device_view(
            devices=[],
            serial_by_target={},
            cached=[("r5cx15d4p7p", "192.168.1.5:5555", "Phone")],
            mdns=[("R5CX15D4P7P", "192.168.1.5:41234")],
            suspended=[])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["serial"], self.SER)

    def test_fresh_mdns_port_is_preferred_for_reconnecting(self):
        rows = adbtray.merge_device_view(
            devices=[], serial_by_target={},
            cached=[(self.SER, "192.168.1.5:5555", "Phone")],
            mdns=[(self.SER, "192.168.1.5:41234")],
            suspended=[])
        self.assertEqual(rows[0]["known_target"], "192.168.1.5:41234")
        self.assertFalse(rows[0]["online"])

    def test_two_phones_stay_two_rows(self):
        rows = adbtray.merge_device_view(
            devices=[], serial_by_target={},
            cached=[("SER_A", "192.168.1.5:5555", "A"),
                    ("SER_B", "192.168.1.6:5555", "B")],
            mdns=[], suspended=[])
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["serial"] for r in rows}, {"SER_A", "SER_B"})

    def test_recycled_dhcp_lease_does_not_fuse_two_phones(self):
        rows = adbtray.merge_device_view(
            devices=[], serial_by_target={},
            cached=[("SER_OLD", "192.168.1.5:5555", "old phone")],
            mdns=[("SER_NEW", "192.168.1.5:41234")],
            suspended=[])
        self.assertEqual(len(rows), 2,
                         "same address but different serials are not one phone")

    def test_cache_row_without_serial_merges_on_address(self):
        rows = adbtray.merge_device_view(
            devices=[], serial_by_target={},
            cached=[("", "192.168.1.5:5555", "legacy row")],
            mdns=[(self.SER, "192.168.1.5:41234")],
            suspended=[])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["serial"], self.SER)

    def test_suspended_flag_only_applies_while_offline(self):
        offline = adbtray.merge_device_view(
            devices=[], serial_by_target={},
            cached=[(self.SER, "192.168.1.5:5555", "Phone")],
            mdns=[], suspended=[self.SER.lower()])
        self.assertTrue(offline[0]["suspended"])
        online = adbtray.merge_device_view(
            devices=[{"serial": "192.168.1.5:5555", "state": "device",
                      "model": "Phone", "usb": False}],
            serial_by_target={"192.168.1.5:5555": self.SER},
            cached=[(self.SER, "192.168.1.5:5555", "Phone")],
            mdns=[], suspended=[self.SER])
        self.assertFalse(online[0]["suspended"])

    def test_unauthorized_device_is_not_online(self):
        rows = adbtray.merge_device_view(
            devices=[{"serial": self.SER, "state": "unauthorized",
                      "model": self.SER, "usb": True}],
            serial_by_target={}, cached=[], mdns=[], suspended=[])
        self.assertFalse(rows[0]["online"])
        self.assertEqual(rows[0]["state"], "unauthorized")

    def test_alias_wins_over_model(self):
        rows = adbtray.merge_device_view(
            devices=[{"serial": self.SER, "state": "device",
                      "model": "SM S928U1", "usb": True}],
            serial_by_target={self.SER: self.SER},
            cached=[], mdns=[], suspended=[],
            aliases={self.SER: "Work phone"})
        self.assertEqual(rows[0]["label"], "Work phone")

    def test_battery_is_carried_on_the_row(self):
        rows = adbtray.merge_device_view(
            devices=[{"serial": self.SER, "state": "device",
                      "model": "P", "usb": True}],
            serial_by_target={self.SER: self.SER},
            cached=[], mdns=[], suspended=[],
            batteries={self.SER: 42})
        self.assertEqual(rows[0]["battery"], 42)

    def test_empty_world_is_an_empty_view(self):
        self.assertEqual(
            adbtray.merge_device_view([], {}, [], [], []), [])

    def test_signature_changes_only_with_visible_state(self):
        args = ([], {}, [(self.SER, "1.2.3.4:5555", "P")], [], [])
        a = adbtray.view_signature(adbtray.merge_device_view(*args), "ar")
        b = adbtray.view_signature(adbtray.merge_device_view(*args), "ar")
        self.assertEqual(a, b)
        c = adbtray.view_signature(adbtray.merge_device_view(*args), "en")
        self.assertNotEqual(a, c)


class CacheDeduplicationTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".tsv")
        os.close(fd)
        self._orig = adbtray.CACHE_FILE
        adbtray.CACHE_FILE = self.path

    def tearDown(self):
        adbtray.CACHE_FILE = self._orig
        if os.path.exists(self.path):
            os.unlink(self.path)

    def _write(self, text):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)

    def test_rotated_port_replaces_the_row(self):
        adbtray.save_cache_entry("SER1", "10.0.0.5:5555", "Phone")
        adbtray.save_cache_entry("SER1", "10.0.0.5:41234", "Phone")
        rows = adbtray.cached_entries()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], "10.0.0.5:41234")

    def test_serial_casing_does_not_create_a_second_row(self):
        adbtray.save_cache_entry("ser1", "10.0.0.5:5555", "Phone")
        adbtray.save_cache_entry("SER1", "10.0.0.9:5555", "Phone")
        self.assertEqual(len(adbtray.cached_entries()), 1)

    def test_new_device_on_a_recycled_address_replaces_the_old_row(self):
        adbtray.save_cache_entry("OLD", "10.0.0.5:5555", "Old")
        adbtray.save_cache_entry("NEW", "10.0.0.5:5555", "New")
        rows = adbtray.cached_entries()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "NEW")

    def test_legacy_duplicated_file_is_repaired_on_read(self):
        self._write("SER1\t10.0.0.5\t5555\tPhone\t1\n"
                    "ser1\t10.0.0.5\t41234\tPhone\t2\n"
                    "SER2\t10.0.0.6\t5555\tOther\t3\n")
        rows = adbtray.cached_entries()
        self.assertEqual(len(rows), 2)
        by_serial = {s: t for s, t, _ in rows}
        self.assertEqual(by_serial["SER1"], "10.0.0.5:41234")

    def test_short_and_blank_lines_are_ignored(self):
        self._write("\nbroken\nSER1\t10.0.0.5\t5555\tPhone\t1\n")
        self.assertEqual(len(adbtray.cached_entries()), 1)


class ScreenOffOnTests(unittest.TestCase):
    """Per-device screen off/on: same scrcpy -S method as the tray menu."""

    T = "192.168.100.65:5555"

    def test_screen_off_args_contents(self):
        self.assertIn("-S", adbtray.SCREEN_OFF_ARGS)
        self.assertIn("-w", adbtray.SCREEN_OFF_ARGS)
        self.assertIn("--power-off-on-close", adbtray.SCREEN_OFF_ARGS)

    def test_launch_merges_user_args_and_dedupes(self):
        with mock.patch.object(adbtray, "scrcpy_running",
                               return_value=False), \
             mock.patch("subprocess.Popen") as pop, \
             mock.patch.object(adbtray, "S") as s:
            s.get.return_value = "--max-fps 60 -S"
            self.assertTrue(adbtray.launch_scrcpy_screen_off(self.T))
            cmd = pop.call_args[0][0]
            self.assertEqual(cmd[:3], ["scrcpy", "-s", self.T])
            self.assertEqual(cmd.count("-S"), 1)
            for a in adbtray.SCREEN_OFF_ARGS:
                self.assertIn(a, cmd)

    def test_launch_skips_restart_when_already_off(self):
        with mock.patch.object(adbtray, "scrcpy_running",
                               return_value=True), \
             mock.patch.object(
                 adbtray, "_scrcpy_cmdline",
                 return_value=f"1234 scrcpy -s {self.T} -S -w"), \
             mock.patch.object(adbtray, "stop_scrcpy") as stop, \
             mock.patch("subprocess.Popen") as pop, \
             mock.patch.object(adbtray, "notify"):
            self.assertTrue(adbtray.launch_scrcpy_screen_off(self.T))
            stop.assert_not_called()
            pop.assert_not_called()

    def test_launch_restarts_when_running_without_flag(self):
        with mock.patch.object(adbtray, "scrcpy_running",
                               side_effect=[True, False, False]), \
             mock.patch.object(
                 adbtray, "_scrcpy_cmdline",
                 return_value=f"1234 scrcpy -s {self.T}"), \
             mock.patch.object(adbtray, "stop_scrcpy",
                               return_value=True) as stop, \
             mock.patch("subprocess.Popen") as pop, \
             mock.patch.object(adbtray, "S") as s:
            s.get.return_value = ""
            self.assertTrue(adbtray.launch_scrcpy_screen_off(self.T))
            stop.assert_called_once_with(self.T)
            pop.assert_called_once()

    def test_stop_kills_only_matching_target(self):
        out = ("111 scrcpy -s 10.0.0.1:5555\n"
               f"222 scrcpy -s {self.T}\n")
        with mock.patch.object(adbtray, "sh", return_value=out):
            if adbtray.IS_WINDOWS:
                with mock.patch("subprocess.run") as run:
                    self.assertTrue(adbtray.stop_scrcpy(self.T))
                    run.assert_called_once_with(
                        ["taskkill", "/PID", "222", "/F"],
                        capture_output=True, timeout=8)
            else:
                with mock.patch("os.kill") as kill:
                    self.assertTrue(adbtray.stop_scrcpy(self.T))
                    kill.assert_called_once_with(222, 15)

    def test_device_screen_on_reports_adb_result(self):
        ok = mock.Mock(returncode=0)
        with mock.patch("subprocess.run", return_value=ok) as run:
            self.assertTrue(adbtray.device_screen_on(self.T))
            first = run.call_args_list[0][0][0]
            self.assertIn("KEYCODE_WAKEUP", first)
        bad = mock.Mock(returncode=1)
        with mock.patch("subprocess.run", return_value=bad):
            self.assertFalse(adbtray.device_screen_on(self.T))

    def test_screen_off_active_matches_flag_token_only(self):
        with mock.patch.object(
                adbtray, "_scrcpy_cmdline",
                return_value=f"1234 scrcpy -s {self.T}"):
            self.assertFalse(adbtray.scrcpy_screen_off_active(self.T))
        with mock.patch.object(
                adbtray, "_scrcpy_cmdline",
                return_value=f"1234 scrcpy -s {self.T} -S -w"):
            self.assertTrue(adbtray.scrcpy_screen_off_active(self.T))
        with mock.patch.object(
                adbtray, "_scrcpy_cmdline",
                return_value=f"1234 scrcpy -s {self.T} --turn-screen-off"):
            self.assertTrue(adbtray.scrcpy_screen_off_active(self.T))
        with mock.patch.object(adbtray, "_scrcpy_cmdline", return_value=""):
            self.assertFalse(adbtray.scrcpy_screen_off_active(self.T))

    def test_cli_parity_for_screen_commands(self):
        """screen-off/screen-on must exist in help, parsing and dispatch."""
        root = os.path.join(os.path.dirname(__file__), "..")
        with open(os.path.join(root, "scripts", "adbconnect.sh"),
                  encoding="utf-8") as f:
            sh_src = f.read()
        for cmd in ("screen-off", "screen-on"):
            self.assertIn(cmd, sh_src)
        self.assertIn("action_screen", sh_src)
        with open(os.path.join(root, "scripts", "adbconnect.ps1"),
                  encoding="utf-8") as f:
            ps_src = f.read()
        for cmd in ("screen-off", "screen-on"):
            self.assertIn(cmd, ps_src)
        self.assertIn("Invoke-ScreenOff", ps_src)
        self.assertIn("Invoke-ScreenOn", ps_src)

    def test_windows_flag_check_is_case_sensitive(self):
        """PowerShell -match is case-insensitive: the -S check must use
        -cmatch, otherwise lowercase -s always looks like screen-off."""
        with open(os.path.join(os.path.dirname(__file__), "..", "scripts",
                               "adbconnect.ps1"), encoding="utf-8") as f:
            ps_src = f.read()
        self.assertIn("-cmatch '(^|\\s)-S(\\s|$)", ps_src)

    def test_menu_wiring_present_in_source(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "tray",
                               "adbtray.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("run_scrcpy_screen_off", src)
        self.assertIn("turn_screen_on", src)
        self.assertIn("Screen off (laptop only)", src)
        self.assertIn("Screen on", src)

    def test_no_target_interpolation_in_shell_commands(self):
        """A hostile serial must not reach a shell: matching stays in Python."""
        with open(os.path.join(os.path.dirname(__file__), "..", "tray",
                               "adbtray.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("*-s {target}*", src)


class ConnectVerifyTests(unittest.TestCase):
    """Identity verification must fail closed on the wireless path."""

    TARGET = "1.2.3.4:5555"

    def _run(self, probe, expect="SER1"):
        with mock.patch.object(adbtray, "sh",
                               return_value="connected") as msh, \
             mock.patch.object(adbtray, "target_state",
                               return_value="device"), \
             mock.patch.object(adbtray, "probe_device",
                               return_value=probe), \
             mock.patch.object(adbtray.time, "sleep", return_value=None):
            result = adbtray.connect_and_verify(self.TARGET, expect,
                                                attempts=1)
        return result, msh

    def _disconnected(self, msh):
        return ["adb", "disconnect", self.TARGET] in \
            [c.args[0] for c in msh.call_args_list]

    def test_unreadable_serial_disconnects_and_fails(self):
        probe = dict(adbtray.EMPTY_PROBE, alive=True, serial="")
        (ok, got, reason), msh = self._run(probe)
        self.assertFalse(ok)
        self.assertEqual(got, "")
        self.assertTrue(reason)
        self.assertTrue(self._disconnected(msh))

    def test_wrong_serial_disconnects_and_fails(self):
        probe = dict(adbtray.EMPTY_PROBE, alive=True, serial="OTHER9")
        (ok, got, reason), msh = self._run(probe)
        self.assertFalse(ok)
        self.assertEqual(got, "OTHER9")
        self.assertTrue(reason)
        self.assertTrue(self._disconnected(msh))

    def test_matching_serial_passes(self):
        probe = dict(adbtray.EMPTY_PROBE, alive=True, serial="SER1")
        (ok, got, reason), msh = self._run(probe)
        self.assertTrue(ok)
        self.assertEqual(got, "SER1")
        self.assertFalse(self._disconnected(msh))

    def test_fresh_pair_without_expected_serial_still_passes(self):
        probe = dict(adbtray.EMPTY_PROBE, alive=True, serial="NEW9")
        (ok, got, reason), _ = self._run(probe, expect="")
        self.assertTrue(ok)
        self.assertEqual(got, "NEW9")


class LowLatencyMirrorTests(unittest.TestCase):
    """The gaming profile: 60 fps, trimmed audio buffer, per-link bitrate."""

    USB = "R5CX15D4P7P"
    NET = "192.168.100.65:5555"

    def _flags(self, target, user="", version=(3, 3), enabled=True):
        with mock.patch.object(adbtray, "S") as s, \
             mock.patch.object(adbtray, "scrcpy_version",
                               return_value=version):
            s.get.side_effect = \
                lambda k: enabled if k == "low_latency" else None
            return adbtray.low_latency_flags(target, user)

    def test_usb_profile_caps_fps_and_raises_bitrate(self):
        added = self._flags(self.USB)
        self.assertIn("--max-fps=60", added)
        self.assertIn("--audio-buffer=20", added)
        self.assertIn("--video-bit-rate=24M", added)

    def test_wifi_profile_is_leaner_on_bitrate(self):
        added = self._flags(self.NET)
        self.assertIn("--video-bit-rate=12M", added)
        self.assertNotIn("--video-bit-rate=24M", added)

    def test_user_flags_win_over_the_profile(self):
        added = self._flags(self.USB,
                            "--max-fps 30 -b 40M --audio-buffer=100")
        self.assertEqual(added, [])

    def test_profile_can_be_switched_off(self):
        self.assertEqual(self._flags(self.USB, enabled=False), [])

    def test_old_scrcpy_only_gets_the_bitrate(self):
        added = self._flags(self.USB, version=(1, 23))
        self.assertEqual(added, ["--video-bit-rate=24M"])

    def test_launch_includes_profile(self):
        with mock.patch.object(adbtray, "scrcpy_running",
                               return_value=False), \
             mock.patch.object(adbtray, "low_latency_flags",
                               return_value=["--max-fps=60"]), \
             mock.patch.object(adbtray, "hid_flags", return_value=[]), \
             mock.patch("subprocess.Popen") as pop, \
             mock.patch("time.sleep"):
            pop.return_value.poll.return_value = None
            self.assertTrue(adbtray.launch_scrcpy(self.USB, "--no-audio"))
            cmd = pop.call_args_list[0][0][0]
            self.assertEqual(cmd[:3], ["scrcpy", "-s", self.USB])
            self.assertIn("--no-audio", cmd)
            self.assertIn("--max-fps=60", cmd)
            self.assertEqual(pop.call_count, 1)

    def test_dead_scrcpy_retries_with_user_args_only(self):
        """An old scrcpy rejecting an added flag must not lose the mirror."""
        with mock.patch.object(adbtray, "scrcpy_running",
                               return_value=False), \
             mock.patch.object(adbtray, "low_latency_flags",
                               return_value=["--max-fps=60"]), \
             mock.patch.object(adbtray, "hid_flags", return_value=[]), \
             mock.patch("subprocess.Popen") as pop, \
             mock.patch("time.sleep"):
            pop.return_value.poll.side_effect = [2, None, None]
            self.assertTrue(adbtray.launch_scrcpy(self.USB, "--no-audio"))
            self.assertEqual(pop.call_count, 2)
            fallback = pop.call_args_list[1][0][0]
            self.assertNotIn("--max-fps=60", fallback)
            self.assertIn("--no-audio", fallback)

    def test_all_attempts_dead_reports_failure(self):
        with mock.patch.object(adbtray, "scrcpy_running",
                               return_value=False), \
             mock.patch.object(adbtray, "low_latency_flags",
                               return_value=["--max-fps=60"]), \
             mock.patch.object(adbtray, "hid_flags", return_value=[]), \
             mock.patch("subprocess.Popen") as pop, \
             mock.patch("time.sleep"):
            pop.return_value.poll.side_effect = [1, 1]
            self.assertFalse(adbtray.launch_scrcpy(self.USB, ""))
            self.assertEqual(pop.call_count, 2)

    def test_low_latency_is_on_by_default(self):
        self.assertTrue(adbtray.DEFAULT_SETTINGS.get("low_latency"))

    def test_cli_and_windows_parity(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        with open(os.path.join(root, "scripts", "adbconnect.sh"),
                  encoding="utf-8") as f:
            sh_src = f.read()
        for token in ("low_latency_flags", "prefer_usb_target",
                      "--max-fps=60", "--audio-buffer=20",
                      "--video-bit-rate=24M", "--video-bit-rate=12M",
                      "read -r -a flags"):
            self.assertIn(token, sh_src)
        # the script runs with IFS=$'\n\t', so every scrcpy launch must
        # split its flag strings explicitly instead of relying on $IFS
        self.assertNotIn(" $ll $hid ", sh_src)
        with open(os.path.join(root, "scripts", "adbconnect.ps1"),
                  encoding="utf-8") as f:
            ps_src = f.read()
        for token in ("Get-LowLatencyArgs", "Resolve-UsbTarget",
                      "--max-fps=60", "--video-bit-rate=24M"):
            self.assertIn(token, ps_src)


class HidModeTests(unittest.TestCase):
    """UHID: PC keyboard as a physical device; mouse keeps the free default."""

    T = "R5CX15D4P7P"

    def _flags(self, user="", version=(3, 3), enabled=True):
        with mock.patch.object(adbtray, "S") as s, \
             mock.patch.object(adbtray, "scrcpy_version",
                               return_value=version):
            s.get.side_effect = \
                lambda k: enabled if k == "hid_mode" else None
            return adbtray.hid_flags(self.T, user)

    def test_keyboard_uhid_default_mouse(self):
        added = self._flags()
        self.assertEqual(added, ["--keyboard=uhid"])
        # the pointer must stay with the computer: never captured (uhid)
        # and never swallowed by the window either (disabled)
        self.assertNotIn("--mouse=uhid", added)
        self.assertNotIn("--mouse=disabled", added)

    def test_off_by_default(self):
        self.assertFalse(adbtray.DEFAULT_SETTINGS.get("hid_mode"))
        self.assertEqual(self._flags(enabled=False), [])

    def test_requires_scrcpy_2_4(self):
        self.assertEqual(self._flags(version=(2, 3)), [])
        self.assertEqual(self._flags(version=(2, 4)), ["--keyboard=uhid"])

    def test_user_choice_wins(self):
        self.assertEqual(self._flags(user="--keyboard=sdk"), [])
        self.assertEqual(self._flags(user="-K"), [])
        self.assertEqual(self._flags(user="--mouse=sdk"), ["--keyboard=uhid"])
        self.assertEqual(self._flags(user="-M"), ["--keyboard=uhid"])
        self.assertEqual(self._flags(user="--keyboard=sdk --mouse=sdk"), [])

    def test_otg_mode_gets_no_uhid_flags(self):
        self.assertEqual(self._flags(user="--otg"), [])

    def test_launch_includes_hid_flags(self):
        with mock.patch.object(adbtray, "scrcpy_running",
                               return_value=False), \
             mock.patch.object(adbtray, "low_latency_flags",
                               return_value=[]), \
             mock.patch.object(adbtray, "hid_flags",
                               return_value=["--keyboard=uhid"]), \
             mock.patch("subprocess.Popen") as pop, \
             mock.patch("time.sleep"):
            pop.return_value.poll.return_value = None
            self.assertTrue(adbtray.launch_scrcpy(self.T, ""))
            cmd = pop.call_args_list[0][0][0]
            self.assertIn("--keyboard=uhid", cmd)
            # a plain mirror must never capture or swallow the pointer
            self.assertNotIn("--mouse=uhid", cmd)
            self.assertNotIn("--mouse=disabled", cmd)

    def test_keyboard_layout_helper_and_menu_wiring(self):
        ok = mock.Mock(returncode=0)
        with mock.patch("subprocess.run", return_value=ok) as run:
            self.assertTrue(
                adbtray.open_physical_keyboard_settings(self.T))
            args = run.call_args[0][0]
            self.assertIn("android.settings.HARD_KEYBOARD_SETTINGS", args)
        with mock.patch("subprocess.run", side_effect=OSError):
            self.assertFalse(
                adbtray.open_physical_keyboard_settings(self.T))
        with open(os.path.join(os.path.dirname(__file__), "..", "tray",
                               "adbtray.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("open_input_settings", src)
        self.assertIn("Phone keyboard settings (for UHID)", src)

    def test_cli_and_windows_parity_hid(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        with open(os.path.join(root, "scripts", "adbconnect.sh"),
                  encoding="utf-8") as f:
            sh_src = f.read()
        for token in ("hid_flags", "HID_MODE", "--keyboard=uhid",
                      "--mouse=uhid"):
            self.assertIn(token, sh_src)
        with open(os.path.join(root, "scripts", "adbconnect.ps1"),
                  encoding="utf-8") as f:
            ps_src = f.read()
        for token in ("Get-HidArgs", "Test-ScrcpyHidSupport", "HidMode",
                      "--keyboard=uhid", "--mouse=uhid"):
            self.assertIn(token, ps_src)


class InputOnlyTests(unittest.TestCase):
    """Input-only mode: control the phone, never mirror it."""

    T = "192.168.0.10:41219"

    def test_input_argv_is_control_only(self):
        argv = adbtray.input_argv(self.T)
        self.assertEqual(argv[:3], ["scrcpy", "-s", self.T])
        for token in ("--no-video", "--no-audio", "--keyboard=uhid",
                      "--mouse=uhid", "--window-width=320",
                      "--window-height=120", "--always-on-top"):
            self.assertIn(token, argv)
        # the 1x1 dot was unfocusable: a clickable pad is what allows a
        # re-capture after Alt/Super frees the pointer
        self.assertNotIn("--window-borderless", argv)
        self.assertNotIn("--max-fps=60", argv)
        self.assertIn(f"AWM input ({self.T})", " ".join(argv))

    def test_toggle_starts_when_idle(self):
        with mock.patch.object(adbtray, "input_running",
                               return_value=False), \
             mock.patch.object(adbtray, "launch_input",
                               return_value=True) as launch, \
             mock.patch.object(adbtray, "notify"):
            self.assertTrue(adbtray.toggle_input(self.T))
            launch.assert_called_once_with(self.T)

    def test_toggle_stops_when_running(self):
        with mock.patch.object(adbtray, "input_running",
                               return_value=True), \
             mock.patch.object(adbtray, "stop_input",
                               return_value=True) as stop, \
             mock.patch.object(adbtray, "notify"):
            self.assertFalse(adbtray.toggle_input(self.T))
            stop.assert_called_once_with(self.T)

    def test_launch_input_needs_scrcpy_2_4(self):
        with mock.patch.object(adbtray, "scrcpy_version",
                               return_value=(2, 3)), \
             mock.patch.object(adbtray, "_spawn_scrcpy") as spawn, \
             mock.patch.object(adbtray, "notify") as note:
            self.assertFalse(adbtray.launch_input(self.T))
            spawn.assert_not_called()
            note.assert_called_once()
        with mock.patch.object(adbtray, "scrcpy_version",
                               return_value=(3, 3)), \
             mock.patch.object(adbtray, "_spawn_scrcpy",
                               return_value=True) as spawn, \
             mock.patch.object(adbtray, "_focus_input_window"), \
             mock.patch.object(adbtray.threading, "Thread") as th:
            self.assertTrue(adbtray.launch_input(self.T))
            self.assertEqual(spawn.call_args[0][0],
                             adbtray.input_argv(self.T))
            # the pad gets focused in the background so capture starts
            th.assert_called_once()
            th.return_value.start.assert_called_once()

    def test_focus_input_window_skips_wm_frame(self):
        # id 99 is the mutter WM frame (not a scrcpy process) and cannot
        # hold input focus, so it must be skipped; the real client 1234,
        # owned by scrcpy pid 4321, wins
        def fake_run(argv, **kw):
            out = ""
            if argv[:2] == ["pgrep", "-x"]:
                out = "4321\n"
            elif argv[:3] == ["xdotool", "search", "--name"]:
                out = "99 1234\n"
            elif argv[:2] == ["xdotool", "getwindowpid"]:
                out = "1000\n" if argv[2] == "99" else "4321\n"
            elif argv[:2] == ["xdotool", "getwindowfocus"]:
                out = "1234\n"
            return mock.Mock(stdout=out, returncode=0)

        with mock.patch.dict(os.environ, {"DISPLAY": ":1"}), \
             mock.patch.object(adbtray, "IS_WINDOWS", False), \
             mock.patch.object(adbtray.shutil, "which",
                               return_value="/usr/bin/xdotool"), \
             mock.patch("subprocess.run", side_effect=fake_run) as run:
            adbtray._focus_input_window()
        acts = [c[0][0] for c in run.call_args_list
                if c[0][0][:2] == ["xdotool", "windowactivate"]]
        self.assertEqual([a[3] for a in acts], ["1234"])
        done = mock.Mock(stdout="", returncode=0)
        with mock.patch.dict(os.environ, {}, clear=True), \
             mock.patch.object(adbtray, "IS_WINDOWS", False), \
             mock.patch("subprocess.run", return_value=done) as run:
            adbtray._focus_input_window()
            run.assert_not_called()

    def test_stop_input_kills_only_control_sessions(self):
        lines = (f"123 scrcpy -s {self.T} --no-video --no-audio "
                 "--keyboard=uhid\n"
                 f"456 scrcpy -s {self.T} --max-fps=60\n"
                 "789 scrcpy -s 10.0.0.2:5555 --no-video\n")
        with mock.patch.object(adbtray, "IS_WINDOWS", False), \
             mock.patch.object(adbtray, "sh", return_value=lines), \
             mock.patch("os.kill") as kill:
            self.assertTrue(adbtray.stop_input(self.T))
            kill.assert_called_once_with(123, 15)
            kill.reset_mock()
            self.assertTrue(adbtray.stop_input())
            self.assertEqual(sorted(c.args[0] for c in kill.call_args_list),
                             [123, 789])
        with mock.patch.object(adbtray, "IS_WINDOWS", False), \
             mock.patch.object(adbtray, "sh", return_value=""):
            self.assertFalse(adbtray.stop_input(self.T))
            self.assertFalse(adbtray.input_running(self.T))

    def test_menu_and_cli_parity(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        with open(os.path.join(root, "tray", "adbtray.py"),
                  encoding="utf-8") as f:
            tr_src = f.read()
        for token in ("toggle_input_mode", "input_argv", "stop_input",
                      "getwindowpid",
                      "Input only: mouse + keyboard, no screen"):
            self.assertIn(token, tr_src)
        with open(os.path.join(root, "scripts", "adbconnect.sh"),
                  encoding="utf-8") as f:
            sh_src = f.read()
        for token in ("action_input", "input_target", "input_session_pids",
                      "launch_otg", "focus_input_window", "getwindowpid",
                      "--always-on-top", "--no-video", "--otg"):
            self.assertIn(token, sh_src)
        with open(os.path.join(root, "scripts", "adbconnect.ps1"),
                  encoding="utf-8") as f:
            ps_src = f.read()
        for token in ("Invoke-Input", "Resolve-InputTarget",
                      "Get-ScrcpySessions", "--always-on-top",
                      "--no-video", "Otg"):
            self.assertIn(token, ps_src)


ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def _modern_bash():
    """Path of a bash >= 4 to run extracted functions, else None.

    Windows is skipped on purpose: `bash` there may resolve to WSL. macOS
    ships bash 3.2, which the script does not support either.
    """
    import shutil
    import subprocess
    if os.name == "nt":
        return None
    path = shutil.which("bash")
    if not path:
        return None
    try:
        out = subprocess.run([path, "-c", "echo ${BASH_VERSINFO[0]}"],
                             capture_output=True, text=True, timeout=10)
        return path if int(out.stdout.strip() or 0) >= 4 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


BASH = _modern_bash()


def sh_functions(*names):
    """Source text of the named functions, cut out of adbconnect.sh."""
    src = _read("scripts", "adbconnect.sh")
    out = []
    for name in names:
        m = re.search(r"^%s\(\) \{.*?^\}\n" % re.escape(name), src,
                      re.S | re.M)
        if not m:
            raise AssertionError(f"function {name} not found")
        out.append(m.group(0))
    return "\n".join(out)


def run_bash(script):
    import subprocess
    prelude = "set -uo pipefail\nIFS=$'\\n\\t'\n"
    return subprocess.run([BASH, "-c", prelude + script],
                          capture_output=True, text=True, timeout=30)


class TransportPolicyTests(unittest.TestCase):
    """Who carries the video: both / USB only / Wi-Fi only / nothing."""

    U, N = "R5CX15D4P7P", "192.168.100.100:41219"

    def test_matrix_python(self):
        p = adbtray.pick_transport
        # auto: USB first, then wireless, else nothing
        self.assertEqual(p("auto", self.U, self.N), self.U)
        self.assertEqual(p("auto", self.U, ""), self.U)
        self.assertEqual(p("auto", "", self.N), self.N)
        self.assertIsNone(p("auto", "", ""))
        # a forced link never falls back silently
        self.assertEqual(p("usb", self.U, self.N), self.U)
        self.assertIsNone(p("usb", "", self.N))
        self.assertEqual(p("wifi", self.U, self.N), self.N)
        self.assertIsNone(p("wifi", self.U, ""))

    def test_defaults(self):
        d = adbtray.DEFAULT_SETTINGS
        self.assertEqual(d["transport"], "auto")
        self.assertIn(d["transport"], adbtray.TRANSPORT_MODES)
        self.assertTrue(d["failover"])
        self.assertEqual(
            adbtray.display_spec(d["desktop_size"], d["desktop_dpi"]),
            "1920x1080/160")

    def test_sessions_are_per_physical_phone_and_exact(self):
        rows = [
            f"10 scrcpy -s {self.N} --window-title SM ({self.N})",
            f"11 scrcpy -s {self.U} --no-video --keyboard=uhid",
            f"12 scrcpy -s {self.U} --new-display=1920x1080/160",
            "13 scrcpy -s 192.168.100.100:412190",
        ]
        both = (self.U, self.N)
        self.assertEqual(
            [r.split()[0] for r in
             adbtray.phone_sessions(both, ("mirror",), rows)], ["10"])
        self.assertEqual(
            [r.split()[0] for r in
             adbtray.phone_sessions(both, ("input",), rows)], ["11"])
        self.assertEqual(
            [r.split()[0] for r in
             adbtray.phone_sessions(both, ("desktop",), rows)], ["12"])
        # a USB-only lookup still finds the mirror opened over Wi-Fi when
        # the Wi-Fi name is passed as a peer, and never the 412190 row
        self.assertEqual(
            adbtray.phone_sessions(("192.168.100.100:41219",),
                                   ("mirror",), rows[3:]), [])

    def test_session_kind(self):
        k = adbtray.session_kind
        self.assertEqual(k("1 scrcpy -s X"), "mirror")
        self.assertEqual(k("1 scrcpy -s X --no-video"), "input")
        self.assertEqual(k("1 scrcpy -s X --new-display"), "desktop")
        self.assertEqual(k('1 "scrcpy.exe" -s X "--new-display=800x600/120"'),
                         "desktop")

    def test_cli_parity(self):
        sh_src = _read("scripts", "adbconnect.sh")
        for token in ("pick_transport", "device_links", "resolve_links",
                      "rows_for_targets", "session_kind_filter",
                      "supervise_session", "should_failover", "--transport",
                      "--no-failover", "ADBC_TRANSPORT", "ADBC_FAILOVER",
                      "action_links"):
            self.assertIn(token, sh_src)
        ps_src = _read("scripts", "adbconnect.ps1")
        for token in ("Select-Transport", "Get-DeviceLinks",
                      "Resolve-VideoTarget", "Get-PhoneSessions",
                      "[ValidateSet('auto', 'usb', 'wifi')]", "Show-Links"):
            self.assertIn(token, ps_src)

    def test_adb_probes_never_eat_a_loop_stdin(self):
        """`adb shell` forwards stdin; inside `while read` it swallowed the
        rest of the device list, so adbq must close stdin."""
        src = _read("scripts", "adbconnect.sh")
        line = next(ln for ln in src.splitlines() if ln.startswith("adbq()"))
        self.assertIn("</dev/null", line)


class VirtualDisplayTests(unittest.TestCase):
    """desktop mode: scrcpy 3.0+ --new-display, a DeX-like second screen."""

    T = "R5CX15D4P7P"

    def test_display_spec_bounds(self):
        s = adbtray.display_spec
        self.assertEqual(s("1920x1080", 160), "1920x1080/160")
        self.assertEqual(s(" 2560x1440 ", "240"), "2560x1440/240")
        self.assertEqual(s("320x320", 72), "320x320/72")
        self.assertEqual(s("7680x4320", 640), "7680x4320/640")
        for size, dpi in (("100x100", 160), ("1920x1080", 71),
                          ("1920x1080", 641), ("1920*1080", 160),
                          ("1920x1080;reboot", 160), ("", 160),
                          ("9999x1080", 160), ("1920x1080", "abc"),
                          (None, None)):
            self.assertIsNone(s(size, dpi), (size, dpi))

    def test_conflicting_user_flags(self):
        c = adbtray.desktop_conflict
        self.assertEqual(c("--display-id=2"), "--display-id=2")
        self.assertEqual(c("--max-fps 30 --display-id 1"), "--display-id")
        self.assertEqual(c("--no-video"), "--no-video")
        self.assertEqual(c("--otg"), "--otg")
        self.assertEqual(c("--video-source=camera"), "--video-source=camera")
        self.assertEqual(c("-b 8M --no-audio --video-source=display"), "")

    def _argv(self, user=""):
        with mock.patch.object(adbtray, "low_latency_flags",
                               return_value=["--max-fps=60"]), \
             mock.patch.object(adbtray, "hid_flags",
                               return_value=["--keyboard=uhid"]):
            return adbtray.desktop_argv(self.T, user, "1920x1080/160")

    def test_argv_merges_profile_and_user_last(self):
        argv = self._argv("--no-audio")
        self.assertEqual(argv[:3], ["scrcpy", "-s", self.T])
        self.assertIn("--new-display=1920x1080/160", argv)
        self.assertIn("--max-fps=60", argv)
        self.assertIn("--keyboard=uhid", argv)
        self.assertEqual(argv[-1], "--no-audio")
        # never a screen-off or a control-only flag on a desktop
        for bad in ("-S", "--no-video", "--display-id"):
            self.assertNotIn(bad, argv)

    def _dex(self, user="", version=(3, 3), enabled=True):
        with mock.patch.object(adbtray, "S") as s, \
             mock.patch.object(adbtray, "scrcpy_version",
                               return_value=version):
            s.get.side_effect = \
                lambda k: enabled if k == "dex_profile" else None
            return adbtray.dex_flags(user)

    def test_dex_profile_gates_each_flag_on_its_scrcpy_version(self):
        self.assertEqual(self._dex(version=(3, 0)),
                         ["--mouse-bind=++++:bhsn"])
        self.assertEqual(self._dex(version=(3, 1)),
                         ["--mouse-bind=++++:bhsn", "--no-vd-destroy-content"])
        self.assertEqual(self._dex(version=(3, 3)),
                         ["--mouse-bind=++++:bhsn", "--no-vd-destroy-content",
                          "--display-ime-policy=local"])

    def test_dex_profile_steps_aside_for_the_user(self):
        self.assertEqual(
            self._dex("--mouse-bind=bhsn --display-ime-policy=hide "
                      "--no-vd-destroy-content"), [])
        self.assertEqual(self._dex(enabled=False), [])
        self.assertTrue(adbtray.DEFAULT_SETTINGS["dex_profile"])

    def test_argv_carries_the_dex_profile(self):
        with mock.patch.object(adbtray, "low_latency_flags", return_value=[]), \
             mock.patch.object(adbtray, "hid_flags", return_value=[]), \
             mock.patch.object(adbtray, "dex_flags",
                               return_value=["--mouse-bind=++++:bhsn"]):
            argv = adbtray.desktop_argv(self.T, "", "1920x1080/160")
        self.assertIn("--mouse-bind=++++:bhsn", argv)

    def test_user_new_display_wins(self):
        argv = self._argv("--new-display=1280x720/120")
        self.assertEqual(
            [a for a in argv if a.startswith("--new-display")],
            ["--new-display=1280x720/120"])

    def _launch(self, version=(3, 3), user="", running=(),
                displays=([], [7]), exited=None, log="", freeform=True,
                dex=True):
        proc = mock.Mock()
        proc.poll.return_value = exited
        settings = dict(adbtray.DEFAULT_SETTINGS, dex_profile=dex, lang="en")
        with mock.patch.object(adbtray, "scrcpy_version",
                               return_value=version), \
             mock.patch.object(adbtray, "phone_sessions",
                               return_value=list(running)), \
             mock.patch.object(adbtray, "low_latency_flags",
                               return_value=[]), \
             mock.patch.object(adbtray, "hid_flags", return_value=[]), \
             mock.patch.object(adbtray, "scrcpy_display_ids",
                               side_effect=list(displays)
                               + [displays[-1]] * 30), \
             mock.patch.object(adbtray, "_start_scrcpy_logged",
                               return_value=proc) as spawn, \
             mock.patch.object(adbtray, "_read_log_since",
                               return_value=log), \
             mock.patch.object(adbtray, "set_display_freeform",
                               return_value=freeform) as ff, \
             mock.patch.object(adbtray, "wait_for_dex",
                               return_value=self.dex_present), \
             mock.patch("time.sleep"), \
             mock.patch.object(adbtray, "S") as s:
            s.get.side_effect = settings.get
            ok, msg = adbtray.launch_desktop(self.T, ("1.2.3.4:5555",), user)
            self.last_msg, self.freeform = msg, ff
            return ok, spawn

    dex_present = True

    def test_phone_without_dex_on_virtual_displays_is_told(self):
        self.dex_present = False
        ok, _ = self._launch()
        self.assertTrue(ok)
        self.assertIn("No DeX", self.last_msg)

    def test_new_display_is_switched_to_freeform(self):
        ok, spawn = self._launch(displays=([3], [3, 9]))
        self.assertTrue(ok)
        self.freeform.assert_called_once_with(self.T, 9)
        self.assertIn("DeX", self.last_msg)

    def test_plain_virtual_display_without_dex_profile(self):
        ok, _ = self._launch(dex=False)
        self.assertTrue(ok)
        self.freeform.assert_not_called()

    def test_refused_window_mode_is_reported_not_fatal(self):
        ok, _ = self._launch(freeform=False)
        self.assertTrue(ok)
        self.assertIn("could not be set", self.last_msg)

    def test_scrcpy_failure_surfaces_its_own_error(self):
        ok, _ = self._launch(displays=([], []), exited=1,
                             log="INFO: x\nERROR: Could not find ADB device "
                                 "X:\nERROR: Server connection failed\n")
        self.assertFalse(ok)
        self.assertIn("Could not find ADB device", self.last_msg)
        self.freeform.assert_not_called()

    def test_version_gate_is_3_0(self):
        ok, spawn = self._launch(version=(2, 7))
        self.assertFalse(ok)
        spawn.assert_not_called()
        ok, spawn = self._launch(version=(3, 0))
        self.assertTrue(ok)
        spawn.assert_called_once()

    def test_conflict_blocks_launch(self):
        ok, spawn = self._launch(user="--display-id=1")
        self.assertFalse(ok)
        spawn.assert_not_called()

    def test_one_desktop_per_phone(self):
        ok, spawn = self._launch(running=["9 scrcpy -s 1.2.3.4:5555 "
                                          "--new-display"])
        self.assertTrue(ok)
        spawn.assert_not_called()

    def test_cli_parity(self):
        sh_src = _read("scripts", "adbconnect.sh")
        for token in ("action_desktop", "scrcpy_at_least 3 0", "desktop|dex)",
                      "dex_flags", "--mouse-bind=++++:bhsn",
                      "display_spec", "desktop_conflict", "--new-display=",
                      "ADBC_DESKTOP_SIZE", "ADBC_DESKTOP_DPI", "--size",
                      "--dpi"):
            self.assertIn(token, sh_src)
        ps_src = _read("scripts", "adbconnect.ps1")
        for token in ("Invoke-Desktop", "Test-ScrcpyAtLeast 3 0", "'dex'",
                      "--mouse-bind=++++:bhsn", "--no-vd-destroy-content",
                      "Get-DisplaySpec", "--new-display=", "'desktop'"):
            self.assertIn(token, ps_src)
        tr_src = _read("tray", "adbtray.py")
        self.assertIn("DeX desktop (virtual display)", tr_src)
        self.assertIn("run_desktop", tr_src)


class DexDisplayHelperTests(unittest.TestCase):
    def test_new_display_id_takes_the_newest_fresh_one(self):
        f = adbtray.new_display_id
        self.assertEqual(f([3], [3, 9, 11]), 11)
        self.assertIsNone(f([3], [3]))
        self.assertIsNone(f([], []))

    def test_scrcpy_display_ids_parse(self):
        out = ('Displays:\n'
               'Display id 0: DisplayInfo{"Built-in Screen", displayId 0}\n'
               'Display id 26: DisplayInfo{"scrcpy", displayId 26}\n'
               'Display id 30: DisplayInfo{"Other", displayId 30}\n'
               # Android 13 indents the same lines
               '  Display id 18: DisplayInfo{"scrcpy", displayId 18"}\n')
        with mock.patch.object(adbtray, "sh", return_value=out) as sh:
            self.assertEqual(adbtray.scrcpy_display_ids("T"), [26, 18])
            self.assertEqual(sh.call_args[0][0][:3], ["adb", "-s", "T"])

    ACTIVITIES = (
        "Display #0 (activities from top to bottom):\n"
        "  * Task{1 type=home I=com.sec.android.app.launcher/.activities."
        "LauncherActivity}\n"
        "Display #26 (activities from top to bottom):\n"
        "  * Task{2 type=home I=com.sec.android.app.launcher/com.honeyspace."
        "dexservice.SecondaryLauncher}\n"
        "Display #18 (activities from top to bottom):\n"
        "  * Task{3 type=home A=10153:com.sec.android.app.launcher}\n")

    def test_dex_on_display(self):
        self.assertTrue(adbtray.dex_on_display(self.ACTIVITIES, 26))
        self.assertFalse(adbtray.dex_on_display(self.ACTIVITIES, 18))
        self.assertFalse(adbtray.dex_on_display(self.ACTIVITIES, 0))
        self.assertFalse(adbtray.dex_on_display("", 26))

    def test_first_scrcpy_error_names_the_cause(self):
        self.assertEqual(adbtray.first_scrcpy_error(
            "INFO: a\nERROR: cause\nERROR: effect\n"), "cause")
        self.assertEqual(adbtray.first_scrcpy_error("INFO: fine"), "")

    def test_set_display_freeform_reads_the_mode_back(self):
        replies = ["", "display windowing mode=freeform for displayId=9"]
        with mock.patch.object(adbtray, "sh", side_effect=replies) as sh:
            self.assertTrue(adbtray.set_display_freeform("T", 9))
            first = sh.call_args_list[0][0][0]
            self.assertEqual(first[-4:], ["set-display-windowing-mode",
                                          "-d", "9", "5"])
        with mock.patch.object(adbtray, "sh",
                               side_effect=["", "mode=fullscreen"]):
            self.assertFalse(adbtray.set_display_freeform("T", 9))

    def test_cli_and_windows_parity(self):
        sh_src = _read("scripts", "adbconnect.sh")
        for token in ("finish_desktop", "set-display-windowing-mode",
                      "first_scrcpy_error", "new_display_id", "--notify",
                      "notify-send"):
            self.assertIn(token, sh_src)
        ps_src = _read("scripts", "adbconnect.ps1")
        for token in ("Complete-Desktop", "Get-ScrcpyDisplayIds",
                      "set-display-windowing-mode", "-PassThru"):
            self.assertIn(token, ps_src)

    def test_installer_adds_and_uninstaller_removes_launchers(self):
        inst, uninst = _read("install.sh"), _read("uninstall.sh")
        for name in ("awm-tray.desktop", "awm-dex.desktop"):
            self.assertIn(name, inst)
            self.assertIn(name, uninst)
        self.assertIn('dex --notify', inst)


class DexHdmiTests(unittest.TestCase):
    """Full DeX through an HDMI capture card: picture + UHID input + sound."""

    WEBCAM = ("/dev/video0", "USB 2.0 Camera: USB Camera", "0")
    WEBCAM_META = ("/dev/video1", "USB 2.0 Camera: USB Camera", "1")
    CARD = ("/dev/video2", "USB Video: USB Video", "0")
    CARD_META = ("/dev/video3", "USB Video: USB Video", "1")

    def test_a_webcam_is_never_picked_by_itself(self):
        pick = adbtray.pick_capture_device
        self.assertIsNone(pick([self.WEBCAM, self.WEBCAM_META]))
        self.assertEqual(pick([self.WEBCAM, self.WEBCAM_META, self.CARD,
                               self.CARD_META]), "/dev/video2")
        self.assertIsNone(pick([self.CARD_META]))       # metadata node only
        for name in ("Cam Link 4K", "MS2130 Capture", "UGREEN 25854",
                     "AVerMedia Live Gamer", "HDMI to USB"):
            self.assertEqual(pick([("/dev/video4", name, "0")]),
                             "/dev/video4", name)
        self.assertIsNone(pick([("/dev/video4", "Integrated Webcam", "0")]))

    def test_named_device_is_taken_as_is(self):
        pick = adbtray.pick_capture_device
        self.assertEqual(pick([self.WEBCAM], "/dev/video0"), "/dev/video0")
        self.assertIsNone(pick([self.WEBCAM], "/dev/video9"))

    def test_capture_devices_reads_sysfs(self):
        with tempfile.TemporaryDirectory() as root:
            for node, name, idx in (("video0", "Cam", "0"),
                                    ("video2", "USB Video", "0")):
                os.makedirs(os.path.join(root, node))
                with open(os.path.join(root, node, "name"), "w") as f:
                    f.write(name + "\n")
                with open(os.path.join(root, node, "index"), "w") as f:
                    f.write(idx + "\n")
            self.assertEqual(adbtray.capture_devices(root),
                             [("/dev/video0", "Cam", "0"),
                              ("/dev/video2", "USB Video", "0")])
        self.assertEqual(adbtray.capture_devices("/nonexistent"), [])

    def test_viewer_attempts_go_from_best_to_defaults(self):
        a0 = adbtray.hdmi_viewer_argv("/dev/video2", "1920x1080", 60, 0)
        self.assertEqual(a0[0], "ffplay")
        for token in ("nobuffer", "low_delay", "-framedrop", "mjpeg",
                      "1920x1080", "60", adbtray.HDMI_TITLE):
            self.assertIn(token, a0)
        self.assertEqual(a0[-2:], ["-i", "/dev/video2"])
        a1 = adbtray.hdmi_viewer_argv("/dev/video2", "1920x1080", 60, 1)
        self.assertNotIn("mjpeg", a1)
        self.assertIn("1920x1080", a1)
        a2 = adbtray.hdmi_viewer_argv("/dev/video2", "1920x1080", 60, 2)
        self.assertNotIn("-video_size", a2)

    def test_input_session_brings_mouse_keyboard_and_sound(self):
        argv = adbtray.hdmi_input_argv("T")
        for token in ("--no-video", "--keyboard=uhid", "--mouse=uhid",
                      "--audio-buffer=20"):
            self.assertIn(token, argv)
        self.assertNotIn("--no-audio", argv)

    def test_hdmi_pids_only_our_processes(self):
        rows = [f"10 /usr/bin/ffplay -window_title {adbtray.HDMI_TITLE}",
                f"11 scrcpy -s T --window-title {adbtray.HDMI_TITLE} input (T)",
                f"12 bash -c echo {adbtray.HDMI_TITLE}",
                "13 ffplay other.mp4"]
        self.assertEqual(adbtray.hdmi_pids(rows), [10, 11])

    def _toggle(self, devices=(), running=(), polls=(None,), ffplay=True,
                version=(3, 3)):
        procs = []
        for rc in polls:
            p = mock.Mock()
            p.poll.return_value = rc
            procs.append(p)
        settings = dict(adbtray.DEFAULT_SETTINGS, lang="en")
        with mock.patch.object(adbtray.sys, "platform", "linux"), \
             mock.patch.object(adbtray, "hdmi_pids",
                               return_value=list(running)), \
             mock.patch.object(adbtray.shutil, "which",
                               return_value="/usr/bin/ffplay" if ffplay
                               else None), \
             mock.patch.object(adbtray, "capture_devices",
                               return_value=list(devices)), \
             mock.patch.object(adbtray, "_start_scrcpy_logged",
                               side_effect=procs + [mock.Mock()]) as start, \
             mock.patch.object(adbtray, "_read_log_since",
                               return_value="\n[v4l2] Cannot open\n"), \
             mock.patch.object(adbtray, "scrcpy_version",
                               return_value=version), \
             mock.patch.object(adbtray, "_focus_input_window"), \
             mock.patch.object(adbtray.threading, "Thread"), \
             mock.patch("os.kill") as kill, \
             mock.patch("time.sleep"), \
             mock.patch.object(adbtray, "S") as s:
            s.get.side_effect = settings.get
            ok, msg = adbtray.toggle_dex_hdmi("T")
            return ok, msg, start, kill

    def test_toggle_stops_a_running_session(self):
        ok, msg, start, kill = self._toggle(running=[10, 11])
        self.assertTrue(ok)
        self.assertEqual(sorted(c.args[0] for c in kill.call_args_list),
                         [10, 11])
        start.assert_not_called()

    def test_no_card_lists_what_was_seen(self):
        ok, msg, start, _ = self._toggle(devices=[self.WEBCAM])
        self.assertFalse(ok)
        self.assertIn("USB 2.0 Camera", msg)
        start.assert_not_called()

    def test_missing_ffplay_is_reported(self):
        ok, msg, _, _ = self._toggle(devices=[self.CARD], ffplay=False)
        self.assertFalse(ok)
        self.assertIn("ffplay", msg)

    def test_viewer_falls_back_then_reports_the_error(self):
        ok, msg, start, _ = self._toggle(devices=[self.CARD],
                                         polls=(1, 1, 1))
        self.assertFalse(ok)
        self.assertEqual(start.call_count, 3)
        self.assertIn("Cannot open", msg)

    def test_viewer_then_input_session(self):
        ok, msg, start, _ = self._toggle(devices=[self.CARD], polls=(1, None))
        self.assertTrue(ok)
        argvs = [c.args[0] for c in start.call_args_list]
        self.assertEqual(argvs[0][0], "ffplay")
        self.assertIn("mjpeg", argvs[0])
        self.assertNotIn("mjpeg", argvs[1])       # fell back once
        self.assertEqual(argvs[2][:3], ["scrcpy", "-s", "T"])

    def test_old_scrcpy_gives_picture_only(self):
        ok, msg, start, _ = self._toggle(devices=[self.CARD],
                                         version=(2, 3))
        self.assertTrue(ok)
        self.assertIn("Picture only", msg)
        self.assertEqual(start.call_count, 1)

    def test_not_linux(self):
        with mock.patch.object(adbtray.sys, "platform", "win32"), \
             mock.patch.object(adbtray, "S") as s:
            s.get.side_effect = dict(adbtray.DEFAULT_SETTINGS,
                                     lang="en").get
            ok, msg = adbtray.toggle_dex_hdmi("T")
        self.assertFalse(ok)
        self.assertIn("Linux", msg)

    def test_cli_parity(self):
        sh_src = _read("scripts", "adbconnect.sh")
        for token in ("action_dex_hdmi", "pick_capture_device",
                      "hdmi_viewer_argv", "dex-hdmi|hdmi)", "--capture",
                      "ADBC_CAPTURE_DEVICE", "--audio-buffer=20"):
            self.assertIn(token, sh_src)
        self.assertIn("Full DeX via HDMI capture", _read("tray", "adbtray.py"))


class UpdaterTests(unittest.TestCase):
    """In-app updates: each install kind refuses rather than guesses."""

    def test_install_kind(self):
        with mock.patch.object(adbtray.sys, "frozen", True, create=True):
            self.assertEqual(adbtray.install_kind(), "binary")
        with tempfile.TemporaryDirectory() as root:
            with mock.patch.object(adbtray.shutil, "which",
                                   return_value="/usr/bin/git"):
                self.assertEqual(adbtray.install_kind(root), "source")
                os.makedirs(os.path.join(root, ".git"))
                self.assertEqual(adbtray.install_kind(root), "git")
            with mock.patch.object(adbtray.shutil, "which",
                                   return_value=None):
                self.assertEqual(adbtray.install_kind(root), "source")

    REL = {"tag": "v15.0.0", "url": "u", "assets": [
        {"name": "ADBWirelessTray-linux-x64", "size": 5,
         "browser_download_url": "L", "digest": "sha256:" + "ab" * 32},
        {"name": "ADBWirelessTray-windows-x64.exe", "size": 7,
         "browser_download_url": "W"},
    ]}

    def test_pick_release_asset_per_platform(self):
        self.assertEqual(adbtray.pick_release_asset(self.REL, "linux"),
                         ("L", 5, "ab" * 32))
        self.assertEqual(adbtray.pick_release_asset(self.REL, "win32"),
                         ("W", 7, ""))
        self.assertIsNone(adbtray.pick_release_asset(self.REL, "darwin"))

    def _git_run(self, status="", branch="main", fetch=0, merge=0):
        def run(root, *args, timeout=60):
            if args[0] == "status":
                return mock.Mock(stdout=status, returncode=0)
            if args[0] == "rev-parse":
                return mock.Mock(stdout=branch + "\n", returncode=0)
            if args[0] == "fetch":
                return mock.Mock(stdout="", returncode=fetch)
            if args[0] == "merge":
                self.merged = args
                return mock.Mock(stdout="", returncode=merge)
            raise AssertionError(args)
        return run

    def _git_update(self, **kw):
        self.merged = None
        with mock.patch.object(adbtray, "_git", side_effect=self._git_run(**kw)), \
             mock.patch.object(adbtray, "S") as s:
            s.get.side_effect = dict(adbtray.DEFAULT_SETTINGS, lang="en").get
            return adbtray.git_update("v15.0.0", "/repo")

    def test_git_update_fast_forwards_to_the_tag(self):
        ok, msg = self._git_update()
        self.assertTrue(ok)
        self.assertEqual(self.merged, ("merge", "--ff-only", "v15.0.0"))

    def test_git_update_refuses_local_edits_other_branch_and_divergence(self):
        self.assertIn("local edits", self._git_update(status=" M x")[1])
        self.assertIsNone(self.merged)
        self.assertIn("feature", self._git_update(branch="feature")[1])
        self.assertIn("GitHub", self._git_update(fetch=1)[1])
        ok, msg = self._git_update(merge=1)
        self.assertFalse(ok)
        self.assertIn("diverged", msg)

    def _binary(self, payload, size, sha=""):
        import hashlib
        import io
        rel = {"tag": "v15.0.0", "assets": [{
            "name": adbtray.RELEASE_ASSETS["linux"], "size": size,
            "browser_download_url": "https://example.invalid/app",
            "digest": ("sha256:" + sha) if sha else ""}]}
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "app")
            with open(exe, "wb") as f:
                f.write(b"old")
            opener = mock.MagicMock()
            opener.return_value.__enter__.return_value = io.BytesIO(payload)
            with mock.patch.object(adbtray.sys, "platform", "linux"), \
                 mock.patch.object(adbtray, "IS_WINDOWS", False), \
                 mock.patch.object(adbtray, "S") as s:
                s.get.side_effect = dict(adbtray.DEFAULT_SETTINGS,
                                         lang="en").get
                ok, msg = adbtray.binary_update(rel, exe=exe, opener=opener)
            with open(exe, "rb") as f:
                content = f.read()
            leftovers = os.listdir(d)
        self.good_sha = hashlib.sha256(b"new!!").hexdigest()
        return ok, msg, content, leftovers

    def test_binary_update_swaps_a_verified_download(self):
        import hashlib
        sha = hashlib.sha256(b"new!!").hexdigest()
        ok, msg, content, left = self._binary(b"new!!", 5, sha)
        self.assertTrue(ok)
        self.assertEqual(content, b"new!!")
        self.assertEqual(left, ["app"])

    def test_binary_update_keeps_the_old_build_on_a_bad_download(self):
        for payload, size, sha in ((b"new!!", 9, ""), (b"", 0, ""),
                                   (b"new!!", 5, "00" * 32)):
            ok, msg, content, left = self._binary(payload, size, sha)
            self.assertFalse(ok, (payload, size, sha))
            self.assertIn("corrupt", msg)
            self.assertEqual(content, b"old")
            self.assertEqual(left, ["app"])

    def test_restart_argv_marks_the_restart_once(self):
        with mock.patch.object(adbtray.sys, "argv",
                               ["adbtray.py", "--restarted", "-x"]):
            argv = adbtray.restart_argv()
        self.assertEqual(argv.count("--restarted"), 1)
        self.assertIn("-x", argv)
        self.assertEqual(argv[0], sys.executable)

    def test_update_section_comes_first_only_when_available(self):
        self.assertNotEqual(adbtray.main_menu_sections()[0][0], "update")
        secs = adbtray.main_menu_sections("v15.0.0")
        self.assertEqual(secs[0][0], "update")
        self.assertEqual([i[0] for i in secs[0][1]],
                         ["update_now", "whats_new"])
        tools = dict(adbtray.main_menu_sections())["tools"]
        self.assertIn("check_updates", [i[0] for i in tools])


class ReleaseGateTests(unittest.TestCase):
    """tests/check_release.py: CI and the release workflow both run it."""

    def _mod(self):
        spec = importlib.util.spec_from_file_location(
            "check_release", os.path.join(ROOT, "tests", "check_release.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_repository_is_consistent(self):
        problems, version = self._mod().check()
        self.assertEqual(problems, [])
        self.assertEqual(version, adbtray.__version__)

    def test_wrong_tag_and_disagreeing_files_are_caught(self):
        mod = self._mod()
        problems, _ = mod.check("v0.0.1")
        self.assertTrue(any("does not match" in p for p in problems))
        with mock.patch.object(mod, "versions", return_value={
                "a": "15.0.0", "b": "14.9.9"}):
            problems, _ = mod.check()
        self.assertTrue(any("disagree" in p for p in problems))

    def test_changelog_section_extraction(self):
        text = "# C\n\n## 2.0.0 - d\n\nnew\n\n## 1.0.0 - d\n\nold\n"
        mod = self._mod()
        self.assertEqual(mod.changelog_section("2.0.0", text), "new")
        self.assertEqual(mod.changelog_section("1.0.0", text), "old")
        self.assertIsNone(mod.changelog_section("3.0.0", text))

    def test_workflows_run_the_gate(self):
        self.assertIn("tests/check_release.py",
                      _read(".github", "workflows", "ci.yml"))
        rel = _read(".github", "workflows", "release.yml")
        self.assertIn('check_release.py "$GITHUB_REF_NAME"', rel)
        self.assertIn("body_path: release_notes.md", rel)
        self.assertIn("needs: verify", rel)


# What adb printed on a real machine: the Note20's re-advertised mDNS link
# carries a space ("... (2)._adb-tls-connect._tcp").
ADB_L_SPACED = (
    "List of devices attached\n"
    "RZCN8017T9E            device usb:1-1 product:c2sxxx model:SM_N986B "
    "device:c2s transport_id:1\n"
    "192.168.0.4:46337      device product:e3quew model:SM_S928U1 "
    "device:e3q transport_id:102\n"
    "adb-R5CX15D4P7P-tuHpkT._adb-tls-connect._tcp device product:e3quew "
    "model:SM_S928U1 device:e3q transport_id:101\n"
    "adb-RZCN8017T9E-UECh2r (2)._adb-tls-connect._tcp device "
    "product:c2sxxx model:SM_N986B device:c2s transport_id:3\n"
    "\n")
ADB_PLAIN_SPACED = (
    "List of devices attached\n"
    "RZCN8017T9E\tdevice\n"
    "192.168.0.4:46337\tdevice\n"
    "adb-R5CX15D4P7P-tuHpkT._adb-tls-connect._tcp\tdevice\n"
    "adb-RZCN8017T9E-UECh2r (2)._adb-tls-connect._tcp\tdevice\n"
    "ABC123\tunauthorized\n"
    "\n")
SPACED = "adb-RZCN8017T9E-UECh2r (2)._adb-tls-connect._tcp"


class SpacedTransportNameTests(unittest.TestCase):
    """A transport name with a space must stay one device, not two."""

    def test_row_parser_keeps_the_whole_name(self):
        row = adbtray.parse_adb_row(
            SPACED + " device product:c2sxxx model:SM_N986B")
        self.assertEqual(row[0], SPACED)
        self.assertEqual(row[1], "device")
        self.assertIn("model:SM_N986B", row[2])
        self.assertEqual(adbtray.parse_adb_row("R5CX\tunauthorized")[:2],
                         ("R5CX", "unauthorized"))
        self.assertEqual(
            adbtray.parse_adb_row("ZY22 no permissions (user in plugdev)")[1],
            "no permissions")
        self.assertIsNone(adbtray.parse_adb_row("List of devices attached"))
        self.assertIsNone(adbtray.parse_adb_row(""))

    def test_list_devices_reports_the_spaced_link_as_online(self):
        with mock.patch.object(adbtray, "sh", return_value=ADB_L_SPACED):
            devs = adbtray.list_devices()
        by = {d["serial"]: d for d in devs}
        self.assertEqual(len(devs), 4)
        self.assertIn(SPACED, by)
        self.assertEqual(by[SPACED]["state"], "device")
        self.assertEqual(by[SPACED]["model"], "SM N986B")
        self.assertFalse(by[SPACED]["usb"])
        self.assertNotIn("adb-RZCN8017T9E-UECh2r", by)

    def test_cli_and_windows_parity(self):
        sh_src = _read("scripts", "adbconnect.sh")
        self.assertIn("adb_rows", sh_src)
        self.assertIn("ready_targets", sh_src)
        # no device-list parser may split on blanks any more
        self.assertNotIn("""awk 'NR>1 && $2=="device" {print $1}'""", sh_src)
        ps_src = _read("scripts", "adbconnect.ps1")
        self.assertIn("never at the first blank", ps_src)
        self.assertNotIn("$p = $line -split '\\s+'", ps_src)


class AutoReconnectTests(unittest.TestCase):
    """Every dropped link comes back by itself, unless the user paused it."""

    def _row(self, serial, online=False, net="", usb="", known="1.2.3.4:5555",
             state=None, label=None):
        return {"serial": serial, "online": online, "net_target": net,
                "usb_target": usb, "known_target": known, "state": state,
                "label": label or serial, "suspended": False}

    def test_plan_scenarios(self):
        view = [
            self._row("DROPPED"),                                 # Wi-Fi lost
            self._row("ONLINE", online=True, net="9.9.9.9:5555"),  # fine
            self._row("PAUSED"),                                  # user's pause
            self._row("CABLE", online=True, usb="CABLE"),         # USB only now
            self._row("NEVERWIFI", online=True, usb="N", known=""),
            self._row("AUTH", state="unauthorized"),
            self._row("BACKOFF"),
        ]
        state = {"BACKOFF": (2, 200.0)}
        due = adbtray.heal_plan(view, {"PAUSED"}, state, now=100.0)
        self.assertEqual([r["serial"] for r in due], ["DROPPED", "CABLE"])
        due = adbtray.heal_plan(view, {"PAUSED"}, state, now=201.0)
        self.assertIn("BACKOFF", [r["serial"] for r in due])

    def test_backoff_grows_and_caps(self):
        self.assertEqual([adbtray.heal_backoff(n) for n in range(7)],
                         [5, 10, 20, 40, 60, 60, 60])
        self.assertLessEqual(max(adbtray.HEAL_BACKOFF_SEC), 60)

    def test_every_wireless_link_of_a_phone(self):
        devices = [
            {"serial": "192.168.0.4:46337", "state": "device"},
            {"serial": "adb-R5CX15D4P7P-tuHpkT._adb-tls-connect._tcp",
             "state": "device"},
            {"serial": "R5CX15D4P7P", "state": "device"},          # USB
            {"serial": "192.168.0.9:5555", "state": "device"},     # other
            {"serial": "192.168.0.5:5555", "state": "offline"},
        ]
        serials = {"192.168.0.4:46337": "R5CX15D4P7P",
                   "192.168.0.9:5555": "OTHER"}
        self.assertEqual(
            adbtray.wireless_links_of("r5cx15d4p7p", devices, serials),
            ["192.168.0.4:46337",
             "adb-R5CX15D4P7P-tuHpkT._adb-tls-connect._tcp"])

    def _tray(self, view, devices=(), serials=None):
        t = adbtray.Tray.__new__(adbtray.Tray)
        t.view, t.devices, t.serials = list(view), list(devices), serials or {}
        t.suspended = set()
        t._heal_state, t._heal_notified = {}, set()
        t.op_refresh = mock.Mock()
        return t

    def _pass(self, tray, paused=(), attach=(True, "1.2.3.4:5555", ""),
              lock=True, now=100.0):
        lock_cm = mock.MagicMock()
        lock_cm.__enter__.return_value = lock
        with mock.patch.object(adbtray, "suspended_serials",
                               return_value=list(paused)), \
             mock.patch.object(adbtray, "heal_lock", return_value=lock_cm), \
             mock.patch.object(adbtray, "sh") as sh, \
             mock.patch.object(adbtray, "notify") as note, \
             mock.patch.object(adbtray, "log"), \
             mock.patch.object(adbtray.Tray, "_attach",
                               return_value=attach) as att, \
             mock.patch.object(adbtray.Tray, "_heal_over_cable",
                               return_value=None) as cable:
            tray.heal_pass(now=now)
            return sh, note, att, cable

    def test_dropped_phone_comes_back_and_user_is_told(self):
        t = self._tray([self._row("DROPPED")])
        t._heal_notified.add("DROPPED")
        sh, note, att, _ = self._pass(t)
        att.assert_called_once()
        self.assertEqual(t._heal_state, {})
        note.assert_called_once()
        t.op_refresh.emit.assert_called_once()

    def test_failure_backs_off(self):
        t = self._tray([self._row("AWAY")])
        self._pass(t, attach=(False, "1.2.3.4:5555", "no route"), now=100.0)
        self.assertEqual(t._heal_state["AWAY"], (1, 105.0))
        _, _, att, _ = self._pass(t, attach=(False, "x", "no"), now=101.0)
        att.assert_not_called()                     # still backing off
        self._pass(t, attach=(False, "x", "no"), now=106.0)
        self.assertEqual(t._heal_state["AWAY"], (2, 116.0))

    def test_watch_service_holding_the_lock_is_left_alone(self):
        t = self._tray([self._row("DROPPED")])
        _, _, att, _ = self._pass(t, lock=False)
        att.assert_not_called()

    def test_paused_phone_is_kept_off_even_if_adb_reattached_it(self):
        devices = [{"serial": "adb-PAUSED-x._adb-tls-connect._tcp",
                    "state": "device"}]
        t = self._tray([self._row("PAUSED", online=True,
                                  net="adb-PAUSED-x._adb-tls-connect._tcp")],
                       devices)
        sh, _, att, _ = self._pass(t, paused=["paused"])
        sh.assert_called_once_with(
            ["adb", "disconnect", "adb-PAUSED-x._adb-tls-connect._tcp"], 6)
        att.assert_not_called()

    def test_cable_path_when_wireless_debugging_went_off(self):
        t = self._tray([self._row("CABLE", online=True, usb="CABLE")])
        lock_cm = mock.MagicMock()
        lock_cm.__enter__.return_value = True
        with mock.patch.object(adbtray, "suspended_serials", return_value=[]), \
             mock.patch.object(adbtray, "heal_lock", return_value=lock_cm), \
             mock.patch.object(adbtray, "log"), \
             mock.patch.object(adbtray, "notify"), \
             mock.patch.object(adbtray.Tray, "_attach",
                               return_value=(False, "x", "refused")), \
             mock.patch.object(adbtray.Tray, "_heal_over_cable",
                               return_value=(True, "9.9.9.9:4444", "")) as c:
            t.heal_pass(now=1.0)
        c.assert_called_once()
        self.assertEqual(t._heal_state, {})

    def test_loss_is_announced_not_asked_when_automatic(self):
        t = self._tray([])
        with mock.patch.object(adbtray, "S") as s, \
             mock.patch.object(adbtray, "notify") as note, \
             mock.patch.object(adbtray, "actionable_notify") as ask:
            s.get.side_effect = dict(adbtray.DEFAULT_SETTINGS,
                                     lang="en").get
            t._loss_handler("SER", "Phone", "1.2.3.4:5555")
        ask.assert_not_called()
        note.assert_called_once()
        self.assertIn("SER", t._heal_notified)
        self.assertTrue(adbtray.DEFAULT_SETTINGS["auto_reconnect"])

    def test_disconnect_drops_every_link_of_the_phone(self):
        t = self._tray([], serials={"192.168.0.4:46337": "R5CX"})
        t.run_job = lambda job, **kw: job()
        t.kick_refresh = mock.Mock()
        t._label_for = mock.Mock(return_value="S24")
        devices = [{"serial": "192.168.0.4:46337", "state": "device"},
                   {"serial": "adb-R5CX-a._adb-tls-connect._tcp",
                    "state": "device"}]
        with mock.patch.object(adbtray, "list_devices", return_value=devices), \
             mock.patch.object(adbtray, "suspend_add") as sus, \
             mock.patch.object(adbtray, "sh") as sh, \
             mock.patch.object(adbtray, "notify"):
            t.drop_one("192.168.0.4:46337", "R5CX")
        sus.assert_called_once_with("R5CX")
        dropped = sorted(c.args[0][2] for c in sh.call_args_list)
        self.assertEqual(dropped, ["192.168.0.4:46337",
                                   "adb-R5CX-a._adb-tls-connect._tcp"])

    def test_heal_lock_shares_the_cli_lock_file(self):
        if adbtray.IS_WINDOWS:
            self.skipTest("POSIX lock")
        self.assertTrue(adbtray.HEAL_LOCK_FILE.endswith(
            f"adbconnect.{os.getuid()}.lock"))
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(adbtray, "HEAL_LOCK_FILE",
                               os.path.join(d, "l.lock")):
            with adbtray.heal_lock() as first:
                self.assertTrue(first)
                import fcntl
                fd = os.open(adbtray.HEAL_LOCK_FILE, os.O_RDWR)
                try:
                    with self.assertRaises(OSError):
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(fd)


class TrayLookTests(unittest.TestCase):
    """Panel icon state, menu header, device titles, icons on every item."""

    def setUp(self):
        self._lang = adbtray.S.data.get("lang")
        adbtray.S.data["lang"] = "en"

    def tearDown(self):
        adbtray.S.data["lang"] = self._lang

    def test_tray_status(self):
        on = {"online": True}
        off = {"online": False}
        self.assertEqual(adbtray.tray_status([on, on, off]), ("ok", 2))
        self.assertEqual(adbtray.tray_status([off]), ("none", 0))
        self.assertEqual(adbtray.tray_status([on], adb_ok=False),
                         ("missing", 0))
        self.assertEqual(adbtray.tray_status([on], busy=True), ("busy", 0))

    def test_menu_summary(self):
        view = [{"online": True, "serial": "A"},
                {"online": True, "serial": "B"},
                {"online": False, "state": "unauthorized", "serial": "C"},
                {"online": False, "state": None, "serial": "D"},
                {"online": False, "state": None, "serial": "E"}]
        self.assertEqual(adbtray.menu_summary(view, {"d"}),
                         "2 connected  \u00b7  1 waiting  \u00b7  "
                         "1 paused  \u00b7  1 offline")
        self.assertEqual(adbtray.menu_summary([]), "No devices yet")

    def test_device_title_and_link(self):
        row = {"label": "S24", "battery": 80, "usb_target": "U",
               "net_target": "N"}
        self.assertEqual(adbtray.device_title(row),
                         "S24   \u00b7   80%   \u00b7   USB + Wi-Fi")
        usb_paused = {"label": "Note20", "battery": None, "usb_target": "U",
                      "net_target": ""}
        self.assertEqual(adbtray.link_text(usb_paused, paused=True),
                         "USB \u00b7 Wi-Fi paused")
        self.assertEqual(adbtray.link_text(usb_paused), "USB")

    def test_paused_usb_phone_offers_resume(self):
        secs = adbtray.device_menu_sections(
            {"usb_target": "U", "net_target": "", "paused": True},
            linux=False)
        self.assertEqual(dict(secs[-1][1])["to_wireless"], "Resume wireless")

    def test_every_menu_key_has_an_icon(self):
        keys = []
        for _, items in adbtray.main_menu_sections("v9.9.9"):
            for it in items:
                keys.append(it[0])
                keys += [c[0] for c in (it[2] if len(it) > 2 else [])]
        for usb, net in (("U", ""), ("U", "N")):
            for _, items in adbtray.device_menu_sections(
                    {"usb_target": usb, "net_target": net}, linux=True):
                keys += [i[0] for i in items]
        missing = sorted(set(keys) - set(adbtray.MENU_ICONS))
        self.assertEqual(missing, [])

    def test_status_icon_draws_every_state(self):
        ensure_qt_app()
        for kind, count in (("ok", 3), ("ok", 12), ("busy", 0),
                            ("none", 0), ("missing", 0)):
            icon = adbtray.status_icon(kind, count)
            self.assertFalse(icon.isNull(), kind)
            self.assertGreaterEqual(len(icon.availableSizes()), 3)
        self.assertFalse(adbtray.dot_icon("paused").isNull())

    def test_icon_theme_is_found_when_qt_has_none(self):
        gs = mock.Mock(return_value=mock.Mock(stdout="'Yaru'\n"))
        self.assertEqual(adbtray.desktop_icon_theme(run=gs), "Yaru")
        none = mock.Mock(return_value=mock.Mock(stdout=""))
        # os.path.join uses '\' on Windows; the probe must not care
        self.assertEqual(
            adbtray.desktop_icon_theme(
                run=none,
                exists=lambda p: p.replace("\\", "/").endswith("/Adwaita")),
            "Adwaita")
        broken = mock.Mock(side_effect=OSError)
        self.assertEqual(adbtray.desktop_icon_theme(
            run=broken, exists=lambda p: False), "")

    def test_restart_spawns_a_new_process_never_exec(self):
        """exec kept the pid, and GNOME dropped the re-registered icon."""
        src = _read("tray", "adbtray.py")
        body = src[src.index("    def restart_app(self):"):]
        body = body[:body.index("\n    def ", 10)]
        self.assertNotIn("os.execv(", body)
        self.assertIn("subprocess.Popen(argv", body)
        t = adbtray.Tray.__new__(adbtray.Tray)
        t.hide = mock.Mock()
        with mock.patch.object(adbtray, "IS_WINDOWS", False), \
             mock.patch("subprocess.Popen") as pop, \
             mock.patch.object(adbtray, "QApplication") as qa, \
             mock.patch.object(adbtray, "log"), \
             mock.patch("os.execv") as execv:
            t.restart_app()
        pop.assert_called_once()
        self.assertTrue(pop.call_args.kwargs.get("start_new_session"))
        qa.quit.assert_called_once()
        execv.assert_not_called()


class MenuLayoutTests(unittest.TestCase):
    """The tray menu is built from ordered data, not added ad hoc."""

    def _keys(self, items):
        out = []
        for it in items:
            out.append(it[0])
            if len(it) > 2:
                out += self._keys(it[2])
        return out

    def test_main_menu_groups_and_order(self):
        secs = adbtray.main_menu_sections()
        self.assertEqual([name for name, _ in secs],
                         ["connect", "apps", "tools", "app"])
        connect = secs[0][1]
        self.assertEqual([i[0] for i in connect],
                         ["reconnect_all", "add_device", "disconnect_all"])
        self.assertEqual([i[0] for i in connect[1][2]],
                         ["pair_qr", "pair_code", "usb_connect"])
        self.assertEqual(secs[-1][1][0][0], "quit")

    def test_hdmi_entry_only_on_linux(self):
        row = {"usb_target": "U", "net_target": "N"}
        on = adbtray.device_menu_sections(row, linux=True)
        self.assertEqual([i[0] for i in on[0][1]],
                         ["mirror", "dex", "dex_hdmi", "screen_off",
                          "screen_on"])
        off = adbtray.device_menu_sections(row, linux=False)
        self.assertNotIn("dex_hdmi", [i[0] for i in off[0][1]])

    def test_device_menu_groups_and_order(self):
        row = {"usb_target": "U", "net_target": "N"}
        secs = adbtray.device_menu_sections(row, linux=False)
        self.assertEqual([[i[0] for i in items] for _, items in secs], [
            ["mirror", "dex", "screen_off", "screen_on"],
            ["input", "kbd_settings"],
            ["screenshot", "record"],
            ["info", "rename", "disconnect"]])

    def test_link_action_depends_on_the_transport(self):
        usb_only = adbtray.device_menu_sections(
            {"usb_target": "U", "net_target": ""})
        self.assertEqual([i[0] for i in usb_only[-1][1]][-1], "to_wireless")

    def test_every_key_has_a_handler(self):
        src = _read("tray", "adbtray.py")
        keys = self._keys(sum((items for _, items in
                               adbtray.main_menu_sections()), []))
        keys += self._keys(sum((items for _, items in
                                adbtray.device_menu_sections(
                                    {"usb_target": "U", "net_target": ""},
                                    linux=True)),
                               []))
        keys += ["disconnect"]
        for k in keys:
            if k == "add_device":
                continue            # a submenu, not an action
            self.assertIn(f'"{k}":', src, k)

    def test_device_rows_are_stable_and_grouped(self):
        rows = [
            {"online": False, "state": None, "label": "a-off",
             "known_target": "1"},
            {"online": True, "state": "device", "label": "Zed",
             "target": "2"},
            {"online": False, "state": "unauthorized", "label": "b-auth",
             "target": "3"},
            {"online": True, "state": "device", "label": "alpha",
             "target": "4"},
        ]
        self.assertEqual([r["label"] for r in
                          adbtray.ordered_device_rows(rows)],
                         ["alpha", "Zed", "b-auth", "a-off"])


class ShellTranslationTests(unittest.TestCase):
    def test_every_key_exists_in_both_languages(self):
        src = _read("scripts", "adbconnect.sh")

        def keys(name):
            block = re.search(r"declare -A %s=\((.*?)\n\)" % name, src, re.S)
            return set(re.findall(r"^\s+\[(\w+)\]=", block.group(1), re.M))

        ar, en = keys("T_AR"), keys("T_EN")
        self.assertEqual(ar - en, set())
        self.assertEqual(en - ar, set())
        for k in ("via_usb_dual", "failover", "desktop_old", "desktop_bad",
                  "transport_missing", "links_row"):
            self.assertIn(k, en)


@unittest.skipUnless(BASH, "needs bash >= 4 (not run on Windows/macOS 3.2)")
class ShellPureLogicTests(unittest.TestCase):
    """The new shell decisions, run for real in bash - no device needed."""

    def test_pick_transport_matrix(self):
        script = sh_functions("pick_transport") + r"""
for c in "auto U N" "auto U -" "auto - N" "auto - -" \
         "usb U N" "usb - N" "wifi U N" "wifi U -"; do
    IFS=' ' read -r m u n <<<"$c"
    [[ "$u" == - ]] && u=""; [[ "$n" == - ]] && n=""
    if r=$(pick_transport "$m" "$u" "$n"); then echo "$c=$r"
    else echo "$c=NONE"; fi
done
"""
        out = run_bash(script)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), [
            "auto", "U", "N=U", "auto", "U", "-=U", "auto", "-", "N=N",
            "auto", "-", "-=NONE", "usb", "U", "N=U", "usb", "-", "N=NONE",
            "wifi", "U", "N=N", "wifi", "U", "-=NONE"])

    def test_display_spec(self):
        script = sh_functions("display_spec") + r"""
for c in "1920x1080 160" "0320x0320 072" "100x100 160" "1920x1080 641" \
         "1920x1080;id 160" "1920x1080 16a"; do
    IFS=' ' read -r a b <<<"$c"
    display_spec "$a" "$b" || printf 'BAD'
    echo
done
"""
        out = run_bash(script)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split("\n")[:6], [
            "1920x1080/160", "320x320/72", "BAD", "BAD", "BAD", "BAD"])

    def test_desktop_conflict(self):
        script = sh_functions("desktop_conflict") + r"""
desktop_conflict "--max-fps 30 --display-id=2" && echo
desktop_conflict "--no-video" && echo
desktop_conflict "-b 8M --no-audio" || echo NONE
desktop_conflict "" || echo NONE
"""
        out = run_bash(script)
        self.assertEqual(out.stdout.split(),
                         ["--display-id=2", "--no-video", "NONE", "NONE"])

    def test_session_rows_match_exact_target_and_kind(self):
        script = sh_functions("rows_for_targets", "session_kind_filter") + \
            r"""
rows='10 scrcpy -s 1.2.3.4:5555 --window-title A (1.2.3.4:5555)
11 scrcpy -s 1.2.3.4:55551
12 scrcpy -s USB1 --no-video --mouse=uhid
13 scrcpy -s USB1 --new-display=1920x1080/160
14 scrcpy -s OTHER'
echo "M:$(rows_for_targets USB1 "" 1.2.3.4:5555 <<<"$rows" \
    | session_kind_filter "mirror input" | awk '{printf "%s,", $1}')"
echo "D:$(rows_for_targets USB1 1.2.3.4:5555 <<<"$rows" \
    | session_kind_filter desktop | awk '{printf "%s,", $1}')"
"""
        out = run_bash(script)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["M:10,12,", "D:13,"])

    def test_new_display_id(self):
        script = sh_functions("new_display_id") + r"""
new_display_id "3 5" $'3\n5\n9\n11' || echo NONE
new_display_id "3" "3" || echo NONE
new_display_id "" "" || echo NONE
"""
        out = run_bash(script)
        self.assertEqual(out.stdout.split(), ["11", "NONE", "NONE"])

    def test_scrcpy_display_ids_parse_both_android_formats(self):
        script = sh_functions("scrcpy_display_ids") + r"""
adbq() { printf '%s\n' 'Displays:' \
    'Display id 0: DisplayInfo{"Built-in Screen", displayId 0}' \
    'Display id 26: DisplayInfo{"scrcpy", displayId 26}' \
    '  Display id 18: DisplayInfo{"scrcpy", displayId 18"}' \
    '  Display id 2: DisplayInfo{"Desktop", displayId 2}'; }
scrcpy_display_ids T
"""
        out = run_bash(script)
        self.assertEqual(out.stdout.split(), ["26", "18"])

    def test_dex_on_display(self):
        acts = DexDisplayHelperTests.ACTIVITIES
        script = sh_functions("dex_on_display") + f"""
acts={_shq(acts)}
for d in 26 18 0; do dex_on_display $d <<<"$acts" && echo yes || echo no; done
"""
        out = run_bash(script)
        self.assertEqual(out.stdout.split(), ["yes", "no", "no"])

    def test_pick_capture_device(self):
        rows = ("/dev/video0\tUSB 2.0 Camera: USB Camera\t0\n"
                "/dev/video1\tUSB 2.0 Camera: USB Camera\t1\n"
                "/dev/video2\tUSB Video: USB Video\t0\n")
        webcam_only = "/dev/video0\tUSB 2.0 Camera: USB Camera\t0\n"
        script = sh_functions("pick_capture_device") + f"""
pick_capture_device auto <<<{_shq(rows)} || echo NONE
pick_capture_device auto <<<{_shq(webcam_only)} || echo NONE
pick_capture_device /dev/video0 <<<{_shq(webcam_only)} || echo NONE
pick_capture_device /dev/video9 <<<{_shq(rows)} || echo NONE
"""
        out = run_bash(script)
        self.assertEqual(out.stdout.split(),
                         ["/dev/video2", "NONE", "/dev/video0", "NONE"])

    def test_hdmi_viewer_argv(self):
        script = sh_functions("hdmi_viewer_argv") + r"""
HDMI_TITLE="AWM DeX HDMI"; HDMI_ARGV=()
for n in 0 1 2; do
    hdmi_viewer_argv $n /dev/video2 1920x1080 60
    ( IFS=' '; echo "${#HDMI_ARGV[@]}|${HDMI_ARGV[*]}" )
done
"""
        out = run_bash(script)
        lines = out.stdout.strip().split("\n")
        self.assertEqual(len(lines), 3)
        self.assertIn("-input_format mjpeg -video_size 1920x1080 "
                      "-framerate 60 -i /dev/video2", lines[0])
        self.assertNotIn("mjpeg", lines[1])
        self.assertTrue(lines[2].endswith("-f v4l2 -i /dev/video2"))
        # the window title stays ONE argument despite its spaces
        n0 = int(lines[0].split("|")[0])
        self.assertEqual(n0, 27)

    def test_cli_pair_connects_the_paired_host(self):
        rows = ("OTHER\t192.168.0.4:46337\n"
                "NEWPHONE\t192.168.0.50:37555\n"
                "DUPLICATE\t192.168.0.50:37556\n")
        script = sh_functions("mdns_connect_for_host") + f"""
mdns_connect_for_host 192.168.0.50 {_shq(rows)}
mdns_connect_for_host 192.168.0.5 {_shq(rows)} || echo NONE
mdns_connect_for_host 192.168.0.4 {_shq(rows)}
mdns_connect_for_host "" {_shq(rows)} || echo NONE
"""
        out = run_bash(script)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), [
            "192.168.0.50:37555", "NONE", "192.168.0.4:46337", "NONE"])
        self.assertIn('conn=$(mdns_connect_for_host "$host")',
                      _read("scripts", "adbconnect.sh"))

    # what `avahi-browse -rptk` printed on a machine whose Debian adb listed
    # no mDNS services at all, while a phone sat on "Pairing device..."
    AVAHI = (
        "+;wlp3s0;IPv6;awm-963792;_adb-tls-pairing._tcp;local\n"
        "=;wlp3s0;IPv6;awm-963792;_adb-tls-pairing._tcp;local;"
        "Android_O9.local;192.168.0.4;44639;\"name=SM-S928U1\"\n"
        "=;wlp3s0;IPv6;adb-R5CX15D4P7P-tuHpkT;_adb-tls-connect._tcp;local;"
        "Android_O9.local;192.168.0.4;46337;\"api=37.0\"\n"
        "=;wlp3s0;IPv6;adb-RZCN8017T9E-UECh2r\\032\\0402\\041;"
        "_adb-tls-connect._tcp;local;Android.local;192.168.0.2;42945;\n"
        "=;wlp3s0;IPv6;adb-RZCN8017T9E-UECh2r;_adb-tls-connect._tcp;local;"
        "Android.local;fe80::1;41853;\n")
    AVAHI_ROWS = [
        "awm-963792._adb-tls-pairing._tcp\t192.168.0.4:44639",
        "adb-R5CX15D4P7P-tuHpkT._adb-tls-connect._tcp\t192.168.0.4:46337",
        "adb-RZCN8017T9E-UECh2r (2)._adb-tls-connect._tcp\t192.168.0.2:42945"]

    def test_avahi_stands_in_when_adb_mdns_is_blind(self):
        self.assertEqual(adbtray.avahi_to_adb_rows(self.AVAHI).splitlines(),
                         self.AVAHI_ROWS)
        rows = adbtray.avahi_to_adb_rows(self.AVAHI)
        self.assertEqual(adbtray.find_pairing_service(rows, "awm-963792"),
                         "192.168.0.4:44639")
        self.assertEqual(adbtray.find_connect_service_for_host(
            rows, "192.168.0.4"), "192.168.0.4:46337")

        calls = []

        def fake_sh(cmd, timeout=10):
            calls.append(cmd[0])
            if cmd[:3] == ["adb", "mdns", "services"]:
                return "List of discovered mdns services\n"
            return self.AVAHI if cmd[0] == "avahi-browse" else ""
        with mock.patch.object(adbtray, "sh", fake_sh), \
                mock.patch.object(adbtray, "IS_WINDOWS", False), \
                mock.patch.object(adbtray, "IS_MACOS", False), \
                mock.patch.object(adbtray.shutil, "which",
                                  lambda n: "/usr/bin/" + n):
            self.assertEqual(adbtray.mdns_pairing_targets(),
                             ["192.168.0.4:44639"])
            self.assertIn(("R5CX15D4P7P", "192.168.0.4:46337"),
                          adbtray.mdns_entries())
        self.assertIn("avahi-browse", calls)

        # adb that does see the adverts is never second-guessed
        native = "\tawm-1._adb-tls-pairing._tcp\t10.0.0.5:4000\n"
        with mock.patch.object(adbtray, "sh",
                               lambda cmd, timeout=10: native):
            self.assertEqual(adbtray.mdns_services(), native)

    def test_phone_stuck_on_an_old_code_is_named(self):
        rows = adbtray.avahi_to_adb_rows(self.AVAHI)
        self.assertEqual(adbtray.stale_pairing_name(rows, "awm-NEW123"),
                         "awm-963792")
        self.assertIsNone(adbtray.stale_pairing_name(rows, "awm-963792"))
        self.assertIsNone(adbtray.stale_pairing_name(
            "\tstudio-x._adb-tls-pairing._tcp\t10.0.0.5:4000\n", "awm-1"))
        script = sh_functions("stale_pairing_name") + f"""
stale_pairing_name awm-NEW123 {_shq(rows)}; echo
stale_pairing_name awm-963792 {_shq(rows)} || echo NONE
"""
        out = run_bash(script)
        self.assertEqual(out.stdout.split(), ["awm-963792", "NONE"])

    def test_cli_avahi_fallback(self):
        script = sh_functions("avahi_to_adb_rows") + f"""
printf '%s' {_shq(self.AVAHI)} | avahi_to_adb_rows
"""
        out = run_bash(script)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.splitlines(), self.AVAHI_ROWS)
        src = _read("scripts", "adbconnect.sh")
        self.assertNotIn("$(run_to 8 adb mdns services", src.replace(
            sh_functions("mdns_rows"), ""))
        self.assertIn("mdns_rows _adb-tls-pairing._tcp", sh_functions(
            "pairing_service_for_name"))

    def test_cli_qr_pairing_helpers(self):
        rows = ("\tawm-ABC123._adb-tls-pairing._tcp\t192.168.0.50:39999\n"
                "\tawm-OTHER1._adb-tls-pairing._tcp\t192.168.0.4:40000\n"
                "awm-TAB999\t_adb-tls-pairing._tcp\t10.0.0.9:41000\n")
        script = sh_functions("qr_pair_payload", "qr_random",
                              "pairing_service_for_name") + f"""
qr_pair_payload awm-ABC123 PW12345X; echo
pairing_service_for_name awm-ABC123 {_shq(rows)}
pairing_service_for_name awm-TAB999 {_shq(rows)}
pairing_service_for_name awm-ABC12 {_shq(rows)} || echo NONE
pairing_service_for_name "" {_shq(rows)} || echo NONE
r=$(qr_random 8); [[ "$r" =~ ^[A-Z0-9]{{8}}$ ]] && echo RANDOM_OK
"""
        out = run_bash(script)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), [
            "WIFI:T:ADB;S:awm-ABC123;P:PW12345X;;", "192.168.0.50:39999",
            "10.0.0.9:41000", "NONE", "NONE", "RANDOM_OK"])

    def test_cli_pairing_saves_and_resumes_the_phone(self):
        src = sh_functions("pair_connect_host", "action_pair",
                           "action_pair_qr")
        body = sh_functions("pair_connect_host")
        self.assertIn("cache_put", body)
        self.assertIn("suspend_del", body)
        self.assertIn('pair_connect_host "${target%:*}"', src)
        self.assertIn('pair_connect_host "${svc%:*}"', src)
        self.assertIn("qr|pair-qr)", _read("scripts", "adbconnect.sh"))

    def test_newest_release_tag(self):
        script = sh_functions("newest_release_tag") + r"""
printf '%s\n' v13.0.9 v13.0.10 v14.0.1 v9.9.9 latest v15.0.0-rc1 \
    | newest_release_tag
"""
        out = run_bash(script)
        self.assertEqual(out.stdout.strip(), "v14.0.1")

    def test_spaced_transport_names_stay_whole(self):
        script = sh_functions("adb_rows", "ready_targets", "usb_serials",
                             "state_of", "device_label") + f"""
LOG_FILE=/dev/null
adbc() {{ if [[ "${{2:-}}" == -l ]]; then printf %s {_shq(ADB_L_SPACED)};
          else printf %s {_shq(ADB_PLAIN_SPACED)}; fi; }}
echo "READY:"; ready_targets
echo "USB:"; usb_serials
echo "STATE:$(state_of {_shq(SPACED)})"
echo "LABEL:$(device_label {_shq(SPACED)})"
"""
        out = run_bash(script)
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = out.stdout.split("\n")
        ready = lines[lines.index("READY:") + 1:lines.index("USB:")]
        self.assertIn(SPACED, ready)
        self.assertNotIn("adb-RZCN8017T9E-UECh2r", ready)
        self.assertEqual(len(ready), 4)
        usb = lines[lines.index("USB:") + 1:lines.index("USB:") + 3]
        self.assertEqual(usb, ["RZCN8017T9E\tdevice", "ABC123\tunauthorized"])
        self.assertIn("STATE:device", lines)
        self.assertIn("LABEL:SM_N986B", lines)

    def _cli(self, body):
        script = sh_functions("is_net_transport", "adb_rows", "ready_targets",
                              "wireless_links_of", "drop_links",
                              "keep_paused_off", "action_disconnect") + r"""
LOG_FILE=/dev/null; DROPPED=()
t() { printf '%s' "$1"; }
log() { :; }
suspend_add() { echo "SUSPEND $1"; }
suspended_serials() { printf '%s\n' PAUSED; }
serial_of_target() { case "$1" in 192.168.0.4:*) echo R5CX ;;
                                  192.168.0.9:*) echo OTHER ;; esac; }
adbc() {
    if [[ "$1" == devices ]]; then
        printf 'List of devices attached\n192.168.0.4:46337\tdevice\n'
        printf 'adb-R5CX-a._adb-tls-connect._tcp\tdevice\n'
        printf 'adb-PAUSED-z (2)._adb-tls-connect._tcp\tdevice\n'
        printf '192.168.0.9:5555\tdevice\nR5CX\tdevice\n'
    elif [[ "$1" == disconnect ]]; then echo "DROP ${2:-ALL}" >&3; fi
}
exec 3>&1
""" + body
        out = run_bash(script)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip().split("\n")

    def test_cli_reconnect_one_phone_matching(self):
        script = sh_functions("known_device_matches") + r"""
for w in "" r5cx 192.168.0.4 192.168.0.4:46337 RZCN 192.168.0.40; do
    known_device_matches "$w" R5CX 192.168.0.4:46337 && echo "$w:yes" \
        || echo "$w:no"
done
"""
        out = run_bash(script)
        self.assertEqual(out.stdout.split(), [
            ":yes", "r5cx:yes", "192.168.0.4:yes", "192.168.0.4:46337:yes",
            "RZCN:no", "192.168.0.40:no"])

    def test_watch_service_survives_and_spares_the_adb_server(self):
        unit = _read("install.sh")
        self.assertIn("Restart=always", unit)
        self.assertIn("KillMode=process", unit)

    def test_cli_wireless_links_of_a_phone(self):
        self.assertEqual(self._cli("wireless_links_of r5cx"),
                         ["192.168.0.4:46337",
                          "adb-R5CX-a._adb-tls-connect._tcp"])

    def test_cli_disconnect_drops_every_link(self):
        out = self._cli("action_disconnect 192.168.0.4:46337")
        self.assertIn("SUSPEND R5CX", out)
        self.assertEqual(sorted(l for l in out if l.startswith("DROP")),
                         ["DROP 192.168.0.4:46337",
                          "DROP adb-R5CX-a._adb-tls-connect._tcp"])

    def test_cli_keeps_a_paused_phone_off(self):
        self.assertEqual(self._cli("keep_paused_off"),
                         ["DROP adb-PAUSED-z (2)._adb-tls-connect._tcp"])

    def test_failover_only_on_a_real_unplug(self):
        script = sh_functions("should_failover") + r"""
for c in "2 false true" "2 true true" "2 false false" "0 false true" \
         "143 false true" "1 false true"; do
    IFS=' ' read -r a b d <<<"$c"
    should_failover "$a" "$b" "$d" && echo yes || echo no
done
"""
        out = run_bash(script)
        self.assertEqual(out.stdout.split(),
                         ["yes", "no", "no", "no", "no", "no"])

    def _argv(self, kind, user="", target="R5CX15D4P7P", version="3.3.3",
              dex="true"):
        script = sh_functions("low_latency_flags", "scrcpy_at_least",
                              "hid_flags", "user_has_option", "dex_flags",
                              "build_scrcpy_argv") + f"""
scrcpy() {{ echo "scrcpy {version} <https://github.com/Genymobile/scrcpy>"; }}
LOW_LATENCY=true; HID_MODE=true; DEX_PROFILE={dex}; SCRCPY_ARGS={_shq(user)}
SCRCPY_ARGV=()
build_scrcpy_argv {kind} {target} "SM S928U1" 1920x1080/160
printf '%s\\n' "${{SCRCPY_ARGV[@]}}"
"""
        out = run_bash(script)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.rstrip("\n").split("\n")

    def test_desktop_argv(self):
        argv = self._argv("desktop", "--no-audio")
        self.assertEqual(argv[:3], ["scrcpy", "-s", "R5CX15D4P7P"])
        # the title keeps its spaces as ONE argument (no word splitting)
        self.assertIn("SM S928U1 desktop (R5CX15D4P7P)", argv)
        for token in ("--max-fps=60", "--audio-buffer=20",
                      "--video-bit-rate=24M", "--keyboard=uhid",
                      "--new-display=1920x1080/160"):
            self.assertIn(token, argv)
        self.assertEqual(argv[-1], "--no-audio")
        self.assertNotIn("-S", argv)
        for token in ("--mouse-bind=++++:bhsn", "--no-vd-destroy-content",
                      "--display-ime-policy=local"):
            self.assertIn(token, argv)

    def test_dex_profile_version_gates_and_switch(self):
        old = self._argv("desktop", version="3.0")
        self.assertIn("--mouse-bind=++++:bhsn", old)
        self.assertNotIn("--no-vd-destroy-content", old)
        self.assertNotIn("--display-ime-policy=local", old)
        off = self._argv("desktop", dex="false")
        self.assertFalse(any(a.startswith("--mouse-bind") for a in off))
        mine = self._argv("desktop", "--mouse-bind=bhsn")
        self.assertEqual([a for a in mine if a.startswith("--mouse-bind")],
                         ["--mouse-bind=bhsn"])
        mirror = self._argv("mirror")
        self.assertFalse(any(a.startswith("--mouse-bind") for a in mirror))

    def test_desktop_respects_user_new_display_and_bitrate(self):
        argv = self._argv("desktop", "--new-display=1280x720/120 -b 8M",
                          target="1.2.3.4:5555")
        self.assertEqual([a for a in argv if "--new-display" in a],
                         ["--new-display=1280x720/120"])
        self.assertFalse(any(a.startswith("--video-bit-rate") for a in argv))

    def test_screen_off_and_mirror_argv(self):
        off = self._argv("screen-off")
        for token in ("-S", "-w", "--power-off-on-close"):
            self.assertIn(token, off)
        mirror = self._argv("mirror", target="1.2.3.4:5555")
        self.assertIn("--video-bit-rate=12M", mirror)
        self.assertFalse(any("--new-display" in a for a in mirror))
        self.assertNotIn("-S", mirror)


# --- v15.3 regressions -------------------------------------------------------
PAIRING_MDNS = """List of discovered mdns services
\tadb-OTHEROLD-aaa._adb-tls-connect._tcp\t192.168.0.4:46337
\tawm-123456._adb-tls-pairing._tcp\t192.168.0.50:39999
\tadb-NEWPHONE-bbb._adb-tls-connect._tcp\t192.168.0.50:37555
"""

CONNECTED_DEVICES = """List of devices attached
192.168.0.50:37555	device product:x model:SM_A123 device:x
192.168.0.4:46337	device product:y model:SM_OTHER device:y
"""

PROBE_OUT = ("AWM_SERIAL=NEWPHONE\nAWM_MODEL=SM_A123\n"
             "AWM_SDK=34\nAWM_WIFI=1\nAWM_BATTERY=55\n")


def wait_until(predicate, timeout=8.0):
    app = ensure_qt_app()
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    app.processEvents()
    return bool(predicate())


class PairingRegressionTests(unittest.TestCase):
    """1.1/1.2: pair one phone, connect that phone - never the first advert."""

    def setUp(self):
        ensure_qt_app()
        self.calls = []
        fd, self.cache = tempfile.mkstemp(suffix=".tsv")
        os.close(fd)
        self._cache = adbtray.CACHE_FILE
        adbtray.CACHE_FILE = self.cache
        # pairing clears a pause: never touch the user's real pause list
        fd, self.paused = tempfile.mkstemp(suffix=".tsv")
        os.close(fd)
        self._paused = adbtray.SUSPENDED_FILE
        adbtray.SUSPENDED_FILE = self.paused
        self._tray = adbtray._tray_ref
        adbtray._tray_ref = None
        self._lang = adbtray.S.data.get("lang")
        adbtray.S.data["lang"] = "en"

    def tearDown(self):
        adbtray.CACHE_FILE = self._cache
        adbtray.SUSPENDED_FILE = self._paused
        adbtray._tray_ref = self._tray
        adbtray.S.data["lang"] = self._lang
        for f in (self.cache, self.paused):
            if os.path.exists(f):
                os.unlink(f)

    def fake_sh(self, cmd, timeout=10):
        self.calls.append(list(cmd))
        if cmd[:3] == ["adb", "mdns", "services"]:
            return PAIRING_MDNS
        if cmd[:2] == ["adb", "pair"]:
            return ("Successfully paired to 192.168.0.50:39999 "
                    "[guid=adb-NEWPHONE-bbb]\n")
        if cmd[:2] == ["adb", "connect"]:
            return f"connected to {cmd[2]}\n"
        if cmd[:3] == ["adb", "devices", "-l"]:
            return CONNECTED_DEVICES
        if cmd[:2] == ["adb", "-s"] and cmd[-1].startswith("echo AWM_"):
            return PROBE_OUT
        return ""

    def connects(self):
        return [c[2] for c in self.calls if c[:2] == ["adb", "connect"]]

    def test_qr_scan_connects_the_phone_that_paired(self):
        d = adbtray.PairDialog()
        d._scan_name, d._scan_pwd = "awm-123456", "ABCDEF"
        done = mock.Mock()
        d.scan_done.connect(done)
        with mock.patch.object(adbtray, "sh", side_effect=self.fake_sh), \
                mock.patch.object(adbtray, "notify") as note:
            self.assertTrue(d.scan_watch_loop())
        self.assertEqual(self.connects(), ["192.168.0.50:37555"])
        self.assertNotIn("192.168.0.4:46337", self.connects())
        rows = adbtray.cached_entries()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "NEWPHONE")
        self.assertEqual(rows[0][1], "192.168.0.50:37555")
        self.assertNotEqual(rows[0][2], "?")
        done.assert_called_once()
        self.assertEqual(d.result(), adbtray.QDialog.Accepted)
        for call in note.call_args_list:
            self.assertNotIn("&&", " ".join(str(a) for a in call.args))

    def test_qr_pairing_resumes_a_paused_phone(self):
        # pairing is an explicit "I want this phone"; a pause left over from
        # an earlier disconnect would make the watch loop drop it again
        adbtray.suspend_add("NEWPHONE")
        adbtray.suspend_add("OTHERPHONE")
        d = adbtray.PairDialog()
        d._scan_name, d._scan_pwd = "awm-123456", "ABCDEF"
        with mock.patch.object(adbtray, "sh", side_effect=self.fake_sh), \
                mock.patch.object(adbtray, "notify"):
            self.assertTrue(d.scan_watch_loop())
        paused = {s.upper() for s in adbtray.suspended_serials()}
        self.assertNotIn("NEWPHONE", paused)
        self.assertIn("OTHERPHONE", paused)

    def test_qr_is_the_first_way_to_add_a_device(self):
        add = dict((k, rest) for k, *rest in
                   dict(adbtray.main_menu_sections())["connect"])
        children = [c[0] for c in add["add_device"][1]]
        self.assertEqual(children, ["pair_qr", "pair_code", "usb_connect"])

    def test_pairing_advert_in_either_adb_format(self):
        f = adbtray.find_pairing_service
        self.assertEqual(f("\tawm-1._adb-tls-pairing._tcp\t1.2.3.4:5\n",
                           "awm-1"), "1.2.3.4:5")
        self.assertEqual(f("awm-1\t_adb-tls-pairing._tcp\t1.2.3.4:6\n",
                           "awm-1"), "1.2.3.4:6")
        self.assertIsNone(f("awm-12._adb-tls-pairing._tcp\t1.2.3.4:7\n",
                            "awm-1"))

    def test_qr_failure_is_reported_and_keeps_the_dialog(self):
        d = adbtray.PairDialog()
        d._scan_name, d._scan_pwd = "awm-123456", "ABCDEF"

        def failing(cmd, timeout=10):
            self.calls.append(list(cmd))
            if cmd[:3] == ["adb", "mdns", "services"]:
                return PAIRING_MDNS
            if cmd[:2] == ["adb", "pair"]:
                return "Failed: Wrong password or connection was dropped.\n"
            return ""

        finished = []
        d.scan_finished.connect(finished.append)
        with mock.patch.object(adbtray, "sh", side_effect=failing), \
                mock.patch.object(adbtray, "notify"):
            self.assertFalse(d.scan_watch_loop())
        self.assertEqual(finished, [False])
        self.assertNotEqual(d.result(), adbtray.QDialog.Accepted)
        self.assertIn("Pairing failed", d.scan_status.text())
        self.assertEqual(adbtray.cached_entries(), [])

    def test_code_pairing_uses_the_paired_host_and_stays_open(self):
        d = adbtray.PairDialog()
        d.addr.setText("192.168.0.50:39999")
        d.code.setText("123456")
        with mock.patch.object(adbtray, "sh", side_effect=self.fake_sh), \
                mock.patch.object(adbtray, "notify"):
            d.pair()
            self.assertTrue(wait_until(lambda: not d._pair_busy))
        self.assertEqual(self.connects(), ["192.168.0.50:37555"])
        self.assertNotEqual(d.result(), adbtray.QDialog.Accepted)
        self.assertIn("Connected to SM A123", d.pair_status.text())
        self.assertFalse(d.addr.isEnabled())       # success: inputs stay off
        rows = adbtray.cached_entries()
        self.assertEqual(rows[0][0], "NEWPHONE")

    def test_code_pairing_success_closes_after_the_result(self):
        d = adbtray.PairDialog()
        d.addr.setText("192.168.0.50:39999")
        d.code.setText("123456")
        with mock.patch.object(adbtray.PairDialog, "PAIR_CLOSE_MS", 20), \
                mock.patch.object(adbtray, "sh", side_effect=self.fake_sh), \
                mock.patch.object(adbtray, "notify"):
            d.pair()
            self.assertTrue(wait_until(
                lambda: d.result() == adbtray.QDialog.Accepted))
        self.assertIn("Connected to SM A123", d.pair_status.text())

    def test_code_pairing_failure_reports_the_adb_reason(self):
        d = adbtray.PairDialog()
        d.addr.setText("192.168.0.50:39999")
        d.code.setText("000000")

        def failing(cmd, timeout=10):
            self.calls.append(list(cmd))
            return ("Failed: Wrong password or connection was dropped.\n"
                    if cmd[:2] == ["adb", "pair"] else "")

        with mock.patch.object(adbtray, "sh", side_effect=failing), \
                mock.patch.object(adbtray, "notify"):
            d.pair()
            self.assertTrue(wait_until(lambda: not d._pair_busy))
        self.assertNotEqual(d.result(), adbtray.QDialog.Accepted)
        self.assertIn("Pairing failed", d.pair_status.text())
        self.assertIn("Wrong password", d.pair_status.text())
        self.assertTrue(d.addr.isEnabled())     # failure: retry is possible


class PairScanUxTests(unittest.TestCase):
    """1.4: the scan starts on the scan tab, once, with a retry and a clock."""

    def setUp(self):
        ensure_qt_app()
        self._lang = adbtray.S.data.get("lang")
        adbtray.S.data["lang"] = "en"

    def tearDown(self):
        adbtray.S.data["lang"] = self._lang

    def test_scan_starts_when_the_scan_tab_becomes_current_once(self):
        d = adbtray.PairDialog(start_tab="code")
        calls = []
        d.start_scan = lambda new_creds=False: calls.append(new_creds)
        d._tabs.setCurrentIndex(0)              # user opens Scan QR
        self.assertEqual(calls, [False])
        d._tabs.setCurrentIndex(1)
        d._tabs.setCurrentIndex(0)
        self.assertEqual(calls, [False])        # never restarts by itself

    def test_retry_generates_fresh_credentials(self):
        d = adbtray.PairDialog()
        old = (d._scan_name, d._scan_pwd, d.scan_uri)
        with mock.patch.object(d, "scan_watch_loop", return_value=False):
            d.retry_scan()
        self.assertNotEqual(old, (d._scan_name, d._scan_pwd, d.scan_uri))
        self.assertIn(f"S:{d._scan_name};", d.scan_uri)

    def test_countdown_is_visible(self):
        d = adbtray.PairDialog()
        d._scan_started = True
        d._scan_deadline = time.time() + 65
        d._tick_countdown()
        self.assertIn("Time left", d.countdown.text())
        self.assertRegex(d.countdown.text(), r"1:0[45]")

    def test_failed_scan_shows_try_again(self):
        d = adbtray.PairDialog()
        d._on_scan_finished(False)
        self.assertFalse(d.retry_btn.isHidden())


class GuiThreadTests(unittest.TestCase):
    """1.5: no adb/systemctl call runs on the Qt GUI thread."""

    def setUp(self):
        ensure_qt_app()
        self._tray = adbtray._tray_ref
        self._lang = adbtray.S.data.get("lang")
        adbtray.S.data["lang"] = "en"

    def tearDown(self):
        adbtray._tray_ref = self._tray
        adbtray.S.data["lang"] = self._lang

    def test_readiness_runs_in_a_worker_and_lands_via_signal(self):
        d = adbtray.PairDialog()
        got = []
        d.readiness_ready.connect(got.append)
        threads = []

        def fake_sh(cmd, timeout=10):
            threads.append(threading.current_thread())
            return "1\n"

        dev = {"serial": "USB1", "state": "device", "model": "X", "usb": True}
        with mock.patch.object(adbtray, "list_devices", return_value=[dev]), \
                mock.patch.object(adbtray, "sh", side_effect=fake_sh):
            d.refresh_readiness()
            self.assertTrue(wait_until(lambda: got))
        self.assertTrue(threads)
        self.assertTrue(all(t is not threading.main_thread()
                            for t in threads))
        self.assertTrue(d.readiness.text())
        self.assertTrue(any(ok is True for ok, _ar, _en in got[0]))

    def test_pairing_find_runs_in_a_worker(self):
        d = adbtray.PairDialog()
        threads = []

        def fake_mdns():
            threads.append(threading.current_thread())
            return []

        with mock.patch.object(adbtray, "mdns_pairing_targets",
                               side_effect=fake_mdns):
            d.scan()
            self.assertTrue(wait_until(lambda: d.find_btn.isEnabled()))
        self.assertTrue(threads)
        self.assertTrue(all(t is not threading.main_thread()
                            for t in threads))
        self.assertIn("Nothing found", d.pair_status.text())

    def test_doctor_runs_in_a_worker(self):
        t = adbtray.Tray()
        seen = []

        def fake_sh(cmd, timeout=10):
            if cmd[:2] in (["adb", "version"], ["adb", "mdns"]):
                seen.append((threading.current_thread(), list(cmd)))
            return ""

        with mock.patch.object(adbtray, "sh", side_effect=fake_sh), \
                mock.patch.object(adbtray, "QMessageBox") as box:
            t.doctor()
            self.assertTrue(wait_until(lambda: box.information.called))
        self.assertTrue(seen)
        self.assertTrue(all(th is not threading.main_thread()
                            for th, _cmd in seen))
        self.assertIn(f"v{adbtray.__version__}",
                      box.information.call_args[0][2])


class ExcepthookTests(unittest.TestCase):
    """1.6: a crash in any thread is written to the log, never swallowed."""

    def setUp(self):
        fd, self.log = tempfile.mkstemp(suffix=".log")
        os.close(fd)
        self._log_file = adbtray.LOG_FILE
        adbtray.LOG_FILE = self.log
        self._sys_hook = sys.excepthook
        self._thread_hook = threading.excepthook
        self._stderr = sys.stderr
        sys.stderr = io.StringIO()

    def tearDown(self):
        adbtray.LOG_FILE = self._log_file
        sys.excepthook = self._sys_hook
        threading.excepthook = self._thread_hook
        sys.stderr = self._stderr
        os.unlink(self.log)

    def logged(self):
        with open(self.log, encoding="utf-8") as f:
            return f.read()

    def test_sys_hook_logs_and_still_prints_to_stderr(self):
        adbtray.install_excepthooks()
        try:
            raise ValueError("boom")
        except ValueError:
            sys.excepthook(*sys.exc_info())
        self.assertIn("ValueError: boom", self.logged())
        self.assertIn("uncaught exception", self.logged())
        self.assertIn("ValueError: boom", sys.stderr.getvalue())

    def test_thread_hook_logs_the_thread_name(self):
        from types import SimpleNamespace
        previous = mock.Mock()
        threading.excepthook = previous
        adbtray.install_excepthooks()
        try:
            raise RuntimeError("worker boom")
        except RuntimeError:
            tb = sys.exc_info()[2]
        args = SimpleNamespace(
            exc_type=RuntimeError, exc_value=RuntimeError("worker boom"),
            exc_traceback=tb,
            thread=SimpleNamespace(name="qr-scan"))
        threading.excepthook(args)
        self.assertIn("RuntimeError: worker boom", self.logged())
        self.assertIn("qr-scan", self.logged())
        previous.assert_called_once_with(args)   # default printing preserved


class SettingsDialogTests(unittest.TestCase):
    """2.1: grouped, complete, validated, and every field round-trips."""

    def setUp(self):
        ensure_qt_app()
        self._data = dict(adbtray.S.data)
        self._path = adbtray.S.path
        fd, self.tmp = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        adbtray.S.path = self.tmp
        self._tray = adbtray._tray_ref
        adbtray._tray_ref = None
        adbtray.S.data["lang"] = "en"

    def tearDown(self):
        adbtray.S.data = self._data
        adbtray.S.path = self._path
        adbtray._tray_ref = self._tray
        if os.path.exists(self.tmp):
            os.unlink(self.tmp)

    def test_every_user_facing_key_is_in_the_dialog(self):
        d = adbtray.SettingsDialog()
        expected = set(adbtray.DEFAULT_SETTINGS) \
            - adbtray.SettingsDialog.INTERNAL_KEYS
        if not sys.platform.startswith("linux"):
            expected -= {"capture_device", "capture_size", "capture_fps"}
        self.assertEqual(set(d.fields), expected)
        self.assertEqual(adbtray.SettingsDialog.INTERNAL_KEYS,
                         {"dropzone_geometry", "aliases"})

    def test_save_round_trips_every_field(self):
        d = adbtray.SettingsDialog()
        wanted = {}
        for key, w in d.fields.items():
            from PyQt5.QtWidgets import (QCheckBox, QComboBox, QSpinBox)
            if isinstance(w, QCheckBox):
                w.setChecked(not w.isChecked())
                wanted[key] = w.isChecked()
            elif isinstance(w, QSpinBox):
                new = w.value() + 1 if w.value() < w.maximum() \
                    else w.value() - 1
                w.setValue(new)
                wanted[key] = new
            elif isinstance(w, QComboBox):
                if w.count() > 1:
                    w.setCurrentIndex((w.currentIndex() + 1) % w.count())
                wanted[key] = w.currentData()
            else:
                value = {"desktop_size": "1280x720",
                         "capture_size": "1280x720"}.get(
                             key, "--max-fps 30")
                w.setText(value)
                wanted[key] = value
        d.save()
        self.assertEqual(d.result(), adbtray.QDialog.Accepted)
        for key, value in wanted.items():
            self.assertEqual(adbtray.S.get(key), value, key)

    def test_invalid_virtual_display_blocks_save_without_a_notification(self):
        d = adbtray.SettingsDialog()
        before = adbtray.S.get("desktop_size")
        d.fields["desktop_size"].setText("100x100")
        with mock.patch.object(adbtray, "notify") as note:
            d.save()
        self.assertNotEqual(d.result(), adbtray.QDialog.Accepted)
        self.assertIn("Invalid virtual display", d.error.text())
        self.assertEqual(adbtray.S.get("desktop_size"), before)
        note.assert_not_called()

    def test_empty_virtual_display_warns_while_typing(self):
        d = adbtray.SettingsDialog()
        d.fields["desktop_size"].setText("")
        self.assertIn("Invalid virtual display", d.error.text())

    def test_invalid_saved_size_warns_on_open(self):
        adbtray.S.data["desktop_size"] = ""
        d = adbtray.SettingsDialog()
        self.assertIn("Invalid virtual display", d.error.text())

    def test_unsafe_desktop_flag_gets_a_visible_warning(self):
        d = adbtray.SettingsDialog()
        d.fields["scrcpy_args"].setText("--no-video")
        self.assertIn("--no-video", d.conflict_note.text())
        d.fields["scrcpy_args"].setText("--max-fps 30")
        self.assertEqual(d.conflict_note.text(), "")

    def test_watch_change_offers_a_restart_button(self):
        with mock.patch.object(adbtray.sys, "platform", "linux"), \
                mock.patch.object(adbtray.shutil, "which",
                                  return_value="/bin/systemctl"):
            d = adbtray.SettingsDialog()
            self.assertTrue(d.restart_watch_btn.isHidden())
            spin = d.fields["watch_interval_sec"]
            spin.setValue(spin.value() + 5)
            self.assertFalse(d.restart_watch_btn.isHidden())

    def test_watch_restart_runs_in_a_worker(self):
        threads = []
        done = []

        def fake_run(cmd, **kwargs):
            threads.append(threading.current_thread())
            return mock.Mock(returncode=0)

        with mock.patch.object(adbtray.sys, "platform", "linux"), \
                mock.patch.object(adbtray.shutil, "which",
                                  return_value="/bin/systemctl"), \
                mock.patch.object(adbtray.subprocess, "run",
                                  side_effect=fake_run):
            d = adbtray.SettingsDialog()
            d.watch_restarted.connect(done.append)
            spin = d.fields["watch_interval_sec"]
            spin.setValue(spin.value() + 5)
            d.restart_watch_service()
            self.assertTrue(wait_until(lambda: done))
        self.assertEqual(done, [True])
        self.assertTrue(threads)
        self.assertNotIn(threading.main_thread(), threads)
        self.assertIn("new interval is live", d.restart_note.text())


class RtlAndPairUiTests(unittest.TestCase):
    """2.2/2.3: Arabic mirrors, the QR is crisp, the code field is digits."""

    def setUp(self):
        ensure_qt_app()
        self._lang = adbtray.S.data.get("lang")

    def tearDown(self):
        adbtray.S.data["lang"] = self._lang
        adbtray.apply_layout_direction()

    def test_arabic_mirrors_every_dialog(self):
        from PyQt5.QtCore import Qt
        adbtray.S.data["lang"] = "ar"
        adbtray.apply_layout_direction()
        for d in (adbtray.SettingsDialog(), adbtray.PairDialog(),
                  adbtray.AboutDialog(versions=["adb: 1"])):
            self.assertEqual(d.layoutDirection(), Qt.RightToLeft,
                             type(d).__name__)
        adbtray.S.data["lang"] = "en"
        adbtray.apply_layout_direction()
        for d in (adbtray.SettingsDialog(), adbtray.PairDialog(),
                  adbtray.AboutDialog(versions=["adb: 1"])):
            self.assertEqual(d.layoutDirection(), Qt.LeftToRight)

    def test_arabic_readiness_reads_right_to_left(self):
        # "[ OK ]" is Latin; without a leading RLM Qt laid it out LTR
        items = [(True, "خيارات المطوّر مفعّلة", "Developer options enabled")]
        adbtray.S.data["lang"] = "ar"
        d = adbtray.PairDialog()
        d._stop_scan = True
        d._on_readiness(items)
        self.assertTrue(d.readiness.text().startswith("‏"))
        adbtray.S.data["lang"] = "en"
        d._on_readiness(items)
        self.assertFalse(d.readiness.text().startswith("‏"))

    def test_settings_checkboxes_span_the_form(self):
        # in the field column alone a long label was cut off
        from PyQt5.QtWidgets import QCheckBox, QFormLayout
        d = adbtray.SettingsDialog()
        for key, w in d.fields.items():
            if not isinstance(w, QCheckBox):
                continue
            form = w.parentWidget().layout()
            row, role = form.getWidgetPosition(w)
            self.assertEqual(role, QFormLayout.SpanningRole, key)

    @unittest.skipUnless(importlib.util.find_spec("qrcode"),
                         "qrcode not installed")
    def test_qr_is_crisp_on_an_integer_module_grid(self):
        import qrcode
        from PyQt5.QtGui import QColor
        text = "WIFI:T:ADB;S:awm-123456;P:ABCDEF;;"
        pm = adbtray.make_qr_pixmap(text)
        self.assertIsNotNone(pm)
        qr = qrcode.QRCode(border=4, box_size=1)
        qr.add_data(text)
        qr.make(fit=True)
        n = len(qr.get_matrix())
        self.assertEqual(pm.width(), pm.height())
        self.assertEqual(pm.width() % n, 0)
        scale = pm.width() // n
        self.assertGreaterEqual(scale, 4)       # no blurry sub-pixel modules
        self.assertTrue(240 <= pm.width() <= 320)
        img = pm.toImage()
        row = 4 * scale
        first_black = next(x for x in range(img.width())
                           if img.pixelColor(x, row) == QColor("black"))
        self.assertEqual(first_black, 4 * scale)  # 4-module quiet zone

    def test_qr_is_generated_in_memory(self):
        import inspect
        src = inspect.getsource(adbtray.make_qr_pixmap)
        self.assertIn("BytesIO", src)
        self.assertNotIn("gettempdir", src)

    def test_code_field_only_accepts_six_digits(self):
        from PyQt5.QtGui import QValidator
        d = adbtray.PairDialog()
        v = d.code.validator()
        self.assertIsNotNone(v)
        self.assertEqual(v.validate("12a456", 0)[0], QValidator.Invalid)
        self.assertEqual(v.validate("1234567", 0)[0], QValidator.Invalid)
        self.assertEqual(v.validate("123456", 0)[0], QValidator.Acceptable)


class AboutAndEmptyStateTests(unittest.TestCase):
    """2.4/2.5: About shows the real build; an empty menu leads to pairing."""

    def setUp(self):
        ensure_qt_app()
        self._tray = adbtray._tray_ref
        self._lang = adbtray.S.data.get("lang")
        adbtray.S.data["lang"] = "en"

    def tearDown(self):
        adbtray._tray_ref = self._tray
        adbtray.S.data["lang"] = self._lang

    def test_about_shows_version_kind_and_tools(self):
        d = adbtray.AboutDialog(versions=["adb: 1.0.41", "scrcpy: 3.3.3"])
        self.assertIn(adbtray.__version__, d.summary_label.text())
        self.assertIn("Install kind", d.summary_label.text())
        self.assertIn(adbtray.install_kind(), d.summary_label.text())
        self.assertIn("scrcpy: 3.3.3", d.versions.text())
        self.assertEqual(d.versions.text(), "adb: 1.0.41<br>scrcpy: 3.3.3")
        self.assertTrue(d.update_btn.isEnabled())

    def test_empty_view_offers_an_enabled_add_device(self):
        t = adbtray.Tray()
        t.view = []
        t.rebuild_device_items()
        act = t.empty_add_action
        self.assertTrue(act.isEnabled())
        self.assertIn("Add a device", act.text())
        self.assertEqual(t.header.text(), "No devices yet")

    def test_notifications_have_one_app_name_and_no_mnemonics(self):
        src = _read("tray", "adbtray.py")
        self.assertNotIn("&&", src)
        self.assertIn('"-a", APP_NAME', src)
        self.assertIn('APP_NAME = "ADB Wireless Manager"', src)


class ReleaseAutomationTests(unittest.TestCase):
    """3.3: dependency floors stay, and the release workflow can dry-run."""

    def test_dependabot_keeps_dependency_floors(self):
        cfg = _read(".github", "dependabot.yml")
        self.assertIn("versioning-strategy: increase-if-necessary", cfg)
        pip = cfg[cfg.index("package-ecosystem: pip"):]
        self.assertIn("increase-if-necessary", pip)

    def test_release_workflow_has_a_non_publishing_dry_run(self):
        wf = _read(".github", "workflows", "release.yml")
        self.assertIn("workflow_dispatch:", wf)
        self.assertIn("dry_run:", wf)
        self.assertIn("Upload dry-run binaries", wf)
        attach = wf[wf.index("- name: Attach to release"):]
        self.assertIn("if: github.event_name == 'push'", attach)
        self.assertIn("if: github.event_name == 'workflow_dispatch'",
                      wf[wf.index("- name: Upload dry-run binaries"):])


class WindowsParityTests(unittest.TestCase):
    """3.1/3.2: the Windows CLI drops every link and keeps pauses; the
    installer and uninstaller cover both shortcuts."""

    def test_disconnect_drops_every_link_of_one_phone(self):
        src = _read("scripts", "adbconnect.ps1")
        self.assertIn("function Get-WirelessLinks", src)
        self.assertIn("Get-WirelessLinks $serial $What", src)
        self.assertIn('StartsWith("ADB-${want}-")', src)
        self.assertIn("Get-TargetSerial $d.Serial", src)
        body = src[src.index("function Invoke-Disconnect"):]
        body = body[:body.index("\nfunction ", 10)]
        # the all-device suspend loop is inside the 'all' branch only
        self.assertLess(body.index("if ($What -eq 'all')"),
                        body.index("foreach ($d in (Get-DeviceList))"))

    def test_watch_keeps_paused_phones_off(self):
        src = _read("scripts", "adbconnect.ps1")
        self.assertIn("function Invoke-KeepPausedOff", src)
        keep = src[src.index("function Invoke-KeepPausedOff"):]
        keep = keep[:keep.index("\nfunction ", 10)]
        self.assertIn("Get-Suspended", keep)
        self.assertIn("adb disconnect $t", keep)
        watch = src[src.index("function Invoke-WatchLoop"):]
        watch = watch[:watch.index("\nfunction ", 10)]
        self.assertIn("Invoke-KeepPausedOff", watch)

    def test_installer_creates_start_menu_and_uninstaller_removes_both(self):
        inst = _read("install.ps1")
        self.assertIn(
            "$programs = [Environment]::GetFolderPath('Programs')", inst)
        self.assertIn("ADB Wireless Manager.lnk", inst)
        self.assertIn("ADB Wireless Tray.lnk", inst)
        un = _read("uninstall.ps1")
        self.assertIn("ADB Wireless Manager.lnk", un)
        self.assertIn("ADB Wireless Tray.lnk", un)
        self.assertIn(r"adbtray\.py", un)
        self.assertIn("Stop-Process", un)

    def test_ci_and_run_tests_parse_the_new_installer(self):
        ci = _read(".github", "workflows", "ci.yml")
        self.assertIn("uninstall.ps1", ci)
        runner = _read("tests", "run_tests.sh")
        self.assertIn("install.ps1 uninstall.ps1", runner)


def _shq(value):
    import shlex
    return shlex.quote(value)


if __name__ == "__main__":
    unittest.main(verbosity=2)
