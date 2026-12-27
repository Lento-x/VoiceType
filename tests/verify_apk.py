"""Verify Gradle's merged services, backup rules and packaged DEX for the selected build."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
from pathlib import Path
import re
import subprocess
from xml.etree import ElementTree as ET
from zipfile import ZipFile

BUILD = Path(__file__).resolve().parents[1] / "android" / "app" / "build"
ANDROID = "{http://schemas.android.com/apk/res/android}"
PACKAGE = "com.voicetype.android"


def expected_version() -> tuple[str, str]:
    build_script = (BUILD.parent / "build.gradle.kts").read_text(encoding="utf-8")
    code = re.search(r"^\s*versionCode\s*=\s*(\d+)\s*$", build_script, re.M)
    name = re.search(r'^\s*versionName\s*=\s*"(\d+\.\d+\.\d+)"\s*$', build_script, re.M)
    if not code or not name:
        raise SystemExit("Missing Android version name or code")
    return code.group(1), name.group(1)


def check_manifest(variant: str) -> None:
    manifest_dir = BUILD / "intermediates/packaged_manifests" / variant
    manifests = list(manifest_dir.glob("*/AndroidManifest.xml"))
    if len(manifests) != 1:
        raise SystemExit(f"Missing or ambiguous {variant} manifest. Assemble the selected variant first.")
    root = ET.parse(manifests[0]).getroot()
    name = ANDROID + "name"
    app = root.find("application")
    if root.get("package") != PACKAGE or app is None:
        raise SystemExit("Unexpected package")
    if (root.get(ANDROID + "versionCode"), root.get(ANDROID + "versionName")) != expected_version():
        raise SystemExit("Merged version differs from the project version")
    if variant == "local" and app.get(ANDROID + "debuggable", "false") != "false":
        raise SystemExit("Local installation must not be debuggable")
    if app.get(ANDROID + "networkSecurityConfig") or app.get(ANDROID + "usesCleartextTraffic") == "true":
        raise SystemExit("Unexpected network configuration in installable package")
    permissions = {p.get(name) for p in root.findall("uses-permission")}
    for required in ("RECORD_AUDIO", "FOREGROUND_SERVICE", "FOREGROUND_SERVICE_SPECIAL_USE",
                     "FOREGROUND_SERVICE_MICROPHONE", "WRITE_SECURE_SETTINGS", "SYSTEM_ALERT_WINDOW",
                     "RECEIVE_BOOT_COMPLETED", "POST_NOTIFICATIONS", "REQUEST_IGNORE_BATTERY_OPTIMIZATIONS"):
        if "android.permission." + required not in permissions:
            raise SystemExit(f"Missing required permission {required}")

    services = {s.get(name): s for s in app.findall("service")}
    required_services = {
        "VoiceTypeAccessibilityService": ("BIND_ACCESSIBILITY_SERVICE", {"specialUse"}),
        "VoiceRecordingService": (None, {"specialUse", "microphone"}),
        "VoiceTypeNotificationKeepAliveService": ("BIND_NOTIFICATION_LISTENER_SERVICE", set()),
    }
    for service, (permission, flags) in required_services.items():
        element = services.get(f"{PACKAGE}.service.{service}")
        if element is None or element.get(ANDROID + "stopWithTask") != "false":
            raise SystemExit(f"Missing or task-bound service {service}")
        if permission and element.get(ANDROID + "permission") != "android.permission." + permission:
            raise SystemExit(f"Unexpected binding permission for {service}")
        if not permission and element.get(ANDROID + "exported") != "false":
            raise SystemExit("Recording service must be private")
        if not flags.issubset(element.get(ANDROID + "foregroundServiceType", "").split("|")):
            raise SystemExit(f"Missing foreground service type for {service}")
    if not any(r.get(name) == f"{PACKAGE}.service.BootCompletedReceiver" and
               any(a.get(name) == "android.intent.action.BOOT_COMPLETED" for a in r.findall("intent-filter/action"))
               for r in app.findall("receiver")):
        raise SystemExit("Boot receiver missing")
    xml = BUILD.parent / "src/main/res/xml"
    a11y = ET.parse(xml / "accessibility_service_config.xml").getroot()
    for key in ("isAccessibilityTool", "canRetrieveWindowContent"):
        if a11y.get(ANDROID + key) != "true":
            raise SystemExit(f"Missing accessibility flag {key}")
    for field, file, selector in (("fullBackupContent", "backup_rules", "exclude"),
                                  ("dataExtractionRules", "data_extraction_rules", "cloud-backup/exclude")):
        if app.get(ANDROID + field) != "@xml/" + file:
            raise SystemExit(f"Missing backup rules {file}")
        excluded = {(x.get("domain"), x.get("path")) for x in ET.parse(xml / (file + ".xml")).findall(selector)}
        if not {("file", "last_crash.txt"), ("file", "transcript_history.json"),
                ("sharedpref", "voicetype_prefs.xml")}.issubset(excluded):
            raise SystemExit(f"Missing sensitive data exclusions in {file}")


def check_packaged_xml(apk: Path, variant: str, aapt: Path) -> None:
    """Check the installed resources, even when the APK optimizer renames XML files."""
    def dump(*args):
        # Keep the APK argument relative. Windows aapt can misread non-ASCII directories.
        return subprocess.check_output([str(aapt.resolve()), "dump", *args], cwd=apk.resolve().parent,
                                       timeout=60).decode("utf-8", "replace")

    code, version = expected_version()
    badging = dump("badging", apk.name)
    if f"name='{PACKAGE}' versionCode='{code}' versionName='{version}'" not in badging.splitlines()[0]:
        raise SystemExit("Packaged APK version differs from the project version")
    print(f"Android version {version} (code {code})")
    manifest = dump("xmltree", apk.name, "AndroidManifest.xml")
    if (f'package="{PACKAGE}"' not in manifest or "networkSecurityConfig" in manifest
            or "usesCleartextTraffic" in manifest or "android.permission.BIND_ACCESSIBILITY_SERVICE" not in manifest):
        raise SystemExit("Unexpected package, network or accessibility declaration in installed manifest")
    if variant == "local" and "android:debuggable" in manifest:
        raise SystemExit("Unexpected debug attribute on local APK")
    for name in ("VoiceTypeAccessibilityService", "VoiceTypeNotificationKeepAliveService", "VoiceRecordingService"):
        service = next((s for s in manifest.split("E: service (")[1:] if f".service.{name}\"" in s.split("E: ", 1)[0]), "")
        if not re.search(r"android:stopWithTask\(.*?\)=\(type 0x12\)0x0\b", service.split("E: ", 1)[0]):
            raise SystemExit(f"Packaged service missing or bound to task: {name}")
    resources = dump("--values", "resources", apk.name)
    if any(marker in resources for marker in ("vt_test_loopback", "vt_local_mock")):
        raise SystemExit("Temporary test configuration in installed resources")

    def xml(resource, attribute):
        match = re.search(r"resource (0x[0-9a-f]+) " + re.escape(PACKAGE + ":xml/" + resource) +
                          r":[^\r\n]+\s+\(string(?:8|16)\) \"(res/[^\" ]+\.xml)\"", resources)
        if not match or not re.search(r"android:" + attribute + r"\([^)]*\)=@" + match[1], manifest):
            raise SystemExit(f"APK is missing the resource reference for {resource}")
        return dump("xmltree", apk.name, match[2])

    accessibility = xml("accessibility_service_config", "resource")
    for flag in ("isAccessibilityTool", "canRetrieveWindowContent", "canPerformGestures"):
        if not re.search(r"android:" + flag + r"\([^)]*\)=\(type 0x12\)0xffffffff", accessibility):
            raise SystemExit(f"Required accessibility attribute not enabled in APK: {flag}")
    for name, field in (("backup_rules", "fullBackupContent"), ("data_extraction_rules", "dataExtractionRules")):
        rules = xml(name, field).split("E: device-transfer", 1)[0]
        for path in ("voicetype_prefs.xml", "transcript_history.json", "last_crash.txt"):
            if not any(f'path="{path}"' in item.split("E: ", 1)[0] for item in rules.split("E: exclude")[1:]):
                raise SystemExit(f"Missing packaged backup exclusion for {path}")
    print("Packaged XML verified: services, accessibility, network and cloud backup")


def verify(apk: Path, variant: str = "debug") -> None:
    check_manifest(variant)
    # Non-debuggable variants merge all inputs into one DEX set. Debug packages
    # contain separate project, library and synthetic outputs.
    location = BUILD / "intermediates/dex" / variant
    merged = list(location.glob(f"mergeDex{variant.capitalize()}/**/*.dex"))
    if merged:
        dex_files = merged
        project_files = [p.read_bytes() for p in merged]
    else:
        dex_files = list(location.glob(f"merge*Dex{variant.capitalize()}/**/*.dex"))
        dex_files += list((BUILD / "intermediates/global_synthetics_dex" / variant).glob("**/*.dex"))
        project_files = [p.read_bytes() for p in dex_files if f"mergeProjectDex{variant.capitalize()}" in p.parts]
    expected = Counter(sha256(file.read_bytes()).digest() for file in dex_files)
    with ZipFile(apk) as z:
        names = [name for name in z.namelist() if re.fullmatch(r"classes\d*\.dex", name)]
        included = Counter(sha256(z.read(name)).digest() for name in names)
        if not expected or not project_files:
            raise SystemExit(f"No merged project DEX found. Assemble {variant} first.")
        if expected != included:
            raise SystemExit(f"{(expected-included).total()} dex missing, {(included-expected).total()} unexpected. "
                             f"Run :app:assemble{variant.capitalize()} --rerun-tasks --no-build-cache and verify again.")
        for marker in ("HomeScreenKt", "DetailRow", "VoiceTypeAccessibilityService", "VoiceTypeEngine", "VoiceTypeDrafts",
                       "VoiceRecordingService", "VoiceTypeNotificationKeepAliveService", "AccessibilityAutoHealer",
                       "setEditingApiKey", "inferInput", "ModelCatalog", "ModelDiscovery",
                       "CustomProvider", "CompatibleTranscriber", "ModelPickerKt", "RecordingLibrary",
                       "RecordingPanelKt", "RecordedPcm", "AudioSegmentsKt", "CompletedRecordingDialog"):
            if not any(marker.encode() in dex for dex in project_files):
                raise SystemExit(f"Missing application class {marker}")
        if any(marker in dex for dex in project_files for marker in (b"SIMULATION-NO-KEY", b"127.0.0.1:39090")):
            raise SystemExit("Unexpected emulator test data in application code")
        for name in z.namelist():
            if name.endswith((".env", "config.yaml", ".wav", ".key", "vt_local_mock.xml", "vt_test_loopback.pem")):
                raise SystemExit(f"Unexpected private or test asset {name}")
        print(f"{apk.name}: {variant} manifest, backup rules, {len(names)} dex, SHA-256 {sha256(apk.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path, nargs="?")
    parser.add_argument("--variant", choices=("debug", "local"), default="debug")
    parser.add_argument("--aapt", type=Path, help="Also check the APK's compiled manifest and XML using SDK aapt")
    args = parser.parse_args()
    apk = args.apk or BUILD / f"outputs/apk/{args.variant}/app-{args.variant}.apk"
    verify(apk, args.variant)
    if args.aapt:
        check_packaged_xml(apk, args.variant, args.aapt)
