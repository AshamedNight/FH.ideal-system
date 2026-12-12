# Antigravity 交接文档 · AutoReply 项目

> **最后更新**：2026-12-12 12:50  
> **代码基线**：`main` @ `d41ea39`（含总后台面板/现场包/健康度/每日汇总、720/1080 机型自动发送修复、爱聊系统灰框救援、五格开场白）；**工作区含未提交的回复质量升级改动**（语义接地 `Grounding.kt`、语料挖掘 `mine_corpus.py`、`voice`/`emotion_pattern`、以及本轮新建的人设模板 V2 扩展字段 + 轻量 3 档关系节奏 + 上下文扩容 + 「小陈同学」V2 融合升级与旧版清理）  
> **协作分工**：多 Agent 协作开发（另一协作线主攻总后台 / 自动发送与真机读屏兜底；Antigravity 负责架构诊断、回复质量与人设体系升级、Code Review 及改造方案设计）。

---

## 一、项目速览与铁律（接手必读）

- **形态**：Android 社交平台自动回复辅助 App（Kotlin，支持心遇 / 同城夜聊 / 爱聊 / 伊对 / 他趣 / 觅友 / 欢友 / 抖音），通过无障碍服务读屏 + 自带极简输入法（`AutoReplyImeService`）写入草稿；他趣/觅友等摘树且 `FLAG_SECURE` 平台走通知 + 复制即触发 + 自记账降级链路。
- **产品铁律**：
  1. **永远不代点发送文字**（只填草稿，发送由人点）；语音条采用 `dispatchGesture` 长按平台「按住 说话」录用户真声。唯一例外是默认关闭的「全自动演示」（二次确认 + 条数/时长双闸，只在自动演示整条链路时用）。
  2. **零第三方依赖**：不引 androidx / Material / OkHttp / Gson，网络/JSON/SQLite/UI 全部用 Android 原生 API。
  3. **提交前必须跑预检**：`tools/precheck.sh` 已扩至 **64 步**（Windows 沙箱内可直接用 `python` 批量跑 `tools/check_*.py`、`tools/verify_*.py`、`voice_profile.py`、`export_voice_golden.py --check`、`mine_corpus.py --selfcheck` 等）。
  4. **Kotlin 编译期高频踩坑（无本地编译或跨环境改码时必须人眼核对）**：
     - SQLite `selectionArgs` 中时间戳/数字必须显式 `.toString()`，写库走后台线程；
     - **带尾随 lambda 的函数（如 `runOnce(..., onDone = ...)`）新增默认参数必须放在 lambda 参数之前**；
     - **会被重新赋值的非空局部变量（如 `var root`）必须用 `?: run { ...; return }` 直接声明为非空类型**；
     - **块注释 / KDoc 内严禁出现 `/*` 或 `*/`**；
     - **Java 静态嵌套类在 Kotlin 子类里写全限定名**；
     - **字符串模板 `$var` 紧跟汉字必须加花括号 `${var}汉字`**，且 Kotlin lambda 不支持 `vararg`；
     - **API 34 平台可空注解**：如 `ClipData.Item.uri` 须 `mapNotNull { ... }.toTypedArray()`；
     - **relay `adminPage()` 模板字符串**：严禁裸反引号和单反斜杠 `\n`（须双反斜杠或用「」）。
  5. **保护上游 Prefix Cache**：`system` prompt 必须保持字面稳定（`few_shot`、`dialogues`、`core_tension`、`strategies`、`topic_heat` 固定顺序、绝不打乱），任何按轮次/概率/时间/关系阶段变化的内容一律放 `user`。
  6. **隐私边界**：默认不落盘聊天原文（`ChatLogStore` 默认关），`/素材/` 在 `.gitignore` 内绝不入库，记忆库只存抽取后的事实、跟进项、统计与正样例。
- **项目记忆库**：`.workbuddy/memory/MEMORY.md` 及每日 `.workbuddy/memory/YYYY-MM-DD.md` 记录全部踩坑与决策背景，排查前优先查阅最新日期日志。

---

## 二、截至 2026-12-12 的核心进展

