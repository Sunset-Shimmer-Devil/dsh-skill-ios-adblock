---
name: ios-adblock
description: 给 iPhone 去开屏广告的 DNS 过滤方案（DNS-over-HTTPS 描述文件）。两种模式：①在 Mac 上自建 AdGuard Home + DoH 桥 + Cloudflare 隧道（隐私可控、需电脑常开）；②装公共去广告 DoH 描述文件（手机独立、不依赖电脑）。包含一键安装、描述文件生成、USB/无线自动推送、二维码安装卡、健康检查、隧道自愈守护与卸载。 | Block iOS splash-screen ads with a DNS-over-HTTPS profile: self-hosted AdGuard Home + Cloudflare tunnel, or a public ad-blocking DoH resolver; one-command setup, profile generation, USB/wireless push, QR install card, health checks, auto-heal and uninstall.
argument-hint: "[selfhost|public]"
version: 1.0.0
license: MIT
user-invocable: true
allowed-tools: Read, Write, Edit, Bash
---

# iOS 去开屏广告（DNS 过滤）· DSH Skill

> **DSH 运行适配**
>
> * 下文用 `$SKILL_DIR` 表示本 skill 的安装目录（SKILL.md 所在目录的绝对路径）。DSH 不会注入这个环境变量，执行命令前请替换为真实路径。
> * 工具名对照：`Read`→`read`、`Write`→`write`、`Edit`→`edit`、`Bash`→`bash`。`allowed-tools` 仅为上游声明，DSH 忽略。
> * 本 skill 只操作 **用户本人的设备**。安装 DNS 描述文件会改变整台 iPhone 的 DNS 解析，动手前必须向用户说明影响并取得同意。
> * 默认安装根目录：`~/Library/Application Support/ios-adblock`（不在 TCC 保护目录里，LaunchAgent 才能读取）。

---

## 0. 能力边界（先读，别夸大）

* **能做的**：在 DNS 层拦截广告/追踪域名。用第三方广告 SDK 的 App（多数中小 App、工具类、游戏）开屏广告会拉不到素材而退回普通启动页。
* **做不到的**：App 用**自家域名**下发广告的（淘宝、抖音、知乎、微博、小红书等大 App）拦不住，因为 DNS 分不清「广告接口」和「正文接口」。
* **不要承诺 100%**。想要接近 100% 只能走代理 App 的 MITM 规则（Shadowrocket / Loon / Quantumult X，需付费 + 装证书），本 skill 不负责那条路。
* iOS 不允许第三方 App 用无障碍自动点「跳过」，所以**没有**「李跳跳」式的 iOS 方案；越狱插件也不在支持范围。

---

## 1. 触发条件

用户出现以下意图时使用本 skill：

* 「手机开屏广告太烦」「帮我去掉 iPhone 上的开屏广告」
* 「用 DNS 去广告」「装个去广告描述文件」
* 「让手机不连电脑也能去广告」「把去广告改到手机自己身上」
* 想停用/切换/卸载之前的 iOS 去广告 DNS 配置

---

## 2. 先和用户确认：自建（selfhost）还是公共（public）

两种模式二选一，**先解释差异再让用户选**：

| | 自建 selfhost（默认推荐） | 公共 public |
|---|---|---|
| 过滤在哪 | 用户自己的 Mac（AdGuard Home） | 第三方公共 DoH 服务 |
| 电脑要求 | 必须开机 + 联网（手机可用 Wi-Fi/蜂窝，不要求和电脑同网） | 不需要电脑 |
| 隐私 | 过滤与日志都在本机（DNS 经 Cloudflare 隧道） | DNS 全部经过第三方 |
| 规则 | 自己可改（AdGuard Home 面板） | 不能改 |
| 稳定性 | 依赖 Cloudflare 临时隧道地址，变了要重装描述文件 | 取决于服务方 |
| 适合 | 电脑常年开机、在意隐私 | 想要「手机独立」、不想依赖电脑 |

> 用户明确说「换到手机自己」「电脑关不关都行」→ public。
> 用户在意隐私/想自己控规则 → selfhost。
> 用户没有明确偏好时，默认 selfhost，并说明「电脑需要常开」。

---

## 3. 环境与设备检查

```bash
# 3.1 macOS + 基本工具
sw_vers | head -2
python3 --version

# 3.2 检查 iPhone 是否可被电脑发现（USB 或 Wi-Fi 同步都会出现在 usbmuxd）
python3 -m pymobiledevice3 usbmux list          # 需要 pymobiledevice3
# 若未安装：python3 -m pip install --only-binary :all: pymobiledevice3
# 也可以指定已有解释器：export PYMOBILEDEVICE3_PYTHON=/path/to/python
```

