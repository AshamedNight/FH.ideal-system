# 项目长期约定（AutoReply）

## 构建与验证

- **本机能编译、能跑模拟器**（`D:\android-local`：JDK17 + SDK + AVD x86_64 + gradle-home）。
  正式包走 GitHub Actions（push → artifacts；tag → Release）。**别再写「本机编译不了」。**
- **push 前跑 `bash tools/precheck.sh`**（48 步）。它抓不到类型/作用域错误 —— 那类直接
  本地 `gradle :app:assembleDebug` 就红。
- 纯逻辑验算用 Python 复刻同一份算法，**常量从 .kt 源码 regex 读**，不手抄
  （`verify_splitter.py` / `verify_emotion.py` / `verify_demo_cool.py` 是范例）。
- push 要认证，Agent 会卡在 credential 弹窗 → 由用户在自己终端执行。
  三步 `add` → `commit` → `push`；PS 5.1 不支持 `&&`。Agent 只代跑前两步。

## 技术约束

- **零第三方依赖**：不引 androidx / Material / Compose / OkHttp / Gson。
- Settings / Persona 两页是**纯代码 UI**，没有 XML layout；token 走 `res/values/styles.xml`
  和 `res/drawable/*.xml`。
- style 名字**不能带点**（`Text.Display` 会被当隐式父样式）。
- 自定义 Button 必须 `stateListAnimator=@null` + min/maxSize=0 + inset 0。

## 已知教训

- 改函数名要全局搜（`label()` → `mono()` 漏了顶栏 → CI Unresolved reference）。
- 不要把标点当拼接符（`joinToString("。")`）。
- **WebView 里 alert / file input / a.download 全是静默失效**：不报错、不留日志、只是没反应。
  装本地网页必须接管 onJsAlert/onJsConfirm/onShowFileChooser，导出走 @JavascriptInterface。
- 网页进 APK 只留一份真源（`tools/`），构建时复制 —— 仓库不留副本。

## 位置判据（发送键 / 下一个未读）

- **同城那一格既是表情键又是发送键**：空框时右端是表情键（贴屏幕右缘 36px，
  这一排**没有发送键**）；框里一有字才变成发送键（表情键被挤走，右边距 195px）。
  → 「框里有没有字」**只能看形状**（`NodeQuery.inputRowTail`：右端键贴不贴边）。
  这个平台的输入框不进无障碍树，读内容没用；**读不到内容 ≠ 有字**。
- 界线 `RIGHT_EDGE_RATIO` **只许一份**，`sendAnchor` 与 `inputRowTail` 共用；
  verify 从源码读它再复算两份 dump（改成 0.20 会让三节同时红）。
- **「箭头不见了」有两种意思**：同城 `#fastreplyview` 在框里有字时整体 hidden ——
  「我们的回复还留在框里没发出去」和「真的没有别的未读了」画面上一样，处理完全相反。
  **但这条不是通用规律**：欢友（同源 SDK）有字时不 hidden，球照样挂着（2026-12-08 实测）。
  所以判"框里有没有字"永远只看 `inputRowTail`，不许拿箭头状态旁证。
- `sendEdgeTap` 平台：`sendEdgePoint` 的 x **现读推出来**（发送键和左边那个键同宽同右边距：
  屏宽 − 3.1% 内边距 − 键宽/2），0.90 只在没有可参照键时兜底。
  死比例在欢友上只剩 9px 余量（972 vs 那一格 963~1047），同城 987（实测中心 984）。
  y = `inputBox.exactCenterY`；**跳过文案兜底**（树里没有的东西，兜底只可能命中别的）。
- **沙盒怎么复刻「画着但不在树里」**：`importantForAccessibility` / 关 clickable / 清文案
  全无效，唯一有效是 `accessibilityDelegate.onInitializeAccessibilityNodeInfo` 里
  `info.setBoundsInScreen(Rect(0,0,0,0))` —— 主 App 靠「矩形失效就丢掉」判掉它。
  **uiautomator dump 不能当判据**（它带 `FLAG_INCLUDE_NOT_IMPORTANT_VIEWS`），看 App 日志。
