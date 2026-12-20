# 项目长期约定（AutoReply）

> 细则/日期在 `.workbuddy/memory/YYYY-MM-DD.md`，可执行判据在 `tools/verify_*.py`（判据本身就是规格）。本文件只留「不遵守必翻车」的硬约束（原 20KB 版已压缩）。

## 构建与验证
- 本机可编译、可跑模拟器（`D:\android-local`：JDK17+SDK+AVD）；**别再写「本机编译不了」**。正式包走 GitHub Actions。
- push 前 `bash tools/precheck.sh`；它抓不到类型/作用域错 → 直接 `gradle :app:assembleDebug`；push 要认证，用户自己终端跑（PS 5.1 无 `&&`）。
- **零第三方依赖**；纯逻辑验算用 Python 复刻且常量从 .kt regex 读。
- 改函数名全局搜。verify 通病：先剥注释、查完整分支体（非只查名字）、**每个新 verify 必做 ≥3 反向验证**（否则 12 项全绿还改不红）。

## 接平台 / 读消息 / 位置判据
- **第一步永远先抓 dump**；只登记包名+选择器留空也有效。每个平台自己抓列表页（同源 SDK 行容器仍不同）。新字段进 profiles.json 必须同时加 Selector 解析 + verify 判据。
- 新平台「装了却不在设置页列表」先查 profiles.json 登记 + `<queries>` 包声明（列表来自 profiles.json，Android 11+ 看不见包就当没装）。陌陌：`readFallback=true` / `message=[]`（文字气泡未拍到不猜）、输入框 `#message_ed_msgeditor` + 占位「请输入消息...」、不配 listItem/nextUnread、SOCIAL_PKGS 60/天。
- Soul：空框 `text` 是占位文案→配 `inputPlaceholder`；列表页行只暴露空 ViewGroup→不配 listItem。`NodeQuery.MAX_DEPTH=32`。
- 有没有字**只看 `inputRowTail`**（同城输入框不进树，读不到≠有字）；`RIGHT_EDGE_RATIO` 只许一份；`sendEdgePoint` x 现读、y=exactCenterY。沙盒「画着不在树里」只有 delegate `setBoundsInScreen(0,0,0,0)` 有效，uiautomator dump 不能当判据。
- **唯一判据 `readableMessage`**（三处共用）。代发招呼（startsWith 缘分小助手）必须读出并强制判成对方；不写同名 `exclude`；读空先上滑；`messageList` 不许退化成 RecyclerView；纯表情白名单保守。

## 演示（三道闸门 + 发送 + 冷却 + 草稿）
- 闸门：`Result.pending` 一路透传；`hasComposer` 三处必过；`sessionPrint` 指纹；nextUnread 不许含 `text=">>"`；`tv_unread_count` 区分「真没未读」与「没找到入口」。
- 发送：发出与否**只认文本**（`GreetingProgress.similar`）不数条数；点不动依次换注入；填入后 8s 内不判对方插话。
- 冷却：`enterDemoCool` 4→8→16→20s 封顶 15min、不耗时长预算；两条叫醒路径互斥；停止/新场必清 `demoCoolStart`+`demoCoolTask`；唯一还停的分支 `inputRowTail==SEND`（须配 `hasDraft`）。
- 草稿：`onImeDraftCleared`→`demoReplayDraft` 原样重写（≤2 次，禁 runAuto/batchStep）；耗尽后唯一收口 `demoSendWhatIsThere`；`demoSkipDraft` 不 stopDemo；一轮等待一个编号（`demoPasteSeq` 五处作废）；等粘贴期分条定时器只等不写；读不到内容用剪贴板作证；两链看见字只排一次发送；notesTick 日志变即重画。
- 续聊：发到第几条单独落盘；判据=已确认发出(Dice≥0.55)+对方没回+≥8min 同天；只跟一个会话。

## 配置 / 插件 / 人设
- 改预设 JSON 只对新导入生效；在线那份在 `config.personaJson`，需点「同步内置人设」。
- 插件 14 项默认全开；闸门不构建但变灰保留输入值；isEnabled 须递归。
- 人设工具：lint_persona（守则不算废话）/ forge（好恶先于守则）/ ratchet（只留严格上涨，delta<3 判 HOLD，dev/holdout 的 forbid 不可改）/ studio。

## 58 / BOSS
- 58：结果页两标签（全部/找工作），必须点「找工作」；`jobResults` 按页面标记认；`jobDetail` 只放 `tv_desc`；结果页不点返回；只循环 点卡片→申请→X→下一张；等卡片≥8 拍；间隔 60–150s。
- BOSS：查回复=每满 30 或达上限（`bossReplyCheckDue`，统一 `bossReplyCheckLeft`）；交换微信请求先于固定话术（`EXCHANGE_ACCEPT` 开关+认出同意→`exchangeDonePeer`，否则不发话术）；消息页列表是 `#recyclerView` 非 `#mRecycleView`，用 `NodeQuery.messageListPage`；扫前先点「全部」；收工先 `bossSearchCheckBeforeStop`。

## 模拟器 / 分发 / 签名 / 版本
- 模拟器：force-stop/pm clear 解绑无障碍 → App 起来后重跑 `bash tools/local-dev.sh wire`；默认输入法用 `settings put secure default_input_method`；`--ez` 是 boolean、long 用 `--el`；演示注入值必须落盘；重装丢 `target_pkgs`。
- 分发：`bootstrap.json` + `AddressDiscovery.refresh`（3min 限频/10min 缓存）；换域名跑 `set_public_relay.py --purge`；verify_address_discovery。
- 签名唯一真相 `signing.json`（本机 `D:/android-local/autoreply.p12`），别混发；verify_signing / _rev_signing。
- 版本唯一真相 `version.json`（`app_version.py`）；CI 不用 `run_number`；verify_app_version。
