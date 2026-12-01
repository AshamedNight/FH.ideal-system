# Antigravity 交接文档 · AutoReply 项目

> **最后更新**：2026-12-01 14:27  
> **代码基线**：`main` @ `d298c83`（已推包；在 `8a8fa79` 基础上修复 `PersonaActivity` KDoc `*/` 编译错误 `9be6b11`、补强 `check_encoding.py` 块注释扫描、修复爱聊 `+0.18积分` 误识别 `7e32151`、新增跨会话异步写回校验与通知兜底隔离及爱情树系统卡过滤 `d298c83`）  
> **协作分工**：DeepSeek 负责日常编码落地与提交；Antigravity 负责架构诊断、Code Review、疑难排查、改造方案设计及人设/语料精修（用户需要时也可直接改码）。

---

## 一、项目速览与铁律（接手必读）

- **形态**：Android 社交平台自动回复辅助 App（Kotlin，支持心遇 / 同城夜聊 / 爱聊 / 他趣 / 抖音），通过无障碍服务读屏 + 自带极简输入法（`AutoReplyImeService`）写入草稿。
- **产品铁律**：
  1. **永远不代点发送文字**（只填草稿，发送由人点）；语音条采用 `dispatchGesture` 长按平台「按住 说话」录用户真声。
  2. **零第三方依赖**：不引 androidx / Material / OkHttp / Gson，网络/JSON/SQLite/UI 全部用 Android 原生 API。
  3. **本机无 JDK / Android SDK**：无法本地编译，出包走 GitHub Actions；**任何改码后必须跑完所有静态与逻辑预检**（`tools/precheck.sh` 16 步；Windows 沙箱内 MSYS bash 可能受限，可直接用 `python` 跑 `tools/check_*.py`、`tools/verify_*.py` 及 JSON 校验）。
  4. **Kotlin 编译期高频踩坑（无本地编译必须人眼核对）**：
     - SQLite `selectionArgs` 中时间戳/数字必须显式 `.toString()`，写库走后台线程；
     - **带尾随 lambda 的函数（如 `runOnce(..., onDone = ...)`）新增默认参数必须放在 lambda 参数之前**，否则所有 `{ r -> ... }` 调用方都会类型不匹配；
     - **会被重新赋值的非空局部变量（如 `var root`）必须用 `?: run { ...; return }` 直接声明为非空类型**，不能先接可空再 `if (root == null) return`（重赋后 Kotlin 会丢 smart cast）；
     - **块注释 / KDoc 内严禁出现 `/*` 或 `*/`（包括写成 `"*/*"`）**：Kotlin 注释内引号不生效，`*/` 会直接提前截断块注释报 `Expecting member declaration`（已补强 `tools/check_encoding.py` 块注释扫描）。
  5. **保护上游 Prefix Cache**：`system` prompt 必须保持字面稳定（`few_shot` 与 `dialogues` 固定顺序、绝不打乱），任何按轮次/概率/时间变化的内容一律放 `user`。
  6. **隐私边界**：默认不落盘聊天原文（`ChatLogStore` 默认关），`/素材/` 在 `.gitignore` 内绝不入库，记忆库只存抽取后的事实、跟进项、统计与正样例。
- **项目记忆库**：`.workbuddy/memory/MEMORY.md` 及每日 `.workbuddy/memory/YYYY-MM-DD.md` 记录了全部踩坑与决策背景，排查前优先查阅最新日期日志。

---

## 二、截至 `8a8fa79` 的代码现状（已完成并推包）

1. **一期基础 + 4 项评审修复（`a15618f`..`323baa3`）**
   - 方向判定、5 秒防抖补检、对方插话清 `DraftQueue`、`ReplyDedup` 带我方锚点。
   - 会话记忆 SQLite（`sessions` / `facts` 指数衰减且人工确认 `confidence >= 0.99` 保护 / `followups` / `reply_stats` / `good_replies` 跨 `peer` 查）；`CaptureService` 写库走单线程 `dbExecutor`；`forget`/`clear` 全表清理。
   - 发语音条：自动切语音模式 → 收键盘 → `dispatchGesture` 长按「按住 说话」录真声。

