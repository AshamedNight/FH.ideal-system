# AutoReply 工程交接 · P0 复验

- **基线**：`main` / `51c9e2c` / `0.3.2-dev.236`。提交之后已有其他 Agent 的 P0、场景模式和评测改动；本轮在它们上面继续；首次远程 CI 的测试分支和提交见 [01B](01B-首次远程CI.md)，未升版本或发布。不要把素材、本地资料或配置一起提交。
- **审阅依据**：12/22 脱敏归档与工作区并不完全相同；上一轮验证记录见 `本轮历史记录-2026-12-23.md`，不要与下面的本轮实测相加。
- **最新进度（12/24）**：[01C 预检 17 项](01C-预检17项.md) 已通过；[01D 平台与匿名会话](01D-平台与匿名会话验收.md) 待真机与 API 26 新用例。
- **当前判断**：三组补丁已落地。Relay 本地行为测试和 Android API 34 回归通过；后续设备及 CI 进展见 [01A 复验](01A-IME-API26-CI复验.md)。远程 CI 详见 [01B](01B-首次远程CI.md)，真实平台和发布前验证仍未完成。暂不做大拆分。

## 2026-12-23 · 本轮改动与验证

| 组 | 做了什么 | 实测结果 |
|---|---|---|
| ① Android 时序 | `ReplyRunner` / `NodeQuery` / `CaptureService` 共用挂起式回读。450/400/250 ms 延时真的让出主线程；恢复时检查运行代次、窗口、聊天页与身份线索。停止、解绑、销毁使旧读取及待交付草稿失效；面板只由折叠它的那次任务恢复。 | API 34 模拟器 `scheduled_read` 通过：等待时主线程可处理排队任务，失效后不继续旧读取。后续已补假平台 IME 回路，见 01A。 |
| ② Relay / SQLite | Relay 先验请求体、再同步准入/预占；上游结束或失败只结算一次。新增来源信息跟请求绑定；只淘汰必要数量的符合条件的设备。损坏账本拒绝空库启动，解压异步且限制输出与并发。`SessionStore` 升到 v9，兼修旧 v8 未建索引；保留最新冷却时间，刷新事实不改使用次数或人工事实；不依赖 SQLite 3.24 UPSERT。 | `node relay/selftest.js` **163 通过 / 0 失败**；API 34 `sqlite_upgrade` 通过：新装、v4/v7/v8 升级、索引、冷却及事实计数。API 26 模拟器后续已通过，非实体机。 |
| ③ 模型 / UI / CI | `ReplyRequest` 保留单份聊天记录，并把最后一组对方连发放入最终 user 消息（上一轮去重后可能遗漏）。仅空正文且 `finish_reason=length` 提额一次，常规生成+重写合计最多三次，失败重试的 token 纳入成功草稿统计。风控按交易语境、人设口癖与通用敷衍分流；设置滚动等待布局；问答助手读生效人设来源。CI 加 Relay、自测密钥检查和 Android JVM 行为测试。 | API 34 `model_wire`、`plugin_cards`、`settings_scroll` 均通过；本地 JUnit **3 通过**。假上游无真实模型请求；实际生成质量与费用未复测。 |

## 2026-12-23 · 进行中，未封存

工作区整理已完成，见 [整理与复查记录](工作区整理记录.md)。当时完整预检未通过，以下为历史基线；最新结果见 01C、01D。

## 复验入口

- Relay：Node 22 执行 `node relay/selftest.js`，只用本机端口、临时账本和假上游，不使用生产配置。
- JVM：`gradle :app:testDebugUnitTest`。本机已补齐依赖，Gradle 正式运行 `P0PolicyTest`（3/3）。GitHub Actions 首次运行见 [01B](01B-首次远程CI.md)。
- Android：`gradle :app:assembleDebug :app:assembleDebugAndroidTest :mockplatform:assembleChatADebug -Pp0DeviceTest -PevalBuild`。该选项仅给 debug 加 `.p0test` 后缀并使用 debug 签名，不覆盖现有正式 App。安装 app / androidTest APK 后执行 `adb shell am instrument -w com.autoreply.app.p0test.test/com.autoreply.app.P0DeviceChecks`，看 `failures=0`。本轮 API 34 共 5/5；IME 独立运行见 01A。
- 额外：`git diff --check` 与 Relay JS 语法检查通过。Python 3.12.14 + Git Bash 执行 `bash tools/precheck.sh` 返回 1；凭据与个人路径检查 115 个文件、0 处命中。

### 已于 01C 处理：8 个预检脚本共 17 项失败

`tools/verify_*.py` 按以下后缀单跑，修复后再跑完整预检。不要把静态报错直接等同于线上故障，也不要跳过失败项。

- 演示流程（8 项）：`demo_guards` 3、`send_anchor` 1、`demo_cool` 1、`demo_recover` 2、`demo_boxtext` 1。沿 `batchStep` 的委托调用核对未读、切会话前的草稿和冷却行为。
- 回读（8 项）：`read_rescue` 3、`bottom_guard` 5。后者仅抽取 `batchStep` / `runOnce` 函数体，需追踪挂起回读后的重新取根、翻页和到底确认顺序。
- 现场包（1 项）：`incident` 仍要求 `gunzipSync`，而 Relay 已改用异步 `zlib.gunzip`。验证 gzip 正常、畸形、超限与并发释放，不应退回同步解压。

## 下一位接手

1. 先看 01D，复跑 API 26 新增匿名用例，连接真机验证正式平台。
2. 上线前备份 Relay 账本，确认门户反代下来源桶是否共享；现有实现不信任转发头。原子替换不等于断电耐久，单进程内的额度预占也不等同于多实例共享额度。先跑 CI，再用固定题集对比模型质量/费用。
3. P1 尚未系统清理：服务其他异步任务与线程、备份及明文策略、WebView 导航、APK 发布前校验等。不要把 P0 的局部代次校验当成已解决全部服务生命周期问题。
