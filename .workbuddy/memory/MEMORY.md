# 项目长期约定（AutoReply）

## 构建与验证

- **本机能编译、能跑模拟器**（`D:\android-local`：JDK17 + SDK + AVD x86_64 + gradle-home，
  `local.properties` 已指过去）。命令与环境变量见 `.workbuddy/memory/2026-12-05.md`。
  出正式包仍走 GitHub Actions（`git push` → artifacts；`git tag vX.Y.Z` → Release）。
  **别再写「本机编译不了」** —— 那导致了很多轮「推 CI 等 3 分钟」的浪费。
- **push 前跑 `bash tools/precheck.sh`**（42 步，十几秒）。它抓不到类型/作用域错误
  （但本机能跑 `gradle :app:assembleDebug`，类型错误直接本地就红）。
- 需要验算纯逻辑时，用 Python 复刻同一份算法，**从 .kt 源码 regex 读常量**，不要手抄：
  `tools/verify_splitter.py`、`tools/verify_emotion.py` 是范例。
- push 要认证，Agent 跑会卡在 credential 弹窗 → 由用户在自己终端执行。
  `git add -A` 不等于提交；三步 `add` → `commit` → `push`。PS 5.1 不支持 `&&`。
  Agent 可以代跑 add + commit，只把 push 留给用户。

## 技术约束

- **零第三方依赖**：不引 androidx / Material / Compose / OkHttp / Gson。
  HTTP、JSON、Trie 都用系统 API + 手写。
- 三页里后两页（Settings / Persona）是**纯代码 UI**，没有 XML layout；
  视觉 token 走 `res/values/styles.xml` 和 `res/drawable/*.xml`。
- style 名字**不能带点**（`Text.Display` 会被当隐式父样式）。
- 自定义 Button 必须 `stateListAnimator=@null` + min/maxSize=0 + inset 0。

## 已知教训

- 改函数名要全局搜：`label()` → `mono()` 漏了顶栏，CI 报 Unresolved reference。
- 不要把标点当"拼接符"（`joinToString("。")`）。
- **WebView 里 alert / file input / a.download 全是静默失效**：不报错、不留日志、
  只是"点了没反应"。装本地网页必须接管 onJsAlert + onJsConfirm +
  onShowFileChooser，导出改走 @JavascriptInterface。接缝靠
  `tools/verify_studio_app.py`（precheck 26）比对名字，编译检查不到。
- 网页进 APK 只留一份真源（`tools/`），构建时复制进 assets；仓库不留副本，
  否则改了网页忘了同步就是两套判据。

## 位置判据（发送键 / 下一个未读）

- **同城那一格既是表情键又是发送键**（2026-12-06 第三轮，用户点破）：
  空框时右端是表情键（贴屏幕右缘 36px，这一排**没有发送键**），框里一有字才变成
  发送键（表情键被挤到左边，右边距 195px，右端空出一格给画出来的发送键）。
  → 「框里有没有字」**只能看形状**（`NodeQuery.inputRowTail`：右端键贴不贴边），
  这个平台的输入框压根不进无障碍树，读内容没用。空框点右端 = 弹表情面板，
  日志却写「已点发送」，还会连点三次。**读不到内容 ≠ 有字**。
- **「箭头不见了」有两种意思**：同城 `#fastreplyview` 在框里有字时整体 hidden ——
  「我们的回复还留在框里没发出去」和「真的没有别的未读了」画面上一样。
  收尾文案必须分开说，否则用户以为最后一条已经发了。
- 界线数字 `RIGHT_EDGE_RATIO` 只许有一份，`sendAnchor` 和 `inputRowTail` 共用；
  verify 从源码读它再复算两份 dump（改 0.20 会让三节同时红）。
- 沙盒必须能复现「空框时右端是表情」那个态（`swapSend`），否则这类错在本机永远验不出来。

## 读消息（NodeQuery）

- **「这条能不能读」只有一份判据**：`readableMessage`，读取 / 读空诊断 /
  「是不是全被排掉」三处都走它。分开写必然给出相反结论 —— 踩过「诊断说命中
  1 条被排掉、实际读的时候一条都没看见」（因为一个数整棵树、一个看作用域）。