2. **二期全部 5 个批次（`5eb1d24`..`4bcbe63`）**
   - 原生多轮 `messages` + 合并连续同向气泡 + 人设级 `temperature`/`frequency_penalty`；
   - 提问三模式（`FOLLOWUP` / `ON_TOPIC` / `CHANGE_TOPIC`）+ 字数补偿 + 按会话隔离提问间隔 + `oocOf` 五类防破功；
   - 沉默破冰按钮（`reengage`）全链路 + 面板第 1 页第 2 行三格含「破冰」；
   - `MemoryActivity`「回复效果」汇总卡与每人副标题「发 N 回 M」。

3. **人设重塑 + `dialogues` 多轮切片 + 二期评审修复（`25b3e3b`、`106d05d`）**
   - **P1-2 `dialogues` 多轮切片落地**：`Persona.kt` 新增 `DialogueTurn`/`Dialogue`/`dialogues`（`fromJson` 可选解析）；`PersonaLoader.resolve` 的 `copy()` 原样保留；`ReplyEngine.buildSystem` 在 `few_shot` 后固定顺序渲染，保持 Prefix Cache 稳定。
   - **真实女号版 `小陈大夫.json`（同步根目录 `人设-小陈大夫.json`）**：
     - 依据 26 张心遇截屏（`素材/小陈-真实聊天记录整理.txt`）+ `日常细节.md` + `日常新补.md` + `判断像与不像.md` + `素材-女方话术备份.json` 重写；
     - 身份：女生号、学医淄博医院实习毕业、现常驻济南历城华山（偶尔回淄博）、老家云南文山家里橘子多、做流量给商家获客/副业规划师（主要和中律捷合作、先成交再收钱）；爱做饭/散步/爬山/关注西藏、吃鱼和牛肉、玩王者荣耀貂蝉 7 年、爱看《天道》《大明王朝》；
     - 口头禅：`是这样的`/`好家伙哈`/`好好好`/`这样玩是吧`/`唉`/`对呀`/`可以的`/`话说`/`好的喔`/`你呢`；`tone.emoji = 18`；写入 4 段脱敏高光 `dialogues` 切片；
     - 硬护栏：禁用 `小哥哥`/`老公`/`哥哥`/`亲亲`/`揉揉肩`、不用感叹号与波浪号、绝不发嗲哄人，加班累了正经关心。
   - **新建并精修第二套女号人设 `小张-淄博.json`（同步根目录 `人设-小张-淄博.json`）**：
     - 脱敏素材（`素材/女号2-真实聊天记录脱敏整理.txt`）与完整设定档（`素材/小张人设补充.md`）均已合并入库；
     - 预设名保留 `小张（淄博）`（正文中注明常用名 `Ada`），25 岁淄博张店、哈尔滨大数据本科略带东北口音、毕业后曾在上海从事硬件工程师相关工作、现北京路副业规划师（早 9 晚 5）、INFP、11 点多早睡、完整兴趣/隐私边界/幽默拒关注与拒绿泡泡话术，并保留 3 段真实 `dialogues` 切片。
   - **二期评审修复**：
     - `Persona.styleRules()` 改为按 `tone.emoji` 动态切换；`ReplyEngine.oocOf()` 把波浪号检查移出 `emoji <= 10`，实现 `emoji = 18` 放行基础表情同时严拦波浪号与 AI 套话（已同步 `verify_style_and_ask.py`）；
     - `ReplyRunner.kt` 修复 `reengage` 模式下 30 秒 `justSent` 防手滑连点失效；修正 `runOnce` 参数顺序把 `reengage` 放回 `onDone` 之前；
     - `SessionStore.phraseStats()` 避免高低回复率重叠；`MemoryActivity.statsCard()` 补 `MATCH_PARENT` 对齐；
     - `PersonaPresets.seedBundled()` 由一次性布尔 `seeded` 升级为按文件名增量记录 `seeded_files`（老用户覆盖安装会自动补入新增内置预设，不覆写已有预设）；
     - `tools/precheck.sh` 第 5 步已覆盖 `assets/personas/*.json`。

