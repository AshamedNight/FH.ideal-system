# 项目长期约定（AutoReply）

> 细节在 `.workbuddy/memory/YYYY-MM-DD.md`（按日期）与 `tools/verify_*.py`（判据本身就是规格）。

## 构建与验证

- 本机能编译、能跑模拟器（`D:\android-local`：JDK17+SDK+AVD+gradle-home）。正式包走 GitHub Actions。**别再写「本机编译不了」**。
- push 前 `bash tools/precheck.sh`（51 步）；它抓不到类型/作用域错误 → 那类直接看 `gradle :app:assembleDebug`。
- 纯逻辑验算：Python 复刻同一份算法，**常量从 .kt regex 读**，不手抄。
- push 要认证，Agent 会卡在 credential 弹窗 → 用户在自己终端跑（PS 5.1 不支持 `&&`）。

## 技术约束

- **零第三方依赖**（无 androidx / Material / Compose / OkHttp / Gson）。
- Settings / Persona 是纯代码 UI，无 XML layout；token 走 `res/values/styles.xml` + `res/drawable/*.xml`。
- style 名**不能带点**；自定义 Button 要 `stateListAnimator=@null` + min/maxSize=0 + inset 0。

## 已知教训

- 改函数名要全局搜（`label()`→`mono()` 漏了顶栏 → CI Unresolved reference）。
- 不要把标点当拼接符（`joinToString("。")`）。
- **WebView 里 alert / file input / a.download 全静默失效**；必须接管 onJsAlert/onJsConfirm/onShowFileChooser，导出走 @JavascriptInterface。
- 网页进 APK 只留一份真源（`tools/`），构建时复制。

## 接新平台的标准流程（三次都这么走）

- **第一步永远是抓 dump，不是写逻辑**。`NodeDumper` 对未登记包名也能 dump（头部带「未登记」警告）。
- **只登记包名、选择器留空也有效**（`isTarget()` 靠 `forPackage` 认窗口）→ 登记后 dump 才会被自动回复链路用。
- **每个平台必须自己抓列表页**：同城/欢友同源 SDK，聊天页 11 个 id 全同名（连 `fl_bannner` 双 n 都一致），但列表行容器不同（`ll_root_view` vs `cl_content`）。照抄的症状是「列表 39 条、6 红点，程序说没有未读」——不报错、不崩、日志不红。
- `verify_platform_profiles.py`（precheck 51）专防「只写一半」：listItem 列表页 ≥1 行、聊天页 0 行（两头夹）。别拿 `verify_dump_profile` 的「页面类型」当判据 —— 它只在没有输入框时才走列表页分支，聊天页那半段恒绿。
- 新字段进 profiles.json 必须同时加 Selector 解析 + verify 判据（查函数体）。`listItem` 曾「写了但没解析」。
- **Soul（cn.soulapp.android，2026-12-18）**：聊天页 `#list_conversation` / `#tv_content` / `#tv_title` / `#et_sendmessage` 全可读可写；**空框 `text` 就是占位文案**（「对话由AI生成，非Soul立场」等）→ 必须配 `inputPlaceholder`；**消息列表页的行只暴露空 ViewGroup**（`#content_layout`/`#swipe_msg_header`，昵称/红点/未读全不可见）→ 不配 `listItem`/`listUnread`/`nextUnread`，列表页挑不了未读会话，只能手动点进会话后用界面触发/连点/演示。`NodeDumper` 带 `desc="..."` 的行解析别漏（`verify_dump_profile.py` 已补）。`NodeQuery.MAX_DEPTH=32`（假场景里输入框在第 25 层）。

## 位置判据（发送键 / 有没有字）

- 同城那一格**既是表情键又是发送键**：空框时右端贴屏幕右缘 36px（这一排没有发送键），有字才变发送键（表情键被挤走，右边距 195px）。→ **判「框里有没有字」只看形状**（`inputRowTail`）；该平台输入框不进无障碍树，读内容没用，**读不到 ≠ 有字**。
- 界线 `RIGHT_EDGE_RATIO` **只许一份**，`sendAnchor` 与 `inputRowTail` 共用。
- **「箭头不见了」有两种意思**（我们的话还留在框里 vs 真的没别的未读），处理完全相反。但**不是通用规律**：同城有字时 `#fastreplyview` hidden，欢友不 hidden（2026-12-08 实测）。判有没有字永远只看 `inputRowTail`，不许拿箭头状态旁证。
- `sendEdgePoint` 的 x **现读推出来**（发送键和左边那个键同宽同右边距：屏宽 − 3.1% − 键宽/2），0.90 只在没有可参照键时兜底。死比例在欢友只落 972（那一格 963~1047，只剩 9px），同城 987（实测中心 984）。y = `inputBox.exactCenterY`；**跳过文案兜底**。
- 沙盒复刻「画着但不在树里」：只有 `accessibilityDelegate.onInitializeAccessibilityNodeInfo` 里 `setBoundsInScreen(Rect(0,0,0,0))` 有效；`importantForAccessibility`/关 clickable/清文案全无效。**uiautomator dump 不能当判据**（带 INCLUDE_NOT_IMPORTANT_VIEWS），看 App 日志。
- 假平台的「下一个未读」必须在**右下角**。