- **平台代发招呼（`来自缘分小助手`）必须读出来**：只留标签、卡片上的平台文案
  一律不带（喂给模型只会答非所问），标 `fromAssistant` 并**强制判成对方**
  （全宽卡片会落到「双边留白」被判成我方，那样反而不会回）。
  整条丢掉 = 新会话永远读空（11-22 丢过一次，12-05 复发）。
  判据只认 `startsWith`，别用 contains —— 会吞掉真人那句「缘分小助手推荐的还行」。
- 配置里不要再写一条同名的 `exclude`：两处判据打架，改哪处都像没改。
- **读空 ≠ 没有消息**：先上滑 1~2 页。救回来的判据是「有真人说的话」，
  不是「非空」—— 一张招呼卡会把上面整段对话顶掉。

## 演示（全自动代发）三道闸门

- **「挂起」不等于「没写进去」**：`TextWriter` 走输入法时 `commit` 常因焦点没建立
  而 pending（它会替用户点一下输入框，草稿随即上屏）。演示若把 pending 当
  「这条不用回」往下走，就是「草稿填了、没发、还退出了会话」。
  → `Result.pending` 必须一路透传，`demoAwaitFill` 等到有字才点发送。
- **列表页 ≠ 聊天页**：列表行里的最后一条消息会被 `message` 选择器读到，
  `sendTapOffset` 又按输入框算坐标（列表页没有输入框）→ 点在列表行上 = 跳走。
  → `NodeQuery.hasComposer`（input 命中 / 可编辑 / pageHint 里**按 id** 的锚点；
  className 的 recyclerview 不算，列表页也有）。三处都要过：发送前、数条数前、读消息前。
- **读不到昵称 = 换会话校验空转**：`afterPeer.isNotEmpty() && afterPeer == peer`
  在同城（两个空串）直接跳过。→ `NodeQuery.sessionPrint`（末两条消息 + 条数）做指纹。
- **没有「下一个未读」按钮的平台**（同城那种悬浮球时有时无）：`demoWentBack` 只按
  一次返回，回列表 → `listUnreadRow` 点**行右侧 62%**（正中是头像，会进个人主页）。
  按之前必须有 `listItem` 配置，按完没到列表页就停，绝不连按。
- **`tv_unread_count` 是唯一能拆开「真没未读」和「我没找到入口」的东西**。没有它，
  日志就会把"能力不足"说成"平台没有未读"——用户看着红点只会认为程序坏了。
- `nextUnread` 里**不许有 `text=">>"`**：任何界面上的箭头都会被点，那是全项目
  唯一主动点击的东西。
- `listItem` 这个字段心遇早就写了、`Selector` 从来没解析 —— 又一个「声明了没接线」。
  新字段进 profiles.json 时，必须同时加 Selector 解析 + verify 判据（查函数体，
  不查整份文件；第一版只查"文件里有没有这句话"，删掉整段照样绿）。

## 情绪与"像不像人"

- 改预设 JSON 只对"新导入"生效；在跑的那份在 `config.personaJson`，要点「同步内置人设」。
  代码层（Emotion 段 / oocOf / styleRules）立刻生效。
- 情绪靠**反应位置**不靠形容词。提示词写"动作"，不写台词（会被抄）。
- 三处指令打架时模型只执行最响的那句（system 末尾 / user 末行）。要压住就从源头关掉，
  加"例外"没用。
- `CONFLICT_REPLACE` 是删了重插：带状态的列（`first_seen`）必须先读再写回。

## 人设蒸馏（女娲 / nuwa-skill）

- 仓库 `alchaincyf/nuwa-skill`（MIT，39.6k stars）。**借方法论，不借流程**：
  它的六路调研要求对象有公开语料，我们的 preset 是虚构角色，第一步就卡死。
  六层里我们只用得上「表达 DNA」那一层。
- **不做运行时依赖**：APK 零依赖，且它要 agent runtime + 联网调研。只能做**构建期工具**
  （`tools/*.py` → 产出 `assets/personas/*.json`，APK 依赖数不变）。
- 最锋利的一条是「增量筛」：不看这份文档的模型会不会也这么说？会，就删。
  已落成 `tools/lint_persona_increment.py`（具体 / 守则 / 混合 / 空泛 / 中性，
  **守则不算废话**——护栏删掉人设只会更差）。
- 它的评分卡引 arXiv 2605.23899：LLM 自评接近随机。所以 `oocOf` 只能抓硬伤，不能当质量门。
- `tools/persona_studio.html`：网页版人设编辑器（单文件、无依赖）。实时跑同一套增量判据，
  刻意反「填得越多越好」——空泛条目一直红着且不计入增量率。
