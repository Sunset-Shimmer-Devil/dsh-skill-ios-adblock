# dsh-skill-ios-adblock

> 给 iPhone 去开屏广告的 **DNS-over-HTTPS 描述文件**方案，打包成一个可复用的 Agent Skill。
>
> Block iOS splash-screen ads with a DNS-over-HTTPS profile — packaged as a reusable agent skill.

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Platform: macOS](https://img.shields.io/badge/Platform-macOS-lightgrey.svg)]()
[![DSH Skill](https://img.shields.io/badge/DSH-Skill-blue.svg)](SKILL.md)

---

## 这是什么

iOS 上不允许第三方 App 用无障碍自动点「跳过」按钮，所以安卓的「李跳跳」式方案在 iPhone 上不存在；
越狱插件也不适合普通用户。**免费、免装 App、全局生效**的可行路线只有一条：**DNS 层过滤**。

本 skill 会帮你在 iPhone 上装一个 DNS-over-HTTPS 描述文件，把手机的 DNS 查询交给一个**广告过滤 DNS**：

- 广告 SDK 的域名（穿山甲、优量汇、快手联盟、百度联盟、阿里妈妈、TopOn、Sigmob、Unity Ads、AppLovin…）被解析成 `0.0.0.0`
- App 拉不到开屏广告素材 → 退回普通启动页 → **开屏广告消失**
- 描述文件带 `AllowFailover`：DNS 服务器不可达时自动回退系统 DNS，**不会断网**

### 能去掉 / 去不掉

| 能去掉 ✅ | 去不掉 ❌ |
|---|---|
| 用第三方广告 SDK 的 App（大多数中小 App、工具类、游戏） | 广告走**自家域名**的 App：淘宝、抖音、知乎、微博、小红书等 |
| 各类追踪/统计域名 | 已安装 App 内的信息流广告（属于正文） |

> 想要接近 100% 只能走代理 App 的 MITM 规则（Shadowrocket / Loon / Quantumult X，付费 + 装证书），不在本 skill 范围内。

---

## 两种模式

| | 自建 `selfhost`（推荐：隐私可控） | 公共 `public`（手机独立） |
|---|---|---|
| 过滤在哪 | 你自己的 Mac：AdGuard Home + DoH 桥 | 第三方公共去广告 DNS |
| 电脑要求 | 必须开机 + 联网（手机可用 Wi-Fi / 蜂窝） | 不需要电脑 |
| 隐私 | 规则/日志都在本机（DNS 经 Cloudflare 隧道） | DNS 全部经过第三方 |
| 规则 | 可改（AdGuard Home 面板 + 自定义规则） | 不能改 |
| 稳定性 | 依赖 Cloudflare 临时隧道，地址变了要重装描述文件 | 取决于服务方 |
| 适合 | 电脑常年开机、在意隐私 | 手机独立、不依赖电脑 |

---

## 架构（自建模式）

```
 iPhone（DNS-over-HTTPS）
        │  profile 里的 ServerURL: https://<tunnel>/dns-query
        ▼
 Cloudflare Quick Tunnel（cloudflared，本机进程，公网 HTTPS + 有效证书）
        ▼
 DoH Bridge（scripts/doh_bridge.py，HTTP/1.1，localhost:<bridge>）
        ▼
 AdGuard Home（scripts 启动，localhost:<adguard_dns>）
        │  anti-AD + AdGuard DNS filter + 自定义广告 SDK 规则
        ▼
 上游 DNS（默认 223.5.5.5 / 119.29.29.29）
```

守护进程 `supervisor.py` 负责：拉起/重启三个子进程、监听隧道地址变化并自动重建描述文件/二维码/安装卡、
健康检查、公网隧道连续失败时自动换隧道。

---

## 环境要求

- macOS（LaunchAgent + `plutil`；Linux 未测试）
- Python 3.9+（系统自带即可）
- 可选：`pymobiledevice3`（自动推送描述文件到 iPhone；没有的话用二维码安装）
- 可选：`qrcode[pil]`（生成二维码/安装卡；`bootstrap.py` 会自动尝试安装到 `<root>/vendor`）
- 网络能访问 GitHub（下载 AdGuard Home / cloudflared）、Cloudflare（隧道）

---

## 快速开始

### 方式一：作为 DSH Skill 安装

```bash
# DSH 的 skills 目录（macOS Desktop 版）
cp -R dsh-skill-ios-adblock "$HOME/Library/Application Support/dsh-desktop/harness/skills/ios-adblock"
```

然后在 DSH 里说「帮我去掉 iPhone 的开屏广告」，agent 会按 `SKILL.md` 的流程执行。

> Claude Code / 其它支持 Agent Skills 的客户端：把目录放到对应的 skills 目录（如 `~/.claude/skills/ios-adblock`）即可。

### 方式二：直接运行（不经过 agent）

```bash
git clone https://github.com/Sunset-Shimmer-Devil/dsh-skill-ios-adblock.git
cd dsh-skill-ios-adblock

# 自建模式：一键安装（默认装到 ~/Library/Application Support/ios-adblock）
python3 scripts/bootstrap.py --mode selfhost

# 公共 DNS 模式：只生成描述文件，不需要常开电脑
python3 scripts/bootstrap.py --mode public \
  --public-doh https://dns.adguard-dns.com/dns-query
```

安装完成后：

```bash
ROOT="$HOME/Library/Application Support/ios-adblock"
python3 "$ROOT/scripts/status.py"             # 状态 + DoH 实测
open "$ROOT/state/install_card.png"           # 扫码安装卡（自建模式）
```

### 把描述文件装到 iPhone

1. **扫码**：把 `state/install_card.png` 显示在电脑屏幕上，用 iPhone 相机扫码 →
   点链接 → Safari 下载 → 设置 → 通用 → VPN 与设备管理 → 安装。
2. **无线/USB 自动推送**（需 `pymobiledevice3`，手机会弹窗确认）：

```bash
python3 "$ROOT/scripts/install_profile.py" --root "$ROOT"
```

3. **手动**：AirDrop `profiles/current.mobileconfig` 到 iPhone 后安装。

---

## 验证

```bash
python3 "$ROOT/scripts/status.py"
```

期望输出：

```
 gdt.qq.com:          0.0.0.0  BLOCKED ✅
 pangolin-sdk-toutiao.com: 0.0.0.0  BLOCKED ✅
 www.baidu.com:       223.109.82.16,...  pass
 iphone:              iPhone XS Max | iPhone11,6 | iOS 18.7.10 | Network
```

手机上确认：设置 → 通用 → VPN 与设备管理 里能看到 DNS 描述文件。
自建模式下还可以在 AdGuard Home 面板（`http://127.0.0.1:3000`）看到手机产生的实时查询与被拦域名。

---

## 维护 / 卸载

```bash
ROOT="$HOME/Library/Application Support/ios-adblock"

launchctl print gui/$(id -u)/local.ios-adblock   # 查看服务
launchctl kickstart -k gui/$(id -u)/local.ios-adblock   # 重启

"$ROOT/scripts/uninstall.sh"          # 停服务 + 删 LaunchAgent（保留数据）
"$ROOT/scripts/uninstall.sh" --purge  # 连数据一起删
```

> 手机上的描述文件请在「设置 → 通用 → VPN 与设备管理」中手动移除。

---

## 隐私与安全

- 自建模式：手机 → Cloudflare 的 DNS 查询是 TLS 加密的；Cloudflare 边缘能看到查询元数据，但**解析、规则、日志都在你自己的 Mac 上**。
- 公共模式：所有 DNS 查询经过第三方服务商，请自行评估可信度。
- DoH 桥在公网隧道上是一个开放解析器（URL 随机不可猜）；介意可随时停服务。
- 本 skill 不上传任何用户数据；`logs/queries.jsonl` 只在本机，可随时删除。
- 不越狱、不装 App、不需要 Apple 开发者账号；只修改 DNS 设置。

详见 [docs/security-privacy.md](docs/security-privacy.md)。

---

## 目录结构

```
dsh-skill-ios-adblock/
├── SKILL.md                 # Agent 使用说明（核心）
├── README.md                # 本文件
├── scripts/
│   ├── bootstrap.py         # 一键安装（自建/公共两种模式）
│   ├── supervisor.py        # 守护进程：子进程管理 + 隧道自愈 + 描述文件重建
│   ├── doh_bridge.py        # DoH 桥 + 查询日志 + 描述文件/二维码托管
│   ├── make_profile.py      # 生成 iOS DNS 描述文件
│   ├── make_card.py         # 生成扫码安装卡（PNG，需要 Pillow）
│   ├── install_profile.py   # USB/无线推送描述文件到 iPhone（需要 pymobiledevice3）
│   ├── status.py            # 健康检查与 DoH 实测
│   └── uninstall.sh         # 卸载
├── examples/                # 参考配置
├── docs/                    # 架构、排障、安全说明
└── requirements.txt         # 可选依赖
```

---

## 常见问题

| 问题 | 处理 |
|---|---|
| 装了描述文件广告还在 | ① 是否同时开着 Tailscale/VPN（会接管 DNS）；② 该 App 可能用自家域名下广告（DNS 天然去不掉）；③ 看 AdGuard 面板查询日志 |
| 手机突然上不了网 | 描述文件带 `AllowFailover`，正常会自动回退系统 DNS；用 `status.py` 检查隧道是否被 Cloudflare 回收 |
| 隧道地址变了怎么办 | 守护进程会自动重建 profile/QR/card；重新安装一次描述文件即可 |
| 没有数据线能装吗 | 能：iPhone 和 Mac 在同一 Wi-Fi 且开启「无线同步」时可自动推送；或直接扫码安装 |
| 提示 profile 装不上 | 手机需解锁；「安装描述文件」弹窗点允许；一机只保留一个 DNS 描述文件 |
| GitHub 下载慢 | 手动下载 AdGuard Home / cloudflared，用 `--adguard-bin` / `--cloudflared-bin` 传入 |

更多见 [docs/troubleshooting.md](docs/troubleshooting.md)。

---

## 第三方组件与致谢

运行时会下载/使用以下组件（均在用户本机）：

- [AdGuard Home](https://github.com/AdguardTeam/AdGuardHome)（GPL-3.0）
- [cloudflared](https://github.com/cloudflare/cloudflared)（Apache-2.0）
- 过滤规则：[anti-AD](https://anti-ad.net/)、[AdGuard DNS filter](https://github.com/AdguardTeam/AdguardFilters)
- 可选：[pymobiledevice3](https://github.com/doronz88/pymobiledevice3)（GPL-3.0）、[qrcode](https://github.com/lincolnloop/python-qrcode) / [Pillow](https://python-pillow.org/)

本仓库自身代码以 MIT 协议发布。

---

## English summary

**dsh-skill-ios-adblock** is a reusable agent skill that sets up DNS-based ad blocking for a
non-jailbroken iPhone via a DNS-over-HTTPS configuration profile.

Two modes:
- `selfhost` (default): run AdGuard Home + a small DoH bridge on your Mac, expose it through a
  Cloudflare quick tunnel with a valid TLS certificate; the iPhone profile points at it.
  Customizable filters, logs stay local. The Mac must stay online.
- `public`: generate a profile pointing at a public ad-blocking DoH resolver (e.g.
  `dns.adguard-dns.com`). No computer required; DNS goes through the third party.

Features: one-command bootstrap, filter auto-configuration, profile/QR/install-card generation,
USB or wireless profile push via pymobiledevice3, health checks, tunnel self-healing, LaunchAgent
persistence, uninstall. `AllowFailover` keeps the phone online if the resolver is unreachable.

Limitation: DNS-level filtering only — apps that serve ads from their own domains (Taobao,
Douyin, Zhihu, Weibo, Xiaohongshu) are not affected. No jailbreak, no App Store app, no Apple
developer account required.

License: MIT.
