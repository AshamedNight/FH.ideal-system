# 步骤 03 · 审稿 P1 结构性建议 · 交接

- 状态：**进行中**（UiSurface 4.1 已完成；OCR 暂放）
- 基线：`main` / `0.3.2-dev.236`；当前分支 `ci/p0-ime-api-20261223` @ `288f282`（工作区有未提交改动，本文记录的是这些改动里的 UiSurface 部分）
- 范围：只做方案稿 **4.1 UiSurface 抽象**（`ReplyRunner` 侧读路径）。**不做** 4.2 多信号融合、4.3 版本指纹安全模式、**不做 OCR（P2，已拍板暂放）**、不切 `CaptureService`/`MainActivity`
- 验收条件：`verify_mock_platform.py`、`mock_from_dump.py` 全绿；沙盒 A/B 链路（读→判→填→确认）行为与改前一致；「空实现」的 `UiSurface` 能让上层单测脱离 Android 跑起来

## 改动记录

- 2026-12-25 新建 `app/src/main/java/com/autoreply/app/platform/surface/`：
  - `UiSurface.kt`：接口（`pageKind` / `messages(root, scrollToBottom, keepTail)` / `inputBox` / `sendButton` / `profileSignature`）+ `SurfaceResult<T>`（value/confidence/source/evidence）+ `SurfaceSource`（TREE/NOTIFY/CLIPBOARD/VISION/NONE）+ `PageKind`（CHAT/LIST/SEARCH/UNKNOWN）。
    - **参数 `root` 定为 `AccessibilityNodeInfo?`（可空）**：方案稿原文非空；但 JVM 单测里没法构造 `AccessibilityNodeInfo`（`android.jar` 桩会抛 not mocked），可空才能让 `EmptySurface` 与单测跑起来。代价：`TreeSurface` 各方法开头多一句 `root == null` 保护。
  - `TreeSurface.kt`：**原样委托** `NodeQuery`（`isChatPage`/`listUnreadRow`/`messageListPage`/`searchInputNode`/`readMessages`/`inputBox`/`findSendButton`/`sendAnchor`），不写新判据、不改阈值；`messages` 把 `scrollToBottom`/`keepTail` 透传下去。
  - `EmptySurface.kt`：空实现——`pageKind=UNKNOWN`、`messages=空列表`（source=NONE, confidence=0）、`inputBox/sendButton=null`、`profileSignature=""`。
- 2026-12-25 改 `app/src/main/java/com/autoreply/app/platform/ReplyRunner.kt`：
  - `runOnMain` 在 `if (profile == null) {...}` 之后加 `val surface: UiSurface = TreeSurface(profile)`（在 profile 已非空之后，否则编译不过）；
  - 6 处 `NodeQuery.readMessages(...)` 改为 `surface.messages(...).value ?: emptyList()`（:180 `var messages`、:212 `again`、:231 `alt`、:316 `messages=`、:488 `scrolled`、:955 `curMsgs`）；
  - `deliver(...)` 新增参数 `surface: UiSurface = TreeSurface(profile)`；`runOnMain` 里的 `deliver` 调用传 `surface = surface`，`runGreetOnly` 里的 `deliver` 调用传 `surface = TreeSurface(profile)`。
- 2026-12-25 新建 `app/src/test/java/com/autoreply/app/UiSurfaceTest.kt`：3 个 JUnit（`EmptySurface` 空读/带 profile 签名/`SurfaceResult` 默认置信度），不碰 `AccessibilityNodeInfo`，可 JVM 直跑。
- 2026-12-25 新建 `tools/verify_ui_surface.py`：6 节判据（文件存在 / 接口方法齐 / TreeSurface 委托 + 透传 / ReplyRunner 无直呼 + 声明为接口类型 + 构造位置 / EmptySurface 语义 / **NodeQuery.kt 仍 3547 行** / 单测不碰节点）。挂 `tools/precheck.sh` 第 108 节。
- 2026-12-25 改 `tools/verify_ime_collapse.py`、`tools/verify_greet_only.py`：两处判据原先按源码文本锚定 `NodeQuery.readMessages` 的调用；`ReplyRunner` 改写法后同步判据（`surface.messages` 或 `readMessages` 都算；锚点改为「var messages 那一行」）。
- 2026-12-25 改 `.github/workflows/build.yml`：`Relay behavior checks` / `Secret hygiene` 之后新增 `Precheck (tools/precheck.sh)` 步骤（用户拍板「可以进」）。