- `tools/persona_ratchet.py`：棘轮回归。改人设/提示词后，**只允许分数严格上涨的改动留下**。
  打分全是确定性规则（词表正则从 .kt 抽，自检会查一致性），不调模型——LLM 自评接近随机。
  刻度：95+ 可直接发 / 80~94 露怯 / <80 不像人。`delta < 3` 判 HOLD，别拿噪声当结论。
  考题（`tools/regression/cases.json`）只写**能被机器判定**的约束（ask/max_len/forbid），
  不写标准答案——写成标准答案会训出复读机。

## 插件体系（core/Features.kt）

- 14 项开关，四组。**默认全开 = 保持一致**，减配靠「基础」预设（3 项），不能替老用户关。
- 每个 Feature 三个必填：做什么 / 关掉后会怎样 / 默认值。"关掉后会怎样"那句是页面
  能不能用起来的关键 —— 不写，用户只能全部开着不敢动。
- 闸门在 UI 侧要**不构建**而不是 GONE：IME 那几行是均分宽度，藏一格留空洞。
- 不要在插件页和设置页各放一个开关管同一件事（clipboard_auto 踩过）。
  插件页只收**原本没有开关**的功能。
- `tools/verify_features.py`（precheck 21）：枚举写错不报错只不生效 ——
  id 撞车、needs 成环、声明了没接线，三种都编译能过运行不崩。
- **双闸段落必须写状态行**。插件（装没装）+ 本页勾（用不用）是 AND，设置页只画
  自己那一道时，插件关掉后界面还在说"启用中"。六处：开场白/提问/分条/早安/人设/记忆。
  状态文字、灰化、说明条都要在 `onResume` 重算（不做整页 recreate，会丢未保存输入）。
- 关掉时**变灰保留输入框**，不要不构建：`save()` 从 `inputs` 读，不建就等于把内容写成空。
  ViewGroup 的 `isEnabled` 不传给子 View，必须递归。
- 一次开关要能对上"它管哪一半"：`REENGAGE` 只有面板按钮（不是自动回访），
  `DRILL` 只藏面板 chip 不改 drillMode —— 文案承诺自动 = 用户以为关了其实还在跑。

## 多发开场白的状态机（core/guard/GreetingProgress.kt）

- DraftQueue 是**内存态**，跨重启就没了；而重进会话时 `iSaidAlready` 为 true，
  开场白分支根本不会进。所以"发到第几条"必须单独落盘。
- 续发判据三条，缺一条就是连发：**上次那条确认发出**（填入原文 vs 最后一条我方消息，
  字符多重集 Dice ≥0.55）+ **对方没回** + **≥8 分钟且同一天**。
- **填入即推进**，不等"确认发出"：等确认的话，读屏读不到时同一条会被反复填。
  推进了但其实没发也不会重发（pending 和 lastSelf 对不上 → 按没发处理）。
- 刚填不久（<8min）**一律不动**。否则"填完还没点发送"的那次界面变化会让
  `lastSelf` 还是上一条 → 判"不像" → 游标被自己的填入动作清掉。
- 只跟**一个**会话（后填的覆盖前一个）。多槽要过期清理，漏清的后果是
  "回到旧会话它自己补一句"，比少发一条难受。宁可少发。
- `tools/verify_greeting_resume.py`（precheck 28）：8 处接缝。最容易错的是
  续发分支被写进 `!iSaidAlready` 门**里面**（等于没做）。

## 人设工具链（构建期，APK 零依赖）

- `tools/persona_forge.py`：素材 → persona.json。**只搬运不改写**，空字段留空（不编），
  口头禅只报频次不写入（声明了没示范的口癖，模型会去追它）。
  判据 import `lint_persona_increment` —— 只有一份。
  **好恶必须先于守则判**：「受不了 X」会被 classify 判成守则（「不」是守则标记），
  但它既不是命令也不是说话方式，所以有 `opinions` 这个字段。
- 棘轮考题分 **dev / holdout**（`--split`，默认 dev）。8 条留出集的考点不与 dev 重叠。
  规矩：**为让 holdout 变好去改它的 forbid，它就不再是 holdout**。
  技术拦不住，只能写进报告。
- `tools/verify_refs.py`（precheck 30）：precheck→脚本、Kotlin→assets、HERE 路径、
  脚本间 import。这类错没有任何症状（脚本改名后那一步静默跳过）。

## verify 脚本的两个通病（都踩过两次以上）

