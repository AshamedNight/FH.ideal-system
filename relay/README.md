# relay —— 分发用的模型中转

一个文件、零依赖（只用 Node 内置模块）、跑在哪都行。

## 它解决什么

分发出去的 APK 里**没有真实 Key**，只有一枚"设备令牌"。真正调模型接口的是中转，
Key 只在中转所在的机器上。所以：

| 你的要求 | 谁保证 | 成员设备能绕过吗 |
|---|---|---|
| 超额当天停用 | 中转的账本 | 不能（不在同一台机器） |
| Key 隐藏且不可复制 | 中转持有 Key | 不能（设备上压根没有） |
| 本机决定是否上调额度 | 本机调 `/admin/quota` | 不能（要 `ADMIN_TOKEN` 口令） |
| 换令牌 = 全员旧包失效 | 换 `SHARED_KEY` 即可 | 不能（旧 key 服务端直接拒） |

## 跑起来（先在本机验）

```bash
cd relay
node selftest.js                 # 39 项断言，不联网、不花钱
node relay.js keygen             # 生成一把 SHARED_KEY
UPSTREAM_KEY=sk-xxx node relay.js
curl http://127.0.0.1:8021/healthz   # 只回 {"ok":true}，不泄露任何信息
```

`selftest.js` 覆盖：无令牌、伪造令牌、正常放行、上游失败不计数、额度用尽 429、
另一台设备不受影响、调额后立刻恢复、**pinned 假 key 模式**、**穿透转发但无口令被拒**、
签名模式签发与校验。改中转之后先跑它。

## 端口：为什么是 8021

之前的内网穿透就是按 `0.0.0.0:8021` 起的，relay 默认端口对齐它，省得每次改。
`0.0.0.0` 是**服务端监听地址**（"谁都可以连进来"），不是别人手机里填的地址 ——
成员设备填的是穿透后的**公网域名**（或局域网下手机的 IP），这点最容易搞混。

**2026-12-24 起，监听地址默认是 `127.0.0.1`（回环）**，不再是 `0.0.0.0`。
`relay.js` 如果绑定非回环地址（`HOST=0.0.0.0` 或局域网 IP）而 **`AUTH_MODE` / `ADMIN_TOKEN` 至少有一个没设**，
会**直接拒绝启动**（退出码 1）—— 原来只打警告。要充分到公网：显式 `HOST=0.0.0.0`，
并且 `AUTH_MODE`、`ADMIN_TOKEN` 都设上。启动脚本（`start-termux.sh` / `start-windows.bat`）
里都已经这么配。

WiFi 和流量两种网络都能用：穿透隧道在服务端，客户端设备不感知网络切换。

## 手机（Termux）

```bash
pkg install nodejs
# 把 relay/ 整个目录拷到手机，改 start-termux.sh 里的四个值
bash start-termux.sh
```

`start-termux.sh` 默认就是分发形态：`PORT=8021`、`AUTH_MODE=pinned`，
`SHARED_KEY` / `ADMIN_TOKEN` / `UPSTREAM_KEY` 三项要填。

**装在 Termux 里的坑**（都踩过）：

