#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One-command installer for the self-hosted iOS ad-block DNS service.

What it does (selfhost mode)
  1. creates the install root (default: ~/Library/Application Support/ios-adblock)
  2. copies the runtime scripts into <root>/scripts (self-contained install)
  3. downloads AdGuard Home (pinned version) and cloudflared, or accepts local copies
  4. writes <root>/config.json + <root>/adguard/AdGuardHome.yaml
  5. starts the supervisor through a LaunchAgent (or in the background with --no-launchd)
  6. waits for the Cloudflare quick tunnel, then generates the iOS profile + QR code
  7. adds the ad filter lists through the AdGuard Home API and verifies that a
     known ad domain resolves to 0.0.0.0

public mode only generates a profile that points at a public ad-blocking DoH
resolver (no local service, no LaunchAgent).

Examples
    # self-hosted filtering (Mac stays on)
    python3 scripts/bootstrap.py

    # phone-only filtering with a public DoH resolver
    python3 scripts/bootstrap.py --mode public --public-doh https://dns.adguard-dns.com/dns-query

    # custom install root / ports
    python3 scripts/bootstrap.py --root /tmp/ios-adblock --ports 15353,13000,18053
"""

import argparse
import json
import os
import platform
import shutil
import socket
import stat
import struct
import subprocess
import sys
import time
import urllib.request
import zipfile

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ROOT = os.path.join(os.path.expanduser("~"), "Library", "Application Support", "ios-adblock")
DEFAULT_PORTS = "5353,3000,8053"
PINNED_ADGUARD = "v0.107.80"

ADGUARD_YAML = """http:
  address: 127.0.0.1:{adguard_web}
  session_ttl: 720h
users: []
auth_attempts: 5
block_auth_min: 15
language: ""
theme: auto
dns:
  bind_hosts:
    - 127.0.0.1
  port: {adguard_dns}
  upstream_dns:
{upstreams}
  bootstrap_dns:
{upstreams}
  fallback_dns: []
  upstream_mode: load_balance
  cache_size: 4194304
  cache_ttl_min: 60
  cache_ttl_max: 3600
  cache_optimistic: false
  resolve_clients: true
filtering:
  enabled: true
filters: []
user_rules: []
querylog:
  enabled: true
  interval: 24h
  size_memory: 1000
  file_enabled: true
statistics:
  enabled: true
  interval: 24h
schema_version: 34
"""

LAUNCHAGENT_TMPL = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{label}</string>
    <key>ProgramArguments</key>
    <array>
        <string>{python}</string>
        <string>{supervisor}</string>
    </array>
    <key>WorkingDirectory</key>
    <string>{root}</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>ThrottleInterval</key>
    <integer>10</integer>
    <key>ProcessType</key>
    <string>Background</string>
    <key>StandardOutPath</key>
    <string>{out_log}</string>
    <key>StandardErrorPath</key>
    <string>{err_log}</string>
</dict>
</plist>
"""

FILTERS = [
    {"name": "anti-AD", "url": "https://anti-ad.net/easylist.txt"},
    {"name": "AdGuard DNS filter", "url": "https://adguardteam.github.io/HostlistsRegistry/assets/filter_1.txt"},
]

USER_RULES = [
    "! --- ios-adblock: ad SDK domains (splash ads) ---",
    "||pangolin-sdk-toutiao.com^",
    "||pangolin-sdk-toutiao-b.com^",
    "||pglstatp-toutiao.com^",
    "||gdt.qq.com^",
    "||gdtimg.com^",
    "||adsmind.gdt.qq.com^",
    "||kuaishouzt.com^",
    "||adkwai.com^",
    "||open.e.kuaishou.com^",
    "||open.e.kuaishou.cn^",
    "||dsp-x.jd.com^",
    "||pos.baidu.com^",
    "||cpro.baidu.com^",
    "||cbjs.baidu.com^",
    "||cpro.baidustatic.com^",
    "||tanx.com^",
    "||alimama.com^",
    "||umeng.com^",
    "||umengcloud.com^",
    "||cnzz.com^",
    "||admaster.com.cn^",
    "||miaozhen.com^",
    "||dc.sigmob.cn^",
    "||anythinktech.com^",
    "||adx-data.yfanads.com^",
    "||sigmob.com^",
    "||applovin.com^",
    "||ads.unity3d.com^",
    "||splash.unity3d.com^",
    "||doubleclick.net^",
    "||googlesyndication.com^",
    "||googleadservices.com^",
]

