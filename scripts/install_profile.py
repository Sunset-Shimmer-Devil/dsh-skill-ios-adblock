#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Install / remove the generated iOS profile on a connected iPhone.

Requires pymobiledevice3 (https://github.com/doronz88/pymobiledevice3) somewhere:
    pip install --only-binary :all: pymobiledevice3

Point the skill at that interpreter with --pymobiledevice3-python or the
PYMOBILEDEVICE3_PYTHON environment variable. If pymobiledevice3 is unavailable,
fall back to the QR-code / Safari install path (see state/qr.png / install_card.png).

The iPhone can be connected by USB **or** by Wi-Fi sync (Network); both show up
through usbmuxd. Without `--keybag` (device supervised) iOS asks the user to
approve the profile on the phone — that confirmation is expected.

Examples
    python3 install_profile.py --root ~/Library/Application\\ Support/ios-adblock
    python3 install_profile.py --list
    python3 install_profile.py --remove local.ios-adblock.dns.profile
"""
import argparse
import json
import os
import subprocess
import sys
import time

ROOT = os.environ.get("ADBLOCK_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_config(root):
    try:
        with open(os.path.join(root, "config.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def find_pymobiledevice3_python(args, cfg):
    for candidate in (args.pymobiledevice3_python,
                      os.environ.get("PYMOBILEDEVICE3_PYTHON"),
                      cfg.get("pymobiledevice3_python")):
        if candidate:
            return os.path.expanduser(candidate)
    return sys.executable


def pymob(py, cmd, timeout=180):
    return subprocess.run([py, "-m", "pymobiledevice3"] + cmd,
                          capture_output=True, text=True, timeout=timeout)


def parse_json_stdout(out):
    for marker in ("[", "{"):
        i = out.find(marker)
        if i >= 0:
            try:
                return json.loads(out[i:])
            except Exception:
                continue
    return None


def devices(py):
    r = pymob(py, ["usbmux", "list"], timeout=90)
    data = parse_json_stdout(r.stdout) or []
    if isinstance(data, dict):
        data = [data]
    return [d for d in data if isinstance(d, dict)
            and d.get("DeviceClass") in ("iPhone", "iPad", "iPod")]


def profiles(py, udid):
    r = pymob(py, ["profile", "list", "--udid", udid], timeout=120)
    data = parse_json_stdout(r.stdout) or {}
    return data


def print_devices(devs):
    if not devs:
        print("no iPhone/iPad detected over usbmuxd.")
        print("tip: unlock the iPhone, enable 'Sync over Wi-Fi' in Finder, or connect it by USB.")
        return
    for d in devs:
        print("  - %s | %s | iOS %s | %s | %s" % (
            d.get("DeviceName"), d.get("ProductType"), d.get("ProductVersion"),
            d.get("ConnectionType"), d.get("UniqueDeviceID")))


def main():
    ap = argparse.ArgumentParser(description="Install/remove the iOS DNS profile")
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--profile", default=None, help="profile file (default: <root>/profiles/current.mobileconfig)")
    ap.add_argument("--udid", default=None)
    ap.add_argument("--wait", type=int, default=300, help="seconds to wait for a device")
    ap.add_argument("--pymobiledevice3-python", default=None)
    ap.add_argument("--old-id", action="append", default=[], help="extra profile identifiers to remove first")
    ap.add_argument("--list", action="store_true", help="list connected devices only")
    ap.add_argument("--remove", default=None, help="remove a profile identifier instead of installing")
    ap.add_argument("--yes", action="store_true")
    args = ap.parse_args()

    root = os.path.abspath(os.path.expanduser(args.root))
    cfg = load_config(root)
    py = find_pymobiledevice3_python(args, cfg)

    if args.list:
        print_devices(devices(py))
        return 0

    if args.remove:
        deadline = time.time() + args.wait
        while True:
            devs = devices(py)
            if devs:
                break
            if time.time() > deadline:
                print("device not found")
                return 2
            time.sleep(5)
        udid = args.udid or devs[0].get("UniqueDeviceID")
        r = pymob(["profile", "remove", "--udid", udid, args.remove])
        print("remove rc=%s" % r.returncode)
        print((r.stdout or r.stderr or "")[-500:])
        return 0 if r.returncode == 0 else 1

    profile = os.path.expanduser(args.profile or os.path.join(root, "profiles", "current.mobileconfig"))
    if not os.path.exists(profile):
        print("error: profile not found: %s (run make_profile.py / bootstrap.py first)" % profile)
        return 2

    deadline = time.time() + args.wait
    dev = None
    while True:
        devs = devices(py)
        if devs:
            if args.udid:
                dev = next((d for d in devs if d.get("UniqueDeviceID") == args.udid), None)
            else:
                dev = devs[0]
            if dev:
                break
        if time.time() > deadline:
            print("no device found within %ss." % args.wait)
            print_devices(devs)
            return 2
        time.sleep(6)

    udid = dev["UniqueDeviceID"]
    print("device: %s | %s | iOS %s | %s" % (
        dev.get("DeviceName"), dev.get("ProductType"), dev.get("ProductVersion"),
        dev.get("ConnectionType")))

    # remove stale versions of our own profile first (identifier prefix match)
    try:
        data = profiles(py, udid)
        manifest = data.get("ProfileManifest") or {}
        prefixes = [p for p in [cfg.get("profile_id"), "local.ios-adblock"] if p]
        existing = [k for k in manifest if any(str(k).startswith(p) for p in prefixes)]
        existing += [x for x in args.old_id]
        for name in dict.fromkeys(existing):
            r = pymob(["profile", "remove", "--udid", udid, str(name)])
            print("removed old profile %r rc=%s" % (name, r.returncode))
    except Exception as e:
        print("warn: could not inspect/remove old profiles: %r" % (e,))

    r = pymob(["profile", "install", "--udid", udid, profile], timeout=300)
    print("install rc=%s" % r.returncode)
    out = (r.stdout or "") + (r.stderr or "")
    print(out[-800:])
    print("\nIf the iPhone showed an 'Install Profile' prompt, tap Allow; the profile appears")
    print("under Settings > General > VPN & Device Management once approved.")

    time.sleep(3)
    try:
        data = profiles(py, udid)
        ids = list(data.get("OrderedIdentifiers") or [])
        print("installed profiles: %d" % len(ids))
        if any("ios-adblock" in str(x) for x in ids):
            print("✅ our profile is installed")
            return 0
        print("profile not visible yet (approval pending on the iPhone?)")
        return 3
    except Exception as e:
        print("verify failed: %r" % (e,))
        return 4


if __name__ == "__main__":
    sys.exit(main())
