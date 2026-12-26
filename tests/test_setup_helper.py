"""Exercise only a disposable copy of the menu with a synthetic command runner.

No real adb binary, path search, USB connection or Android device is involved.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "一键开启VIVO无障碍永久自愈.bat"
FIXTURE = r'''
from pathlib import Path
import os, sys

args = sys.argv[1:]
case = os.environ["SCENARIO"]
with Path("actions.txt").open("a", encoding="utf-8") as output:
    output.write(" ".join(args) + "\n")
if args == ["devices"]:
    print("List of devices attached")
    if case != "none":
        print("test-device-54\t" + ("unauthorized" if case == "unauthorized" else "device"))
    if case == "multiple":
        print("test-device-55\tdevice")
    print()
    sys.exit(0)
if args[:2] != ["-s", "test-device-54"]:
    sys.exit(23)
args = args[2:]
if args[:2] == ["install", "-r"]:
    sys.exit(2 if case == "install_failed" else 0)
if args[:3] == ["shell", "getprop", "ro.product.model"]:
    print("FictionalDevice")
elif args[:3] == ["shell", "getprop", "ro.build.version.sdk"]:
    print("28" if case == "legacy" else "35")
elif args[:3] == ["shell", "pm", "path"]:
    if case != "missing_app":
        print("package:/testing/example.apk")
elif args[:3] == ["shell", "pm", "grant"]:
    if args[-1].endswith("WRITE_SECURE_SETTINGS") and case == "denied":
        sys.exit(1)
    if args[-1].endswith("RECORD_AUDIO") and case == "partial":
        sys.exit(1)
elif args[:3] == ["shell", "dumpsys", "package"]:
    print("  android.permission.WRITE_SECURE_SETTINGS: granted=" + ("false" if case == "ignored" else "true"))
'''


@unittest.skipUnless(sys.platform == "win32", "Windows setup menu")
class SetupMenuTest(unittest.TestCase):
    def run_menu(self, scenario, choice="A"):
        body = SOURCE.read_text(encoding="utf-8")
        # Remove the whole discovery block. Every invocation now targets the
        # current Python interpreter and our own fixture, even if a real SDK exists.
        marker = body.index('set "VT_ADB=')
        rest = body[body.index('set "VT_APK='):]
        body = body[:marker] + rest.replace('"%VT_ADB%"', '"%VT_TEST_PYTHON%" -I stub.py')
        self.assertNotIn("adb.exe", "\n".join(line for line in body.lower().splitlines()
                                               if not line.strip().startswith("echo ")))
        self.assertNotIn("%VT_ADB%", body)
        with tempfile.TemporaryDirectory(prefix="vt menu ") as tmp:
            wd = Path(tmp)
            (wd / "stub.py").write_text(FIXTURE, encoding="utf-8")
            (wd / "menu.cmd").write_text(body, encoding="utf-8", newline="\r\n")
            if scenario != "missing_apk":
                (wd / "VoiceType-Android.apk").touch()
            if scenario in ("install", "release"):
                (wd / "dist" / "新版").mkdir(parents=True)
                (wd / "dist" / "新版" / "VoiceType-Android.apk").touch()
            if scenario == "release":
                (wd / "release").mkdir()
                (wd / "release" / "VoiceType-Android.apk").touch()
            system = Path(os.environ["SystemRoot"]) / "System32"
            env = dict(os.environ, VT_TEST_PYTHON=sys.executable, SCENARIO=scenario, PATH=str(system))
            result = subprocess.run([str(system / "cmd.exe"), "/d", "/c", "menu.cmd"],
                                    cwd=wd, env=env, input=(choice + "\r\n").encode(),
                                    capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
            log = (wd / "actions.txt").read_text(encoding="utf-8").splitlines()
            self.assertEqual(log[0], "devices")
            self.assertTrue(all(line.startswith("-s test-device-54 ") for line in log[1:]), log)
            return result.returncode, "\n".join(log), (result.stdout + result.stderr).decode("utf-8", "replace")

    def test_block_ambiguous_offline_or_unauthorized_devices(self):
        for scenario in ("multiple", "none", "unauthorized"):
            with self.subTest(scenario=scenario):
                code, log, output = self.run_menu(scenario)
                self.assertNotEqual(0, code, output)
                self.assertEqual("devices", log)

    def test_cancel_before_changes(self):
        code, log, output = self.run_menu("cancel", "Q")
        self.assertEqual(0, code, output)
        self.assertNotIn(" install ", log)
        self.assertNotIn(" pm ", log)

    def test_failed_install_or_missing_package_stops_before_grants(self):
        for scenario in ("install_failed", "missing_apk", "missing_app"):
            with self.subTest(scenario=scenario):
                code, log, output = self.run_menu(scenario, "I")
                self.assertNotEqual(0, code, output)
                self.assertNotIn(" pm grant ", log)
                self.assertEqual(scenario != "missing_apk", " install -r " in log, output)

    def test_rejected_or_ineffective_grant_does_not_report_success(self):
        for scenario in ("denied", "ignored"):
            with self.subTest(scenario=scenario):
                code, log, output = self.run_menu(scenario)
                self.assertNotEqual(0, code, output)
                self.assertIn("WRITE_SECURE_SETTINGS", log)
                self.assertNotIn("RECORD_AUDIO", log)
                self.assertNotIn(" am start", log)

    def test_install_prefers_release_over_older_workspace_copies(self):
        code, log, output = self.run_menu("release", "I")
        self.assertEqual(0, code, output)
        installs = [line for line in log.splitlines() if " install -r " in line]
        self.assertEqual(1, len(installs))
        self.assertTrue(installs[0].endswith(r"\release\VoiceType-Android.apk"), log)

    def test_install_uses_legacy_build_directory_and_explicit_serial(self):
        code, log, output = self.run_menu("install", "I")
        self.assertEqual(0, code, output)
        self.assertIn(" install -r ", log)
        self.assertIn(r"dist\新版\VoiceType-Android.apk", log)
        self.assertIn("POST_NOTIFICATIONS", log)
        self.assertIn(" am start -W ", log)
        self.assertNotIn("settings put", log)

    def test_authorize_existing_without_reinstall_or_newer_permission(self):
        code, log, output = self.run_menu("legacy")
        self.assertEqual(0, code, output)
        self.assertNotIn(" install ", log)
        self.assertNotIn("POST_NOTIFICATIONS", log)
        self.assertIn(" am start -W ", log)

    def test_partial_failure_is_reported(self):
        code, log, output = self.run_menu("partial")
        self.assertNotEqual(0, code, output)
        self.assertIn(" am start -W ", log)
        self.assertIn("部分设置", output)