- 假平台那颗「下一个未读」必须在**右下角**（真机就在右下）。

## 读消息（NodeQuery）

- **「这条能不能读」只有一份判据**：`readableMessage`，读取 / 读空诊断 / 是否全被排掉三处共用。
  分开写必然给出相反结论。
- **平台代发招呼（`来自缘分小助手`）必须读出来**：只留标签、卡片文案不带，标
  `fromAssistant` 并**强制判成对方**（全宽卡片会被判成我方，那样反而不回）。
  整条丢掉 = 新会话永远读空。判据只认 `startsWith`，别用 contains。
- 配置里不要再写同名的 `exclude`：两处判据打架，改哪处都像没改。
- **读空 ≠ 没有消息**：先上滑 1~2 页。救回来的判据是「有真人说的话」，不是「非空」。
- **接新平台先对 id，别先写逻辑**：欢友（`com.pangdaishu.huanyou`，2026-12-08）和同城
  是同一套 SDK，`recyclerview` / `tv_content` / `cl_container` / `ccv_content` /
  `et_content_container` / `ll_edit_input` / `chat_input` / `txt_top_center` / `tv_next` /
  `tv_unread_count` / `fastreplyview` 全同名（连 `fl_bannner` 双 n 都一致）→ **聊天页**照抄即可。
  **但列表页不行**：欢友的行容器是 `#cl_content`（同城是 `#ll_root_view`），照抄会一行都不命中 ——
  症状是「列表上 39 条、6 个红点，程序说没有未读」，不报错不崩。所以每个马甲都要**自己抓一份列表页**。
  同名系列还有别的马甲，脚本 `verify_platform_profiles.py`（precheck 51）专门防「只写一半」。
- **`messageList` 绝不能退化成 `className=RecyclerView`**：欢友的快捷回复条
  （`#quick_replies_recyclerview`）里也有一个 `#tv_content` 写着"语音"，first 命中它就会
  把快捷语读成对方说话。`viewId=recyclerview` 那份候选必须排第一。
- **纯表情补抓的包名白名单**收在 `NodeQuery.FLAT_ROW_PKGS`（同城/爱聊/欢友）。这一族只共用
  「消息列表的直接子节点就是消息行」这个动作，**selector 并不相同**（爱聊是 `editText`）。
  新马甲先走保守支（必须有贴边头像），没有纯表情 dump 不要放开。

## 演示：三道闸门

- **「挂起」不等于「没写进去」**：`TextWriter` 走输入法时 `commit` 常 pending（它会替用户
  点一下输入框）。`Result.pending` 必须一路透传，`demoAwaitFill` 等到有字才点发送。
- **列表页 ≠ 聊天页**：列表行最后一条会被 `message` 读到，坐标又按输入框算 → 点列表行 =
  跳走。`NodeQuery.hasComposer`（input / 可编辑 / pageHint 里**按 id** 的锚点；
  className 的 recyclerview 不算）三处都要过：发送前、数条数前、读消息前。
- **读不到昵称 = 换会话校验空转**：`afterPeer.isNotEmpty()` 在同城（两个空串）直接跳过。
  → `NodeQuery.sessionPrint`（末两条 + 条数）做指纹。
- **`tv_unread_count` 是唯一能拆开「真没未读」和「我没找到入口」的东西**。没有它，
  日志就把"能力不足"说成"平台没有未读"，用户看着红点只会认为程序坏了。
- `nextUnread` 里**不许有 `text=">>"`**：任何界面上的箭头都会被点。
- 新字段进 profiles.json 必须同时加 Selector 解析 + verify 判据（查函数体，不查整份文件）。
  `listItem` 曾"写了但没解析"。

## 演示：点发送（2026-12-06）

- 「点发送」三档：树里输入框右侧**贴右缘、最右**那个方块 → `sendEdgePoint`（屏宽 0.90）
  → 旧比例（基准必须是 `inputBox` 本体）。**锚点取"最近"的必然是表情键。**
- 节点要**一次读取**（`SendTarget.rect`）：重排中再读会拿到 `top>bottom` 负矩形。
- **「发出去了没有」只认文本**：拿刚写进去的原句比「最后一条我方消息」
  （`GreetingProgress.similar`）。**不许数条数** —— 表情面板/键盘重排会多读一条。
  演示里 `if (demoActive) sentByText else ...`。