* 能列出 `iPhone` → 可以「无线/USB 自动推送描述文件」（安装时手机会弹窗让用户点允许）。
* 列不出来也没关系 → 走**二维码 / Safari 手动安装**，功能不打折。

---

## 4. 模式 A：自建（Mac 上跑 AdGuard Home + DoH 桥 + Cloudflare 隧道）

### 4.1 一键安装

```bash
python3 "$SKILL_DIR/scripts/bootstrap.py" \
  --mode selfhost \
  --profile-name "iOS 去广告 DNS"
```

脚本会：创建 `~/Library/Application Support/ios-adblock` → 下载 AdGuard Home（固定版本）和 cloudflared → 写配置 → 通过 LaunchAgent 启动守护进程 → 等 Cloudflare 隧道 → 生成描述文件 + 二维码 + 安装卡 → 添加广告过滤规则并自检（广告域名解析为 `0.0.0.0`）。

常用参数：

| 参数 | 说明 |
|---|---|
| `--root /path` | 自定义安装根目录（**不要**放在 `~/Desktop`、`~/Documents`、`~/Downloads`，launchd 读不了 TCC 保护目录） |
| `--ports 5353,3000,8053` | DNS / AdGuard 面板 / DoH 桥端口；被占用时会自动往后顺延 |
| `--adguard-bin PATH` / `--cloudflared-bin PATH` | 复用本机已有二进制，跳过下载 |
| `--no-launchd` | 不用 LaunchAgent，后台进程方式启动（调试用） |
| `--force` | 覆盖重装已有安装 |

> 在中国大陆网络下 GitHub 下载可能较慢；可手动下载后通过 `--adguard-bin` / `--cloudflared-bin` 传入。

### 4.2 验证服务

```bash
python3 "$ROOT/scripts/status.py" --root "$ROOT"
```

期望结果：`launchd: state = running`、`tunnel: https://…`、`gdt.qq.com → 0.0.0.0 BLOCKED`、`www.baidu.com → 正常 IP`。

### 4.3 把描述文件装到 iPhone

**首选：无线/USB 自动推送（手机需解锁；会弹窗点「允许」）**

```bash
python3 "$ROOT/scripts/install_profile.py" \
  --root "$ROOT" \
  --pymobiledevice3-python "$(command -v python3)"
```

* 安装成功后脚本会列出设备上的描述文件并确认 `local.ios-adblock.dns*` 已存在。
* 手机会提示「安装描述文件」→ 点允许 → 可能要输入锁屏密码。

**备选：扫码安装（不需要 pymobiledevice3/数据线）**

把 `$ROOT/state/install_card.png`（或 `$ROOT/state/qr.png`）展示给用户：
用 iPhone「相机」扫码 → 点链接 → Safari 下载 → 设置 → 通用 → VPN 与设备管理 → 安装。
Agent 可以用 Markdown 图片或 `present` 把这张卡展示给用户。

**备选：手动输入地址**

`$ROOT/state/profile.json` 里的 `profile_url`，在 iPhone Safari 打开即可下载。

### 4.4 验收

| 检查 | 方法 |
|---|---|
| 描述文件已装 | iPhone 设置 → 通用 → VPN 与设备管理 里能看到「iOS 去广告 DNS」 |
| 手机流量在过滤 | AdGuard 面板 `http://127.0.0.1:3000` → 查询日志出现手机产生的域名；或 `tail -f $ROOT/logs/queries.jsonl` |
| 拦截生效 | 面板/日志里广告 SDK 域名（`gdt.qq.com`、`pangolin-sdk-toutiao.com`、`open.e.kuaishou.cn`…）显示被拦截 |
| 服务健康 | `$ROOT/scripts/status.py` |

---

## 5. 模式 B：公共 DoH（手机独立，不依赖电脑）

### 5.1 选择公共 DoH

| 服务 | DoH URL | 说明 |
|---|---|---|
| AdGuard DNS（默认） | `https://dns.adguard-dns.com/dns-query` | 国际知名、稳定；国内部分网络握手较慢（可用 `status.py` 实测） |
| 18Bit DNS（国内） | `https://doh.18bit.cn/dns-query` | 国内速度快、规则偏中文广告；第三方个人服务，隐私需用户自行判断 |
| 其它 | 任意 RFC 8484 DoH | 用户自备 |

切换前先测延迟/可用性（下面测的是 DoH 端点握手耗时，几百毫秒内为好）：

```bash
curl -s -o /dev/null -w "connect=%{time_connect} total=%{time_total}\n" \
  "<DoH_URL>?dns=AAABAAABAAAAAAAAA3d3dwdleGFtcGxlA2NvbQAAAQAB"
```