## 读消息（NodeQuery）

- **「这条能不能读」只有一份判据** `readableMessage`（读取 / 读空诊断 / 是否全被排掉三处共用）。分开写必然给出相反结论。
- 平台代发招呼（`来自缘分小助手`）**必须读出来**：只留标签、卡片文案不带，标 `fromAssistant` 并**强制判成对方**。整条丢掉 = 新会话永远读空。只认 `startsWith`。
- 配置里不要再写同名 `exclude`：两处判据打架。
- **读空 ≠ 没有消息**：先上滑 1~2 页；救回来的判据是「有真人说的话」。
- `messageList` **绝不能退化成 `className=RecyclerView`**：欢友快捷回复条里也有 `#tv_content`（"语音"），first 命中会把快捷语读成对方说话。
- 纯表情补抓白名单 `FLAT_ROW_PKGS`（同城/爱聊/欢友）：只共用「消息列表直接子节点就是消息行」，**selector 并不相同**（爱聊是 `editText`）。新马甲先走保守支，没有纯表情 dump 不放开。

## 演示：三道闸门

- **「挂起」≠「没写进去」**：走输入法时 commit 常 pending，`Result.pending` 必须一路透传，`demoAwaitFill` 等到有字才点发送。
- **列表页 ≠ 聊天页**：列表行最后一条会被读到，坐标又按输入框算 → 点列表行 = 跳走。`hasComposer`（input / 可编辑 / pageHint 按 id；className 的 recyclerview 不算）三处都要过：发送前、数条数前、读消息前。
- **读不到昵称 = 换会话校验空转** → `sessionPrint`（末两条 + 条数）做指纹。
- **`tv_unread_count` 是唯一能拆开「真没未读」和「我没找到入口」的东西**。
- `nextUnread` 里**不许有 `text=">>"`**。

## 演示：点发送

- 三档：树里输入框右侧贴右缘最右那个方块 → `sendEdgePoint` → 旧比例（基准必须是 `inputBox` 本体）。**锚点取「最近」的必然是表情键**。
- 节点要**一次读取**（`SendTarget.rect`）：重排中再读会拿到 `top>bottom` 负矩形。
- **「发出去了没有」只认文本**（`GreetingProgress.similar`），**不许数条数**（表情面板/键盘重排会多读一条）。
- 点不动就换注入（坐标手势 → ACTION_CLICK → IME_ACTION_SEND）；确认阶段先多看几眼再换招（`demoPolls`）。
- 填入后 8 秒内不判「对方插话」（填入本身触发事件，实测 231ms 就清空断句队列）。

## 演示：冷却待命（2026-12-07）

- 「三次重试用完就不再点」→ `enterDemoCool`：退避 4s→8s→16s→20s 封顶，上限 15 分钟；箭头一现就接着跑、**不重开演示**。
- 两条叫醒路径必须互斥（定时轮询 + `wakeDemoCool` 事件，节流 2s）。**先撤排队轮询再叫醒**，否则各点一次箭头、连切两个会话。
- **冷却不消耗时长预算**（`leaveDemoCool` 把等待加回 `demoDeadline`）；冷却中跳过那三次短重试，否则退避被拖成 7 秒起。
- 停止 / 开新一场必须清 `demoCoolStart` **和** `demoCoolTask`（漏一个 → 点停止 20 秒后又自己动）。心跳 idle 报警要排除冷却。
- 唯一还停的分支：`inputRowTail == SEND`（框里有字 = 上一条没发出去，那是故障）。
- 沙盒 `coolTest`（`--el 45000`）：放回时排除当前会话。判据 `verify_demo_cool.py`。

## 演示：草稿被清空 / 进了剪贴板（2026-12-07~08）