- 点不动就换注入（坐标手势 → ACTION_CLICK → `IME_ACTION_SEND`），但输入法那一路只在
  imeOptions 真声明 actionSend 时能用。确认阶段**先多看几眼再换招**（`demoPolls`）。
- `replaceExisting` 这类"声明了没接线"踩过：参数要一路接到 `ACTION_SET_TEXT`，写完回读校验。
- 填入后 8 秒内不判"对方插话"（填入本身触发事件，实测 231ms 就把断句队列清空）。
- 老坑：`getBooleanExtra(default=false)` 缺 key 返回 false 不是 null；`func_body()` 对表达式体
  函数会返回**下一个函数**的函数体（判据假绿）。

## 演示：找不到「下一个未读」→ 冷却待命（2026-12-07）

- 用户报的：「三次点击下一个会话用完之后，重新出现下一个会话也不会再点」。
  那三次重试只覆盖约 7 秒（1.2/2.4/3.6 递增），而"对面几分钟后才回"是常态 ——
  原来这里 `stopDemo`，等箭头真出现，已经没人点了。
- 现在：进 `enterDemoCool`，退避 4s→8s→16s→20s 封顶，**上限 15 分钟**；
  箭头一出现就接着跑，**不重开演示**（条数/时长/已发计数都沿用）。
- 两条叫醒路径必须互斥：定时轮询 + `wakeDemoCool`（无障碍事件里一看到箭头就接上，
  节流 2 秒）。**先撤排队的轮询再叫醒**，否则两条链各点一次箭头、连切两个会话。
- **冷却不消耗时长预算**：`leaveDemoCool` 把等待时长加回 `demoDeadline`，
  `demoGuardOk` 在冷却中跳过时长闸。否则「跑 10 分钟 + 等 15 分钟」一回来就报上限。
- **冷却中跳过那三次短重试**（`demoCoolStart == 0L && nextMiss < nextMissLimit`）：
  不跳的话每轮先刷三行「稍等再看」，退避被拖成 7 秒起。
- 唯一还停的分支：`inputRowTail == SEND`（框里有字 = 上一条没发出去，那是故障）。
- 停止 / 开新一场都必须清 `demoCoolStart` **和** `demoCoolTask`（漏一个 → 点了停止
  20 秒后又自己动）。心跳的 idle 报警也要排除冷却（那是设计，不是卡住）。
- 沙盒 `coolTest`（`--el coolTest 45000`）：发一条后 1.5 秒收箭头、N 毫秒后放回，
  **只触发一次**；放回时排除当前会话（否则点箭头切回自己，判成"没换会话"）。
- 判据 `tools/verify_demo_cool.py`（precheck 48）。本机实测：
  `演示冷却 → 4s/8s 轮询 → 箭头回来（冷却了 24 秒）→ 已切到「阿May」→ 3/3`。

## 草稿被平台清空：重放同一句，不许重新生成（2026-12-07）

- 三个缺口叠加才出症状：① IME 回读发现框空了、放剪贴板但**不告诉服务** → 点空框；
  ② 两条等待链的出口是 `batchStep` → **重新调模型**；③ `dedup.mark` 的 `selfText` 传成
  对方那句，与 `isDuplicate` 的我方上一句永不匹配 → 去重全废。
- 处置：`onImeDraftCleared(text)` 回传 → 撤已排发送 → `demoReplayDraft` **原样重写**
  （最多 2 次）→ 上屏再点。**这条路径里绝不许出现 runAuto / batchStep。**
- 两道护栏：重放前先看消息区有没有那句（有的平台"清空即发送"）；清空回调是**迟到**的，
  框里已经有字就丢掉这条通知。
- `demoDraftText` 必须是**实际填进去的那一段**（`Result.filledText = parts.first()`）。
  `demoDoSend` 的空框分支**先重放、再 fillNextSegment**。
- 沙盒 `clearOnce`：200ms 清空 + 落剪贴板，**只清第一次**（200ms 必须早于 IME 的 250ms）。
- 判据 `verify_ime_clear_replay.py`（precheck 47）。