### 5.2 生成并安装描述文件

```bash
python3 "$SKILL_DIR/scripts/bootstrap.py" \
  --mode public \
  --public-doh "https://dns.adguard-dns.com/dns-query" \
  --profile-name "去广告 DNS"
```

然后二选一安装：

* 无线/USB 推送：`python3 "$ROOT/scripts/install_profile.py" --root "$ROOT" ...`
* 把 `$ROOT/profiles/current.mobileconfig` 隔空投送/AirDrop 到 iPhone → 设置里安装

> public 模式没有可访问的 profile 下载地址，所以**不生成二维码**，这是正常现象。

---

## 6. 验证清单（必须做）

1. `status.py`：服务状态 / 隧道 / DoH 实测（广告域名 → `0.0.0.0`，正常域名放行）。
2. iPhone 设置里能看到描述文件，状态「已安装」。
3. 让用户打开 1~2 个带开屏广告的 App 实测。
4. 提醒用户：**不要同时装多个 DNS 描述文件**，否则解析行为可能互相覆盖。

---

## 7. 日常维护与故障处理

| 现象 | 处理 |
|---|---|
| 描述文件装了但广告还在 | ① 确认没有同时开 Tailscale/其他 VPN（它们可能接管 DNS）；② 看 AdGuard 日志里该 App 的域名是否被拦；③ 该 App 可能是自家广告域名（DNS 天然去不掉） |
| 手机突然上不了网 | 描述文件里 `AllowFailover=true` 会在 DNS 服务器不可达时回退系统 DNS；用电脑跑 `status.py` 看隧道是否已被 Cloudflare 回收 |
| 隧道地址变了 | `status.py` 里 tunnel 与 profile.json 的 URL 不一致时，重新生成/推送描述文件：`python3 "$ROOT/scripts/install_profile.py" --root "$ROOT" ...`（守护进程已自动重建 profile/QR/card） |
| LaunchAgent 起不来 / 读不到文件 | 安装根目录在 TCC 保护目录（桌面/文档/下载）；把 `--root` 换到 `~/Library/Application Support/...` |
| 端口被占用 | `bootstrap.py --ports ...` 自动顺延；或手动改 `<root>/config.json` 后重启服务 |
| `pymobiledevice3` 安装失败 | 用 Python ≥3.10 的环境 + `pip install --only-binary :all: pymobiledevice3`；编不动 cryptography 时直接走二维码安装 |
| 手机弹窗点了允许但脚本说没装上 | 手机可能锁屏；解锁后重跑 `install_profile.py`，或在设置里确认描述文件 |
| 过滤器添加失败/规则为空 | AdGuard Home 首次下载列表较慢；等 1~2 分钟后 `status.py` 复测，或在面板里手动刷新 |

重启/停止服务：

```bash
launchctl kickstart -k gui/$(id -u)/local.ios-adblock     # 重启
launchctl print gui/$(id -u)/local.ios-adblock            # 查看状态
```

卸载：

```bash
"$ROOT/scripts/uninstall.sh"            # 停服务 + 删 LaunchAgent，保留数据
"$ROOT/scripts/uninstall.sh" --purge    # 连数据一起删
# 别忘了在 iPhone 上移除描述文件（设置 → 通用 → VPN 与设备管理）
```

---

## 8. 安全与隐私（必须主动告诉用户）

* 自建模式：手机 → Cloudflare 隧道的 DNS 查询是 TLS 加密的；**Cloudflare 边缘能看到查询元数据**，但解析、规则、日志都在用户本机。`$ROOT/logs/queries.jsonl` 只在本机。
* 公共模式：所有 DNS 查询经过第三方服务商，用户需自行评估其可信度。
* DoH 桥在公网隧道上是一个「开放解析器」：URL 随机不可猜、风险低，但介意的话可以随用随关（`uninstall.sh` 或 `launchctl bootout`）。
* 本 skill 不会上传任何用户数据；`queries.jsonl` 可随时删除。
* 只改 DNS，不越狱、不装 App、不需要 Apple 开发者账号。

---

## 9. 给用户的交付话术（模板）

> 已经给你装好了：手机上多了一个「iOS 去广告 DNS」描述文件，DNS 查询会走[你的 Mac / 公共去广告 DNS]过滤，广告 SDK 域名解析成 0.0.0.0，开屏广告拉不到素材就会退回普通启动页。
>
> 能去掉：大多数中小 App、工具类、游戏的开屏广告。
> 去不掉：淘宝/抖音/知乎/微博/小红书这类自家域名下广告的大 App。
> 如果某个 App 出现「网络异常」或登录问题，告诉我，我给它加白名单。
