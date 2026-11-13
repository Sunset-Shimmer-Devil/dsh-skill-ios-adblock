#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One-command health report for the iOS ad-block DNS setup.

    python3 status.py --root ~/Library/Application\\ Support/ios-adblock

Prints: service state, DoH endpoint, profile/QR paths, live DoH tests
(blocked ad domain + normal domain), AdGuard stats and iPhone presence
(when pymobiledevice3 is available).
"""
import argparse
import base64
import json
import os
import socket
import struct
import subprocess
import sys
import time
import urllib.request

ROOT = os.environ.get("ADBLOCK_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def http_get(url, timeout=10):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def make_query(name, qtype=1):
    q = struct.pack(">HHHHHH", 1, 0x0100, 1, 0, 0, 0)
    for p in name.split("."):
        q += bytes([len(p)]) + p.encode()
    return q + b"\x00" + struct.pack(">HH", qtype, 1)


def parse_ips(data):
    if len(data) < 12:
        return []
    an = struct.unpack(">H", data[6:8])[0]
    i = 12

    def skip(i):
        while i < len(data):
            l = data[i]
            if l == 0:
                return i + 1
            if l & 0xC0:
                return i + 2
            i += 1 + l
        return i

    i = skip(i) + 4
    out = []
    for _ in range(an):
        i = skip(i)
        if i + 10 > len(data):
            break
        rtype, _, _, rdlen = struct.unpack(">HHIH", data[i:i + 10])
        i += 10
        rd = data[i:i + rdlen]
        i += rdlen
        if rtype == 1 and rdlen == 4:
            out.append(socket.inet_ntoa(rd))
        elif rtype == 28 and rdlen == 16:
            out.append(socket.inet_ntop(socket.AF_INET6, rd))
    return out


def doh_test(doh_url, name):
    t = time.time()
    data = http_get(doh_url + "?dns=" + base64.urlsafe_b64encode(make_query(name)).decode().rstrip("="))
    return parse_ips(data), int((time.time() - t) * 1000)


def launchd_state(label):
    r = subprocess.run(["launchctl", "print", "gui/%d/%s" % (os.getuid(), label)],
                       capture_output=True, text=True)
    for line in (r.stdout or "").splitlines():
        if "state = " in line:
            return line.strip()
    return "not loaded"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--lang", default="zh", choices=["zh", "en"])
    args = ap.parse_args()
    root = os.path.abspath(os.path.expanduser(args.root))
    cfg = load(os.path.join(root, "config.json"), {})
    state = os.path.join(root, "state")
    zh = args.lang == "zh"

    def line(label, value):
        print(" %-18s %s" % (label + ":", value))

    print("=" * 64)
    print(" iOS ad-block DNS · " + ("status" if zh else "status"))
    print("=" * 64)
    line("root", root)
    mode = cfg.get("mode", "selfhost")
    line("mode", mode)

    meta = load(os.path.join(state, "profile.json"), {})
    if meta:
        line("profile url", meta.get("profile_url") or "(file only)")
        line("profile file", meta.get("profile_path"))
        if meta.get("qr_path"):
            line("qr / card", "%s | %s" % (meta.get("qr_path"),
                                           os.path.join(state, "install_card.png")))

    sup = load(os.path.join(state, "supervisor.json"), {})
    if mode == "selfhost":
        label = cfg.get("launchagent_label")
        if label:
            line("launchd", launchd_state(label))
        tunnel = sup.get("tunnel_url")
        if not tunnel:
            try:
                with open(os.path.join(state, "tunnel_url.txt")) as f:
                    tunnel = f.read().strip() or None
            except OSError:
                tunnel = None
        if sup or tunnel:
            line("tunnel", tunnel or "(pending)")
            sup = sup or {}
            line("health", "local=%s public=%s" % (sup.get("doh_healthy"), sup.get("public_tunnel_ok")))
        ports = cfg.get("ports") or {}
        bridge = ports.get("bridge")
        if bridge:
            try:
                s = json.loads(http_get("http://127.0.0.1:%d/api/stats" % int(bridge), timeout=3))
                line("queries", "total=%s blocked=%s" % (s.get("total"), s.get("blocked")))
                for rec in (s.get("recent") or [])[:3]:
                    if rec.get("domain"):
                        line("  recent", "%s %s %s" % (rec.get("ts", "")[11:19], rec.get("domain"),
                                                       "BLOCKED" if rec.get("blocked") else "pass"))
            except Exception:
                pass

    # live DoH tests
    doh_url = (meta.get("doh_url") if meta else None) or cfg.get("doh_url")
    if doh_url:
        print("-" * 64)
        print("DoH tests: %s" % doh_url)
        for name in cfg.get("test_domains", ["gdt.qq.com", "www.baidu.com"]):
            try:
                ips, ms = doh_test(doh_url, name)
                blocked = bool(ips) and ips[0] in ("0.0.0.0", "::")
                line("  " + name, "%s  %s (%dms)" % (",".join(ips)[:32] or "-",
                                                     "BLOCKED ✅" if blocked else "pass", ms))
            except Exception as e:
                line("  " + name, "request failed: %r" % (e,))

    # iPhone presence
    print("-" * 64)
    py = os.environ.get("PYMOBILEDEVICE3_PYTHON") or cfg.get("pymobiledevice3_python") or sys.executable
    try:
        r = subprocess.run([py, "-m", "pymobiledevice3", "usbmux", "list"],
                           capture_output=True, text=True, timeout=60)
        out = r.stdout
        i = out.find("[")
        devs = json.loads(out[i:]) if i >= 0 else []
    except Exception:
        devs = None
    if devs is None:
        line("iphone", "pymobiledevice3 not available (install it to enable wireless push)")
    elif not devs:
        line("iphone", "not connected (unlock it / same Wi-Fi, or plug in the cable)")
    else:
        for d in devs:
            line("iphone", "%s | %s | iOS %s | %s" % (d.get("DeviceName"), d.get("ProductType"),
                                                      d.get("ProductVersion"), d.get("ConnectionType")))
    print("=" * 64)
    return 0


if __name__ == "__main__":
    sys.exit(main())
