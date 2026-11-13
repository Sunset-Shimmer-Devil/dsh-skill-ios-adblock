#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DoH Bridge — expose the local AdGuard Home DNS resolver over DNS-over-HTTPS.

The bridge is what the iOS DNS profile points at. It speaks plain HTTP/1.1 so it
can sit behind a TLS-terminating reverse proxy (we recommend a Cloudflare quick
tunnel for a public HTTPS URL with a valid certificate).

Endpoints
    /dns-query               DNS-over-HTTPS (POST + GET, RFC 8484)
    /profile.mobileconfig    current iOS profile (for QR-code / Safari install)
    /qr.png                  QR code for the profile URL (if qrcode is installed)
    /healthz                 200 when the bridge and AdGuard Home are reachable
    /api/stats               JSON stats + recent queries
    /                        tiny status page

Configuration is read from ``<root>/config.json`` (see config.example.json).
Every query is logged to ``<root>/logs/queries.jsonl`` together with the real
client IP (taken from CF-Connecting-IP / X-Forwarded-For when behind a tunnel).
"""

import base64
import json
import os
import socket
import struct
import sys
import threading
import time
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.environ.get("ADBLOCK_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config.json")

DEFAULT_CONFIG = {
    "ports": {"adguard_dns": 5353, "bridge": 8053},
    "profile_dir": "profiles",
    "log_dir": "logs",
    "state_dir": "state",
}


def load_config():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
    merged = json.loads(json.dumps(DEFAULT_CONFIG))
    for k, v in cfg.items():
        if k == "ports":
            merged["ports"].update(v or {})
        else:
            merged[k] = v
    return merged


CFG = load_config()
CONFIG = CFG
ADGUARD_DNS_PORT = int(CFG["ports"]["adguard_dns"])
BIND = CFG.get("bridge_bind", "127.0.0.1")
PORT = int(CFG["ports"]["bridge"])
PROFILE_PATH = os.path.join(ROOT, CFG["profile_dir"], "current.mobileconfig")
LOG_DIR = os.path.join(ROOT, CFG["log_dir"])
STATE_DIR = os.path.join(ROOT, CFG["state_dir"])
QUERY_LOG = os.path.join(LOG_DIR, "queries.jsonl")
ADGUARD_WEB_PORT = int(CFG["ports"].get("adguard_web", 3000))

_lock = threading.Lock()
_recent = []
_stats = {"total": 0, "blocked": 0, "clients": {}}


def log(msg):
    print("[doh-bridge] %s" % msg, flush=True)


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


# --------------------------------------------------------------------------
# Minimal DNS wire parsing (only what we need: QNAME / QTYPE / 0.0.0.0 answer)
# --------------------------------------------------------------------------

def parse_qname(data):
    try:
        if len(data) < 12:
            return None, None
        qdcount = struct.unpack(">H", data[4:6])[0]
        if qdcount < 1:
            return None, None
        i = 12
        labels = []
        while i < len(data):
            l = data[i]
            if l == 0:
                i += 1
                break
            if l & 0xC0:  # compression pointer
                i += 2
                break
            i += 1
            labels.append(data[i:i + l].decode("idna", "ignore"))
            i += l
        qtype = struct.unpack(">H", data[i:i + 2])[0] if i + 2 <= len(data) else 0
        return ".".join(labels).lower(), qtype
    except Exception:
        return None, None


def is_blocked_answer(resp):
    try:
        if len(resp) < 12:
            return False
        ancount = struct.unpack(">H", resp[6:8])[0]
        if ancount < 1:
            return False
        i = 12

        def skip_name(i):
            while i < len(resp):
                l = resp[i]
                if l == 0:
                    return i + 1
                if l & 0xC0:
                    return i + 2
                i += 1 + l
            return i

        i = skip_name(i) + 4
        for _ in range(ancount):
            i = skip_name(i)
            if i + 10 > len(resp):
                return False
            rtype, _, _, rdlen = struct.unpack(">HHIH", resp[i:i + 10])
            i += 10
            rdata = resp[i:i + rdlen]
            i += rdlen
            if rtype == 1 and rdlen == 4 and rdata == b"\x00\x00\x00\x00":
                return True
            if rtype == 28 and rdlen == 16 and rdata == b"\x00" * 16:
                return True
        return False
    except Exception:
        return False


# --------------------------------------------------------------------------
# Upstream (local AdGuard Home)
# --------------------------------------------------------------------------

def resolve_udp(q, timeout=4.0):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        s.sendto(q, ("127.0.0.1", ADGUARD_DNS_PORT))
        return s.recvfrom(65535)[0]
    finally:
        s.close()


def resolve_tcp(q, timeout=6.0):
    s = socket.create_connection(("127.0.0.1", ADGUARD_DNS_PORT), timeout=timeout)
    try:
        s.sendall(struct.pack(">H", len(q)) + q)
        head = b""
        while len(head) < 2:
            chunk = s.recv(2 - len(head))
            if not chunk:
                return b""
            head += chunk
        n = struct.unpack(">H", head)[0]
        buf = b""
        while len(buf) < n:
            chunk = s.recv(n - len(buf))
            if not chunk:
                break
            buf += chunk
        return buf
    finally:
        s.close()


def resolve(q):
    resp = resolve_udp(q)
    if len(resp) >= 4 and (resp[2] & 0x02):  # TC -> retry over TCP
        try:
            tcp = resolve_tcp(q)
            if tcp:
                return tcp
        except Exception:
            pass
    return resp


# --------------------------------------------------------------------------
# HTTP handler
# --------------------------------------------------------------------------

STATUS_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>iOS ad-block DNS · status</title>
<style>
body{font-family:-apple-system,"PingFang SC",sans-serif;background:#0f1115;color:#e6e6e6;margin:0;padding:24px}
h1{font-size:20px;margin:0 0 16px}.card{background:#171a21;border-radius:14px;padding:16px 18px;margin-bottom:14px}
.k{color:#8b93a7;font-size:13px;margin-bottom:2px}.v{font-size:22px;font-weight:600;margin-bottom:10px}
.ok{color:#4ade80}table{width:100%%;border-collapse:collapse;font-size:13px}
td,th{padding:6px 4px;border-bottom:1px solid #22262f;text-align:left}.small{color:#8b93a7;font-size:12px}
</style></head><body>
<h1>🛡️ iOS ad-block DNS · running</h1>
<div class="card"><div class="k">DoH endpoint (used by the iOS profile)</div>
<div class="v" id="url">—</div>
<div class="k">queries / blocked</div><div class="v"><span id="total">0</span> / <span id="blocked" class="ok">0</span></div>
<div class="k">recent queries</div><table><thead><tr><th>time</th><th>client</th><th>domain</th><th>result</th></tr></thead><tbody id="rows"></tbody></table>
<div class="small" style="margin-top:10px">AdGuard Home panel: <a style="color:#60a5fa" href="http://127.0.0.1:%d">http://127.0.0.1:%d</a></div></div>
<script>
fetch('/api/stats').then(r=>r.json()).then(d=>{
  document.getElementById('total').textContent=d.total;
  document.getElementById('blocked').textContent=d.blocked;
  const rows=document.getElementById('rows');
  d.recent.forEach(x=>{if(!x.domain)return;const tr=document.createElement('tr');
    tr.innerHTML='<td>'+x.ts.slice(11,19)+'</td><td>'+x.client+'</td><td>'+x.domain+'</td><td>'+(x.blocked?'blocked':'pass')+'</td>';
    rows.appendChild(tr);});
});
</script></body></html>""" % (ADGUARD_WEB_PORT, ADGUARD_WEB_PORT)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def send_body(self, code, body, ctype="text/plain", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_headers_only(self, code, ctype, length):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.end_headers()

    def read_body(self):
        """Read a request body, supporting both Content-Length and chunked."""
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks = []
            while True:
                line = self.rfile.readline().strip()
                try:
                    size = int(line.split(b";")[0], 16)
                except Exception:
                    return b""
                if size == 0:
                    self.rfile.readline()
                    return b"".join(chunks)
                chunks.append(self.rfile.read(size))
                self.rfile.read(2)
        length = int(self.headers.get("Content-Length", "0") or 0)
        return self.rfile.read(length) if length else b""

    def client_ip(self):
        xff = self.headers.get("X-Forwarded-For", "")
        if xff:
            return xff.split(",")[0].strip()
        return self.headers.get("CF-Connecting-IP", "") or self.client_address[0]

    # ---- GET ----
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/dns-query":
            q = urllib.parse.parse_qs(u.query).get("dns", [""])[0]
            try:
                raw = base64.urlsafe_b64decode(q + "=" * (-len(q) % 4))
            except Exception:
                return self.send_body(400, "bad dns parameter")
            return self.handle_dns(raw)
        return self.serve_asset(u.path)

    def serve_asset(self, path):
        if path == "/profile.mobileconfig":
            try:
                with open(PROFILE_PATH, "rb") as f:
                    data = f.read()
            except OSError:
                return self.send_body(404, "profile not ready")
            return self.send_body(200, data, "application/x-apple-aspen-config")
        if path == "/qr.png":
            p = os.path.join(STATE_DIR, "qr.png")
            try:
                with open(p, "rb") as f:
                    data = f.read()
            except OSError:
                return self.send_body(404, "qr not ready")
            return self.send_body(200, data, "image/png")
        if path == "/healthz":
            try:
                resolve_udp(b"\x00\x00\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x03www\x06google\x03com\x00\x00\x01\x00\x01", timeout=2)
                return self.send_body(200, "ok")
            except Exception as e:
                return self.send_body(503, "upstream error: %r" % (e,))
        if path == "/api/stats":
            with _lock:
                s = {"total": _stats["total"], "blocked": _stats["blocked"],
                     "clients": _stats["clients"], "recent": _recent[-40:][::-1]}
            return self.send_body(200, json.dumps(s, ensure_ascii=False), "application/json")
        if path in ("/", "/index.html"):
            return self.send_body(200, STATUS_HTML, "text/html; charset=utf-8")
        return self.send_body(404, "not found")

    # ---- HEAD ----
    def do_HEAD(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/profile.mobileconfig":
            try:
                n = os.path.getsize(PROFILE_PATH)
            except OSError:
                return self.send_headers_only(404, "text/plain", 0)
            return self.send_headers_only(200, "application/x-apple-aspen-config", n)
        if u.path == "/healthz":
            return self.send_headers_only(200, "text/plain", 2)
        return self.send_headers_only(404, "text/plain", 0)

    # ---- POST ----
    def do_POST(self):
        if urllib.parse.urlparse(self.path).path != "/dns-query":
            return self.send_body(404, "not found")
        raw = self.read_body()
        if not raw:
            with _lock:
                _stats["total"] += 1
                _recent.append({"ts": now_iso(), "client": self.client_ip(), "domain": None,
                                "qtype": None, "blocked": False, "ms": 0, "error": "empty-body"})
                if len(_recent) > 500:
                    del _recent[:200]
            return self.send_body(400, "empty body")
        return self.handle_dns(raw)

    # ---- core ----
    def handle_dns(self, raw):
        t0 = time.time()
        try:
            resp = resolve(raw)
        except Exception as e:
            log("upstream error: %r" % (e,))
            return self.send_body(502, "dns upstream error")
        qname, qtype = parse_qname(raw)
        blocked = is_blocked_answer(resp)
        ip = self.client_ip()
        took = int((time.time() - t0) * 1000)
        rec = {"ts": now_iso(), "client": ip, "domain": qname, "qtype": qtype,
               "blocked": blocked, "ms": took}
        with _lock:
            _stats["total"] += 1
            if blocked:
                _stats["blocked"] += 1
                _stats["clients"][ip] = _stats["clients"].get(ip, 0) + 1
            _recent.append(rec)
            if len(_recent) > 500:
                del _recent[:200]
        if blocked or qtype in (1, 28):
            try:
                os.makedirs(LOG_DIR, exist_ok=True)
                with open(QUERY_LOG, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except Exception:
                pass
        return self.send_body(200, resp, "application/dns-message", {"Cache-Control": "no-store"})


def main():
    os.makedirs(LOG_DIR, exist_ok=True)
    os.makedirs(STATE_DIR, exist_ok=True)
    srv = ThreadingHTTPServer((BIND, PORT), Handler)
    srv.daemon_threads = True
    log("listening on http://%s:%d  (DoH: /dns-query -> 127.0.0.1:%d)"
        % (BIND, PORT, ADGUARD_DNS_PORT))
    srv.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