- 三个缺口叠加才出症状：IME 发现框空了但**不告诉服务** → 点空框；两条等待链出口是 `batchStep` → 重新调模型；`dedup.mark` 的 `selfText` 传成对方那句 → 去重全废。
- 处置：`onImeDraftCleared(text)` → `demoReplayDraft` **原样重写**（≤2 次）。**这条路径里绝不许出现 runAuto / batchStep**。护栏：重放前先看消息区有没有那句；清空回调是迟到的，框里已有字就丢掉这条通知。
- `demoDraftText` 必须是**实际填进去的那一段**（`Result.filledText`）。
- **重放预算烧完不许 `return false`**：`demoSendWhatIsThere(why)` 是唯一收口（框里有字就发，只发认得出的）。四个出口都过它：重放放弃 / batchStep 的 SEND 闸 / **切会话之前** / 心跳兜底。
- `demoSkipDraft`：跳过这条、本场继续（**不 stopDemo**），原文存 `demoSkippedDraft`（平台把草稿贴回时靠它认人）。
- 心跳：静默 8s + 有草稿 + 无排程 → 救一次；`demoRescued` **真接手后才置位**（先前是先置再试 → 标记白烧，手动粘贴永不生效）；冷却中也救。
- `inputRowTail == SEND` **必须配 `hasDraft`**：有的平台发送键恒常可见，只看形状会每 8s 空转。
- **「跳过」≠「走人」**：出口是 `demoAwaitPaste`（90s / 每 3s 看框里，看到就点发送，等不到才跳过）。
- **一轮等待只有一个编号**（`demoPasteSeq` / `pollPasteWait(token)`），作废点五处：`demoSkipDraft` / `demoConfirmSent` / **`demoDoSend`** / `clearDemoState` / `startDemo`。不撤会：双链各点一次发送、跳过后在下一个会话重开 90s、点完又补一次空框重试。
- **等粘贴期间分条定时器只等不写**（否则顶掉粘进来那句或拼成一句，`commitText` 是插入）。
- 读不到输入框内容的平台**用剪贴板作证**（`AutoReplyImeService.clipboardDraft()`，只有默认输入法读得到）。
- 两条链同时看见字**只排一次点发送**（`if (demoSendTask != null) return`）。
- 面板 `notesTick` **日志一变就重画**（停止原因写在 `demoActive` 变 false 之后，`busy &&` 会永远挡住）。

## 情绪与「像不像人」

- 改预设 JSON 只对「新导入」生效；在跑的那份在 `config.personaJson`，要点「同步内置人设」。
- 情绪靠**反应位置**不靠形容词；提示词写动作不写台词（会被抄）。
- 三处指令打架时模型只执行最响那句（system 末尾 / user 末行）。要压住就从源头关掉。
- `CONFLICT_REPLACE` 是删了重插：带状态的列（`first_seen`）必须先读再写回。

## 人设工具链（构建期，APK 零依赖）

- `lint_persona_increment.py`：**守则不算废话**（护栏删掉人设只会更差）。
- `persona_forge.py`：只搬运不改写；**好恶先于守则判**（`opinions`）。
- `persona_ratchet.py`：只允许分数严格上涨的改动留下，`delta<3` 判 HOLD；考题只写能被机器判定的约束；分 dev/holdout，**为让 holdout 变好去改它的 forbid，它就不再是 holdout**。
- `persona_studio.html` 反「填得越多越好」：空泛条目一直红且不计入增量率。

## 插件体系（core/Features.kt）

- 14 项四组。**默认全开**；减配靠「基础」预设。每项三必填：做什么 / 关掉会怎样 / 默认值。
- 闸门 UI 侧要**不构建**（IME 几行均分宽度，藏一格留空洞），但要**变灰保留输入框**（`save()` 从 inputs 读）；ViewGroup 的 `isEnabled` 不传子 View，必须递归。
- 不在两个页面各放一个开关管同一件事。`verify_features.py` 查 id 撞车 / needs 成环 / 声明没接线。

## 开场白状态机（GreetingProgress）

- DraftQueue 是内存态；重进会话 `iSaidAlready` 为 true → **「发到第几条」必须单独落盘**。
- 续发三条判据：上次那条确认发出（Dice ≥0.55）+ 对方没回 + ≥8 分钟且同一天。**填入即推进**，不等确认。
- 只跟**一个**会话。`verify_greeting_resume.py`：最容易错的是续发分支被写进 `!iSaidAlready` 门**里面**。