4. **真机实测两轮热修（`44ea4a8`、`721a6f1`、`f80d3ee`）**
   - **禁忌词防误杀（`44ea4a8`）**：
     - 真机问题：对方说「机器人公司」，被默认禁忌词 `机器人` 连续拦两次卡死；
     - 修复：全量 JSON 与 `DEFAULT_TABOO` 中 `机器人` → `我是机器人`/`AI机器人`、`裸` → `裸聊`/`裸照`；`ReplyEngine.hitTaboo()` 兼容手机里未重导的老预设（对旧词 `机器人` 仅匹配自曝句式 `BOT_SELF_EXPOSE`），同时强化命中禁词后的重写提示词。
   - **同城夜聊两处读屏问题根治（`721a6f1` + `f80d3ee`）**：
     - **问题 A（上午聊完、下午提示「没读到消息 · 命中 1 条，但全被当系统提示排掉了（例如『来自缘分小助手』）」）**：平台下午在底部塞满家族卡/推荐卡/`来自缘分小助手`，叠加输入法占半屏和自动滚到底把真消息顶出视口 → `NodeQuery.kt` 改为保留滚前真消息 + 新增 `hasOnlyExcludedMessages()` / `scrollUpOnce()`；`ReplyRunner.kt` 新增多窗口回退与底部全系统提示时自动上滑 1~2 页重读（`scrollToBottom = false`），并将 `root` 声明为非空类型防 smart cast 丢失；
     - **问题 B（`傲娇的仙人球` 宽 VIP 气泡明明是对方发的却提示「最后一条不是对方发的」）**：同城夜聊头像节点为 `[0,0,0,0] hidden`，两行宽气泡 `[195..900]` 导致 `leftMargin(195) > rightMargin(180)` 被双边留白反判成我方 → `NodeQuery.kt` 新增高优先级结构判据 `rowStructuralSide()`（同城 `#fl_gold_text`/`#tv_gold_text` 金币角标 + `#ccv_content` 与隐藏头像的兄弟顺序），已在 `dumps/同城语音dump.txt` 与 `dumps/测试dump.txt` 8/8 全部验通。

5. **小张人设精修 + 对方单发表情支持 + `TalkStyle` 增强 + 免导入同步内置人设（`8a8fa79`）**
   - **升级 `小张（淄博）` 人设**：合并 `素材/小张人设补充.md` 至 `app/src/main/assets/personas/小张-淄博.json` 与根目录 `人设-小张-淄博.json`（保留预设名 `小张（淄博）`、正文注明常用名 `Ada`、职业统一为北京路副业规划师并补入上海硬件工程师经历、12 条 `knowledge` / 24 条 `few_shot` / 保留 3 段真实 `dialogues`）；4 份未入库参考文档归入 `.gitignore` 的 `素材/`。
   - **对方单发表情/贴图识别与回复**：`NodeQuery.kt` 新增 `\uFFFC` 标准化与三平台（心遇/同城夜聊/爱聊）无文字表情气泡识别（`extractMediaPlaceholders`，经 5 份真机 dump 验证 0 误判）；`ReplyEngine.kt` 新增 `isEmojiOnly()`、在 `buildUser()` 末尾注入单发表情接话引导，并在 `oocOf()` 对单发表情场景放行基础表情回复。
   - **`TalkStyle` 挪至 `user` 末尾**：保护 `system` 前缀缓存、增强切换体感，选「高冷」时自动压掉主动提问避免打架（已同步 `tools/verify_talk_style.py`）。
   - **修复 JSON 导入 & 一键同步内置人设**：`PersonaActivity.kt` 去掉易误拦 `.json` 的 `EXTRA_MIME_TYPES`、显式加读权限 flag 与 `ACTION_GET_CONTENT` 回退并暴露真实异常；`PersonaPresets.kt` 新增 `syncBundled()`，话术管理页新增「同步最新内置人设（免导入）」按钮，覆盖安装无需卸载即可更新内置人设且保留 API Key 与记忆库。

6. **爱聊两轮热修（积分奖励误识别 + 跨会话串填防护 + 爱情树系统卡）**
   - **积分获得误识别（`7e32151`）**：爱聊（`com.mosheng`）新匹配页仅含「爱聊猫牵线成功」与气泡下方 `[硬币图标] +0.18积分` 时，前置 ImageSpan `\uFFFC` 绕过锚定正则 `PLUS_POINTS` → `NodeQuery.normalizeMessageText()` 剥离混排 `\uFFFC`/零宽字符、`PLUS_POINTS` 升级为任意位置匹配积分/金币结算模式并增 `BARE_REWARD`、`SYSTEM_SENDERS` 补入 `爱聊猫`、`profiles.json` 补齐排除词；
   - **跨会话串填防护 & 爱情树系统卡**：爱聊亲密度达 `3.0℃` 后顶栏 `#textTitle` 变为双方头像导致读不到昵称，叠加后台调模型期间切会话或能读树平台误走通知兜底可能将其他会话草稿（如「玫瑰花」）填入当前会话 → `ReplyRunner.deliver()` 写回前增加「同包名 + 同昵称 + 末条可见消息一致」校验；通知兜底与 `notifyPeer` 回退仅限 `readFallback || profile.message.isEmpty()`（他趣/剪贴板模式）；`CaptureService.tryAutoReply()` 拦截异会话通知；`NodeQuery` 与 `profiles.json` 同步加入 `爱情树` / `邀请合种` / `小树苗` / `爱情树勋章`；已同步 `tools/verify_drill_pools.py` 与 `tools/verify_xinyu_dump.py`。