- **读到了注释/文档字符串**：`verify_studio_sync` 读到注释里的常量、
  `verify_refs` 把文档里的示例 `HERE / "xxx"` 当真引用。
  → 字符串里的东西是给人看的；要判代码，先剥注释或走 AST。
- **只查名字存在，不查是不是真的在传值**：`verify_greeting_resume` 第一版查
  `"greetingPart >= 0"` 字符串，注释里也有，删掉整个分支照样绿。
  → 查**完整条件**和**赋值链**（`greetingIndex = draftRes.greetingIndex`）。
  每个新 verify 写完必须做反向验证（至少三向），不做就等于没写。

## 演示点发送（2026-12-06）

- **"点发送"只认两个东西**：树里「输入框右边那个方块」（`NodeQuery.sendAnchor`），和比例兜底
  （`sendTapOffset`，**基准必须是输入框本体** `inputBox`，宽度 < 92% 屏宽）。
  - 基准取成整行容器 → 点会夹到屏幕右缘，落进缝里：派发成功、日志全绿、什么也不发生。
  - **锚点必须是"贴屏幕右缘、最右"那个，不能是"最近"那个。** 输入区一排是
    `输入框 | 表情 | 加号 | 发送`，最近的永远是表情键 —— 点下去弹的是表情面板
    （12-06 第二轮真机：日志全绿、输入框里那句还在、屏幕上多了表情面板）。
    判据：右边 + 同一行 60% 交集 + 右边距 ≤10% 屏宽，多候选取最右。
  - 节点要**一次读取**（`SendTarget.rect`）：重排中再读会拿到 `top>bottom` 的负矩形。
- **"发出去了没有"只认文本**：拿刚写进去的原句（`Result.draft`）跟"最后一条我方消息"比
  （`GreetingProgress.similar`）。**不许数我方消息条数** —— 表情面板/键盘弹起会把消息区
  重排，`readMessages` 多读出一条，条数 +1 就报"已发出"，其实什么都没发。
- **演示不回会话列表**：同城右下角那颗悬浮球就是未读的存在证明，它在就有、不在就没有。
  一直在会话页里点它换会话；重试 3 次仍不在 → 结束。按返回回列表是"一路退出 App"的起点。
- 点不动就换注入方式（坐标手势 → ACTION_CLICK → 输入法 `IME_ACTION_SEND`），
  但**输入法那一路只在 imeOptions 真声明了 actionSend 时才能用**，否则是多行框插换行。
- 确认阶段**先多看几眼再换招**（`demoPolls`）：一眼没清空就重点一次 = 对方收到两条一样的。
- 假平台用「发送键无 id / 无文案」开关模拟同城自绘键，本机可闭环
  （`verify_send_anchor.py` 是 precheck 43）。
- 老坑：`getBooleanExtra(default=false)` 缺 key 返回 false 不是 null，`?:` 兜底是死代码；
  `func_body()` 对表达式体函数会返回**下一个函数**的函数体（判据会假绿）。
- `replaceExisting` 这类"声明了没接线"又踩一次：`TextWriter.write(replaceExisting=true)` 只传给
  输入法通道，无障碍通道一律"框里有内容就不覆盖" → 断句第二段被推给输入法 →
  `commit` 乐观返回 true、字没上屏 → 下轮读到空框就停。参数要一路接到 `ACTION_SET_TEXT`，
  写完**回读校验**（返回 true 只代表请求被接受）。
- 填入后 8 秒内不判"对方插话"：填入本身就触发事件回调，读到的是同一条旧消息，
  实测 231ms 就把断句队列清空（回复只剩半句）。
- 反向验证要改**完整条件**：把 `if (res.written && next.isNotBlank()) demoDraftText = next`
  改成 `if (false) demoDraftText = next`，子串还在 → 判据假绿。

## 发送键「框里有字就没了」（2026-12-06 第三轮，同城）

- **同一次 dump 里存在两种态，不要拿空框那份当全部**：空框时发送键在树里
  （`FrameLayout [924,1928,1044,2042]`），框里一有字就退化成 `View [0,0,0,0]`，
  而表情键 `[765,1928,885,2042]` 照常挂着，输入框右缘 915→756。
  旧比例 0.66 算出来 (825,1985) = **表情键中心** → 弹表情面板 → 日志全绿啥也没发。
  判据只有一份：`dumps/同城聊天页-有字.txt`，`verify_send_anchor.py` 第 2 节复刻。
