# 架构与实现说明

## 1. 为什么是 DNS 描述文件

iPhone 上能全系统生效、免费、无需越狱的方案只有「加密 DNS（DoH）」描述文件：

- iOS 不允许第三方 App 使用无障碍自动点击，所以没有「跳过广告」类 App；
- 越狱工具有版本限制，不适合普通用户；
- 代理 App（Shadowrocket / Loon 等）的 MITM 规则效果最好，但需要付费 App + 装证书；
- DNS 描述文件是 Apple 官方支持的「加密 DNS」能力（`com.apple.dnsSettings.managed` 载荷），
  装一次即可作用于 Wi-Fi 与蜂窝网络、所有 App。

代价：DNS 只能按**域名**过滤，App 用自家域名下发广告时无法区分广告与正文。

## 2. 组件

| 组件 | 文件 | 作用 |
|---|---|---|
| 安装器 | `scripts/bootstrap.py` | 创建目录、下载二进制、写配置、装 LaunchAgent、生成描述文件、自检 |
| 守护进程 | `scripts/supervisor.py` | 管理 AdGuard Home / DoH 桥 / cloudflared 三个子进程；隧道地址变化时重建描述文件；健康检查与自愈 |
| DNS 引擎 | AdGuard Home（下载） | 过滤规则引擎，监听 `127.0.0.1:<adguard_dns>` |
| DoH 桥 | `scripts/doh_bridge.py` | 把公网 DoH 请求转给本机 AdGuard Home；托管描述文件/二维码/状态页/查询日志 |
| 隧道 | cloudflared（下载） | 把 `127.0.0.1:<bridge>` 暴露成 `https://<random>.trycloudflare.com` |
| 描述文件 | `scripts/make_profile.py` | 生成 `com.apple.dnsSettings.managed` 的 `.mobileconfig` |
| 安装卡 | `scripts/make_card.py` | 把描述文件 URL 生成二维码 + 步骤说明的 PNG |
| 推送 | `scripts/install_profile.py` | 通过 usbmuxd/pymobiledevice3 把描述文件推到 iPhone（USB 或无线） |
| 状态 | `scripts/status.py` | 服务、隧道、DoH 实测、查询统计、设备在线状态 |
| 卸载 | `scripts/uninstall.sh` | 停服务、删 LaunchAgent、可选清数据 |

## 3. 数据流（自建模式）

```
iPhone --DoH(HTTPS)--> Cloudflare edge --tunnel--> cloudflared
        --> 127.0.0.1:<bridge> (doh_bridge.py)
        --> 127.0.0.1:<adguard_dns> (AdGuard Home)
        --> 上游 DNS (223.5.5.5 / 119.29.29.29)
```

1. iOS 读取描述文件后，把所有 DNS 查询发到 `https://<tunnel>/dns-query`（RFC 8484，POST/GET）。
2. Cloudflare 终止 TLS（证书由 Cloudflare 提供，iOS 直接信任），把明文 HTTP 转发给 cloudflared。
3. cloudflared 转发给本机 DoH 桥。
4. DoH 桥把 DNS 报文转给 AdGuard Home（UDP，必要时 TCP 重试）。
5. AdGuard Home 按规则返回 `0.0.0.0`（拦截）或上游解析结果。
6. DoH 桥把原始 DNS 响应返回给 iPhone，并记录一行查询日志（含真实客户端 IP）。

## 4. 关键设计

### 4.1 `AllowFailover = true`

描述文件的 DNS payload 里显式写入该字段。当隧道/本机服务不可达时，iOS 会回退系统 DNS：

- 手机不会断网（只是广告过滤暂时失效）；
- 隧道地址被 Cloudflare 回收时，用户最多「广告回来了」，不会「网都上不了」。

### 4.2 端口

| 端口 | 默认 | 绑定 |
|---|---|---|
| AdGuard DNS | 5353 | 127.0.0.1 |
| AdGuard Web | 3000 | 127.0.0.1 |
| DoH 桥 | 8053 | 127.0.0.1 |

`bootstrap.py` 会检测占用并自动顺延；端口写在 `<root>/config.json` 里，所有脚本共享。

### 4.3 隧道地址变化

Cloudflare Quick Tunnel 的域名不保证永久（被回收、cloudflared 重启都会变）。`supervisor.py` 的做法：

1. 持续解析 `logs/cloudflared.log` 中的 `https://xxx.trycloudflare.com`；
2. 发现地址变化 → 调用 `make_profile.py` + `make_card.py` 重建描述文件/二维码/安装卡；
3. 在 `state/supervisor.json` 中记录当前地址；
4. 公网可用性连续 3 次失败 → 重启 cloudflared 换一个新地址。

> 描述文件里的 URL 不会自己变，所以地址变化后需要在 iPhone 上**重装一次描述文件**。
> `status.py` 会同时显示隧道地址和描述文件里的地址，方便发现不一致。

### 4.4 macOS TCC 与安装位置

LaunchAgent 读取 `~/Desktop`、`~/Documents`、`~/Downloads` 时会触发 TCC 限制
（`PermissionError: Operation not permitted`）。因此默认安装到：

```
~/Library/Application Support/ios-adblock
```

`bootstrap.py` 会对不安全的 `--root` 给出警告。

### 4.5 LaunchAgent 与 `--no-launchd`

- 默认：写 `~/Library/LaunchAgents/local.ios-adblock.plist`，`launchctl bootstrap` 加载，开机自启、崩溃自启。
- `--no-launchd`：后台进程方式启动 supervisor（调试/容器环境用），pid 写入 `state/supervisor.pid`，`uninstall.sh` 会清理。

supervisor 会读取 `state/children.json` 杀掉上一轮残留的子进程，避免端口冲突。

### 4.6 过滤规则

启动后通过 AdGuard Home HTTP API 添加：

- `anti-AD`（国内广告规则，约 9.5 万条）
- `AdGuard DNS filter`（约 19 万条）
- 自定义「广告 SDK 根域名」规则（穿山甲、优量汇、快手联盟、京东 DSP、TopOn、Sigmob、Unity、AppLovin 等）

并轮询 `/control/filtering/status`，确认规则真正加载（首次下载可能较慢）。

## 5. 安全边界

- DoH 桥只监听 `127.0.0.1`，公网入口是 Cloudflare 隧道；URL 随机不可猜。
- AdGuard Home Web 面板也只监听 `127.0.0.1`，无需鉴权（本机可访问）。
- 描述文件不包含任何账号信息，仅一个 DoH URL + 显示名。
- 不修改系统代理、不装证书、不越狱。

## 6. 备选方案对比

| 方案 | 效果 | 成本 | 依赖 |
|---|---|---|---|
| 本 skill（DNS） | 中等（第三方 SDK 广告基本消失） | 免费 | 自建需电脑常开 |
| 代理 App + MITM 规则 | 高（50%~99%） | 付费 App + 证书 | 手机端配置复杂 |
| 越狱插件 | 高 | 越狱风险 | 系统版本限制 |
