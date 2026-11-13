#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Supervisor — keep the self-hosted DNS filter alive and up to date.

It owns three child processes:
  1. AdGuard Home   (filtering engine, local DNS on 127.0.0.1:<adguard_dns>)
  2. DoH bridge     (HTTP -> DNS bridge on 127.0.0.1:<bridge>)
  3. cloudflared    (public HTTPS URL for the bridge; iOS profile points here)

Responsibilities
  * restart children if they die
  * watch the tunnel URL written by cloudflared; regenerate the iOS profile,
    QR code and install card whenever it changes
  * health-check the local resolver and the public tunnel; recycle the tunnel
    after repeated public failures (Cloudflare reclaims quick tunnels)
  * write <root>/state/supervisor.json heartbeat + <root>/logs/supervisor.log

Run through the generated LaunchAgent, or manually for debugging:
    /usr/bin/python3 <root>/scripts/supervisor.py
"""

import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
from datetime import datetime

ROOT = os.environ.get("ADBLOCK_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config.json")
LOG_DIR = os.path.join(ROOT, "logs")
STATE_DIR = os.path.join(ROOT, "state")
os.makedirs(LOG_DIR, exist_ok=True)
os.makedirs(STATE_DIR, exist_ok=True)

CHILDREN_FILE = os.path.join(STATE_DIR, "children.json")
TUNNEL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
PY = sys.executable


def load_config():
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


def log(msg):
    line = "[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    try:
        with open(os.path.join(LOG_DIR, "supervisor.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


class Child:
    def __init__(self, name, args, logfile=None):
        self.name = name
        self.args = args
        self.cwd = ROOT
        self.env = os.environ.copy()
        self.logfile = logfile
        self.proc = None

    def start(self):
        out = open(self.logfile, "ab") if self.logfile else subprocess.DEVNULL
        self.proc = subprocess.Popen(self.args, cwd=self.cwd, env=self.env,
                                     stdout=out, stderr=out, stdin=subprocess.DEVNULL,
                                     start_new_session=True)
        log("started %s pid=%d" % (self.name, self.proc.pid))
        return self.proc

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def stop(self):
        if not self.alive():
            return
        try:
            os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
        except Exception:
            try:
                self.proc.terminate()
            except Exception:
                pass


def save_children(children):
    try:
        with open(CHILDREN_FILE, "w", encoding="utf-8") as f:
            json.dump({c.name: (c.proc.pid if c.proc else None) for c in children}, f)
    except Exception:
        pass


def cleanup_stale_children():
    try:
        with open(CHILDREN_FILE, encoding="utf-8") as f:
            old = json.load(f)
    except Exception:
        return
    for name, pid in old.items():
        if not pid:
            continue
        try:
            os.kill(pid, 0)
        except OSError:
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            log("killed stale child %s pid=%s" % (name, pid))
        except Exception:
            pass
    time.sleep(1)
    try:
        os.remove(CHILDREN_FILE)
    except Exception:
        pass


def http_ok(url, timeout=3):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def health_local():
    import base64
    import struct
    q = struct.pack(">HHHHHH", 1, 0x0100, 1, 0, 0, 0)
    for p in "www.baidu.com".split("."):
        q += bytes([len(p)]) + p.encode()
    q += b"\x00" + struct.pack(">HH", 1, 1)
    url = "http://127.0.0.1:%d/dns-query?dns=%s" % (
        int(cfg["ports"]["bridge"]), base64.urlsafe_b64encode(q).decode().rstrip("="))
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return len(r.read()) > 12
    except Exception:
        return False


def main():
    global cfg
    cfg = load_config()
    mode = cfg.get("mode", "selfhost")
    if mode != "selfhost":
        log("mode=%s: supervisor is only used by selfhost mode, exiting" % mode)
        return 0

    log("=" * 60)
    log("ios-adblock supervisor starting (root=%s)" % ROOT)
    cleanup_stale_children()

    launcher = cfg.get("launcher", "python3")
    scripts = os.path.join(ROOT, "scripts")
    bin_dir = os.path.join(ROOT, "bin")

    adguard = Child("AdGuardHome", [
        os.path.join(bin_dir, "AdGuardHome"),
        "-w", os.path.join(ROOT, "adguard", "work"),
        "-c", os.path.join(ROOT, "adguard", "AdGuardHome.yaml"),
        "--no-check-update",
    ], logfile=os.path.join(LOG_DIR, "adguardhome.log"))

    bridge = Child("DoH-bridge", [PY, os.path.join(scripts, "doh_bridge.py")],
                   logfile=os.path.join(LOG_DIR, "doh_bridge.log"))

    cf_log = os.path.join(LOG_DIR, "cloudflared.log")
    tunnel = Child("cloudflared", [
        os.path.join(bin_dir, "cloudflared"),
        "--no-autoupdate", "tunnel",
        "--url", "http://127.0.0.1:%d" % int(cfg["ports"]["bridge"]),
        "--protocol", "http2",
    ], logfile=cf_log)

    children = [adguard, bridge, tunnel]

    def shutdown(*_):
        log("shutting down")
        for c in children:
            c.stop()
        sys.exit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    for c in children:
        c.start()
    save_children(children)

    for _ in range(40):
        if http_ok("http://127.0.0.1:%d/" % int(cfg["ports"].get("adguard_web", 3000))):
            log("AdGuard Home web is ready")
            break
        time.sleep(0.5)

    current_url = None
    last_health = 0
    last_health_ok = True
    last_public_ok = True
    public_fails = 0

    def read_tunnel_url():
        try:
            with open(cf_log, "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 200000))
                text = f.read().decode("utf-8", "ignore")
            found = TUNNEL_RE.findall(text)
            return found[-1] if found else None
        except Exception:
            return None

    def rebuild_profile(url):
        with open(os.path.join(STATE_DIR, "tunnel_url.txt"), "w") as f:
            f.write(url + "\n")
        try:
            subprocess.run([PY, os.path.join(scripts, "make_profile.py"), "--root", ROOT,
                            "--doh-url", url + "/dns-query"],
                           timeout=90, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run([PY, os.path.join(scripts, "make_card.py"), "--root", ROOT],
                           timeout=90, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            log("tunnel url = %s (profile + QR + card rebuilt)" % url)
        except Exception as e:
            log("profile rebuild failed: %r" % (e,))
        # mark that the phone needs to reinstall the profile
        try:
            state_file = os.path.join(STATE_DIR, "profile.json")
            with open(state_file, encoding="utf-8") as f:
                meta = json.load(f)
            meta["installed_hint"] = "profile URL changed; reinstall on the iPhone"
            with open(state_file, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    while True:
        time.sleep(2)
        for c in children:
            if not c.alive():
                log("!! %s exited (code=%r), restarting" % (c.name, c.proc.returncode))
                time.sleep(1)
                c.start()
                save_children(children)
                if c is tunnel:
                    time.sleep(8)
                    current_url = None

        url = cfg.get("tunnel_url_override") or read_tunnel_url()
        if url and url != current_url:
            current_url = url
            rebuild_profile(url)

        now = time.time()
        if now - last_health > 60:
            last_health = now
            ok = health_local()
            if ok != last_health_ok:
                log("local DoH health: %s" % ("OK" if ok else "FAILED"))
                last_health_ok = ok
            pub = None
            if current_url:
                pub = http_ok(current_url + "/", timeout=10)
                if pub:
                    public_fails = 0
                else:
                    public_fails += 1
                if pub != last_public_ok:
                    log("public tunnel: %s" % ("OK" if pub else "FAILED"))
                    last_public_ok = pub
                if public_fails >= 3:
                    log("public tunnel failed %d times, restarting cloudflared" % public_fails)
                    tunnel.stop()
                    time.sleep(3)
                    tunnel.start()
                    save_children(children)
                    time.sleep(12)
                    current_url = None
                    public_fails = 0
            state = {
                "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
                "tunnel_url": current_url,
                "doh_healthy": ok,
                "public_tunnel_ok": pub,
                "adguard": adguard.alive(),
                "bridge": bridge.alive(),
                "cloudflared": tunnel.alive(),
            }
            try:
                with open(os.path.join(STATE_DIR, "supervisor.json"), "w", encoding="utf-8") as f:
                    json.dump(state, f, ensure_ascii=False, indent=2)
            except Exception:
                pass


cfg = {}
if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