RUNTIME_SCRIPTS = [
    "doh_bridge.py", "make_profile.py", "make_card.py", "supervisor.py",
    "install_profile.py", "status.py",
]


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def log(msg):
    print("[bootstrap] %s" % msg, flush=True)


def run(cmd, cwd=None):
    log("$ " + " ".join(cmd))
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)


def free_port(preferred):
    for port in range(preferred, preferred + 100):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", port))
            return port
        except OSError:
            continue
        finally:
            s.close()
    return preferred


def parse_ports(spec):
    parts = [p.strip() for p in spec.split(",") if p.strip()]
    if len(parts) != 3:
        raise SystemExit("--ports must be 'dns,web,bridge', e.g. 5353,3000,8053")
    return [int(x) for x in parts]


def arch_name():
    machine = platform.machine().lower()
    return "arm64" if machine in ("arm64", "aarch64") else "amd64"


def http_json(url, payload=None, method="GET", timeout=30):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", "ignore")


def http_ok(url, timeout=3):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def dns_lookup(port, name, timeout=3):
    q = struct.pack(">HHHHHH", 1, 0x0100, 1, 0, 0, 0)
    for p in name.split("."):
        q += bytes([len(p)]) + p.encode()
    q += b"\x00" + struct.pack(">HH", 1, 1)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        s.sendto(q, ("127.0.0.1", port))
        resp = s.recvfrom(65535)[0]
    finally:
        s.close()
    if len(resp) < 12:
        return []
    an = struct.unpack(">H", resp[6:8])[0]
    i = 12

    def skip(i):
        while i < len(resp):
            l = resp[i]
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
        if i + 10 > len(resp):
            break
        rtype, _, _, rdlen = struct.unpack(">HHIH", resp[i:i + 10])
        i += 10
        rd = resp[i:i + rdlen]
        i += rdlen
        if rtype == 1 and rdlen == 4:
            out.append(socket.inet_ntoa(rd))
    return out


# --------------------------------------------------------------------------
# downloads
# --------------------------------------------------------------------------

def download(url, dest):
    log("downloading %s" % url)
    tmp = dest + ".part"
    urllib.request.urlretrieve(url, tmp)
    os.replace(tmp, dest)


def install_adguard(root, version, explicit_bin, skip_download=False):
    bin_dir = os.path.join(root, "bin")
    target = os.path.join(bin_dir, "AdGuardHome")
    if explicit_bin:
        shutil.copy2(os.path.expanduser(explicit_bin), target)
        os.chmod(target, 0o755)
        return target
    if os.path.exists(target):
        log("AdGuardHome already present: %s" % target)
        return target
    if skip_download:
        raise SystemExit("AdGuardHome binary missing and --skip-download was given")
    arch = arch_name()
    url = "https://github.com/AdguardTeam/AdGuardHome/releases/download/%s/AdGuardHome_darwin_%s.zip" % (version, arch)
    zip_path = os.path.join(root, "adguard-home.zip")
    download(url, zip_path)
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(root)
    os.remove(zip_path)
    src = os.path.join(root, "AdGuardHome", "AdGuardHome")
    if not os.path.exists(src):
        raise SystemExit("unexpected AdGuard Home archive layout")
    shutil.move(src, target)
    os.chmod(target, 0o755)
    shutil.rmtree(os.path.join(root, "AdGuardHome"), ignore_errors=True)
    return target


def install_cloudflared(root, explicit_bin, skip_download=False):
    bin_dir = os.path.join(root, "bin")
    target = os.path.join(bin_dir, "cloudflared")
    if explicit_bin:
        shutil.copy2(os.path.expanduser(explicit_bin), target)
        os.chmod(target, 0o755)
        return target
    if os.path.exists(target):
        log("cloudflared already present: %s" % target)
        return target
    if skip_download:
        raise SystemExit("cloudflared binary missing and --skip-download was given")
    arch = "arm64" if arch_name() == "arm64" else "amd64"
    url = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-darwin-%s.tgz" % arch
    tgz = os.path.join(root, "cloudflared.tgz")
    download(url, tgz)
    run(["tar", "-xzf", tgz, "-C", bin_dir])
    os.remove(tgz)
    os.chmod(target, 0o755)
    return target


# --------------------------------------------------------------------------
# AdGuard Home configuration
# --------------------------------------------------------------------------