## 连着被清空之后卡死：框里有字就发出去（2026-12-07 21:55）

- 上一版的尾巴：**重放预算烧完的出口全是 `return false`** → 调用方 stop/跳过，
  而那一刻框里往往正躺着一整句（平台把草稿贴回来了），**没人再看一眼输入框**。
- `demoSendWhatIsThere(why)` 是唯一收口：框里有字就发，但**只发认得出是我们要写的**
  （读得到 → `GreetingProgress.similar`；读不到又只有"跳过的那句" → 不动）。
  判据与 `demoDoSend` 一致：内容优先、形状兜底。
- 四个出口都过它：重放放弃分支 / batchStep 的 SEND 闸 / **切会话之前** / 心跳兜底。
- `demoSkipDraft`：跳过这一条、本场继续，**不 stopDemo**；跳过时把原文存进
  `demoSkippedDraft`（平台把草稿恢复回框里时靠它认人）。
- 心跳：静默 8s + 有草稿 + 没排定时器 → 救一次（`demoRescued` 防重复点）。
  **冷却中也救**（原来 `demoCoolStart == 0L` 恰好把截图那个状态排除在外）。
- `inputRowTail == SEND` 必须配 `hasDraft`：有的平台发送键恒常可见，只看形状会把
  "已发完、框空"判成"上一条没发出去"，每 8 秒空转一圈。
- 切会话时框里留着字 = 下一段被拼在旧字后面（`commitText` 是插入）/ 丢在别人对话框里。
- 沙盒：`clearTimes`（`--ei`，清前 N 次，布尔表达不了"清两次"）+ `restoreDraft`
  （`--el` 毫秒，清完把草稿贴回框）。long 用 `--el`，`--ei/--ez` 静默取 0。
- 判据 `verify_demo_recover.py`（precheck 49）。反向验证 7 向全红；
  "闸门套 `if (false)`"第一版假绿 → 要查作用域（`if (demoActive) {`）+ 条件原文。

## 草稿进了剪贴板：停在这一页等你手动粘（2026-12-08）

- **「跳过」= 走人。** 跳过之后用户再粘进去，没人会点发送（心跳的"已救"标记
  在框还空着时就烧掉了）。现在的出口是 `demoAwaitPaste`：90 秒内每 3 秒看一眼框里，
  看到这句就点发送，等不到才跳过（跳过仍继续跑）。
- **一轮等待只有一个编号**（`demoPasteSeq` / `pollPasteWait(token)`）。作废点五处：
  `demoSkipDraft` / `demoConfirmSent` / **`demoDoSend`（点了就撤）** /
  `clearDemoState` / `startDemo`。不撤会：双链各点一次发送、跳过后在下一个会话上
  重开 90 秒、点完发送又补一次空框重试（三种都在本机复现过）。
- **等粘贴期间分条定时器只等不写**：那时"框空"不是"上一段已发"，抢着写下一段
  会把粘进来的那句顶掉或拼成一句（`commitText` 是插入）。
- **读不到输入框内容的平台用剪贴板作证**（`AutoReplyImeService.clipboardDraft()`，
  只有默认输入法读得到）：证明框里这句是我们写的，才敢按形状点发送。
- 两条链同时看见字时**只排一次点发送**：`demoSendWhatIsThere` 与 `demoAwaitFill`
  都有 `if (demoSendTask != null) return`。
- 面板 `notesTick` **日志一变就重画**：停止原因那一行写在 `demoActive` 变 false 之后，
  原来 `busy &&` 过滤把它永远挡在外面。
- 判据 `verify_demo_paste_wait.py`（precheck 50，11 项），反向验证 10 向全红。

## 情绪与"像不像人"

- 改预设 JSON 只对"新导入"生效；在跑的那份在 `config.personaJson`，要点「同步内置人设」。
- 情绪靠**反应位置**不靠形容词。提示词写"动作"，不写台词（会被抄）。
- 三处指令打架时模型只执行最响的那句（system 末尾 / user 末行）。要压住就从源头关掉。
- `CONFLICT_REPLACE` 是删了重插：带状态的列（`first_seen`）必须先读再写回。