## 58 同城「搜索并投递」（演示）

- **结果页分「全部」/「找工作」两个标签页**（2026-12-16 用户确认；不是改版两套布局）：搜索后默认落在「全部」页（`#tab_layout` 全部/找工作/法律咨询 + `#recycleView`），**那页不能投递**；必须点 `#tab_layout` 里的「找工作」切到职位结果页（`#recycler_list` + `#sys_actb_back_nav`，即 #215 跑通的页）。配置：`jobTabBar`=`tab_layout`、`jobTab`=text「找工作」；`wubaSearchStep` 结果页分支先 `jobTabNode`/`jobTabSelected`，未选中就 `tapNode` 切页并 return（上限 `WUBA_SEARCH_TAB_MAX=3`，`wubaTabTries` 在 reset/advance 清零）。两套页面标记都保留：全部页要被认出来才能切 tab。
- **结果页按页面标记认**（`jobResults`）：两套标签页对应两套标记 —— 找工作页：`sys_actb_back_nav`/`sys_actb_search_bar`/筛选栏/`recycler_list`；全部页：`top_search_layout`/`search_text`/`complex_search_refresh_all`/`recycleView`。不许只看 `#recycler_list`：刚提交/加载中列表容器还不在树里，整屏只剩顶栏；顶栏 `#sys_sach_search_hint` 是 EditText，会被 `searchInputNode` 通用兜底当搜索框 → 反复点搜索打回加载态死循环。`jobList` 同时认 `recycleView` 与 `recycler_list`；`searchHint`/`searchEntry` 同时认 `search_text` 与旧 id。
- **`#tv_job_name` 全部页卡片上也有，`jobDetail` 只许放 `#tv_desc`**：放 `tv_job_name` 会把结果页判成详情页 → 等 4 拍 → 找返回键失败停演示「找不到返回按钮」。全部页底部那个 `#tv_desc` 是 hidden，isVisibleToUser 过滤后不会命中。
- **结果页不点返回**：全部页的返回键叫 `#back_btn`，**不要**登记进 `jobBack`（结果页上绝不点返回，用户要求）。`wubaSearchGoBack` 见 `jobResultsPage` 直接跳过。
- `wubaSearchStep` 结果页判定排在详情页/详情等待/搜索输入页/搜索入口**之前**；`searchInputNode` 通用兜底排掉 `searchHint` 节点。
- **结果页上只循环**：点开 JD 卡片 → 详情「申请职位」→ 投递成功页点 X 退出 → 回到结果列表继续下一张；不点返回、不点搜索条（只有顶部明确是别的关键词才重搜；`wubaSearchOnInput` 不清 `wubaEntryTries`，否则次数上限失效）。关键词读不到/刚提交也认下结果页；等卡片 `WUBA_SEARCH_EMPTY_WAIT_MAX`≥8 拍≈12s；卡片间隔仍 60~150 秒随机。
- 不同页面返回键 id 不同：详情 `#ivBack`、旧结果页 `#sys_actb_back_nav` —— `jobBack` 登记这两个（布局 B `#back_btn` 故意不登记）。

## verify 脚本的通病

- **读到了注释/文档字符串**：先剥注释（`strip_comments`）或走 AST。
- **只查名字存在，不查是否真在传值/在哪个分支**：查完整条件、赋值链、分支体（大括号配对）。`seq()` 返回 None 才是「顺序正确」（写反过，12 项全绿还改不红）。
- **每个新 verify 写完必须做反向验证**（≥3 向），不做就等于没写。

## BOSS 搜索演示（查回复 / 交换微信）