def write_adguard_config(root, cfg):
    adguard_dir = os.path.join(root, "adguard")
    os.makedirs(os.path.join(adguard_dir, "work"), exist_ok=True)
    upstreams = "\n".join("    - %s" % u for u in cfg["upstreams"])
    yaml = ADGUARD_YAML.format(
        adguard_web=cfg["ports"]["adguard_web"],
        adguard_dns=cfg["ports"]["adguard_dns"],
        upstreams=upstreams,
    )
    with open(os.path.join(adguard_dir, "AdGuardHome.yaml"), "w", encoding="utf-8") as f:
        f.write(yaml)


def configure_filters(cfg):
    """Add ad filter lists + custom rules through the AdGuard Home API.

    AdGuard Home downloads the lists asynchronously and can be slow to answer the
    first requests, so every call is retried and the final state is polled.
    """
    web = "http://127.0.0.1:%d" % int(cfg["ports"]["adguard_web"])

    def post(path, payload, timeout=60):
        last = None
        for attempt in range(3):
            try:
                return http_json(web + path, payload, "POST", timeout=timeout)
            except Exception as e:
                last = e
                log("  retry %d %s: %r" % (attempt + 1, path, e))
                time.sleep(4)
        raise last

    for flt in FILTERS:
        try:
            status, _ = post("/control/filtering/add_url",
                             {"name": flt["name"], "url": flt["url"], "whitelist": False})
            log("filter added (%s): %s" % (flt["name"], status))
        except Exception as e:
            log("WARN: could not add filter %s: %r" % (flt["name"], e))
    try:
        post("/control/filtering/set_rules", {"rules": USER_RULES})
        post("/control/filtering/refresh", {"whitelist": False})
        log("custom ad-SDK rules sent")
    except Exception as e:
        log("WARN: could not set custom rules: %r" % (e,))

    # poll until the filter lists are actually loaded
    for _ in range(45):
        try:
            _, body = http_json(web + "/control/filtering/status", timeout=10)
            data = json.loads(body)
            filters = data.get("filters") or []
            loaded = [f for f in filters if f.get("enabled") and (f.get("rules_count") or 0) > 0]
            if len(loaded) >= len(FILTERS):
                log("filters loaded: " + ", ".join("%s=%d" % (f["name"], f["rules_count"]) for f in loaded))
                return
        except Exception:
            pass
        time.sleep(2)
    log("WARN: filter lists may still be downloading; check AdGuard Home panel later")


def verify_filtering(cfg, retries=20):
    port = int(cfg["ports"]["adguard_dns"])
    domains = ["gdt.qq.com", "pangolin-sdk-toutiao.com"]
    for attempt in range(retries):
        ok = all("0.0.0.0" in dns_lookup(port, d) for d in domains)
        if ok:
            return True
        time.sleep(2)
    return False


# --------------------------------------------------------------------------
# service (LaunchAgent / background)
# --------------------------------------------------------------------------

