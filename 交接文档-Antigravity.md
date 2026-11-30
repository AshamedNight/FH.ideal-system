# Antigravity 交接文档 · AutoReply 项目

> **最后更新**：2026-11-30 11:55  
> **代码基线**：`main` @ `2cb41bb`（本地工作区干净，前 4 笔提交 `a15618f` / `41a15d4` / `b58f0a2` / `2cb41bb` 由 DeepSeek 落地）  
> **协作分工**：DeepSeek 负责日常编码落地与提交；Antigravity 负责架构诊断、Code Review、疑难排查、改造方案设计（用户需要时也可直接改码）。

---

## 一、项目速览与铁律（接手必读）

- **形态**：Android 社交平台自动回复辅助 App（Kotlin，支持心遇 / 同城夜聊 / 爱聊 / 他趣 / 抖音），通过无障碍服务读屏 + 自带极简输入法（`AutoReplyImeService`）写入草稿。
- **产品铁律**：
  1. **永远不代点发送文字**（只填草稿，发送由人点）；语音条采用 `dispatchGesture` 长按平台「按住 说话」录用户真声。
  2. **零第三方依赖**：不引 androidx / Material / OkHttp / Gson，网络/JSON/SQLite/UI 全部用 Android 原生 API。
  3. **本机无 JDK / Android SDK**：无法本地编译，出包走 GitHub Actions；**任何改码后必须跑 `bash tools/precheck.sh`**（共 14 步静态检查 + Python 逻辑复刻校验），且 SQLite `selectionArgs` 里时间戳必须显式 `.toString()`。
  4. **保护上游 Prefix Cache**：`system` prompt 必须保持字面稳定，任何按轮次/概率/时间变化的内容一律放 `user`。
  5. **隐私边界**：默认不落盘聊天原文（`ChatLogStore` 默认关），记忆库只存抽取后的事实、跟进项、统计与正样例。
- **项目记忆库**：`.workbuddy/memory/MEMORY.md` 及每日 `.workbuddy/memory/YYYY-MM-DD.md` 记录了全部踩坑与决策背景，排查前优先查阅最新日期日志。

---

## 二、截至 `2cb41bb` 的功能现状

1. **会话记忆体系（[SessionStore.kt](app/src/main/java/com/autoreply/app/core/memory/SessionStore.kt)、[FactExtractor.kt](app/src/main/java/com/autoreply/app/core/memory/FactExtractor.kt)、[ConversationMemory.kt](app/src/main/java/com/autoreply/app/core/llm/ConversationMemory.kt)）**
   - 内存滑动窗口 `ConversationMemory`（40 条/会话，32 会话，含尾部重叠 + 翻历史识别 + `lastReset` 联动清断句）。
   - SQLite `session_memory.db`：
     - `sessions` / `facts`（带 `confidence`、`src` 来源原文、`last_seen_at` 指数衰减，支持 [MemoryActivity.kt](app/src/main/java/com/autoreply/app/ui/MemoryActivity.kt) 查看/编辑/删除）。
     - `followups`（提取“她明天要面试”等有下文事件，到点强制在回复末尾跟进提问一次）。
     - `reply_stats`（最近 500 条：记录我发出消息与对方是否回复/回复长度，**数据层已通，UI 未做**）。
     - `good_replies`（最近 200 条：对方回 ≥ 6 字时自动沉淀我方原话，生成时召回 3 条塞进 `user`）。
2. **方向判定与防回自己（P0 已落地，commit `a15618f`）**
   - [NodeQuery.kt](app/src/main/java/com/autoreply/app/platform/NodeQuery.kt) 改为四档判定：`id 前缀` → [EchoGuard.kt](app/src/main/java/com/autoreply/app/core/guard/EchoGuard.kt) 回声表 → `avatarOnLeft` 同行头像 → `doubleMarginIsOther` 双边留白。
   - [CaptureService.kt](app/src/main/java/com/autoreply/app/capture/CaptureService.kt) 补齐：5 秒防抖期满补检（`scheduleDeferredAutoCheck`）、对方插话清 `DraftQueue`。
   - [ReplyDedup.kt](app/src/main/java/com/autoreply/app/core/guard/ReplyDedup.kt) 指纹加入我方上一条文本；[SentTracker.kt](app/src/main/java/com/autoreply/app/core/guard/SentTracker.kt) `justSent` 按会话隔离。
