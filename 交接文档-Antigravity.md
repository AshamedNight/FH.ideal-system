# Antigravity 交接文档 · AutoReply 项目

> **最后更新**：2026-12-19 21:45  
> **代码基线**：`main` @ `8266f88` + 半自动/手动每小时上限放行补丁（本机 `:app:assembleDebug` 编译通过，88/88 校验脚本全绿）  
> **配套知识库**：`D:\zsk`（Obsidian Karpathy LLM Wiki，与本仓库独立存放，通过 `tools/sync_zsk_personas.py` 双向对账编译，同步规范见 `D:\zsk\outputs\同步书-zsk与autoreply闭环.md`）  
> **协作分工**：多 Agent 协作开发（另一协作线主攻多平台 dump 接入 / BOSS & 58 / Soul / 总后台与发布；Antigravity 负责架构诊断、回复质量与人设体系升级、知识库闭环、风控审计与改造方案落地）。

---

## 一、项目速览与铁律（接手必读）

- **形态**：Android 社交与招聘平台辅助回复 App（Kotlin，内置 11 个真实平台：抖音 / 心遇 / 同城夜聊 / 欢友 / 他趣 / 爱聊 / 伊对 / 觅友 / BOSS 直聘 / 58 同城 / Soul），通过无障碍服务读屏 + 自带极简输入法（`AutoReplyImeService` / 简输入）写入草稿；他趣/觅友等摘树平台走通知 + 复制即触发 + 打招呼降级链路。
- **产品铁律**：
  1. **默认模式永远不代点发送文字**（只填草稿，发送由人点）；语音条采用 `dispatchGesture` 长按平台「按住 说话」录用户真声。唯一例外是出厂默认关闭的「全自动演示」（二次确认 + 条数/时长双闸 + 平台每日硬上限 + 夜间静默 + 熔断护栏）。
  2. **零第三方依赖**：不引 androidx / Material / OkHttp / Gson，网络/JSON/SQLite/UI 全部用 Android 原生 API。
  3. **本机可编译、可跑模拟器**：`D:\android-local` 已装好 JDK 17 + Android SDK + Gradle 8.2 + AVD + 固定签名密钥 `autoreply.p12`（**别再写本机编译不了**）。本地编译命令参考 `tools/local-dev.sh`，正式发布包仍走 GitHub Actions。
  4. **提交前必须跑预检 + 反向验证**：`tools/precheck.sh` 已扩至 **96 步**（Windows 下可用 `python` 批量跑全部 `tools/check_*.py` + `tools/verify_*.py`、`voice_profile.py`、`export_voice_golden.py --check`、`mine_corpus.py --selfcheck`）；**新增 `verify_*.py` 必须配 `_rev_*.py` 反向破坏验证**，且直接用 `:app:assembleDebug` 验真编译。
  5. **Kotlin 编译期高频注意项**：
     - SQLite `selectionArgs` 中时间戳/数字必须显式 `.toString()`，写库走后台线程；
     - **带尾随 lambda 的函数（如 `runOnce(..., onDone = ...)`）新增默认参数必须放在 lambda 参数之前**；
     - **会被重新赋值的非空局部变量必须用 `?: run { ...; return }` 声明为非空类型**；
     - **块注释 / KDoc 内严禁出现 `/*` 或 `*/`**；
     - **字符串模板 `$var` 紧跟汉字必须加花括号 `${var}汉字`**，且 Kotlin lambda 不支持 `vararg`；
     - **relay `adminPage()` 模板字符串**：严禁裸反引号和单反斜杠 `\n`；
     - **VoiceCheck 安全约束**：`VoiceCheck.kt` 调 `engine.oocOf(sample, "", burst = true)` 时 `lastOtherText` 为空，任何依赖对方原话的 `oocOf` 判据在 `lastOtherText.isBlank()` 时必须直接跳过。
  6. **保护上游 Prefix Cache**：`ReplyEngine.buildSystem()` 必须保持字节稳定（字段与条目固定顺序、追加只往末尾加），任何按轮次/概率/时间/关系阶段/软钩子变化的内容一律放 `buildUser()`。
  7. **隐私与目录边界**：默认不落盘聊天原文（`ChatLogStore` 默认关）；`素材/` 在 `.gitignore` 内绝不入库；`D:\zsk` 保持独立在仓库外（防止 `raw\` 隐私素材误入 Git）；**根目录当前有未跟踪的 vlog 素材（8 个 `.mp4`、`vlog/`、`制作清爽明亮vlog参考讨论.miora`），提交代码时切勿 `git add .` 误带入库**。
- **项目记忆库**：`.workbuddy/memory/MEMORY.md`（精简硬约束）及每日 `.workbuddy/memory/YYYY-MM-DD.md` 记录全部踩坑与决策背景，排查前优先查阅最新日期日志。

---

## 二、截至 2026-12-19 的核心进展

### A. 回复质量升级 & `D:\zsk` 知识库闭环（12-12 ~ 12-19）
1. **人设 V2 体系 + 关系节奏 + 上下文扩容（`da4289e`）**：
   - `Persona.kt` / `ReplyEngine.kt` 支持 V2 扩展字段：`core_tension`、`strategies`、`topic_heat`（固定进 `system`）与 `relationship_stages`（`newbie`/`familiar`/`close`，仅命中档位进 `user`）；
   - 上下文扩容至最近 100 条（`CONTEXT_TURNS=50` + `OLDER_TURNS=50`），`SessionStore.digest` 扩至 10 条，接入 `Grounding.kt` 语义接地、`voice`/`emotion_pattern`、`mine_corpus.py`；
   - 「小陈同学」完成 V2 融合升级并清理旧版「小陈大夫」，同步更新 `voice_golden.json`。
2. **治敷衍与高聊欲防线（`1d5ef30`，precheck 第 69 步）**：
   - 收紧极短轮 `shortTurn`（概率 20%→10%，新手期/问句/情绪轮/对方 ≥7 字禁用）；
   - 新增非问句 **Soft Hook（软钩子）** 居中档位（`askMode==NONE` 且对方积极聊天时在 `user` 末尾轻推一句非问句接话引子，不破前缀缓存）；
   - `oocOf` 增设第 ⑤ 步 `isPerfunctoryReply` 纯敷衍拦截与 `PERFUNCTORY` 专用重写（豁免空原话/告别语/`COLD`/安慰场景）；
   - 放宽 `adaptiveMaxChars`，默认 `askGapMinutes` 从 `8 → 3` 分钟。
3. **Obsidian `D:\zsk` 闭环落地（`f5438c8` + `D:\zsk` 全量同步）**：
   - 确立 Karpathy LLM Wiki 无向量 RAG 离线编译路线（运行时 0ms 延迟）；
   - 新建 [tools/sync_zsk_personas.py](file:///c:/Users/19506/Desktop/jobpilot/autoreply/tools/sync_zsk_personas.py)（`--check` / `--write` / `--sync-root` / `--bootstrap`），`小张-淄博` 与 `小陈同学` 各自 5 文件（`00`~`40.md`）与 `assets/personas/*.json` 已实现 0 差异对齐。

### B. 平台扩展、半自动交互与发布基础设施（#219 ~ #229，至 `52de5b7`）
1. **分发与构建防翻车**：地址发现 `bootstrap.json` + `activeRelayUrl`（防 cpolar 随机域名失效）、`signing.json` 唯一签名指纹（防本机/CI 密钥分叉）、`version.json` 版本号单一真相（防降级安装）。
2. **招聘平台（BOSS 直聘 / 58 同城）**：搜索关键词逐岗打招呼/投递（60~150s 间隔）、BOSS 每 30 个查回复 + 固定话术 + 换微信开关、**`GreetQuota` 每日 50 个硬上限（9:00 刷新）+ 两包名同填自动互切**。
3. **Soul / 他趣 / 觅友 / 陌陌**：
   - 模拟打字 `Feature.TYPING_SIM`（1~3 字分段 90~260ms 上屏 + 标点停顿 + 四层防重复输入）；
   - 他趣/觅友打招呼模式 `GreetedStore` + `ClipboardPeerText` 过滤包名/代码垃圾；
   - Soul 普通聊天页 + 纯表情补 `[表情]` + 半自动「回列表/下一位」（`ListHopper`）+ 主页无障碍浮签「私聊打招呼」（`ProfileGreetBubble`，免悬浮窗权限）；
   - `PlatformCatalog` 内置平台自动检测 + 设置页勾选/首页单多平台运行选择；
   - 陌陌（`com.immomo.momo`）首批 3 份 dump 评估完成（列表可读、输入框可读可写、消息气泡为 WebView 需补普通文字气泡 dump）。

### C. 欢友封号复盘 + 风控四件套 & 半自动辅助解绑（`8266f88` 起，precheck 第 96 步）
1. **拟人化手势（`TextWriter.kt`）**：`tapNode` 节点安全区内 ±22%（≤14px，留 2px 边距）随机落点；`tapAt` 默认 ±6px 偏移 + 指尖微漂移（≤1.8px）+ **50~135ms** 随机按压时长；`swipeUpIn` 二次贝塞尔微弯轨迹 + **320~540ms** 随机时长。
2. **演示节奏与冷却护栏（`CaptureService.kt`）**：
   - 跨会话主间隔由 4~10s 收紧为 **35~90s** 随机（尊重更大的 `minGapSeconds`）+ **15% 长尾发呆停顿（30~120s）**，首页实时显示防风控倒计时；
   - 修复欢友/同城 `inputText == null` 导致 `typingDelayMs` 恒定 1.8s 的 Bug（回退用 `demoDraftText` 算真实字数，区间提至 2.4~12s）；
   - `recordPacerSent`（2s 去重）统一向 `PacerGuard` 记账，演示在预检/主循环/排下一轮接入每小时上限拦截与连发长冷却排程。
3. **交友/聊赚每日硬上限 + 夜间静默 + 强风控告警 + 半自动解绑（`ChatRiskGuard.kt` + `PacerGuard.kt` + `ReplyFlow.kt` + `ReplyRunner.kt` + `NodeQuery.kt`）**：
   - 高敏聊赚（欢友/同城夜聊）单日硬上限 **40 条**，其余交友平台 **60 条**（9:00 刷新、不受演示设置影响、沙盒 `com.mock.*` 豁免）；夜间静默窗口 **00:30–07:30**；
   - **全自动严管、半自动/手动不卡生成**：单日硬上限与每小时条数上限仅约束全自动演示（及后台自动触发）；上限停演示后，半自动连点与简输入面板点「生成下一条 / 换一句 / 打招呼 / 破冰」均不限条数、继续由人发送（平台真报警后的整段熔断 `haltedUntil` 始终照常拦）；
   - `riskBanner()` 扩充滑块/图形/人机验证、封禁、禁言、达上限等强告警短语（保留 ≤24 字防误报护栏）。
4. **标签中性化（`strings.xml`）**：`app_name` / `service_label` / `service_notify_label` 统一改为「简助 / 简助 界面辅助 / 简助 通知辅助」，去除「AutoReply / 自动回复」明牌字样（保留 `applicationId = "com.autoreply.app"` 兼容覆盖升级）。

---

## 三、当前待办与下一步方向

1. **真机实测新包**：重点核验防风控节奏倒计时、全自动达单日/每小时上限停演示后手动「生成下一条 / 换一句」可继续生成、欢友/同城随机落点命中率、Soul 浮签与防重复输入、以及内置平台自动检测弹窗。
3. **抓不到树平台的读侧破局（他趣 / 觅友 / 陌陌 WebView 气泡）**：
   - 若坚持零第三方依赖：评估 **Android 11+ `AccessibilityService.takeScreenshot()` 按需单帧 + 中转 VLM 读图直回**（最省维护，需确认隐私边界）；
   - 若坚持聊天图不离机：评估端侧 OCR（ML Kit / RapidOCR，见 [方案-他趣OCR评估.md](file:///c:/Users/19506/Desktop/jobpilot/autoreply/%E6%96%B9%E6%A1%88-%E4%BB%96%E8%B6%A3OCR%E8%AF%84%E4%BC%B0.md)）。
4. **人设升级与 `D:\zsk` 沉淀（按需）**：
   - 在 `D:\zsk\wiki\personas\小张-淄博\` 补齐 V2 字段（`core_tension` / `strategies` / `topic_heat` / `relationship_stages`）与 `10-事实库.md` 已知缺口，跑 `python tools/sync_zsk_personas.py --write --sync-root` 同步；
   - 后续如单人设 `knowledge[]` 超 20 条，再开启本地 `keys` + BM25 轻量按需召回进 `user`（保 `system` 前缀缓存）。
5. **独立换包名迁移（仅在确有需要时单开）**：若后续决定彻底改掉 `com.autoreply.app`，需同步更新 `app/build.gradle.kts`、`tools/local-dev.sh`、中转更新配置，并通知所有真机先导出数据后卸载重装。

---

## 四、核心文件快速定位

| 模块 | 文件 |
|---|---|
| 风控与配额护栏 | [ChatRiskGuard.kt](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/java/com/autoreply/app/core/guard/ChatRiskGuard.kt)、[GreetQuota.kt](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/java/com/autoreply/app/core/guard/GreetQuota.kt)、[PacerGuard.kt](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/java/com/autoreply/app/core/guard/PacerGuard.kt)、[DraftRisk.kt](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/java/com/autoreply/app/core/guard/DraftRisk.kt) |
| 拟人手势 / 输入法 / 平台目录 | [TextWriter.kt](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/java/com/autoreply/app/platform/TextWriter.kt)、[AutoReplyImeService.kt](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt)、[PlatformCatalog.kt](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/java/com/autoreply/app/platform/PlatformCatalog.kt)、[ProfileGreetBubble.kt](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/java/com/autoreply/app/platform/ProfileGreetBubble.kt) |
| 读屏主循环 / 选择器 / 平台配置 | [CaptureService.kt](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/java/com/autoreply/app/capture/CaptureService.kt)、[NodeQuery.kt](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/java/com/autoreply/app/platform/NodeQuery.kt)、[profiles.json](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/assets/profiles.json) |
| 提示词 / 反敷衍 / 情绪 / 接地 / 记忆 | [ReplyEngine.kt](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt)、[Grounding.kt](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/java/com/autoreply/app/core/llm/Grounding.kt)、[Emotion.kt](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/java/com/autoreply/app/core/persona/Emotion.kt)、[SessionStore.kt](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/java/com/autoreply/app/core/memory/SessionStore.kt) |
| 人设资产与 `D:\zsk` 编译同步 | [sync_zsk_personas.py](file:///c:/Users/19506/Desktop/jobpilot/autoreply/tools/sync_zsk_personas.py)、[小陈同学.json](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/assets/personas/%E5%B0%8F%E9%99%88%E5%90%8C%E5%AD%A6.json)、[小张-淄博.json](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/assets/personas/%E5%B0%8F%E5%BC%A0-%E6%B7%84%E5%8D%9A.json)、[voice_golden.json](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/assets/voice_golden.json) |
| 96 步预检与本机联调 | [precheck.sh](file:///c:/Users/19506/Desktop/jobpilot/autoreply/tools/precheck.sh)、[verify_risk_guards.py](file:///c:/Users/19506/Desktop/jobpilot/autoreply/tools/verify_risk_guards.py)、[_rev_risk_guards.py](file:///c:/Users/19506/Desktop/jobpilot/autoreply/tools/_rev_risk_guards.py)、[local-dev.sh](file:///c:/Users/19506/Desktop/jobpilot/autoreply/tools/local-dev.sh) |

---

## 五、给下一个 Antigravity 会话的启动提示

1. 接手后先跑 `git log -n 5 --oneline` 和 `git status --short` 确认最新提交与工作区状态，顺手查看 `.workbuddy/memory/` 最新日期日志。
2. 改动 Kotlin 代码或内置人设后，跑全量 `tools/check_*.py` + `tools/verify_*.py`（含 `voice_profile.py` / `export_voice_golden.py --check`），新增校验必须配 `_rev_*.py` 反向破坏验证，并用本机 `D:\android-local\gradle\bin\gradle.bat :app:assembleDebug --offline --no-daemon` 验真编译。
3. 提交时按文件精确 `git add`，避开根目录未跟踪的 vlog 素材（`.mp4` / `vlog/` / `.miora`）及任何隐私素材。