---

## 三、新会话优先待办

### P0 优先修复：跨天沉默后视口全是我方消息，点「破冰」仍报「最后一条不是对方发的」
- **真机复现场景（同城夜聊 `com.huwei.fox`，2026-12-01 14:25 截图）**：
  - 第一天正常聊过 → 第二天我方发了消息对方没回 → 第三天再进该会话，此时当前视口内只剩我方气泡（如 `干嘛呢这是`）和平台提示卡（`消息发出还没回复？试试热聊话题吧~`），第一天对方的消息已滚出视口上方，且跨天后内存 `ConversationMemory` 也已清空。
  - 用户点击面板「破冰」（或「生成下一条」）时，面板直接提示：**`最后一条不是对方发的 · 上下文 3 条`**，无法生成破冰草稿。
- **根因定位（三处硬拦截未对 `reengage = true` 放行）**：
  1. `ReplyRunner.kt`（L236-240）：`val lastOther = messages.lastOrNull { it.fromOther }; if (lastOther == null) { finish(..., "最后一条不是对方发的", ...); return }` —— 视口里全是我方消息时，即使 `reengage == true` 也直接拦截（正是截图里的文案）。
  2. `ReplyFlow.kt`（L173-177）：`val last = turns.lastOrNull { it.fromOther } ?: return Outcome.Silent("没有对方发来的消息")` —— 下面的 `lastIsMine`（L192-199）和 `NecessityJudge`（L204）已对 `reengage` 放行，但 L173 仍硬要求必须有一条对方消息。
  3. `ReplyEngine.kt`（L115-116）：`val last = turns.lastOrNull { it.fromOther } ?: return Result.Blocked("没有对方发来的消息")` —— 同样未对 `reengage == true` 放行。
- **下个会话实施要点**：
  1. **三处对 `reengage == true` 放行**（非破冰模式保持原拦截，避免对方没回时自动/误点连发）：
     - `ReplyRunner.kt`：当 `reengage == true && lastOther == null` 且 `messages.isNotEmpty()` 时，允许继续走破冰链路（`deliver` / `dedup` 锚点文本回退用 `messages.last().text`；并可考虑先尝试上滑 1 页拉回第一天对方的上下文后再 `scrollToBottom = false` 读，若拉不到也允许纯靠我方历史 + `SessionStore` 记忆破冰）。
     - `ReplyFlow.kt`：`reengage == true` 时跳过 `turns.lastOrNull { it.fromOther }` 非空硬门槛（但仍要求 `turns.isNotEmpty()` 且照常过平台闸门）。
     - `ReplyEngine.kt`：`reengage == true` 时 `last` 允许为 `null`；输入侧 `boundaries` 检查仅在 `last != null` 时执行；检查 `adaptiveMaxChars()` 和 `oocOf()`（`lastOtherText` 为空时规则 ④ `lastOtherText.length <= 4` 不能把破冰句误判为「对方只回了几个字」）；`buildUser()` 中已有的 `# 这一次是沉默破冰` 分支与 `SessionStore` 持久化 `facts` 可直接复用，同时让模型看到我方前两天发过的未回消息避免重复发类似的话。
  2. **非破冰点击的提示语优化**：当普通点击「生成下一条」遇到全是我方消息时，提示可更清晰地引导「对方还没回，想主动换话题请点「破冰」」（避免用户误以为读屏出错）。
  3. **同步单测与预检**：在 `tools/verify_message_merge.py` / `tools/verify_style_and_ask.py` 补测「全是我方消息 + `reengage = true`」场景，跑完所有静态与逻辑预检后再推包。

