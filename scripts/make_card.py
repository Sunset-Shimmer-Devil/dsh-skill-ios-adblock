#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Render a "scan to install" card (PNG) for the generated iOS profile.

Requires Pillow (pip install pillow). This is a convenience step: the skill still
works without it — the profile URL is printed by make_profile.py and the agent
can show it directly.

Usage
    python3 make_card.py [--root <install root>] [--lang zh|en]
"""
import argparse
import json
import os
import sys
import textwrap

ROOT = os.environ.get("ADBLOCK_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_config(root):
    try:
        with open(os.path.join(root, "config.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


FONT_CANDIDATES = [
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]


def pick_font(size, bold=False):
    from PIL import ImageFont
    for path in FONT_CANDIDATES:
        if not os.path.exists(path):
            continue
        for idx in ((2, 1, 0) if bold else (0, 1, 2)):
            try:
                f = ImageFont.truetype(path, size, index=idx)
                if f.getmask("中文").getbbox():
                    return f
            except Exception:
                continue
    return ImageFont.load_default()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--lang", default="zh", choices=["zh", "en"])
    args = ap.parse_args()
    root = os.path.abspath(os.path.expanduser(args.root))
    sys.path.insert(0, os.path.join(root, "vendor"))  # Pillow installed by bootstrap
    cfg = load_config(root)
    state = os.path.join(root, cfg.get("state_dir", "state"))

    try:
        with open(os.path.join(state, "profile.json"), encoding="utf-8") as f:
            meta = json.load(f)
    except Exception:
        print("error: state/profile.json not found; run make_profile.py first", file=sys.stderr)
        return 2
    qr_path = meta.get("qr_path")
    url = meta.get("profile_url") or meta.get("doh_url")

    try:
        from PIL import Image, ImageDraw  # noqa: F401
    except Exception:
        print("Pillow not installed (pip install pillow); profile URL: %s" % url)
        return 3
    if not qr_path or not os.path.exists(qr_path):
        print("QR image not found (qrcode package missing); profile URL: %s" % url)
        return 3

    from PIL import Image, ImageDraw
    zh = args.lang == "zh"
    title = "iPhone 去开屏广告 · DNS 过滤器" if zh else "iPhone Ad-block DNS"
    subtitle = ("扫码安装到你的 iPhone（无需数据线）" if zh
                else "Scan to install the DNS profile (no cable needed)")
    steps = (["1. 打开 iPhone「相机」，对准二维码",
              "2. 点链接 → Safari 下载描述文件",
              "3. 设置 → 通用 → VPN 与设备管理 → 安装",
              "4. 回到桌面，打开任意 App 试开屏广告"] if zh else
             ["1. Open Camera on your iPhone and scan",
              "2. Tap the link -> Safari downloads the profile",
              "3. Settings > General > VPN & Device Management -> Install",
              "4. Open any app with a splash ad to test"])
    footer = "下载地址（扫码失败时在 Safari 输入）：" if zh else "Profile URL (type in Safari if scanning fails):"

    qr = Image.open(qr_path).convert("RGB")
    W, H = 1080, 1440
    bg, fg, sub, accent = (15, 17, 21), (235, 238, 245), (150, 158, 175), (74, 222, 128)
    im = Image.new("RGB", (W, H), bg)
    d = ImageDraw.Draw(im)
    d.text((60, 56), title, font=pick_font(50, True), fill=fg)
    d.text((60, 130), subtitle, font=pick_font(27), fill=sub)
    qs = 600
    qr = qr.resize((qs, qs), Image.LANCZOS)
    qx, qy = (W - qs) // 2, 208
    d.rounded_rectangle([qx - 26, qy - 26, qx + qs + 26, qy + qs + 26], radius=24, fill=(255, 255, 255))
    im.paste(qr, (qx, qy))
    y = qy + qs + 46
    for line in steps:
        d.text((80, y), line, font=pick_font(31), fill=fg)
        y += 54
    d.text((60, H - 150), footer, font=pick_font(24), fill=sub)
    shown = (url or "").replace("https://", "")
    for i, line in enumerate(textwrap.wrap(shown, 52)[:2]):
        d.text((60, H - 108 + i * 38), line, font=pick_font(24), fill=accent)

    out = os.path.join(state, "install_card.png")
    im.save(out)
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
