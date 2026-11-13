# 故障排查

> 通用诊断命令（先收集这些信息再问别人）：
>
> ```bash
> ROOT="$HOME/Library/Application Support/ios-adblock"
> python3 "$ROOT/scripts/status.py" --root "$ROOT"
> launchctl print gui/$(id -u)/local.ios-adblock | head -20
> tail -n 50 "$ROOT/logs/supervisor.log"
> tail -n 50 "$ROOT/logs/cloudflared.log"
> tail -n 50 "$ROOT/logs/adguardhome.log"
> ```

## 安装阶段

### `launchctl bootstrap failed` / 服务起不来

1. 看 `~/Library/Logs/LaunchAgents` 不存在也没关系，直接看 plist 里的日志路径：
   `<root>/logs/launchd.err.log`。
2. 最常见原因：**安装根目录在 TCC 保护目录**（桌面/文档/下载）。
   launchd 代理读取这些目录会得到 `Operation not permitted`。
   解决：默认根目录（`~/Library/Application Support/ios-adblock`）重新安装。
3. 端口被占用：`bootstrap.py` 会自动顺延；若手动改过 `config.json`，记得重启服务。

### `AdGuard Home did not come up`

```bash
tail -n 100 "<root>/logs/adguardhome.log"
```

- 若提示 `this is the first launch of adguard home; you must run it as administrator`：
  说明 `<root>/adguard/AdGuardHome.yaml` 没写成功（配置缺失）。重新跑 `bootstrap.py --force`。
- 若端口冲突：`lsof -nP -iTCP:<port>` 找到占用进程。

### 下载失败（GitHub 连不上/很慢）

手动下载后复用：

```bash
python3 scripts/bootstrap.py \
  --adguard-bin /path/to/AdGuardHome \
  --cloudflared-bin /path/to/cloudflared
```

AdGuard Home 需要与配置模板匹配的版本（默认 `v0.107.80`），见 `bootstrap.py` 里的 `PINNED_ADGUARD`。

## 过滤不生效

### 描述文件装了，但开屏广告还在

按顺序排查：

1. **其他 VPN 接管了 DNS**：iPhone 上开 Tailscale / 其他 VPN / 私人中继时，系统 DNS 可能被它们覆盖。
   关掉再试。
2. **该 App 用自家域名下广告**：看 AdGuard 查询日志里该 App 的域名有没有出现。
   出现了但没被拦 → 需要把域名加进自定义规则；没出现 → DNS 层管不到。
3. **规则还没加载**：`status.py` 或 AdGuard 面板看 filter 条数；首次启动要下载几 MB 规则。
4. **描述文件没生效**：iPhone 设置 → 通用 → VPN 与设备管理 → 确认描述文件状态；
   可以移除后重装一次。

### 手动加/去白名单

AdGuard 面板 → 过滤器 → 自定义规则 / 用户规则；或 API：

```bash
# 添加自定义拦截
curl -s -XPOST http://127.0.0.1:3000/control/filtering/set_rules \
  -H 'Content-Type: application/json' \
  -d '{"rules":["||example-ad.com^"]}'
```

## 网络/隧道

### 手机突然上不了网

描述文件带 `AllowFailover=true`，正常会自动回退系统 DNS。
若真的断网：

1. 在 iPhone「设置 → 无线局域网 → 当前网络 → 配置 DNS」里改回「自动」，或临时移除描述文件。
2. 电脑上 `status.py` 看隧道是否被 Cloudflare 回收（`public_tunnel_ok=false`）。
3. 守护进程会在连续失败 3 次后自动重启 cloudflared；等 1~2 分钟后重启描述文件。

### 隧道地址变了，怎么恢复

```bash
ROOT="$HOME/Library/Application Support/ios-adblock"
python3 "$ROOT/scripts/status.py"       # 对比 tunnel 与 profile url
python3 "$ROOT/scripts/install_profile.py" --root "$ROOT"   # 重装描述文件（手机需在线）
```

守护进程已自动重建 `profiles/current.mobileconfig`、`state/qr.png`、`state/install_card.png`。

### Cloudflare 隧道老是断

Quick Tunnel 本来就是临时服务，断/被回收是正常的。
长期使用建议：自备域名 + Cloudflare Named Tunnel（需要 Cloudflare 账号），
把固定 URL 写入 `<root>/config.json` 的 `tunnel_url_override`，supervisor 会直接使用它。

## iPhone 安装

### 无线/USB 推送失败

```bash
ROOT="$HOME/Library/Application Support/ios-adblock"
python3 "$ROOT/scripts/install_profile.py" --root "$ROOT" --list
```

- 没有设备：iPhone 解锁、与 Mac 同 Wi-Fi 并开启「无线同步」（Finder 里勾选），或插数据线。
- 有设备但装不上：手机会弹「安装描述文件」，需要点允许并输入锁屏密码。
- 报 `pymobiledevice3` 缺失：`pip install --only-binary :all: pymobiledevice3`（建议 Python ≥ 3.10），
  或用 `--pymobiledevice3-python /path/to/python` 指定已有环境。
- 实在装不上就走二维码（`state/install_card.png`），不需要数据线和 pymobiledevice3。

### 提示「描述文件安装失败 / 未验证」

- iOS 18 起，手动安装的描述文件在「设置 → 通用 → VPN 与设备管理」里需要点「安装」并输入密码；
- 一个设备**只保留一个 DNS 描述文件**，多个会冲突：先移除旧的（比如别的去广告描述文件）再装。

## 卸载

```bash
ROOT="$HOME/Library/Application Support/ios-adblock"
"$ROOT/scripts/uninstall.sh"          # 停服务 + 删 LaunchAgent
"$ROOT/scripts/uninstall.sh" --purge  # 连数据一起删
```

iPhone：设置 → 通用 → VPN 与设备管理 → 移除对应的 DNS 描述文件。
