# 安全与隐私

## 1. 这个 skill 会改动什么

在 Mac 上：

- 新建安装目录（默认 `~/Library/Application Support/ios-adblock`）
- 下载并运行 `AdGuard Home`、`cloudflared` 两个可执行文件
- 写一个 LaunchAgent：`~/Library/LaunchAgents/local.ios-adblock.plist`（开机自启）
- 监听三个**仅本机**（`127.0.0.1`）端口：AdGuard DNS / AdGuard Web / DoH 桥
- 把 DoH 桥通过 Cloudflare Quick Tunnel 暴露成一个随机 HTTPS 域名

在 iPhone 上：

- 安装一个 DNS 描述文件（`com.apple.dnsSettings.managed`），把系统 DNS 指向上述 DoH 端点
- 不装 App、不越狱、不装证书、不改代理

## 2. 数据在哪里

| 数据 | 位置 | 说明 |
|---|---|---|
| DNS 查询日志 | `<root>/logs/queries.jsonl` | 只记录被拦截的域名 + 时间 + 客户端 IP（公网 IP）；可随时删 |
| AdGuard 查询日志/统计 | `<root>/adguard/work/data/` | 本机 SQLite |
| 描述文件 | `<root>/profiles/current.mobileconfig` | 只有一个 DoH URL 与显示名，不含账号信息 |
| 隧道地址 | `<root>/state/tunnel_url.txt` | 公开 URL（随机不可猜） |
| 守护进程状态 | `<root>/state/supervisor.json` | 健康状态 |

**没有**任何数据上传到第三方；skill 本身不发起遥测。

## 3. 隐私权衡

### 自建模式

```
iPhone --TLS--> Cloudflare edge --tunnel--> 你的 Mac
```

- 手机到 Cloudflare 是标准 TLS（证书由 Cloudflare 提供），链路加密；
- Cloudflare 作为隧道边缘能看到**元数据（谁在何时查询了什么域名）**——这一点和用任何公共 DoH 服务类似；
- 解析、过滤规则、日志全部在你本机，不经过第三方解析器；
- 如果要连 Cloudflare 元数据都避免，可改用 Tailscale 内网 / 自建带证书的域名（超出本 skill 默认范围）。

### 公共模式

```
iPhone --TLS--> 公共 DoH 服务商（如 AdGuard DNS / 18Bit）
```

- 所有 DNS 查询经过服务商，按其隐私政策处理；
- 优点是不依赖你的电脑；
- 选择前建议看服务商口碑与隐私条款。

## 4. 公网暴露面

自建模式下 DoH 桥是一个公网可访问的 DNS 解析器（URL 随机、HTTPS）：

- 风险较低（无认证、只返回 DNS 结果，不能执行代码）；
- 但严格来说属于「开放解析器」，可能被他人滥用（例如放大攻击的层面有限，因为 DoH 基于 HTTPS/TCP）；
- 介意的话可以：不使用时 `uninstall.sh` 停掉，或只在需要时启动；
- 也可以给 cloudflared 配 Cloudflare Access / 自有域名 + WAF（进阶，需要 Cloudflare 账号）。

## 5. 权限与合规

- 不需要 root：AdGuard Home 用非特权端口（默认 5353），DoH 桥用 8053，cloudflared 普通用户运行。
- LaunchAgent 以当前用户身份运行，不提升权限。
- iPhone 端只是 DNS 设置，不涉及企业 MDM、不涉及监管（非 supervised 设备手动安装即可）。
- 遵守当地法律法规；不要用它绕过法律禁止的内容管控。

## 6. 清理

```bash
ROOT="$HOME/Library/Application Support/ios-adblock"
"$ROOT/scripts/uninstall.sh" --purge     # 停服务 + 删 LaunchAgent + 删数据
```

iPhone：设置 → 通用 → VPN 与设备管理 → 移除 DNS 描述文件。

删除后系统 DNS 恢复为运营商/路由器下发，广告过滤随之消失。

## 7. 已知限制

1. DNS 层过滤不能区分「广告接口」和「正文接口」，自家域名下广告的 App 拦不到。
2. 多个 DNS/VPN 配置可能互相覆盖（Tailscale、其他去广告描述文件）。
3. Cloudflare Quick Tunnel 地址不保证永久，变化后需重装描述文件（`AllowFailover` 保证不断网）。
4. 自建模式要求 Mac 开机且联网。