- 这类平台配 `sendEdgeTap`：x = 屏宽 × 0.90、y = **inputBox.exactCenterY**；
  同时**跳过文案兜底**（树里没有的东西，兜底只可能命中别的 —— 真机那下把会话点走了）。
- **演示的「已发出」只认文本**（`if (demoActive) sentByText else ...`）。
  SentTracker 的条数判据在演示里必须禁用：表情面板弹起会把消息区重排、多读出一条。
- **沙盒怎么复刻「画着但不在树里」**：`importantForAccessibility = NO /
  NO_HIDE_DESCENDANTS` 无用、关 clickable 无用、清空文案无用。
  唯一有效的是在 `accessibilityDelegate.onInitializeAccessibilityNodeInfo` 里
  `info.setBoundsInScreen(Rect(0,0,0,0))` —— 因为主 App 的锚点真正判掉它靠的是
  「矩形失效就丢掉」，不是「节点在不在」。
  **uiautomator dump 不能当判据**：它会带 `FLAG_INCLUDE_NOT_IMPORTANT_VIEWS`，
  把不该出现的节点也列出来；要看 App 自己的日志。
- 假平台那颗「下一个未读」必须在**右下角**（`bottomMargin=160dp`），真机就在右下。

## 草稿被平台清空：重放同一句，不许重新生成（2026-12-07）

- **三个缺口叠在一起才会出这个症状**（每个单独都不报错）：
  ① `AutoReplyImeService.verifyWritten` 250ms 回读发现框空了、把草稿放剪贴板，
  **但不告诉服务** → 服务以为写好，点空框；
  ② 两条等待链的出口是 `batchStep` → **重新调模型**（同一句换个说法说两遍）；
  ③ `dedup.mark` 的 `selfText` 传成对方那句，与 `isDuplicate` 的我方上一句
  **永不匹配** → 30 分钟去重全废。
- 处置：`onImeDraftCleared(text)` 回传 → 撤回已排的发送 → `demoReplayDraft`
  把 `demoDraftText` **原样重写**（最多 2 次，真机第二次能留住）→ 上屏再点发送。
  **重放路径里绝不许出现 runAuto / batchStep。**
- 两道护栏：重放前先看消息区有没有那句（有的平台「清空即发送」）；
  清空回调是**迟到**的（回读挂在主线程队列上），先看框里现在有没有字，
  有字就丢掉这条通知 —— 否则会重放两次、日志两行「草稿已上屏」。
- **`demoDraftText` 必须是「实际填进去的那一段」**（`Result.filledText =
  parts.first()`），不是 `Result.draft`（整段）。拿整段比对，清空回调对不上
  → 不重放 → 第一段丢掉、只发后半句。
- **`demoDoSend` 的空框分支：先重放，再 `fillNextSegment`。** 反过来时
  "框空"被当成"上一句已发"，第一段直接跳过。
- 沙盒 `clearOnce`：写入后 **200ms** 清空 + 落剪贴板，**只清第一次**
  （第二次要留住才验得到"重放成功后继续发"）。200ms 必须早于 IME 的 250ms 回读。
- 判据 `tools/verify_ime_clear_replay.py`（precheck 47）。
  `seq()` 返回 None = 全部按顺序找到（别把方向写反）；
  判"在某分支里"要用大括号配对取分支体（`branch_body`），只查字符串存在会假绿。

## 本机跑演示的环境坑（模拟器）

- `pm clear` / `am force-stop` 会**解绑无障碍**（`dumpsys accessibility` 里
  `Bound services:{}`）→ `CaptureService.instance == null` → 点「演示」只弹
  「读屏没开」的 toast，确认框根本不出现。跑之前先 `bash tools/local-dev.sh wire`。
- 默认输入法会被重置：`adb shell settings put secure default_input_method
  com.autoreply.app/.ime.AutoReplyImeService`（别用 `ime set`，它会弹系统选择框）。
- 重装后 `target_pkgs` / `drill_mode` 全丢；**`Feature.DEMO` 默认 false**
  （`Preset.ALL -> f != Feature.DEMO`），不写 `shared_prefs/features.xml` 就没有演示按钮。
  写 SP 文件**属性必须带引号**，否则 XML 解析失败、静默回默认值。
- 演示启动时若前台是 AutoReply，它得先拉目标应用，模拟器上**经常 16 秒不够**；
  先把目标应用放前台再回 AutoReply 起演示就正常。