- Android 12+ 必须用 [F-Droid](https://f-droid.org/packages/com.termux/) 或 GitHub 版。
  Play 商店那个有未修复的崩溃，不是配置问题。
- 监听要写 `0.0.0.0`（脚本里已经是），只写 `127.0.0.1` 别人连不进来。
- `termux-wake-lock` 只管 CPU 不休眠，**不管 ROM 清后台**。还要去电池设置里给 Termux
  开"不受限制"，并在多任务界面锁住它。

## 怎么让别的手机访问到

手机在运营商 NAT 后面，没有公网入口，必须穿透。**已经跑通的方案：你现有的
`0.0.0.0:8021` 穿透**，relay 直接对齐这个形态，不用换工具。

其他路线（备用）：

| 方式 | 成员端要装东西 | 国内可达 | 副作用 | 成本 |
|---|---|---|---|---|
| 同一 WiFi 直连 | 否 | 仅局域网 | —— | 0 |
| ngrok | 否 | 可用 | 免费版域名每次变 | 免费 |
| 花生壳 / natapp | 否 | 稳 | 免费版限速限流量 | 免费起 |
| frp | 否 | 稳 | 需要一台 VPS | 一台机器 |
| Tailscale | **是，每台都要装** | 稳 | ⚠️ 系统出现 VPN，交友 App 可能读到并标记 | 免费 |

> 成员手机**不装任何东西、不连 VPN** 是硬要求 —— 所以上表里需要客户端装软件的方案
> 只在紧急时用。

**先从局域网验**：`curl http://<手机IP>:8021/healthz`。这一步通了，说明中转本身没问题，
剩下的只是"怎么把端口暴露出去"。

## 分发模式（pinned：固定假 key）——推荐

成员设备的界面上**看不到任何 key、也没有可填 key 的输入框**。做法：

1. 中转端：`AUTH_MODE=pinned`，`SHARED_KEY` 设一把随机串（`node relay.js keygen`）
2. 打 APK 前：把穿透后的公网地址和 SHARED_KEY 填进
   `app/src/main/assets/distribution.json` 的 `relayUrl` / `sharedKey`，`enabled` 改 `true`；
   可选再填 `model`（例如 `deepseek-chat`）—— 填了成员就改不了模型名，
   免得被改成上游不认的名字、报错看起来像中转坏了
3. 装到成员手机后：

   - 设置页模型段变成三行只读说明（中转地址、设备编号、额度），**没有输入框可改**
   - App 自动生成一个 16 位 `deviceId`（藏在内部，界面上只显示后四位性质的信息）
   - 实际发给中转的令牌 = `deviceId.SHARED_KEY`，成员看到"已由组织统一接入"即可

4. 管理端：

   ```bash
   node relay.js devices                     # 看每台设备今天用了多少（按 deviceId 区分）
   curl -X POST http://127.0.0.1:8021/admin/quota \
     -H 'Content-Type: application/json' \
     -H "X-Admin-Token: <ADMIN_TOKEN>" \
     -d '{"id":"d1a2b3c4d5e6f7","limit":60,"note":"老张"}'
   ```

5. **一键吊销**：换一把 `SHARED_KEY` 重启中转，所有旧包同时失效；新包填新 key。

防呆设计：`distribution.json` 里 `enabled`、`relayUrl`、`sharedKey` **三项同时填齐**
才进入分发模式，漏填一项就回退到普通模式（不然装上就是"连不上又不让填"的死局）。

## 客户端怎么配（非分发模式）

App 里：

- 接口地址 → `https://<穿透域名>/v1`
- API Key → 设备令牌

`LlmClient` 不用改，它本来就是"OpenAI 兼容 + Bearer"。

## 管理

```bash
node relay.js devices                                   # 每台设备今天用了多少
curl -X POST http://127.0.0.1:8021/admin/quota \
  -H 'Content-Type: application/json' \
  -H 'X-Admin-Token: 你的口令' \
  -d '{"id":"a1b2c3d4e5f6","limit":60,"note":"老张"}'
```

管理接口的鉴权：**设了 `ADMIN_TOKEN` 就只认请求头**（不管请求从哪个 IP 来）；
没设才退回"只认 127.0.0.1"。这个先后顺序很重要 —— 穿透隧道转发进来的请求，
到达 relay 时源地址是 `127.0.0.1`，"只认本机"在穿透场景下会被整个打穿，
所以公网部署**必须设 `ADMIN_TOKEN`**。

**2026-12-24 起**：绑定非回环地址（`HOST=0.0.0.0` / 局域网 IP）而没设 `ADMIN_TOKEN`（或
`AUTH_MODE`）时**拒绝启动**，不再只是打警告。回环限本机时仍可省。

## 三种授权模式

- `AUTH_MODE=pinned`（分发推荐）：令牌 = `<deviceId>.<SHARED_KEY>`，key 固定在
  中转端，设备界面不显示、不可改。换 key = 全员吊销。
- `AUTH_MODE=open`（默认）：设备自己生成 id 就能用，自动建档、按默认额度发。
  朋友间分发够用；代价是改包能刷出新 id。
- `AUTH_MODE=signed`：id 必须带上 `HMAC(SECRET, id)`，由你签发：
  ```bash
  SECRET=xxx node relay.js issue a1b2c3d4e5f6
  ```
  改包刷不出有效令牌（SECRET 不在成员设备上），但每台设备要你手动发一次令牌。

## 计费真相

deepseek-chat 一条回复约 1000 token ≈ ¥0.002。30 条/天/设备 ≈ 每天 5 分钱，
100 台 ≈ ¥150/月。所以这道锁的意义是**授权与控制**，不是省钱。

## 应用内更新（2026-12-13）

成员设备不用再手动装包：App 自己来中转问版本、自己下、自己弹系统安装。

### 中转这边

两条接口（**暂不校验令牌**，2026-12-24 拍板：先用「中转只监听 127.0.0.1 + 穿透/门户域名白名单」
挡住公网扫描，令牌化留到和设备端 `UpdateChecker` 一起改，理由见 relay.js 里那段注释）：

```
GET /v1/update         → {"code":42,"name":"0.1.0-dev.42","size":1745959,
                          "sha256":"...","url":"/v1/update/apk","notes":"构建 #42"}
GET /v1/update/apk     → 以附件下发那个 APK（Content-Type: application/vnd.android.package-archive、
                          Content-Disposition: attachment; filename="app-<code>.apk"、Cache-Control: no-store；Content-Length 给足）
```

包从哪来，两条路，任选：

1. **自动**（推荐）：设 `GH_REPO`
   ```bash
   UPSTREAM_KEY=sk-xxx GH_REPO=你的用户名/你的仓库 node relay.js
   ```
   中转每 `UPDATE_SYNC_MIN`（默认 60）分钟去 GitHub Releases 的
   `latest/download/` 拉一次 `update.json` 和 APK，落到 `APK_DIR`。
   你只管打 tag 出包，别的都不用做。

2. **手动**：把 CI 出的两个文件丢进 `APK_DIR`（默认 `relay/apk/`）
   ```
   apk/app-42.apk        ← 文件名里的数字就是 versionCode，必须和包内一致
   apk/update.json       ← 可选；没有就从文件名取版本号
   ```
   手动这条路在**手机连不上 GitHub** 时是唯一能用的（中转那台机器连不上、
   或者你根本不想让它连）。

### 客户端这边

设置 → 版本更新：

- **检查并下载新版本** —— 只下，不装
- **检查、下载并让系统安装** —— 下完直接交系统安装器
- **自动检查更新**（默认开）：每 6 小时问一次，**只查不下**，查到在日志里说一句
- **装的时候自动点「安装」**（默认**关**）：读屏去点系统安装界面的按钮。
  签名校验、权限清单一样不少，它只是替你按那一下

更新地址不单独配：从上报地址推（`.../v1/beat` → `.../v1/update`）。
分发版还有 relayUrl 兜底，所以**只要 App 能生成回复，就能拿到新版本**。

### 自己验证（不用等手机）

```bash
APK_DIR=./apk node relay.js &
curl -s localhost:8021/v1/update                  # 看有没有读到包、code 对不对
curl -sO localhost:8021/v1/update/apk             # 下下来（响应头带 attachment/app-<code>.apk 与 no-store）
sha256sum app-42.apk                              # 和 /v1/update 给的 sha256 对一下
```

### 两个最容易踩的

- **签名必须一致**：中转只能发和手机上那个包**同一把签名**的 APK。
  唯一允许的证书指纹钉在仓库根 `signing.json`；本机 `local-dev.sh`、`publish`、CI
  三处都按它校验，不一致直接拒绝出包/拒绝发布。2026-12-17 之前 CI 与本机各用一把，
  混着发系统只会说「签名不一致 / 应用未安装」，一个字都不提签名。
  换密钥时三处同步：`signing.json`、本机 `autoreply.p12`（`tools/local-dev.sh` 用）、
  GitHub Secret `KEYSTORE_B64`（该 p12 的 base64）+ `KEYSTORE_PASS`，并通知全员卸载重装一次。
- **versionCode 必须单调递增**：CI 用 `github.run_number`，天然递增。
  手动往 `APK_DIR` 丢包时文件名里那个数字要**比手机上现有的大**，
  否则设备端会判「已是最新」。

## 本机（Windows）跑中转

不用 `KEY=value node relay.js` —— 那是 bash 语法，这台机器是 PS 5.1：

```bat
cd relay
copy relay.env.example relay.env
rem 用记事本或 VS Code 打开 relay.env，填三个值
start-windows.bat
```

启动后窗口会把 端口 / APK 目录 / 更新源 全写出来。

**relay.js 更新之后只要重启这个窗口**（Ctrl+C 停，再跑一次）。
Node 没有热加载；但往 `relay/apk/` 里丢新包**不用重启**，
`/v1/update` 每次现读目录。

两个坑（都实测过）：

- **不要写 `UPSTREAM_KEY=sk-xxx node relay.js`**：PS 5.1 会把它当成命令名，
  环境变量一个都不生效 —— relay 起来了却每个请求 500，
  报错看着像「上游 Key 失效」。
- **relay.env 必须 CRLF**：LF-only 的文件会让 `for /f` 吞掉第一条数据行，
  实测的症状是 UPSTREAM_KEY 整行消失。启动脚本会提示这一句，
  `tools/verify_relay_launcher.py` 守着。

从 Termux 搬到本机的时候，两件东西要单独迁：

1. `relay-data.json`（账本）—— 不搬的话，每台设备今天的用量从 0 重新算。
2. 穿透 —— 手机填的公网域名是穿透给的，穿透在哪台机器上跑，
   就指向那台机器的 127.0.0.1:8021。换机器就要换穿透的一端。