## 人设工具链（构建期，APK 零依赖）

- 借 nuwa-skill 的方法论（增量筛），不做运行时依赖。`tools/lint_persona_increment.py`
  的「守则不算废话」——护栏删掉人设只会更差。
- `persona_forge.py`：只搬运不改写，空字段留空；**好恶先于守则判**（`opinions` 字段）。
- `persona_ratchet.py`：只允许分数严格上涨的改动留下；`delta < 3` 判 HOLD（噪声）。
  考题只写**能被机器判定**的约束（ask/max_len/forbid），不写标准答案（会训出复读机）。
  分 dev / holdout；**为让 holdout 变好去改它的 forbid，它就不再是 holdout**。
- `persona_studio.html` 反「填得越多越好」：空泛条目一直红且不计入增量率。

## 插件体系（core/Features.kt）

- 14 项，四组。**默认全开 = 保持一致**，减配靠「基础」预设，不能替老用户关。
- 每个 Feature 三个必填：做什么 / 关掉后会怎样 / 默认值。第三句决定页面能不能用。
- 闸门在 UI 侧要**不构建**而不是 GONE（IME 那几行均分宽度，藏一格留空洞）；
  但关掉时要**变灰保留输入框**（`save()` 从 inputs 读，不建 = 写成空）；ViewGroup 的
  `isEnabled` 不传给子 View，必须递归。
- 不在插件页和设置页各放一个开关管同一件事。`REENGAGE` / `DRILL` 的文案要能对上
  "它管哪一半"（承诺自动 = 用户以为关了其实还在跑）。
- `tools/verify_features.py`（precheck 21）：id 撞车 / needs 成环 / 声明没接线，
  三种都编译能过运行不崩。

## 开场白状态机（GreetingProgress）

- DraftQueue 是内存态；重进会话时 `iSaidAlready` 为 true，开场白分支不进 →
  "发到第几条"必须单独落盘。
- 续发三条判据缺一就是连发：**上次那条确认发出**（Dice ≥0.55）+ 对方没回 +
  ≥8 分钟且同一天。**填入即推进**，不等确认。
- 只跟**一个**会话（后填的覆盖前一个）。漏清的后果是"回到旧会话它自己补一句"。
- `tools/verify_greeting_resume.py`（precheck 28）：最容易错的是续发分支被写进
  `!iSaidAlready` 门**里面**（等于没做）。

## verify 脚本的两个通病（都踩过两次以上）

- **读到了注释/文档字符串**：要判代码先剥注释（`strip_comments`）或走 AST。
- **只查名字存在，不查是不是真的在传值/在哪个分支**：查完整条件、赋值链、分支体
  （大括号配对）。`seq()` 返回 None 才是"顺序正确"（写反过，12 项全绿还改不红）。
- **每个新 verify 写完必须做反向验证**（≥3 向），不做就等于没写。

## 本机跑演示的环境坑（模拟器）

- `pm clear` / `am force-stop` 会**解绑无障碍** → `CaptureService.instance == null` →
  点「演示」只弹 toast。跑之前 `bash tools/local-dev.sh wire`；**App 进程起来之后再 wire**
  （先 wire 后起进程会 bind 到不存在的进程，日志是「前台 null / 可见窗口 0」）。
- 默认输入法会被重置：`settings put secure default_input_method
  com.autoreply.app/.ime.AutoReplyImeService`（别用 `ime set`，弹系统选择框）。
- `--ez` 是 boolean，long 要用 `--el`（`coolTest`、`clearOnce` 这类容易写错，错了静默取 0）。
- 演示注入值必须落盘：演示中途会 `am start` 重进，不落盘第二段就退回默认。
- 重装后 `target_pkgs` / `drill_mode` 全丢；`Feature.DEMO` 默认 false，不写
  `shared_prefs/features.xml` 就没有演示按钮（属性**必须带引号**）。
- 演示启动时若前台是 AutoReply，它要先拉目标应用，模拟器上经常 16 秒不够 ——
  先把目标应用放前台再回 AutoReply 起演示。