3. **拟真度与回复率（P1/P2 部分落地，commits `41a15d4` / `b58f0a2`）**
   - [小陈大夫.json](app/src/main/assets/personas/小陈大夫.json) 已剥离 17 条女号/撒娇话术（备份在根目录 `素材-女方话术备份.json`），`rules` 11 → 4 条，去除了回复句尾句号，长度只给上限。
   - [Persona.kt](app/src/main/java/com/autoreply/app/core/persona/Persona.kt) 已有 `never_say` 字段；[ReplyEngine.kt](app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt) 已有 AI 套话检测重写（`slopOf`）、4 种递球方式、分层姿态控制。
   - [TopicBank.kt](app/src/main/java/com/autoreply/app/core/llm/TopicBank.kt) 已重写为低门槛钩子（二选一 / 轻猜 / 画面 / 共鸣），淘汰查户口题库。
4. **发语音条（commits `36a24f3` / `7423a74`）**
   - 面板支持自动点击输入框左侧模式切换键 → 收键盘 → `dispatchGesture` 长按「按住 说话」6 秒录用户真声。

---

## 三、本次 Code Review 发现的 4 个实锤隐患（优先修）

> 以下是审查 DeepSeek 刚提交代码（`a15618f`..`b58f0a2`）时直接读源码发现的问题，**尚未修复**：

1. **`NodeQuery.avatarOnLeft()` 向上遍历深度不够，心遇上实际永远返回 `null`**
   - 位置：`app/src/main/java/com/autoreply/app/platform/NodeQuery.kt:303`（`while (cur != null && depth < 4)`）。
   - 证据：对照 `心遇dump.txt`（L47–55 / L75–84），消息 `TextView` 往上到整行容器 `[0, y1, 1080, y2]` 隔了 **5 层 parent**（`depth = 0,1,2,3,4`）。当前 `depth < 4` 在 `depth = 3` 停下，刚好差一层，导致第 3 档同行头像在心遇上永远不命中，全靠第 4 档双边留白兜底。
   - 修法：放宽到 `depth < 7`（向下搜头像的 `d < 3` 也建议放到 `d < 4`），并在 `tools/verify_xinyu_dump.py` 里把 `avatarOnLeft` 纳入验证。

2. **`good_replies` 召回按 `peer` 隔离，导致新会话永远召回为空、同会话易复读**
   - 位置：`app/src/main/java/com/autoreply/app/core/memory/SessionStore.kt:598-610`。
   - 现状：`WHERE pkg=? AND peer=? AND created_at>?`。
   - 问题：`good_replies` 是模仿**“我自己怎么说话”**的语感池，按单人隔离会导致和新人聊天永远拿不到正样例，而和同一个人聊又把刚才对他说过的话塞回 prompt 引发复读。
   - 修法：改为跨 `peer` 查（例如按 `pkg` 或全局最近 30 天，优先排除当前 `peer` 最近刚说过的句子，或按关键词相关性挑选 3 条）。

3. **`CaptureService` 在主线程直接写 SQLite**
   - 位置：`app/src/main/java/com/autoreply/app/capture/CaptureService.kt:976`（`SessionStore.rememberSent`）及 `markReplied` 调用处。
   - 问题：`maybeAutoReplyOnChange()` 运行在无障碍服务主线程，直接同步写 SQLite 存在卡顿/ANR 风险（违反项目“SQLite 不落主线程”约定）。
   - 修法：丢进轻量后台线程（或单线程 `ExecutorService`）异步落库。

4. **`SessionStore` 清理遗漏 + 人工确认事实被规则覆盖**
   - 位置：`app/src/main/java/com/autoreply/app/core/memory/SessionStore.kt:280-294`、`613-630`。
   - 问题：
     - `forget()` 和 `clear()` 漏删了新增的 `reply_stats` 和 `good_replies` 两张表；
     - `observe()` 对 `facts` 仍是无条件 `CONFLICT_REPLACE`，用户在「会话记忆」页手动改成 `confidence = 1.0f` 的事实，下一轮若对话里还留着旧句子，会被规则覆盖回错误值；
     - `ReplyRunner.kt:298-299` 仍是先 `digest()` 后 `observe()`（顺序可对调）。