## 验证

- `python tools/verify_ui_surface.py`：全过（6 节）。
- 反向验证 5 条（改坏 → 变红 → 还原）：
  1. `TreeSurface.messages` 不再委托 `NodeQuery.readMessages` → FAIL（2 处）
  2. `ReplyRunner` 留一处直呼 `NodeQuery.readMessages` → FAIL
  3. `EmptySurface.pageKind` 改成 `PageKind.CHAT` → FAIL
  4. `TreeSurface` 丢掉 `keepTail` 透传 → FAIL
  5. `ReplyRunner` 的 `surface` 不声明为 `UiSurface` → FAIL
- `gradle :app:compileDebugKotlin`：BUILD SUCCESSFUL
- `gradle :app:assembleDebug`（带 KEYSTORE_* 环境变量）：BUILD SUCCESSFUL
- `gradle :app:testDebugUnitTest`：成功（`P0PolicyTest` 3 + `UiSurfaceTest` 3 = 6，全绿）
- `bash tools/precheck.sh`（PYTHONUTF8=1）：**全部通过**（108 节；约 2 分钟）
- `node relay/selftest.js`：170/0
- `python tools/verify_signing.py`、`verify_p0_security_lines.py`：仍全过
- **模拟器实测（2026-12-25 12:30）**：AVD `autoreply`（emulator-5554），装 debug + 两个假平台；`am start` 启动演示 → 读路径 `surface.messages` 正常（日志「记忆：这个名字还没有事实」「提问：…」「无障碍写入被 App 覆盖（说点什么…）」）；logcat 无 FATAL/NullPointer/UiSurface 异常；`shared_prefs/autoreply.xml`、`files/log/run-20261225.log`、`files/chatlog`（空）均正常；HOME 首页「读屏服务：已连接 / 通知读取：已授权」，演示运行中状态正常。
  - 演示本身仍卡 `fail code=TARGET_LOST`（「看不到目标界面：前台是 null」）——**与上一轮相同的 AVD/A11y 环境问题**（`rootInActiveWindow`/`windows` 返回 null），非本次改动引起。
  - 已知环境坑：`adb shell am start -n com.autoreply.app/.ui.SettingsActivity` 会报 `SecurityException: not exported`（shell uid 无权限，**非 App 崩溃**；从桌面入口 `monkey -p com.autoreply.app -c LAUNCHER 1` 启动即可）；`am force-stop` 后需重跑 `tools/local-dev.sh wire`；`local-dev.sh demo` 写的小 prefs 会被 App 旧内存 SP 写回覆盖（绕法：关无障碍 → force-stop → 立刻写 prefs → wire → am start）。

## 风险与接手下一步

- `NodeQuery.kt` **一行未动**（3547 行），43 个按文本锚定它的 verify 不受影响；`verify_ui_surface.py` 第 5 节把行数钉成判据。
- `TreeSurface.inputBox/sendButton/pageKind` 已实现但**尚无上层调用**；`CaptureService`（158 处 `NodeQuery.`）与 `MainActivity` 仍直呼 `NodeQuery`。
- `profileSignature()` 现在是 `profile.pkg` 占位（真指纹属 4.3）。
- 判据同步：`verify_ime_collapse.py` / `verify_greet_only.py` 的文本锚点已从 `NodeQuery.readMessages` 放宽到「`surface.messages` 或 `readMessages`」；以后若再改这行的写法，两处一起看。
- 未提交：本步改动都在工作区（含前几轮未提交），尚未 commit/push。
- **下一步（P1 其他项）**：4.2 多信号融合置信度（`NodeQuery` 改造）、4.3 版本指纹 + 安全模式；`CaptureService` 拆分属第 2 条；OCR 按拍板暂放（P2）。