### A. 已提交到 `main`（截至 `d41ea39`）
1. **前期基线（至 `05adaf5`）**：方向判定、会话记忆 SQLite（DB v7 含 `first_seen`/`details`/`followups`/`reply_stats`/`good_replies`）、原生多轮 `messages`、提问三模式、破冰、多发开场白续发、女娲/达尔文声音体检与棘轮、人设工坊进 App（支持从聊天记录导入）、分条盯输入框、引用气泡剥离。
2. **全自动演示与真机发送链路深度加固（12-05 ~ 12-12，`d41ea39`）**：
   - 同城/欢友自绘发送键落点与 `inputRowTail` 形状判据；草稿被平台清空后重放不重新生成 + 冷却自启动 + 手动粘贴等待；
   - 720 机型窄屏 `demoBoxHasText` 单一判据 + 列表页无红点按首行兜底 + `RunLog` 日志落盘 + 窗口轨迹 + 前台 1.5s 轮询；
   - 1080x2280 新机型（OPPO R15）`NodeQuery.sendTextButton()` 文案「发送」键优先 + 失败现场采集（`d41ea39`）；
   - 爱聊 `#system_info` 灰框占位识别与自动/手动双路自动上滑救援（`e81a6fc`）；
   - 多发开场白 3 格扩至 5 格（`GREETING_MULTI_SLOTS = 5`，填几条发几条，`c26407f`）。
3. **总后台看板（`relay/relay.js` + 设备心跳/现场包，`8ee1fc7`）**：
   - 设备五档状态 + `idleSec` 跨重启不撒谎 + 现场包 `/v1/incident` + 按机型健康度 + 按 `code` 统计影响台数 + 每日汇总横幅（邮件通道预留但不发信）。

### B. 工作区未提交：回复质量与人设体系升级（2026-12-06 ~ 12-12）
1. **另一协作线留存的回复质量底层改动（未提交）**：
   - **语义接地（`Grounding.kt`）**：拦截“问天气答吃饭”等答非所问，四类可枚举高频话题（天气/吃饭/几点/睡觉）命中即触发 `OFF_TOPIC` 重写；
   - **角色声音与脾气（`Persona.kt` + `Emotion.kt`）**：新增 `voice`（专属口头反应词/语气词/打字习惯）与 `emotion_pattern`（高兴/生气/委屈/累四档行为描写）；
   - **离线语料挖掘（`tools/mine_corpus.py` + `tools/mine.bat`）**：从手机导出的 `ChatLogStore` 日志里按“对方接话/口头禅/长度”打分回流高质量 `few_shot`。