- 查回复触发 = **每满 30 个招呼或达到本场上限**（`bossReplyCheckDue(greeted, limit)`）。只认 `% 30` 时 demoLimit 15 永远不触发；进度/倒计时统一用 `bossReplyCheckLeft`，不许另写一套公式。
- 对方主动发来交换微信请求（`exchangeRequestShown` / `exchangeAcceptNode`）：**先于固定话术**处理——`EXCHANGE_ACCEPT` 开着且认出「同意」就点同意记 `exchangeDonePeer`、不再发固定回复、返回消息列表；闸门关或认不出也不发固定话术，直接跳过。
- 消息页 `convRows` 为空时先等 `BOSS_SEARCH_REPLY_LIST_WAIT_MAX` 拍（1.2s），别把加载中当「没有会话」切回职位页。
- **消息列表页（2026-12-18 dump）**：BOSS 消息页顶部 `#contact_tab_view` 有 4 个 `#tv_title` 分类（「全部」/「新招呼」/「仅沟通」/「有交换」），且 BOSS 会**记住上次停在哪个分类**（真机停在「新招呼」）。消息页三页 ViewPager `#contact_vp` 的列表都是 `#recyclerView`，**不是 `#mRecycleView`（那个是聊天页）**。所以认消息页用 `NodeQuery.messageListPage`（底部 tab 可见 + 会话行 `#tv_name`），**不许用 `firstMatch(root, profile.messageList)`**。扫回复前每轮先点一次「全部」标签（`convTabBar` / `convTabAll` → `NodeQuery.convAllTabNode`，`bossReplyAllTabTapped` 只点一次），到上限 / 关键词全搜完的收工路径都先走 `bossSearchCheckBeforeStop`（还有 `bossReplyCheckedGreeted` 没查完的已招呼就先进查回复阶段再停）。

## 本机模拟器坑

- `pm clear` / `am force-stop` 会**解绑无障碍** → 点「演示」只弹 toast。跑之前 `bash tools/local-dev.sh wire`，且**App 进程起来之后再 wire**。
- 默认输入法用 `settings put secure default_input_method com.autoreply.app/.ime.AutoReplyImeService`（别用 `ime set`，弹系统选择框）。
- `--ez` 是 boolean，long 必须 `--el`（`--ei/--ez` 静默取 0）。
- 演示注入值必须**落盘**（中途会 `am start` 重进）。重装后 `target_pkgs`/`drill_mode` 全丢，`Feature.DEMO` 默认 false（属性必须带引号）。
- 模拟器 SystemUI 会 ANR；点「演示」没反应时先截图确认前台。演示启动时若前台是 AutoReply，要先拉目标应用，16 秒常不够。

## 分发地址发现（防随机域名，2026-12-17 #219）

- cpolar 免费随机子域名会变；写死在 APK distribution.json 里的 relayUrl 一变就全量 404（cpolar 边缘 HTML 404，「心跳通了更新 404 / 重装才好」先查这里）。
- 引导层：仓库根 `bootstrap.json`（relayUrl + updatedAt），APK blob `bootstrap` 列 jsDelivr×2 + raw.github；`AddressDiscovery.refresh` 3 分钟限频、https+/v1 校验、10 分钟缓存桶、后台线程；`AppConfig.activeRelayUrl` 统一给 llmBaseUrl/reportUrl/updateUrl。
- 接线三处：App.onCreate refreshAsync；Diag.beat 失败后 refresh+立即重试；UpdateChecker.check 失败后 refresh+URL 变了重试 attempt。
- 换域名只跑 `python tools/set_public_relay.py --relay-url https://新域/v1 --purge` 并 push（成员机自动恢复，不重装）；判据 `verify_address_discovery.py`（precheck 84）。

## 签名指纹唯一（2026-12-17）

- 两把密钥混发 = 手机只报「签名不一致/应用未安装」。唯一指纹在根 `signing.json`；本机 key 是 `D:/android-local/autoreply.p12`（7907d466…，口令以 `tools/local-dev.sh` 的 `KEYSTORE_PASS` 为唯一真相），CI 必须把 GitHub Secret `KEYSTORE_B64/KEYSTORE_PASS` 对齐同一把。
- `tools/apk_signature.py` 纯标准库解析 APK Signing Block v2/v3 证书 SHA256；`publish` 先 `verify_apk_signature` 再拷贝；`local-dev.sh` 缺密钥/指纹不符直接拒绝不再现场 genkeypair；CI 指纹≠signing.json exit 1。
- 判据 `verify_signing.py` / `_rev_signing.py`（precheck 85）；换密钥必须三处同步并全员卸载重装一次。

## 版本号单一真相（含 CI，2026-12-17）

- `version.json` 是 app 版本号唯一真相：本地 `local-dev.sh build` 与 CI `Resolve version` 步骤都用 `python3 tools/app_version.py --env` 注入 APP_VERSION / APP_VERSION_CODE；**CI 不能再用 `github.run_number` 当版本号**（运行编号与 app 版本是两套数字，实测 CI #217 < 线上 #219，产物被手机当旧包、Release latest 成降级包）。
- `generate update.json` 的 code 取 `$APP_VERSION_CODE`；`tools/verify_app_version.py` 第 [6] 节守这条，反向脚本 `tools/_rev_app_version.py`。