def write_config(root, cfg):
    with open(os.path.join(root, "config.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def start_service(root, cfg, no_launchd):
    python = sys.executable
    supervisor = os.path.join(root, "scripts", "supervisor.py")
    label = cfg["launchagent_label"]
    if no_launchd:
        out = open(os.path.join(root, "logs", "supervisor.out.log"), "ab")
        proc = subprocess.Popen([python, supervisor], cwd=root, stdout=out, stderr=out,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        with open(os.path.join(root, "state", "supervisor.pid"), "w") as f:
            f.write(str(proc.pid))
        log("supervisor started in background (pid=%d, --no-launchd)" % proc.pid)
        return

    plist_path = os.path.expanduser("~/Library/LaunchAgents/%s.plist" % label)
    plist = LAUNCHAGENT_TMPL.format(
        label=label, python=python, supervisor=supervisor, root=root,
        out_log=os.path.join(root, "logs", "launchd.out.log"),
        err_log=os.path.join(root, "logs", "launchd.err.log"),
    )
    os.makedirs(os.path.dirname(plist_path), exist_ok=True)
    with open(plist_path, "w", encoding="utf-8") as f:
        f.write(plist)
    run(["launchctl", "bootout", "gui/%d" % os.getuid(), plist_path])  # may fail, fine
    r = run(["launchctl", "bootstrap", "gui/%d" % os.getuid(), plist_path])
    if r.returncode != 0:
        raise SystemExit("launchctl bootstrap failed: %s" % (r.stderr or r.stdout))
    log("LaunchAgent loaded: %s" % plist_path)


def wait_for_tunnel(root, timeout=150):
    path = os.path.join(root, "state", "tunnel_url.txt")
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with open(path) as f:
                url = f.read().strip()
            if url.startswith("https://"):
                return url
        except OSError:
            pass
        time.sleep(2)
    return None


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def check_root_safety(root):
    protected = [os.path.expanduser(p) for p in ("~/Desktop", "~/Documents", "~/Downloads")]
    for p in protected:
        if root == p or root.startswith(p + os.sep):
            log("WARN: %s is inside a TCC-protected folder (%s)." % (root, p))
            log("WARN: launchd agents cannot read files there on modern macOS;")
            log("WARN: prefer the default root: %s" % DEFAULT_ROOT)


def existing_install(root):
    return os.path.exists(os.path.join(root, "config.json"))


def main():
    ap = argparse.ArgumentParser(description="Install the iOS ad-block DNS skill (selfhost or public mode)")
    ap.add_argument("--root", default=DEFAULT_ROOT, help="install root (default: %s)" % DEFAULT_ROOT)
    ap.add_argument("--mode", default="selfhost", choices=["selfhost", "public"])
    ap.add_argument("--ports", default=DEFAULT_PORTS, help="dns,web,bridge ports")
    ap.add_argument("--upstreams", default="223.5.5.5,119.29.29.29", help="upstream DNS (comma separated)")
    ap.add_argument("--public-doh", default="https://dns.adguard-dns.com/dns-query",
                    help="[public mode] public ad-blocking DoH URL")
    ap.add_argument("--profile-name", default="iOS 去广告 DNS")
    ap.add_argument("--profile-id", default="local.ios-adblock.dns")
    ap.add_argument("--launchagent-label", default="local.ios-adblock")
    ap.add_argument("--adguard-version", default=PINNED_ADGUARD)
    ap.add_argument("--adguard-bin", default=None, help="use an existing AdGuardHome binary")
    ap.add_argument("--cloudflared-bin", default=None, help="use an existing cloudflared binary")
    ap.add_argument("--no-launchd", action="store_true", help="start supervisor in background instead of LaunchAgent")
    ap.add_argument("--no-pip", action="store_true", help="skip optional pip install of qrcode/pillow")
    ap.add_argument("--force", action="store_true", help="reinstall over an existing root")
    ap.add_argument("--skip-download", action="store_true", help="do not download binaries (fail if missing)")
    ap.add_argument("--yes", action="store_true", help="non-interactive")
    args = ap.parse_args()

    root = os.path.abspath(os.path.expanduser(args.root))
    if existing_install(root) and not args.force:
        print("already installed: %s" % root)
        print("use --force to reinstall, or remove it first: %s/scripts/uninstall.sh --purge" % root
              if os.path.exists(os.path.join(root, "scripts", "uninstall.sh")) else
              "remove the folder and retry")
        return 1
    check_root_safety(root)
    if existing_install(root) and args.force:
        log("--force: stopping the previous instance first")
        subprocess.run(["launchctl", "bootout",
                        "gui/%d" % os.getuid(),
                        os.path.expanduser("~/Library/LaunchAgents/%s.plist" % args.launchagent_label)],
                       capture_output=True, text=True)
        pid_file = os.path.join(root, "state", "supervisor.pid")
        try:
            with open(pid_file) as f:
                os.kill(int(f.read().strip()), 15)
        except Exception:
            pass

    dns_port, web_port, bridge_port = parse_ports(args.ports)
    dns_port = free_port(dns_port)
    web_port = free_port(web_port)
    bridge_port = free_port(bridge_port)

    cfg = {
        "root": root,
        "mode": args.mode,
        "profile_id": args.profile_id,
        "profile_name": args.profile_name,
        "launchagent_label": args.launchagent_label,
        "ports": {"adguard_dns": dns_port, "adguard_web": web_port, "bridge": bridge_port},
        "upstreams": [u.strip() for u in args.upstreams.split(",") if u.strip()],
        "filters": FILTERS,
        "user_rules": USER_RULES,
        "adguard_version": args.adguard_version,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }

    for sub in ("bin", "scripts", "logs", "state", "profiles", "vendor", "adguard/work"):
        os.makedirs(os.path.join(root, sub), exist_ok=True)

    # copy runtime scripts
    for name in RUNTIME_SCRIPTS:
        shutil.copy2(os.path.join(SKILL_DIR, "scripts", name), os.path.join(root, "scripts", name))
    shutil.copy2(os.path.join(SKILL_DIR, "scripts", "uninstall.sh"), os.path.join(root, "scripts", "uninstall.sh"))
    os.chmod(os.path.join(root, "scripts", "uninstall.sh"), 0o755)

    if args.mode == "public":
        cfg["doh_url"] = args.public_doh
        cfg["ports"] = {}
        write_config(root, cfg)
        log("public mode: no local service; generating profile for %s" % args.public_doh)
        r = run([sys.executable, os.path.join(root, "scripts", "make_profile.py"),
                 "--root", root, "--doh-url", args.public_doh,
                 "--profile-id", args.profile_id, "--name", args.profile_name])
        print(r.stdout.strip() or r.stderr.strip())
        print("\nInstall the profile on the iPhone:")
        print("  - python3 scripts/install_profile.py --root %r  (requires pymobiledevice3)" % root)
        print("  - or AirDrop %s to the iPhone and install from Settings" %
              os.path.join(root, "profiles", "current.mobileconfig"))
        return 0

    # ---- selfhost mode ----
    if args.skip_download:
        pass
    adguard_bin = install_adguard(root, args.adguard_version, args.adguard_bin, args.skip_download)
    cloudflared_bin = install_cloudflared(root, args.cloudflared_bin, args.skip_download)

    write_adguard_config(root, cfg)
    write_config(root, cfg)

    # optional python deps for QR / card (best effort)
    if not args.no_pip:
        try:
            r = run([sys.executable, "-m", "pip", "install", "-q", "--target",
                     os.path.join(root, "vendor"), "qrcode[pil]"])
            if r.returncode == 0:
                log("qrcode/pillow installed into %s/vendor" % root)
            else:
                log("WARN: pip install qrcode[pil] failed; QR/card generation skipped")
        except Exception as e:
            log("WARN: pip unavailable (%r); QR/card skipped" % (e,))

    start_service(root, cfg, args.no_launchd)

    web = "http://127.0.0.1:%d" % web_port
    for _ in range(60):
        if http_ok(web + "/"):
            break
        time.sleep(1)
    else:
        raise SystemExit("AdGuard Home did not come up on %s (check %s/logs/adguardhome.log)" %
                         (web, root))
    log("AdGuard Home is up: %s" % web)
    configure_filters(cfg)

    tunnel_url = wait_for_tunnel(root)
    if not tunnel_url:
        raise SystemExit("tunnel URL not ready; check %s/logs/cloudflared.log" % root)
    log("public DoH endpoint: %s/dns-query" % tunnel_url)

    r = run([sys.executable, os.path.join(root, "scripts", "make_profile.py"),
             "--root", root, "--doh-url", tunnel_url + "/dns-query",
             "--profile-id", args.profile_id, "--name", args.profile_name])
    print(r.stdout.strip() or r.stderr.strip())
    run([sys.executable, os.path.join(root, "scripts", "make_card.py"), "--root", root])

    blocked_ok = verify_filtering(cfg)
    state = {
        "root": root,
        "mode": "selfhost",
        "web_panel": web,
        "doh_endpoint": tunnel_url + "/dns-query",
        "profile": os.path.join(root, "profiles", "current.mobileconfig"),
        "qr": os.path.join(root, "state", "qr.png"),
        "card": os.path.join(root, "state", "install_card.png"),
        "launchagent": None if args.no_launchd else "~/Library/LaunchAgents/%s.plist" % args.launchagent_label,
        "filtering_verified": blocked_ok,
    }
    with open(os.path.join(root, "state", "bootstrap-summary.json"), "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

    print("\n" + "=" * 66)
    print(" ✅ installed")
    print(" root          : %s" % root)
    print(" AdGuard panel : %s" % web)
    print(" DoH endpoint  : %s/dns-query" % tunnel_url)
    print(" profile       : %s" % state["profile"])
    print(" QR / card     : %s  %s" % (state["qr"], state["card"]))
    print(" filtering     : %s" % ("verified (ad domain -> 0.0.0.0)" if blocked_ok else
                                   "NOT verified yet (lists may still be downloading; check later)"))
    print(" next          : install the profile on the iPhone (QR scan, or wirelessly:)")
    print("                 %s %s --root %r" % (sys.executable,
                                               os.path.join(root, "scripts", "install_profile.py"), root))
    print(" status        : %s %s --root %r" % (sys.executable,
                                               os.path.join(root, "scripts", "status.py"), root))
    print(" uninstall     : %s --purge" % os.path.join(root, "scripts", "uninstall.sh"))
    print("=" * 66)
    return 0


if __name__ == "__main__":
    sys.exit(main())