2. **本轮 Antigravity 完成的 4 项架构与人设升级（未提交，64 步预检已对齐）**：
   - **选型结论固化**：
     - **RAG vs 纯文本聊天记录**：现阶段先不上重型 RAG，继续提纯高质量纯文本聊天记录扩充 `dialogues` / `few_shot`（吃满 `system` Prefix Cache 红利）；等单人设精选案例超 150~200 条或需挂载大体积业务文档时，再在服务端做「BM25 + 中文 Embedding API 轻量混合检索 → Top-K 塞 `user`」。
     - **Obsidian 评估**：Obsidian 本体无内置向量库，社区插件（如 Smart Connections）内置小模型中文差且无法直接作为 Android 生产后端服务；仅可当人类编辑/沉淀 `.md` 素材的前端工具，运行时 RAG 不应绑在 Obsidian 上。
   - **新建融合精简版人设模板 V2 + 引擎字段支持**：
     - 剥离“桃厂 111 灵魂引擎 V1.2”中不适合社交短句聊天的全部冗余（几十个浮点参数与七字段、括号动作描写、350 行伪 Python 代码、1~5 级亲昵/涉黄风险、250 分好感度公式、星火共鸣长模板），只抽取 4 个高价值维度融入现有 JSON 体系：
       - `core_tension`（核心反差，1~2 句）→ `buildSystem()` 紧跟 `identity`；
       - `strategies`（分场景做法与话术包装）→ `buildSystem()` 紧跟 `rules`；
       - `topic_heat`（`hot`/`cold` 话题冷热开关）→ `buildSystem()` 紧跟 `opinions`；
       - `relationship_stages`（`newbie`/`familiar`/`close` 三档分寸）→ 仅命中档位进 `buildUser()`。
     - 新增根目录模板：[人设模板-V2.md](file:///c:/Users/19506/Desktop/jobpilot/autoreply/人设模板-V2.md) 与 [人设模板-V2.json](file:///c:/Users/19506/Desktop/jobpilot/autoreply/人设模板-V2.json)。
   - **轻量级 3 档关系节奏全链路落地**：
     - `SessionStore.relationStage()` / `classifyStage()` 按客观累计消息数与认识天数自动判档：`newbie`（≤8 条且 <2 天）/ `familiar`（9~25 条或满 2 天）/ `close`（≥26 条或满 3 天）；无昵称返回空串防串人；
     - 修复 `SessionStore.observe()` 覆写 `msg_count` 导致重启后聊天深度倒退的问题（改为 `maxOf(prev.second, turns.size)`）；
     - 贯通 `SessionStore` → `ReplyRunner` / `MainActivity` → `ReplyFlow` → `ReplyEngine.buildUser()`（放 `user` 端不破缓存）。
   - **上下文太短系统性扩容**：
     - `ConversationMemory.kt`：`MAX_TURNS` `60 → 120`、`MAX_SESSIONS` `32 → 48`、`OVERLAP_MAX` `6 → 8`；
     - `ReplyEngine.kt`：`CONTEXT_TURNS` `32 → 50`、`OLDER_TURNS` `24 → 50`、`OLDER_CHARS` `26 → 36`（总覆盖深度达 100 条 / 约 40~50 轮），`buildHistory` 同步覆盖最近 100 条气泡；
     - `SessionStore.kt`：`digest(limit)` `6 → 10`。
   - **「小陈同学」V2 融合升级 & 旧版清理**：
     - 确认原「小陈大夫」与新「小陈同学」为同一人设，**已删除旧版** `app/src/main/assets/personas/小陈大夫.json` 与 `人设-小陈大夫.json`；
     - 生成新版 [app/src/main/assets/personas/小陈同学.json](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/assets/personas/小陈同学.json) 与根目录 [人设-小陈同学.json](file:///c:/Users/19506/Desktop/jobpilot/autoreply/人设-小陈同学.json)：融合云南曲靖师宗 + 文山高中 + 七兄妹排老三住校勤工俭学 + 158cm/46kg 爱笑反差穿搭 + 学医淄博实习毕业 + 济南历城华山 + 中律捷流量运营认知 + 务实重品质且尊重他人花钱自由的消费观 + 不接受被剥夺选择权底线；彻底剔除“老谢”剧本绑定（`老谢` 入 `taboo_words`）、另有所属、男女代词混用、2006 出生冲突、植物残留与书面采访腔；保留 5 段真实多轮 `dialogues` + 扩充至 36 条 `few_shot`（总样本 66 条，均长 13.4 字，p90 26 字，0 破功）并重算 [app/src/main/assets/voice_golden.json](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/assets/voice_golden.json)。
   - **新增校验**：[tools/verify_persona_v2.py](file:///c:/Users/19506/Desktop/jobpilot/autoreply/tools/verify_persona_v2.py) 已接入 `tools/precheck.sh`（第 64 步），同步更新 `tools/verify_memory_merge.py`；25 项核心静态与逻辑校验全绿。

---

## 三、新会话优先待办

1. **统一提交工作区未提交的回复质量升级改动并打新包**：
   - 工作区目前集中了 `Grounding.kt`、`mine_corpus.py`、`voice`/`emotion_pattern`、以及本轮 V2 人设字段 + 3 档关系节奏 + 上下文扩容 + 「小陈同学」升级 + `voice_golden.json` 更新，建议先跑一次完整 `bash tools/precheck.sh`（全 64 步）确认全绿后合并提交并触发 CI 出包。
2. **同步升级「小张-淄博.json」到 V2 字段（可选）**：
   - `小张-淄博.json` 目前仍是 V1 结构（向后兼容可正常运行），按 [人设模板-V2.md](file:///c:/Users/19506/Desktop/jobpilot/autoreply/人设模板-V2.md) 补上 `core_tension`、`strategies`、`topic_heat`、`relationship_stages` 4 个字段后，刚认识就喊「哥们/我靠」的问题也能被 `newbie` 档压住。
3. **真机实测与语料沉淀**：
   - 装新包后在「话术管理 → 同步最新内置人设」刷出新版「小陈同学」并切换生效，观察长对话记忆（20~40 轮不遗忘）、初识/渐熟/熟人语气过渡、以及 `strategies`/`topic_heat` 体感；
   - 跑 3~7 天后导出 `ChatLogStore` 真机聊天日志，用 `python tools/mine_corpus.py` 挖掘高光多轮对话，把「小陈同学」和「小张」的 `dialogues` 各扩到 8~10 段；
   - 跟踪 OPPO R15（1080x2280）装 `d41ea39` 新包后文案「发送」键实测日志。
4. **注意根目录未跟踪的 2 份原始 `.docx` 参考文档**：
   - 根目录留有莫菲丝、爱丽丝两份 `.docx` 参考文件（已被提炼进 V2 模板），提交前注意不要误 `git add` 进仓库（可移入 `.gitignore` 的 `素材/` 或删除）。

---

## 四、后续 Backlog（语料规模上来后再做）

1. **轻量级动态 Few-Shot / 业务知识检索**：等单人设精选案例超过 150~200 条或需挂载副业项目业务资料时，在服务端接 BM25 + 中文 Embedding API，将 Top-3 召回片段注入 `user` 末尾（保 `system` Prefix Cache）。
2. **人设工坊 UI 适配 V2 新字段（按需）**：目前 `tools/persona_studio.html` 通过 `state.extra` 自动无损透传 `core_tension` / `strategies` / `topic_heat` / `relationship_stages`，暂不丢数据；后续需要手机上可视化编辑这 4 项时再补表单控件。
3. **会话滚动摘要**：跨天/超百轮超长对话可在后台按需生成滚动摘要存 `sessions`。
4. **GitHub Actions Node 20 deprecation 升级** 与 **伊对/各平台 dump 补全**。

---

## 五、核心文件快速定位

| 模块 | 文件 |
|---|---|
| V2 融合精简人设模板 | [人设模板-V2.md](file:///c:/Users/19506/Desktop/jobpilot/autoreply/人设模板-V2.md)、[人设模板-V2.json](file:///c:/Users/19506/Desktop/jobpilot/autoreply/人设模板-V2.json) |
| 内置人设与根目录导入副本 | [app/src/main/assets/personas/小陈同学.json](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/assets/personas/小陈同学.json)、[人设-小陈同学.json](file:///c:/Users/19506/Desktop/jobpilot/autoreply/人设-小陈同学.json)、[app/src/main/assets/personas/小张-淄博.json](file:///c:/Users/19506/Desktop/jobpilot/autoreply/app/src/main/assets/personas/小张-淄博.json)、[人设-小张-淄博.json](file:///c:/Users/19506/Desktop/jobpilot/autoreply/人设-小张-淄博.json) |
| 提示词 / 情绪层 / 语义接地 / 关系节奏 | `core/llm/ReplyEngine.kt`、`Grounding.kt`、`LlmClient.kt`、`EmojiTokens.kt`、`core/persona/Emotion.kt` |
| 人设模型 / 声音基线 / 工坊 | `core/persona/Persona.kt`、`VoiceCheck.kt`、`PersonaPresets.kt`、`app/src/main/assets/voice_golden.json`、`tools/persona_studio.html` |
| 上下文记忆与关系分档 | `core/llm/ConversationMemory.kt`、`core/memory/SessionStore.kt`、`core/guard/ReplyFlow.kt`、`platform/ReplyRunner.kt`、`ui/MainActivity.kt` |
| 读屏 / 发送兜底 / 总后台 | `platform/NodeQuery.kt`、`capture/CaptureService.kt`、`app/src/main/assets/profiles.json`、`relay/relay.js` |
| 离线工具与 64 步预检 | `tools/precheck.sh`、`verify_persona_v2.py`、`verify_recall.py`、`verify_grounding.py`、`verify_emotion.py`、`mine_corpus.py`、`voice_profile.py`、`export_voice_golden.py` |

---

## 六、给下一个 Antigravity 会话的启动提示

1. 接手后先跑 `git log -n 5 --oneline` 和 `git status --short` 确认最新提交与工作区状态，顺手查看 `.workbuddy/memory/` 最新日期日志。
2. 改动代码或内置人设 JSON 后，必须同步跑 `python tools/export_voice_golden.py`（若动了内置人设）并跑完 `tools/precheck.sh` 对应的全部 64 步检查，逐行做 Kotlin 1.9.22 静态编译核对后再推包。
3. 如工作区仍有跨协作线改动，提交前按文件拆分或先确认对方是否已收口，避免误带无关文件（特别是根目录未入库的 `.docx`）。