---

## 四、明确未做的待办（下一阶段 Backlog）

1. **P1-3：原生多轮 `messages` 数组 + 合并连续同向气泡 + 采样参数可配**
   - `LlmClient.kt` 目前仍是单条 `user` 文本 + 写死 `temperature = 0.8`（无 `frequency_penalty`）。
   - 改动涉及 `ReplyEngine.buildUser` 拆分为 `[system, ...history(user/assistant), tailUser]` 并新增 `LlmClient.chat(messages, temp, freqPenalty)`。需安排在可跑 CI 验证的批次一次做完。
2. **P1-2 剩余：多轮真实对话切片 `dialogues`**
   - 等用户提供 3~4 段本人真实聊天的 4~6 轮脱敏对话切片后，加入 `Persona` Schema 并渲染进 `system`。
3. **P2-3：沉默破冰按钮（`reengage`）**
   - 在输入法面板加「破冰」入口，给 `ReplyRunner.runOnce` / `ReplyFlow.decide` 增加 `reengage: Boolean = false`，允许在距我方上一条发送超阈值（如 >2h）时绕过“最后一句是我发的”拦截，结合 `SessionStore` 事实生成不带怨气的换话题破冰句。
4. **P3-1 剩余：回复率统计 UI**
   - `SessionStore.statsOf()` 已就绪，需在设置页或 `MemoryActivity` 展示各会话/各开场白的发出数、回复数与回复率，便于淘汰低效开场白。
5. **会话记忆进阶（跨会话断层 + 滚动摘要）**
   - `ConversationMemory.merge()` 在同 `peer` 发生视口断层时目前仍走 `cached.clear()`，可改为保留尾部 + `[中间省略]` 软拼接，并在 `CaptureService` 读屏时被动同步；
   - 长期可按需引入“切会话/每 8 轮后台异步滚动摘要”存 `sessions.summary`，记下对方非结构化事实 + 我方承诺过的细节。

---

## 五、核心文件快速定位

| 模块 | 文件 |
|---|---|
| 无障碍监听 / 自动触发 / 发语音 | `app/src/main/java/com/autoreply/app/capture/CaptureService.kt` |
| 节点读取 / 方向四档判定 | `app/src/main/java/com/autoreply/app/platform/NodeQuery.kt` |
| 主链路调度（读→记→判→填） | `app/src/main/java/com/autoreply/app/platform/ReplyRunner.kt` |
| 5 层决策链 / 防回自己门禁 | `app/src/main/java/com/autoreply/app/core/guard/ReplyFlow.kt` |
| 回声表 / 去重 / 发送检测 | `core/guard/EchoGuard.kt`、`ReplyDedup.kt`、`SentTracker.kt` |
| 提示词拼装 / 套话重写 / 提问 | `app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt` |
| HTTP 客户端（OpenAI 兼容） | `app/src/main/java/com/autoreply/app/core/llm/LlmClient.kt` |
| 内存窗口 / SQLite 记忆与统计 | `core/llm/ConversationMemory.kt`、`core/memory/SessionStore.kt`、`FactExtractor.kt` |
| 话题库 / 人设模型与内置人设 | `core/llm/TopicBank.kt`、`core/persona/Persona.kt`、`assets/personas/小陈大夫.json` |
| 平台选择器配置 | `app/src/main/assets/profiles.json` |
| 预检脚本（14 步） | `tools/precheck.sh`、`tools/verify_xinyu_dump.py` |

---

## 六、给下一个 Antigravity 会话的启动提示

1. 接手后先跑 `git log -n 5 --oneline` 确认用户或 DeepSeek 是否有新提交，并核对第三节 4 个隐患是否已被修掉。
2. Windows 环境里 PowerShell 无内置 `bash`，若需跑预检可用 Git Bash 路径或直接 `python tools/verify_*.py` 逐项验证。
3. 切记不要破坏 `system` 前缀缓存，所有改动前先看 `MEMORY.md` 的约束清单。