### 待跟踪：`d298c83` 新包真机实测反馈
- 重点观察：
  1. 爱聊 `+0.18积分` / 爱聊猫 / 爱情树不再误识别，以及跨会话切屏/3.0℃ 顶栏无昵称时不再把上一个会话草稿串填进来；
  2. 升级版 `小张（淄博）` 与新版 `小陈大夫`（覆盖安装老设备点「话术管理 → 同步最新内置人设（免导入）」即可升级）；
  3. 对方单发一个表情/大表情包时，能否顺利识别并自然回表情或继续聊下去；
  4. 切换「温柔 / 俏皮 / 高冷 / 直接」语气后的真实体感差异；
  5. 同城夜聊下午底部全是 `来自缘分小助手` 时自动上滑，以及两行以上宽 VIP 气泡方向判定是否 100% 稳定。

---

## 四、后续 Backlog（真机跑满 3~7 天后再按需做）

1. **会话记忆进阶**：`ConversationMemory.merge()` 视口断层软拼接（保留尾部 + `[中间省略]`）+ 读屏被动同步；每 8 轮/切会话异步滚动摘要存 `sessions.summary`。
2. **提问时间闸门**：深夜不主动问 / 每日主动提问上限（等真机跑几天看 `MemoryActivity` 里的 `reply_stats` 和体感定阈值）。
3. **非心遇/同城平台 dump 验证**：如后续在爱聊 / 他趣 / 抖音使用，补对应平台聊天页 + 语音页 dump 校验方向与语音按钮。
4. **把同城夜聊方向校验脚本固化进 `tools/precheck.sh`**：将针对 `dumps/同城语音dump.txt` 与 `dumps/测试dump.txt` 的 `rowStructuralSide` 校验抽成独立 `tools/verify_tongcheng_dump.py`（有 dump 文件时自动跑），避免后续改动回归。

---

## 五、核心文件快速定位

| 模块 | 文件 |
|---|---|
| 已吸收的参考文档 / 脱敏素材（均在 `.gitignore` 的 `素材/`） | `素材/小张人设补充.md`、`素材/日常细节.md`、`素材/日常新补.md`、`素材/判断像与不像.md`、`素材/小陈-真实聊天记录整理.txt`、`素材/女号2-真实聊天记录脱敏整理.txt`、`素材-女方话术备份.json` |
| 内置人设与根目录导入副本 | `app/src/main/assets/personas/小陈大夫.json`、`人设-小陈大夫.json`、`app/src/main/assets/personas/小张-淄博.json`、`人设-小张-淄博.json` |
| 提示词 / 追问 / 防破功 / 禁词 / 多轮 | `app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt`、`LlmClient.kt` |
| 人设模型 / 加载 / 预设增量发现 | `core/persona/Persona.kt`、`PersonaLoader.kt`、`PersonaPresets.kt` |
| 读屏 / 上滑兜底 / 同城结构方向 | `platform/NodeQuery.kt`、`platform/ReplyRunner.kt`、`app/src/main/assets/profiles.json` |
| 破冰 / 决策链 / 面板 | `core/guard/ReplyFlow.kt`、`ime/AutoReplyImeService.kt` |
| 记忆库与回复率统计 UI | `core/memory/SessionStore.kt`、`ui/MemoryActivity.kt` |
| 预检脚本（16 步） | `tools/precheck.sh`、`verify_xinyu_dump.py`、`verify_message_merge.py`、`verify_style_and_ask.py` |

---

## 六、给下一个 Antigravity 会话的启动提示

1. 接手后先跑 `git log -n 5 --oneline` 和 `git status --short` 确认最新提交与工作区状态。
2. **首要任务**：按第三节 P0 直接落地「跨天沉默后视口全是我方消息时，放行『破冰』链路」的修复（`ReplyRunner.kt` / `ReplyFlow.kt` / `ReplyEngine.kt` + 预检用例）。
3. 如用户带回真机实测截图/日志：优先看 AutoReply 首页诊断日志，定位具体平台（心遇 `com.netease.moyi` / 同城夜聊 `com.huwei.fox` / 爱聊 `com.mosheng`）后再精准修改。
4. 如需继续推进 Backlog，按第四节优先级（会话记忆进阶 / 提问时间闸门 / 非心遇同城 dump 验证 / 同城校验脚本固化）与用户确认后落地。
