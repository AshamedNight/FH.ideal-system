package com.autoreply.app.ui

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.graphics.Rect
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.app.Activity
import android.app.AlertDialog
import android.widget.Button
import android.widget.TextView
import android.widget.Toast
import android.view.View
import com.autoreply.app.BuildConfig
import com.autoreply.app.R
import com.autoreply.app.capture.CaptureService
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.guard.DraftQueue
import com.autoreply.app.core.guard.PacerGuard
import com.autoreply.app.core.guard.ReplyDedup
import com.autoreply.app.core.guard.ReplyFlow
import com.autoreply.app.core.guard.SentenceSplitter
import com.autoreply.app.core.guard.SentTracker
import com.autoreply.app.core.llm.ReplyEngine
import com.autoreply.app.core.llm.ConversationMemory
import com.autoreply.app.core.llm.Turn
import com.autoreply.app.core.log.ChatLogStore
import com.autoreply.app.core.persona.PersonaLoader
import com.autoreply.app.core.persona.PersonaPresets
import com.autoreply.app.notify.NotifyContext
import com.autoreply.app.platform.AccessibilityReplySink
import com.autoreply.app.platform.ChatMessage
import com.autoreply.app.platform.ClipboardPeerText
import com.autoreply.app.platform.FillResult
import com.autoreply.app.platform.NodeQuery
import com.autoreply.app.platform.Profiles
import com.autoreply.app.platform.TextWriter
import kotlin.random.Random

/**
 * 首页。刻意只有状态 + 几个开关，不放任何"开始"主动作 ——
 * 因为本 App 没有"全自动跑"这个状态：它收到消息才动，且发送永远由人点。
 * 给它做一个大开关会让人误以为"点了就托管了"。
 */
class MainActivity : Activity() {

    private lateinit var config: AppConfig
    private lateinit var statusService: TextView
    private lateinit var statusNotify: TextView

    /** 01 块的四件套：结论 / 元信息 / 一条证据 / 剩下几条。 */
    private lateinit var statusVerdict: TextView
    private lateinit var statusMeta: TextView
    private lateinit var statusLogLatest: TextView
    private lateinit var statusLogSame: TextView
    private lateinit var output: TextView

    /** 麦克风权限的请求码（只有「说一句」用得上）。 */
    private val reqMic = 9101

    private val uiHandler = Handler(Looper.getMainLooper())

    /**
     * 「已授权未连接」补看的间隔与次数上限（40 × 1.5s = 60 秒）。
     *
     * 上限按实测定：覆盖安装后系统自己 bind 回来，最快几秒、**最慢见过 45 秒**。
     * 定 36 秒会在最慢那一档刚好放弃。
     */
    private val STALE_EVERY_MS = 1_500L
    private val STALE_MAX_TRIES = 40

    /**
     * 「已授权但没连上」时的补看循环（见 [refresh]）。
     *
     * 为什么是循环而不是"1.5 秒再看一眼"：实测（2026-12-10 模拟器）覆盖安装后
     * 系统要 **20~45 秒**才把服务 bind 回来，看一次根本等不到。而界面自己不会重画
     * （refresh 只挂在 onResume 上），用户就一直盯着一句"未连接"—— 其实后面早就连上了。
     *
     * 只在**真连上了**才重画，且 [STALE_MAX_TRIES] 次之后停：无条件重画会自己喂自己
     * （refresh 里发现没连上又会排一次），1.5 秒一次永远刷下去。
     */
    private val staleRecheck = object : Runnable {
        override fun run() {
            staleWatching = false
            if (CaptureService.instance != null) {
                refresh()
                return
            }
            if (staleTries >= STALE_MAX_TRIES) return
            staleTries++
            staleWatching = true
            uiHandler.postDelayed(this, STALE_EVERY_MS)
        }
    }

    private var staleWatching = false
    private var staleTries = 0

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        // 只给自测用的崩溃开关：`am start --ez crash_test true`。
        // 造"真崩溃"没法从外面伪造 —— `am crash` 走的是 native 崩溃，
        // 不会经过这个进程的 UncaughtExceptionHandler，测不到我们那条路径。
        // 正式包里 BuildConfig.DEBUG 是 false，这段会被整个折掉，不会被人利用。
        // `am start --ez` 与 `-e`（字符串）两种写法都认：不同 shell 版本
        // 对 --ez 的解析不一样，为了一个自测钩子折腾半小时不值得。
        val crashTest = intent?.getBooleanExtra("crash_test", false) == true ||
            intent?.getStringExtra("crash_test") == "true"
        android.util.Log.i("AutoReply", "crash_test=$crashTest debug=${BuildConfig.DEBUG}")
        if (BuildConfig.DEBUG && crashTest) {
            throw IllegalStateException("自测崩溃：用来验证崩溃现场能上报到面板")
        }

        config = AppConfig(this)

        // ---- 「更多」折叠：首屏少一屏 ----
        //
        // 05 调试 + 06 运行日志平时用不到，展开会白占一屏，
        // 而首屏最该被看到的是「状态 / 授权 / 操作 / 打开」。
        // 折叠状态记在本机（下次打开还是你上次的选择）。
        val advanced = findViewById<android.view.View>(R.id.advanced)
        val btnMore = findViewById<android.widget.TextView>(R.id.btn_more)
        val uiSp = getSharedPreferences("main_ui", MODE_PRIVATE)
        val applyMore = { open: Boolean ->
            advanced.visibility = if (open) android.view.View.VISIBLE else android.view.View.GONE
            btnMore.setText(if (open) R.string.btn_more_hide else R.string.btn_more_show)
        }
        applyMore(uiSp.getBoolean("advanced", false))
        btnMore.setOnClickListener {
            val open = advanced.visibility != android.view.View.VISIBLE
            applyMore(open)
            uiSp.edit().putBoolean("advanced", open).apply()
        }

        // 内置人设（assets/personas）：只装一次、不激活。
        // 放在启动时做，这样输入法面板里的人设列表也能看到它，
        // 不用先绕去「话术管理」才出现。
        PersonaPresets.seedBundled(this)

        // 输入法面板里点「说一句」但还没授权麦克风 → 会带着这个 extra 跳过来要一次。
        // 权限必须由一个 Activity 要，输入法服务（Service）自己弹不出来。
        if (intent?.getBooleanExtra("ask_mic", false) == true) askMic()

        statusService = findViewById(R.id.status_service)
        statusNotify = findViewById(R.id.status_notify)
        statusVerdict = findViewById(R.id.status_verdict)
        statusMeta = findViewById(R.id.status_meta)
        statusLogLatest = findViewById(R.id.status_log_latest)
        statusLogSame = findViewById(R.id.status_log_same)
        output = findViewById(R.id.output)

        // 日志只画最新一条，历史记录收进弹窗（完整按天日志仍在设置页导出）。
        findViewById<Button>(R.id.btn_log_all).setOnClickListener { showAllNotes() }

        // **长按状态块 = 复制落盘的运行日志。**
        //
        // 界面上只画 4 条，出事前的那几行一定已经被顶掉（2026-12-11 720 那台：
        // 用户截到的四格全是「看不到目标界面」，前因一条不剩）。日志在
        // `files/log/run-*.log` 里一行不少，但设备没 root 拿不出来 ——
        // 长按复制是唯一不需要电脑的出口。
        //
        // 读盘会阻塞（几百 KB），放到后台线程，回来再写剪贴板。
        // 改：长按结论行（原长按整个状态块）。结论行一直看得见、长度也稳定，
        // 比一个随日志条数变高的块更好按。
        statusVerdict.setOnLongClickListener {
            toast("正在读取运行日志…")
            Thread {
                val lines = runCatching {
                    com.autoreply.app.core.diag.RunLog.tail(this, 400)
                }.getOrDefault(emptyList())
                runOnUiThread {
                    if (lines.isEmpty()) {
                        toast("还没有落盘的日志（演示还没写够一行？）")
                    } else {
                        val clip = getSystemService(CLIPBOARD_SERVICE) as ClipboardManager
                        clip.setPrimaryClip(
                            ClipData.newPlainText("autoreply-runlog", lines.joinToString("\n"))
                        )
                        toast("已复制最近 ${lines.size} 行运行日志")
                    }
                }
            }.start()
            true
        }

        // 状态块本身也能点进系统设置。
        //
        // 「还差 N 步」清单全绿就整块消失，那之后如果读屏服务又挂了（覆盖安装、
        // 被系统省电策略杀掉、崩溃重启失败），首页就只剩一行红字，没有任何入口 ——
        // 用户只能猜"是不是菜单里某个地方"。状态块本来就在最上面，让它可点最省事。
        statusService.setOnClickListener { openAccessibilitySettings() }
        statusNotify.setOnClickListener {
            startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
        }

        findViewById<Button>(R.id.btn_accessibility).setOnClickListener {
            openAccessibilitySettings()
        }

        findViewById<Button>(R.id.btn_notify).setOnClickListener {
            startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
        }

        findViewById<Button>(R.id.btn_open_target).setOnClickListener {
            val targets = config.targetPackages
            if (targets.isEmpty()) {
                toast("先在设置里填目标应用包名")
                return@setOnClickListener
            }
            var opened = false
            for (pkg in targets) {
                val launch = packageManager.getLaunchIntentForPackage(pkg) ?: continue
                startActivity(launch)
                opened = true
                break
            }
            if (!opened) {
                toast("没找到已安装的目标应用：${targets.joinToString(" / ")}")
            }
        }

        // 「问一句」：本地数据问答。首页只放这个小方块，点进去才是完整界面 ——
        // 统计类问题用 SQL 答（模型会编数字），见 DataQA 的注释。
        findViewById<Button>(R.id.btn_ask).setOnClickListener {
            startActivity(Intent(this, AskActivity::class.java))
        }

        findViewById<Button>(R.id.btn_settings).setOnClickListener {
            startActivity(Intent(this, SettingsActivity::class.java))
        }

        // 插件：功能的开关页。放在首页只给一个小方块 ——
        // 它是"装完之后调一次、之后几个月不碰"的地方，和「问一句」同一类。
        //
        // 这个入口**没有闸门**，故意的：它是唯一能把关掉的功能开回来的地方。
        // 如果它自己也能被关，用户点完「基础」再想开个功能就找不到门了。
        // 所以 Features 里也没有对应项 —— 不是漏了，是不能有。
        findViewById<Button>(R.id.btn_plugins).setOnClickListener {
            startActivity(Intent(this, PluginsActivity::class.java))
        }

        // 问答助手：教人怎么调。和插件同一类入口 —— 偶尔进去一次，所以是小方块。
        // 它自己也**没有闸门**：唯一用途就是把不会用的人教会，关掉它等于把说明书藏起来。
        findViewById<Button>(R.id.btn_help).setOnClickListener {
            startActivity(Intent(this, HelpActivity::class.java))
        }

        // 同城 / 他趣 的输入框对无障碍不可见，只能靠「简输入」这条通道写入。
        // 而大多数人的默认输入法是搜狗/百度 —— 填不进去时最费解的一句话就是
        // 「无障碍填不进去」，其实就是没切输入法。
        //
        // 系统没有公开 API 能"自动切"（那要 WRITE_SECURE_SETTINGS），
        // 但可以一步跳到选择器：用户点一下、选「简输入」就完事。
        findViewById<Button>(R.id.btn_ime).setOnClickListener {
            val imm = getSystemService(android.view.inputmethod.InputMethodManager::class.java)
            val ok = runCatching { imm?.showInputMethodPicker() }.isSuccess
            if (!ok || imm == null) {
                output.text = "打不开输入法选择器 —— 去 设置 → 系统 → 语言和输入法 手动切到「简输入」"
            }
        }

        findViewById<Button>(R.id.btn_dump).setOnClickListener {
            val service = CaptureService.instance
            if (service == null) {
                toast("读屏没开：点「开启读屏」→ 找到 AutoReply → 打开")
                return@setOnClickListener
            }
            val snapshot = service.snapshot()
            if (snapshot == null) {
                // 抓不到时把窗口清单也一并显示：这样"为什么抓不到"有据可查，
                // 而不是只能看到一句提示。
                output.text = buildString {
                    append(getString(R.string.hint_no_dump))
                    append("\n\n# ---- 当前窗口（排查用）----\n")
                    append(service.describeWindows())
                }
                toast("没抓到目标界面，已列出当前窗口")
                return@setOnClickListener
            }
            output.text = snapshot.text
            toast("抓到 ${snapshot.text.lines().size} 行（${snapshot.source}）")
        }

        findViewById<Button>(R.id.btn_copy).setOnClickListener {
            val content = output.text?.toString().orEmpty()
            if (content.isBlank()) {
                toast("还没有内容可复制")
                return@setOnClickListener
            }
            val clipboard = getSystemService(CLIPBOARD_SERVICE) as ClipboardManager
            clipboard.setPrimaryClip(ClipData.newPlainText("autoreply-dump", content))
            toast("已复制 ${content.length} 个字符")
        }

        findViewById<Button>(R.id.btn_probe).setOnClickListener { runProbe() }
        findViewById<Button>(R.id.btn_generate).setOnClickListener { runGenerate() }
        findViewById<Button>(R.id.btn_next).setOnClickListener { runNextAndFill() }
        findViewById<Button>(R.id.btn_delayed).setOnClickListener { runDelayedFill() }
        findViewById<Button>(R.id.btn_batch).setOnClickListener { toggleBatch() }
        findViewById<Button>(R.id.btn_demo).setOnClickListener { toggleDemo() }
    }

    /**
     * 真实流程：读消息 → 调模型生成 → 填进输入框。
     *
     * 这里有一条跨线程的链：网络请求必须在后台线程（主线程会抛
     * NetworkOnMainThreadException），而无障碍操作必须在主线程
     * （AccessibilityNodeInfo 不是线程安全的）。所以是"后台生成、主线程填"。
     */
    private fun runGenerate() {
        val service = CaptureService.instance
        if (service == null) {
            toast("读屏没开")
            return
        }
        // 前置检查放在最前面：没 Key 时让网络请求先跑一遍再失败，
        // 报错会被埋在"生成失败"里，看起来像模型坏了。
        // 而且这解释了另一个高频误解 —— 没配 Key 时「试填」只能复读原文，
        // 那是它本来的行为，不是生成坏了。
        //
        // 例外：接口地址填 mock 时走本地假回复，不需要 Key（离线验证管道用）。
        val mockMode = config.llmBaseUrl.trim().equals("mock", ignoreCase = true)
        if (!mockMode && config.llmApiKey.isBlank()) {
            output.text = buildString {
                append("还没配 API Key，所以只能「试填（复读原文）」。\n\n")
                append("去 设置 → 模型，填三项：\n")
                append("  接口地址  https://api.deepseek.com/v1\n")
                append("  API Key   你的 key\n")
                append("  模型名    deepseek-chat\n\n")
                append("想先离线验证整条链路，把接口地址改成 mock（Key 留空也行），\n")
                append("它会用固定的几句假话回答 —— 能验证「判定 → 生成 → 清洗 → 填字」，\n")
                append("但验证不了语气，那个只有真模型能给。")
            }
            return
        }
        val root = service.targetRoot()
        if (root == null) {
            output.text = "目标界面不在前台。先切到聊天页停留 2 秒，再切回来点这个按钮。"
            return
        }
        val pkg = root.packageName?.toString().orEmpty()
        val profile = Profiles.forPackage(pkg)
        if (profile == null) {
            output.text = "「$pkg」还没有界面配置。"
            return
        }

        // 读侧降级（全局开关 / 平台 readFallback / 整条剪贴板）。
        // 与 ReplyRunner.runOnce 的兜底共用 [ClipboardPeerText]：
        // 页面抓不到时，用户长按复制的对方原话就是上下文。
        val readFallback = config.clipboardOnly || profile.readFallback || profile.clipboardPreferred
        // 写侧降级只影响交付方式，不影响"上下文从哪来" —— 他趣读不到，但能填。
        val writeToClipboard = config.clipboardOnly || profile.clipboardPreferred
        // 昵称提前取：通知攒的上下文按「平台+昵称」存，兜底要用它
        var peer = NodeQuery.peerName(root, profile)
        var messages = NodeQuery.readMessages(root, profile)
        // 读空先重读一次：面板刚弹出时目标 App 的列表节点会短暂缺失（心遇真机），
        // 等一拍、换一份新根再读，比直接报"没读到"有用得多。
        if (messages.isEmpty() && !readFallback) {
            SystemClock.sleep(400)
            val fresh = service.targetRoot() ?: root
            messages = NodeQuery.readMessages(fresh, profile)
        }
        val fromTree = messages.size
        // 通知兜底仅限读降级或树为空的平台（他趣/觅友），避免能读树平台误串别的会话通知
        if (messages.isEmpty() && (readFallback || profile.message.isEmpty())) {
            val ctxPeer = peer.ifEmpty { NotifyContext.lastPeer(pkg, System.currentTimeMillis()) }
            if (peer.isBlank() && ctxPeer.isNotBlank()) peer = ctxPeer
            val lines = NotifyContext.recent(
                pkg,
                ctxPeer,
                System.currentTimeMillis(),
            ).map { NodeQuery.normalizeMessageText(it) }
                .filter { line ->
                    NodeQuery.isRealMessage(line) && profile.exclude.none { line.contains(it) }
                }
            if (lines.isNotEmpty()) {
                messages = lines.map { ChatMessage(it, fromOther = true, rect = Rect()) }
            }
        }
        val pendingClips = if (readFallback) service.drainPendingClipBurst(pkg) else emptyList()
        if (readFallback) {
            val batchClips = pendingClips
                .map { NodeQuery.normalizeMessageText(it) }
                .filter { it.isNotBlank() }
                .distinct()
            if (batchClips.isNotEmpty()) {
                for (clip in batchClips) {
                    if (messages.none { it.text == clip }) {
                        messages = messages + ChatMessage(clip, fromOther = true, rect = Rect())
                    }
                }
            } else {
                ClipboardPeerText.read(this, config)?.let { rawClip ->
                    val clip = NodeQuery.normalizeMessageText(rawClip)
                    // 复制的那句放最末当最新一条；和通知/树里的重复就不重复加
                    if (clip.isNotBlank() && messages.none { it.text == clip }) {
                        messages = messages + ChatMessage(clip, fromOther = true, rect = Rect())
                    }
                }
            }
        }
        val useFallbackMemory = readFallback && fromTree == 0
        val fallbackKey = if (useFallbackMemory) ConversationMemory.fallbackKeyOf(pkg, peer) else ""
        if (messages.isEmpty()) {
            // 先分清"还没渲染"和"选择器失效"：前者让人去改配置就是纯浪费
            val loading = NodeQuery.loadingHint(root)
            output.text = when {
                readFallback -> "没拿到对方的话：先在聊天页长按对方消息复制，再回来点生成。"
                loading != null -> "$loading。等 1~2 秒再点一次。"
                else -> "没读到消息，选择器可能失效。\n" + NodeQuery.emptyDiagnosis(root, profile)
            }
            return
        }
        val lastOther = messages.lastOrNull { it.fromOther }
        if (lastOther == null) {
            output.text = "最后几条都不是对方发的，不生成。"
            return
        }

        // ---- 去重：同一条消息 30 分钟内只处理一次 ----
        // 指纹带对方昵称 —— 交友平台大量新会话第一句都是「你好」，
        // 只按文本去重会把第二个会话直接锁死（这个坑踩过）。
        val now = System.currentTimeMillis()

        // 和 ReplyRunner 同一条规则：屏幕只能看到可见区，滚上去的靠会话记忆补回来。
        // （必须放在 peer 之后 —— 记忆是按「平台+昵称」分桶的。）
        // 名字为空时不碰记忆：空 key 会把所有人的对话挤进一个桶。
        val named = peer.isNotBlank()
        val turns = when {
            useFallbackMemory -> {
                ConversationMemory.appendFallback(
                    fallbackKey,
                    messages.map { Turn(it.text, it.fromOther, it.fromAssistant) },
                    now = now,
                    reengage = false,
                    unnamed = !named,
                    explicitNewPeer = pendingClips.isNotEmpty(),
                )
            }
            named -> {
                ConversationMemory.merge(
                    ConversationMemory.keyOf(pkg, peer),
                    messages.map { Turn(it.text, it.fromOther, it.fromAssistant) },
                )
            }
            else -> {
                messages.map { Turn(it.text, it.fromOther, it.fromAssistant) }
            }
        }
        // 记忆判定"换人了"→ 输入法那边挂着的后续分段不能留给下一个人
        if (!useFallbackMemory && named && ConversationMemory.lastReset) {
            com.autoreply.app.core.guard.DraftQueue.clear()
        }

        // 聊天记录（默认关）：记「读到的对话」。和 ReplyRunner 是同一条路径的另一半 ——
        // 首页按钮不经过 ReplyRunner，这里漏了就会「自动触发有记录、手动点击没有」。
        val platformLabel = profile.label.ifEmpty { pkg }
        if (config.chatLogEnabled) {
            ChatLogStore.record(
                this,
                platformLabel,
                peer,
                messages.map { ChatLogStore.Entry(it.text, it.fromOther) },
            )
        }

        // 先看是不是又发出去了一条（同会话里我发的最后一条变了）。
        // 不依赖"草稿被原样发出"：改几个字、自己手打，都是真实发送。
        if (SentTracker(this).detectNewSent(messages, peer, now)) {
            PacerGuard(this, config).recordSent(now)
        }

        val dedup = ReplyDedup(this)
        // **手动点击越过去重窗口。**
        //
        // 去重是给"自动触发"用的：界面一变就重新生成，同一条消息会被回好几遍。
        // 但手动点「生成并填入」是用户明确要求重来 —— 卡住不动的时候，
        // 这是唯一能自救的动作。原来这里直接 return，于是"卡住"就真的没救了：
        // 只能等满 30 分钟，或者等对方再发一句。
        //
        // 代价是连点两次会得到两条意思相近的草稿；手动本来就是一次一击，换得来。
        // 最后一条是我方发的（刚发完、或点得快时界面还没刷新到最后一条）→ 不生成。
        // 这一下拦在生成之前，省一次调用，也给个立刻能看懂的提示。
        if (messages.lastOrNull()?.fromOther != true) {
            output.text = "最后一句是你发的，等对方回了再生成。"
            return
        }

        // 去重指纹带上"我最近说了什么"，否则对方隔轮再回一句「嗯」会被误判成重复
        val lastSelfText = messages.lastOrNull { !it.fromOther }?.text.orEmpty()
        val wasHandled = dedup.isDuplicate(peer, lastOther.text, now, selfText = lastSelfText)

        output.text = buildString {
            if (wasHandled) {
                append("（这条 30 分钟内处理过，这次是你手动要求重来）\n")
            }
            append("正在判定…（对方最后一句：").append(lastOther.text.take(24)).append("）")
        }

        // 「我上一句是多久之前说的」只认**确认发出**的时间。
        // 之前用的是"上次生成草稿"的时间，导致连点几次测试（一条都没发）就被判成
        // 「20 秒前刚说过话 -0.25」，分数一路往下掉，最后每条都判"不回"。
        val sentTracker = SentTracker(this)
        val lastSent = sentTracker.lastConfirmedAt
        // 刚发过（30 秒内）又要回同一条旧消息 —— "点得快"那一下最容易撞：
        // 我方气泡还没渲染出来，界面里"最后一条"仍是对方那句，再生成就是回自己。
        // 同上：同会话才算"刚发过"
        val sameConversation = sentTracker.lastConfirmedPeer.isEmpty() ||
            sentTracker.lastConfirmedPeer == peer
        if (wasHandled && lastSent > 0L && now - lastSent < 30_000L && sameConversation) {
            output.text = "刚发过一条，等对方回了再生成。"
            return
        }
        val selfAgo = if (lastSent <= 0L) {
            Int.MAX_VALUE
        } else {
            ((now - lastSent) / 1000L).toInt().coerceAtLeast(0)
        }

        Thread {
            // ReplyFlow 构造时会读 assets/persona.json，属于 IO，放主线程是 StrictMode 隐患。
            // 而且每点一次都重建，改完人设能立刻生效（不用重启 App）。
            val flow = ReplyFlow(this@MainActivity, config)
            // 会话记忆：读"她是谁"、写回这一轮抽到的事实。和 ReplyRunner 同一条规则 ——
            // 首页按钮不经过 ReplyRunner，这里漏了就会"自动触发记得、手动点击忘"。
            val identity = runCatching {
                com.autoreply.app.core.persona.PersonaLoader
                    .resolve(this@MainActivity, config).persona.identity
            }.getOrDefault("")
            // 关系时间线必须在 observe 之前读：observe 会把 last_active 覆写成 now
            val recap = com.autoreply.app.core.memory.SessionStore
                .recapLine(this@MainActivity, pkg, peer)
            // 先 observe 再 digest，与 ReplyRunner 对齐：本轮刚抽到的事实立刻进提示词
            com.autoreply.app.core.memory.SessionStore
                .observe(this@MainActivity, pkg, peer, turns, selfIdentity = identity)
            val relationStage = com.autoreply.app.core.memory.SessionStore
                .relationStage(this@MainActivity, pkg, peer, turns.size, now)
            val facts = com.autoreply.app.core.memory.SessionStore
                .digest(this@MainActivity, pkg, peer)
            val dueFollowup = if (config.feature(com.autoreply.app.core.Feature.FOLLOWUP)) {
                com.autoreply.app.core.memory.SessionStore.dueFollowup(this@MainActivity, pkg, peer)
            } else null
            val goodReplies = com.autoreply.app.core.memory.SessionStore
                .goodReplies(this@MainActivity, pkg)
            // 与 ReplyRunner 对齐：30% 概率触发细节回访，避免首页手动试填 100% 消耗
            val detail = if (java.util.Random().nextInt(100) < 30) {
                com.autoreply.app.core.memory.SessionStore.takeDetail(this@MainActivity, pkg, peer)
            } else null
            val outcome = flow.decide(
                turns,
                selfSaidAgoSeconds = selfAgo,
                now = now,
                // 手动点击 = 用户明确要求。精力和长冷却都是拟人机制，此时该让路；
                // 每小时上限与熔断仍然生效（那是真风险护栏）。
                respectEnergy = false,
                respectCooldown = false,
                // 手动点击也越过了「想回但先等」那一层 ——
                // 原来只放开精力和冷却，对方回个「在」被判 0.28 分时，
                // 手动点也不动，界面上看着像程序坏了
                manual = true,
                peer = peer,
                facts = facts,
                followup = dueFollowup?.text.orEmpty(),
                goodReplies = goodReplies,
                detail = detail?.text.orEmpty(),
                recap = recap,
                relationStage = relationStage,
                // 和 ReplyRunner 对齐：首页手动试填也要带上当前平台包名，
                // 否则 BOSS 的固定回复库在试填里永远不生效（而演示里生效），
                // 用户会以为是两个毛病。
                pkg = pkg,
            )
            // 真生成了才标"问过"，否则一次闸门拦截就把这机会用光了
            if (outcome is ReplyFlow.Outcome.Fill && dueFollowup != null) {
                com.autoreply.app.core.memory.SessionStore
                    .markFollowupAsked(this@MainActivity, dueFollowup.id)
            }
            // 细节只在真生成了才算用过，被闸门拦下不消耗
            if (outcome is ReplyFlow.Outcome.Fill && detail != null) {
                com.autoreply.app.core.memory.SessionStore
                    .markDetailUsed(this@MainActivity, detail.id)
            }
            // trace 必须在这里取：下一次 decide 会清空它
            val trace = flow.lastTrace
            runOnUiThread {
                // 判定要几秒，这期间用户可能已经退出页面
                if (isFinishing || isDestroyed) return@runOnUiThread

                val head = buildString {
                    // 带时间戳：这块是"这次试填的结果"，不会跟着输入法面板的动作刷新。
                    // 用户拿它去和面板下方的「草稿」行对照时，两张纸其实来自不同时刻 ——
                    // 时间戳至少能让人一眼看出"这是上一次的"。
                    append("判定链（试填 ")
                    append(android.text.format.DateFormat.format("HH:mm:ss", now))
                    append("）：\n")
                    trace.forEach { append("  ").append(it).append('\n') }
                    // 「关于对方」必须在这里单独列出来。
                    //
                    // 它拼在 user 消息里，而下面那段提示词只显示**前 1200 字** ——
                    // system（人设/样例/准则）就占满了，用户永远看不到这一段，
                    // 于是"记了却看不到"被当成"没记"（2026-11-28 真机反馈）。
                    append("  ")
                    append(
                        when {
                            // 名字都读不到 → 记忆整条被跳过。这条要说清楚，
                            // 否则用户只会看到"记了却没带上"，以为功能坏了。
                            peer.isBlank() -> "关于对方：跳过（读不到昵称，避免串会话）"
                            facts.isEmpty() -> "关于对方：无（这个名字还没记到事实）"
                            else -> "关于对方（${facts.size} 条）：" + facts.joinToString("；")
                        }
                    )
                    append('\n')
                    // 提问判定：概率调到 100 却没问时，这一行是唯一的解释。
                    append("  提问：").append(flow.lastAskNote).append('\n')
                }

                when (outcome) {
                    is ReplyFlow.Outcome.Fill -> {
                        // ---- 剪贴板交付：与 ReplyRunner.deliver 同一套早返回 ----
                        // 只有**写不进输入框**的平台走这条（或全局开了剪贴板模式）：
                        // 整段**不断句**（断句队列靠"检测到发送→自动填下一段"推进，
                        // 这里没有输入框可填，队列只会卡住）、只进剪贴板、不碰输入框。
                        if (writeToClipboard) {
                            DraftQueue.clear()
                            val sink = AccessibilityReplySink(service, profile)
                            val copied = sink.copyToClipboard(outcome.text)
                            config.lastClipboardDraft = if (copied) outcome.text else ""
                            if (copied && fallbackKey.isNotEmpty()) {
                                ConversationMemory.recordFallbackSelf(fallbackKey, outcome.text, now)
                            }
                            // 去重/防抖照旧：不 mark 的话界面每变一次就重生成一遍
                            dedup.mark(peer, lastOther.text, now, selfText = lastSelfText)
                            service.noteFill()
                            if (!mockMode) config.recordUsage(outcome.inputTokens, outcome.outputTokens)
                            output.text = buildString {
                                append(head)
                                append("\n草稿（已进剪贴板）：").append(outcome.text)
                                if (copied) {
                                    append("\n\n回聊天页 → 点输入框 → 长按 → 粘贴 → 自己点发送。")
                                    if (outcome.parts.size > 1) {
                                        append("\n（共 ${outcome.parts.size} 条，按行分开发）")
                                    }
                                } else {
                                    append("\n\n剪贴板没写进去（被别的 App 占用？），请手动复制上面这段。")
                                }
                                if (!mockMode) {
                                    appendUsage(
                                        outcome.inputTokens,
                                        outcome.outputTokens,
                                        outcome.estimatedInputTokens,
                                    )
                                }
                            }
                            if (config.chatLogEnabled) {
                                ChatLogStore.draft(
                                    this@MainActivity, platformLabel, peer, outcome.text,
                                    if (copied) "已复制到剪贴板" else "未交付",
                                )
                            }
                            return@runOnUiThread
                        }
                        val sink = AccessibilityReplySink(service, profile)
                        // 断句：拆成 2~3 条发，只填第一段，其余排队等你发完再填。
                        // 和 ReplyRunner 里是同一套逻辑 —— 手动/自动两条路必须一致，
                        // 否则"手动能拆、自动不拆"这种差异查起来最费劲。
                        // 三种来源：多发开场白的 parts → 整句 single → 按标点拆。
                        val rawParts = when {
                            outcome.parts.isNotEmpty() -> outcome.parts
                            outcome.single -> listOf(outcome.text)
                            else -> SentenceSplitter.split(outcome.text)
                        }
                        // 读不到我方消息的平台（他趣）确认不了"上一段已发出"，
                        // 排队只会停在第二段 —— 合成一条填，人自己决定分不分。
                        // 和 ReplyRunner 同一条规则，手动/自动不能有差异。
                        val canAdvance = profile.message.isNotEmpty()
                        val parts = if (!canAdvance && rawParts.size > 1) {
                            listOf(rawParts.joinToString("\n"))
                        } else {
                            rawParts
                        }
                        DraftQueue.reset(parts.drop(1))

                        // 两条通道：无障碍优先，失败自动落到输入法
                        val write = TextWriter.write(service, profile, parts.first())
                        // 只要没真写进输入框就留一份在剪贴板 —— 包括"输入法挂起等焦点"
                        // 的情况：那条路可能等不到人点，手里有份可粘的总比没有强。
                        // 与 ReplyRunner.deliver 保持一致（那边一直是这么做的）。
                        val copied = if (write.written) {
                            false
                        } else {
                            // 只放第一段：整段塞进剪贴板，用户粘一次就发完了，
                            // 分段就没意义了
                            sink.copyToClipboard(parts.first())
                        }
                        if (copied) config.lastClipboardDraft = parts.first()
                        if (fallbackKey.isNotEmpty() && (write.written || write.pending || copied)) {
                            ConversationMemory.recordFallbackSelf(fallbackKey, outcome.text, now)
                        }
                        // 只有真进了输入框才记"已处理"
                        if (write.written) {
                            dedup.mark(peer, lastOther.text, now, selfText = lastSelfText)
                            // 记下"已填、待确认发出"：消息列表里出现这条时才计配额
                            SentTracker(this@MainActivity).markPending(peer, parts.first(), now)
                            // 把"我现在发了几条"钉成基线 —— 否则新会话的第一条永远漏检
                            SentTracker(this@MainActivity).markBaseline(
                                peer.ifEmpty { messages.firstOrNull()?.text?.take(12).orEmpty() },
                                messages.count { !it.fromOther },
                            )
                            // 填入会让界面变化，那个变化又会触发自动回复 —— 5 秒内跳过
                            service.noteFill()
                            // 手动模式也给"下一段"排个兜底
                            service.scheduleNextSegment()
                        } else {
                            // 剪贴板/排队路径：一样要等用户去发，兜底不能缺 ——
                            // 否则没切输入法时，第二段之后就再无保底
                            dedup.mark(peer, lastOther.text, now, selfText = lastSelfText)
                            service.noteFill()
                            service.scheduleNextSegment()
                        }
                        if (!mockMode) config.recordUsage(outcome.inputTokens, outcome.outputTokens)

                        output.text = buildString {
                            append(head)
                            append("\n草稿：").append(outcome.text)
                            if (parts.size > 1) {
                                append("\n（拆成 ").append(parts.size)
                                append(" 段：发完这段会自动填下一段）")
                            } else if (rawParts.size > 1) {
                                append("\n（").append(rawParts.size)
                                append(" 段合在一起，发的时候可以分开）")
                            }
                            append("\n\n填入：").append(write.note)
                            if (copied && write.pending) {
                                append("\n也已复制：点一下输入框草稿会自动出现，万一没出现就长按粘贴")
                            } else if (copied) {
                                append("\n已复制到剪贴板：点一下输入框 → 长按 → 粘贴")
                            }
                            if (!write.written && !write.pending) {
                                val diagRoot = service.targetRoot() ?: root
                                append("\n\n").append(NodeQuery.diagnoseInput(diagRoot, profile))
                            }
                            if (!mockMode) {
                                appendUsage(
                                    outcome.inputTokens,
                                    outcome.outputTokens,
                                    outcome.estimatedInputTokens,
                                )
                            }
                        }
                        if (config.chatLogEnabled) {
                            ChatLogStore.draft(
                                this@MainActivity, platformLabel, peer, outcome.text,
                                when {
                                    write.written -> "已填入输入框"
                                    write.pending -> "已挂起：点一下输入框即填入"
                                    copied -> "已复制到剪贴板"
                                    else -> "未交付"
                                },
                            )
                        }
                    }

                    is ReplyFlow.Outcome.Hold -> {
                        // 风险太高：草稿给你看，但不替你填。
                        // 填进输入框的话人多半顺手就发了 —— 那是用界面诱导犯错。
                        val sink = AccessibilityReplySink(service, profile)
                        val copied = sink.copyToClipboard(outcome.text)
                        // 和 ReplyRunner 的 Hold 分支一致：记下自己写的草稿，
                        // 剪贴板模式下才不会把它当成对方的新消息（自己回自己）
                        if (copied) config.lastClipboardDraft = outcome.text
                        if (!mockMode) config.recordUsage(outcome.inputTokens, outcome.outputTokens)
                        output.text = buildString {
                            append(head)
                            append("\n草稿（不自动填）：").append(outcome.text)
                            append("\n\n为什么没填：").append(outcome.reason)
                            if (copied) append("\n\n已复制到剪贴板，你要用就自己粘贴。")
                        }
                        if (config.chatLogEnabled) {
                            ChatLogStore.draft(
                                this@MainActivity, platformLabel, peer, outcome.text,
                                "仅草稿，不建议发送",
                            )
                        }
                    }

                    is ReplyFlow.Outcome.Wait -> {
                        val minutes = (outcome.afterMs / 60_000L).coerceAtLeast(1L)
                        output.text = buildString {
                            append(head)
                            append("\n等 $minutes 分钟再回：").append(outcome.reason)
                            append("\n\n（现在填也不合适 —— 判定链认为时机不对）")
                        }
                    }

                    is ReplyFlow.Outcome.Silent -> {
                        output.text = buildString {
                            append(head)
                            append("\n这条不参与：").append(outcome.reason)
                            // 引用气泡读错时，唯一的症状就是这句「对方还没回」——
                            // 分不清是"真的没回"还是"读错了块"。这里把最后两条消息的
                            // 子树摊平，引用框/正文/已读各在哪一层一眼可见。
                            if (outcome.reason.contains("对方还没回")) {
                                val r = service.targetRoot()
                                val dump = if (r == null) "" else NodeQuery.lastBubblesDump(r, profile)
                                if (dump.isNotEmpty()) {
                                    append("\n\n最后两条消息的结构：\n").append(dump)
                                }
                            }
                        }
                    }

                    is ReplyFlow.Outcome.Error -> {
                        output.text = buildString {
                            append(head)
                            append("\n生成失败：").append(outcome.reason)
                        }
                    }
                }
            }
        }.start()
    }

    /**
     * 用量三行。抽出来是因为「生成并填入」的几个分支都要写同一段，
     * 而"服务端口径 vs 本地估算"的对照以后可能还要调。
     */
    private fun StringBuilder.appendUsage(
        inputTokens: Int,
        outputTokens: Int,
        estimatedInputTokens: Int,
    ) {
        append("\n\n本次：输入 $inputTokens / 输出 $outputTokens token（服务端口径）")
        append("\n本地估算：约 $estimatedInputTokens token 输入")
        // 差三倍以上基本可以确定不是我们发的东西变多了，
        // 而是接口这一层往请求里加料（自带的 system、工具定义），
        // 或者直接改写了 usage —— 那种数字不能用来估成本。
        if (estimatedInputTokens > 0 && inputTokens > estimatedInputTokens * 3 + 50) {
            append("\n⚠ 两者差很多：多半是接口/中转改写了 usage，或往请求里加了自带的提示词。")
            append("算钱时以「本地估算」为准。")
        }
        append("\n累计：${config.llmCalls} 次调用，输入 ${config.llmTokensIn} / 输出 ${config.llmTokensOut} token")
    }

    /**
     * 全自动演示：生成 → 替你点发送 → 切下一个会话 → 这个平台没了切下一个平台。
     *
     * 和「连点」唯一的区别就是**发送由谁按**，而那正是整个流程里风险最高的一步：
     * 内容不合适、认错会话、把第二段发给下一个人 —— 发出去就撤不回来。
     *
     * 所以这里必须弹一次确认，把"会发生什么"逐条写出来。不能省成一句 toast：
     * 用户点的是「演示」，不等于他同意"让这个 App 替我说话"。
     *
     * 真正的护栏在服务里（条数 + 时长 + 每步失败就停），这里只负责让人知情。
     */
    private fun toggleDemo() {
        val service = CaptureService.instance
        if (service == null) {
            toast("读屏没开")
            return
        }
        if (service.demoActive) {
            service.stopDemo("演示已手动停止")
            output.text = "演示已停止。"
            refresh()
            return
        }
        val maxSends = config.demoMaxSends
        val maxMinutes = config.demoMaxMinutes
        AlertDialog.Builder(this)
            .setTitle(R.string.demo_confirm_title)
            .setMessage(getString(R.string.demo_confirm_body, maxSends, maxMinutes))
            .setPositiveButton("开始") { _, _ ->
                // startDemo 会返回"没开始的原因"（自检没过 / 已熔断 / 包名没装）。
                // 原来这里无条件写"演示开始"，于是自检拦下来之后首页还写着在跑 ——
                // 用户会一直等一个根本没开始的演示。
                val err = service.startDemo(maxSends)
                output.text = if (err != null) {
                    err
                } else {
                    buildString {
                        append("演示开始：最多 $maxSends 条 / $maxMinutes 分钟\n\n")
                        append("流程：当前会话有没回的就回一条 → 替你点发送 → 切下一个会话 → ")
                        append("这个平台没有未读了就切下一个平台\n")
                        append("遇到找不到「发送」按钮、输入框是空的、填不进去，都会立刻停下并说明原因。\n")
                        append("随时点「停止演示」。")
                    }
                }
                refresh()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    /**
     * 连点：切下一个未读 → 填草稿 → 你点发送 → 自动切下一个。
     *
     * **刻意不做成"自动发送"。** 发送是这条链上唯一有对外后果、且不可撤销的动作，
     * 必须留在人手里；连点只自动化"切会话 + 写草稿"这些没有后果的部分。
     * 需要连发送一起自动化的是「演示」（[toggleDemo]），那是另一个入口、另一套护栏。
     *
     * 也不用定时器：每一步的推进信号是"你真的发出去了"，
     * 间隔来自你的手速，天然不规则 —— 固定间隔的循环是最容易被识别的行为。
     */
    private fun toggleBatch() {
        val service = CaptureService.instance
        if (service == null) {
            toast("读屏没开")
            return
        }
        if (service.batchActive) {
            service.stopBatch()
            output.text = "连点已停止。"
        } else {
            val n = config.batchSize
            service.startBatch(n)
            output.text = buildString {
                append("连点开始：$n 个\n\n")
                append("流程：切到下一个未读 → 生成草稿 → 等你点发送 → 自动切下一个\n")
                append("（当前会话如果还有没回的，会先处理它）\n")
                append("45 秒没发就跳过这个。随时可以点「停止连点」。")
            }
        }
        refresh()
    }

    /**
     * 倒计时 5 秒后执行「读 → 生成 → 填」。
     *
     * 存在的理由很具体：点按钮必须切回本 App，而一旦本 App 回到前台，
     * 目标 App 的输入焦点就丢了 —— 焦点一丢，那个本来就不在无障碍树里的输入框
     * 更无从下手。所以给它 5 秒：用户切回去、点开输入框，程序在后台跑。
     *
     * 这也是最接近最终形态的用法：人停在会话里，程序在后台把草稿准备好。
     */
    private fun runDelayedFill() {
        if (CaptureService.instance == null) {
            toast("读屏没开")
            return
        }
        var left = 5
        val tick = object : Runnable {
            override fun run() {
                if (left > 0) {
                    toast("$left 秒后执行：切回目标 App，点一下输入框")
                    output.text = buildString {
                        append("倒计时 $left 秒\n\n")
                        append("现在切回目标 App，点一下输入框让光标留在里面。\n")
                        append("执行结果会写在这里（完成后切回本 App 查看）。")
                    }
                    left--
                    uiHandler.postDelayed(this, 1000)
                } else {
                    // 读不到消息的平台（他趣：整棵树被 noimp 摘掉）在这里会走不动正式流程。
                    // 但"填字能不能成"是独立的问题，值得单独验一次 ——
                    // 否则这类平台连"能不能做"都判断不了。
                    val svc = CaptureService.instance
                    val root = svc?.targetRoot()
                    val prof = root?.let { Profiles.forPackage(it.packageName?.toString()) }
                    val msgs = if (root != null && prof != null) {
                        NodeQuery.readMessages(root, prof)
                    } else {
                        emptyList()
                    }

                    if (svc != null && root != null && prof != null && msgs.isEmpty()) {
                        val probeSink = AccessibilityReplySink(svc, prof)
                        val probeText = "测试填写"
                        val fr = probeSink.fill(probeText)
                        output.text = buildString {
                            append("读不到消息（整棵树被隐藏），改测填字。\n\n")
                            append("写入「$probeText」：")
                            append(
                                when (fr) {
                                    is FillResult.Ok -> "成功 ✓ 这个平台能填，只差消息来源"
                                    is FillResult.Unavailable -> "失败 — ${fr.reason}"
                                    is FillResult.Mismatch -> "回读不一致 — ${fr.actual}"
                                }
                            )
                            append("\n\n").append(NodeQuery.diagnoseInput(root, prof))
                            append("\n\n（切回去把输入框里那句删掉）")
                        }
                    } else {
                        output.text = "执行中…"
                        runGenerate()
                    }
                }
            }
        }
        uiHandler.postDelayed(tick, 0)
    }

    /**
     * 点平台自带的「下一个未读」，等界面换过去，再走一遍完整的生成流程。
     *
     * **刻意做成一次一步，不做循环。** 节奏由人按，程序不负责"连续处理 N 个会话"：
     * 一旦写成循环 + 定时器，行为就从"人点了一下"变成"机器按固定间隔跑"，
     * 那是所有自动化特征里最容易被识别的一种。点多少个、隔多久，交给人决定。
     */
    private fun runNextAndFill() {
        val service = CaptureService.instance
        if (service == null) {
            toast("读屏没开")
            return
        }
        val root = service.targetRoot()
        if (root == null) {
            output.text = "目标界面不在前台。先切到聊天页，再点这个按钮。"
            return
        }
        val profile = Profiles.forPackage(root.packageName?.toString())
        if (profile == null) {
            output.text = "「${root.packageName}」还没有界面配置。"
            return
        }
        if (profile.nextUnread.isEmpty()) {
            output.text = "这个平台没有配置「下一个未读」按钮，只能手动切会话。\n" +
                "（不同平台入口不同，有的在会话列表里，没有统一名字）"
            return
        }
        // 先 ACTION_CLICK；无效就退回坐标手势 —— 这类按钮常是自定义 View，
        // ACTION_CLICK 会返回 true 但界面不动（"点了没反应"就是这个原因）
        //
        // **必须写参数名**：函数现在多了第 4 个参数（onNote），
        // 尾随 lambda 会绑到最后一个参数上，而不是 tap —— 不写名字就会是
        // 「String 不能赋给 AccessibilityNodeInfo」这种莫名其妙的编译错误。
        // 按钮有时挂在同一个 App 的另一个窗口里，只搜当前根会"看得见却找不到"
        val clicked = NodeQuery.clickNextUnread(
            service.allTargetRoots().ifEmpty { listOf(root) }, profile,
            tap = { node -> TextWriter.tapNode(service, node) },
        )
        if (!clicked) {
            output.text = "没点到「下一个未读」。可能被弹窗挡住，或当前不在聊天页。"
            return
        }

        output.text = "已切到下一个会话，等界面加载后自动生成…"
        // 固定延迟会让"点开 → 填字"的间隔像定时器，加一点随机更像人在操作
        val delay = 1400L + Random.nextLong(800)
        uiHandler.postDelayed({ runGenerate() }, delay)
    }

    /**
     * 链路自检：读消息 → 拼一句测试草稿 → 填进输入框 → 回读校验。
     *
     * 刻意不接模型：这一步要证明的是「能不能读到、能不能写进去」，
     * 模型接进来只会让失败原因变得模糊 —— 到底是读错了、写错了，还是模型答错了。
     * 链路通了再接模型，出问题一眼知道该查哪。
     */
    private fun runProbe() {
        val service = CaptureService.instance
        if (service == null) {
            toast("读屏没开")
            return
        }
        val root = service.targetRoot()
        if (root == null) {
            output.text = buildString {
                append("目标界面不在前台。\n")
                append("先切到目标 App 的聊天页，停留 2 秒，再切回来点这个按钮。\n\n")
                append("# ---- 当前窗口 ----\n")
                append(service.describeWindows())
            }
            return
        }

        val pkg = root.packageName?.toString().orEmpty()
        val profile = Profiles.forPackage(pkg)
        if (profile == null) {
            val known = Profiles.supported().joinToString("\n").ifEmpty { "（一个都没有）" }
            output.text = "「$pkg」还没有界面配置。\n\n已配置的平台：\n$known\n\n" +
                "把这个 App 的 dump 发给我，加一段配置就能用。"
            return
        }

        if (!NodeQuery.isChatPage(root, profile)) {
            output.text = "当前界面不像是聊天页（pageHint 没命中）。已配的选择器对不上现在这一页。"
            return
        }

        val messages = NodeQuery.readMessages(root, profile)
        if (messages.isEmpty()) {
            // 整棵树被 noimp 摘掉的平台（他趣：根节点 View [0,0,0]，全树 1 个节点），
            // 消息读不到，但输入焦点可能仍拿得到那个 EditText。
            // 这种情况仍然值得单独验一次填字：能填就说明只差"从哪拿消息"这一步。
            val probeSink = AccessibilityReplySink(service, profile)
            val probeDraft = "测试填写"
            val probeFill = probeSink.fill(probeDraft)
            output.text = buildString {
                append("没读到消息 —— 整棵树可能被 importantForAccessibility=no 摘掉了。\n\n")
                append("单独试一次填字（写入「$probeDraft」，切回去记得删掉）：\n  ")
                append(
                    when (probeFill) {
                        is FillResult.Ok -> "成功 ✓ 这个平台能做，只差消息来源"
                        is FillResult.Unavailable -> "失败 — ${probeFill.reason}"
                        is FillResult.Mismatch -> "回读不一致 — ${probeFill.actual}"
                    }
                )
                append("\n\n").append(NodeQuery.diagnoseInput(root, profile))
            }
            return
        }

        val sb = StringBuilder()
        sb.append("读到 ${messages.size} 条（左=对方 / 右=我）：\n\n")
        messages.forEach { m ->
            sb.append(if (m.fromOther) "[对方] " else "[我]   ")
            sb.append(m.text.replace("\n", " "))
            sb.append("   x=").append(m.rect.centerX())
            sb.append('\n')
        }

        // 引用回复这类"新气泡形态"最容易表现为「明明有消息、程序没读到」：
        // 把消息区里没被选择器命中的文字一并打出来，能直接看出它用的是哪个 id。
        val unmatched = NodeQuery.unmatchedMessageTexts(root, profile)
        if (unmatched.isNotEmpty()) {
            sb.append("\n消息区里没被选择器命中的文字（引用气泡在这里露出真实 id）：\n  ")
            sb.append(unmatched).append('\n')
        }

        val lastOther = messages.lastOrNull { it.fromOther }
        if (lastOther == null) {
            sb.append("\n最后几条都不是对方发的，不生成草稿。")
            output.text = sb.toString()
            return
        }

        // 这个按钮的定位是「验链路」，不是「生成回复」：
        // 草稿就是原文复读，用来证明读到的文本能原样写进输入框。
        //
        // 早先加了「【测试】收到：」前缀防误发，但链路已经验收通过，
        // 前缀留着反而碍事 —— 真要发的时候还得先手动删掉。
        // 所以前缀去掉，改由按钮文案自己说明它是复读。
        val draft = lastOther.text
        // 走和正式流程同一条路（无障碍 → 输入法 → 自动点输入框），
        // 否则试填只能验无障碍那一条，验不出用户在正式流程里会看到什么。
        val write = TextWriter.write(service, profile, draft)
        sb.append("\n草稿：").append(draft)
        sb.append("\n（原文复读，只验链路。要模型生成请点右侧「生成并填入」）")
        sb.append("\n填字：").append(write.note)
        if (write.pending) {
            sb.append("\n（输入法会把草稿挂起，切回去点一下输入框就会写入）")
        }

        // 输入框诊断：这个项目的填字失败几乎全集中在这一层。
        if (!write.written) {
            sb.append("\n\n").append(NodeQuery.diagnoseInput(root, profile))
        }

        // 人设到底有没有进提示词，是这个项目最容易"以为改了其实没生效"的地方。
        // 所以试填顺带把来源、条数、提示词开头都打出来 —— 不配 Key、不联网也能自查。
        val loaded = PersonaLoader.resolve(this, config)
        val p = loaded.persona
        sb.append("\n\n人设：knowledge ${p.knowledge.size} 条 / few_shot ${p.fewShot.size} 条")
        sb.append(" / 边界 ${p.boundaries.size} 个 / 禁忌 ${p.tabooWords.size} 个")
        sb.append("\n来源：").append(loaded.source)

        val probeEngine = ReplyEngine(config, p)
        // 提示词现在带全部样例，比 900 字更容易超，所以把总长度一起写出来 ——
        // 否则用户看到结尾被截断，会以为样例没进提示词。
        val system = probeEngine.previewSystem()
        sb.append("\n\n---- 发给模型的提示词（共 ${system.length} 字，显示前 1200 字）----\n")
        sb.append(system.take(1200))
        if (probeEngine.isMockModel) {
            sb.append("\n\n[本地假模型：接口地址填的是 mock，不会联网，回复是固定的几句话]")
        }

        output.text = sb.toString()

        // 回读校验：ACTION_SET_TEXT 返回 true 不代表界面真的变了，
        // 部分自绘输入框会在下一帧被 App 覆盖掉。
        uiHandler.postDelayed({
            val fresh = service.targetRoot()
            if (fresh == null) {
                output.append("\n校验：已不在目标界面，跳过")
                return@postDelayed
            }
            val actual = NodeQuery.inputText(fresh, profile)
            val note = when {
                actual == draft -> "✓ 回读一致"
                actual.isNullOrEmpty() -> "✗ 回读为空（App 把内容清掉了）"
                else -> "⚠ 回读是「$actual」"
            }
            output.append("\n校验：$note")
        }, 320L)
    }

    /**
     * 已画过的日志版本号。服务每写一行日志 +1，界面靠它判断"要不要重画"。
     *
     * 为什么需要这个：面板只在 onResume 和点按钮那一刻重画，而演示是**后台**在跑。
     * 用户点完「开始」就盯着面板等结果，看到的是静止的旧列表 —— 于是
     * 「开了全自动，好像什么都没变」。真机 2026-12-05 的原话就是这个。
     */
    private var seenNotes = -1

    /**
     * 演示/连点在跑时，界面自己跟着动。
     *
     * 只在这两种状态下跑：平时逐秒重画会把「首次使用清单」反复重建，
     * 正在点「点这里去开」的时候按钮会换掉。
     */
    private val notesTick = object : Runnable {
        override fun run() {
            val svc = CaptureService.instance
            val v = svc?.notesVersion() ?: -1
            val busy = svc?.demoActive == true || svc?.batchActive == true
            // **只在"日志变了"的时候重画**，平时一律不重建 ——
            // 所以这里不必再按 busy 过滤：演示停下的那一行（"为什么停"）
            // 恰恰是在 demoActive 变 false **之后**才写进日志的。
            // 按 busy 过滤，面板就会永远停在停止前的样子 ——
            // 2026-12-08 真机截图就是这样：日志停在两行「重放」，之后再没有任何动静，
            // 用户只能猜是"卡住了"，而其实最后一行写着原因。
            if (v != seenNotes) {
                seenNotes = v
                refresh()
            }
            findViewById<android.view.View>(R.id.btn_demo)?.postDelayed(this, if (busy) 1_500L else 3_000L)
        }
    }

    override fun onResume() {
        super.onResume()
        // 从插件页回来，首页要立刻反映新配置 —— 否则用户关掉「连点」再回来，
        // 按钮还在，点了没反应，看起来就是坏了。
        applyFeatureGates()
        refresh()
        seenNotes = CaptureService.instance?.notesVersion() ?: -1
        findViewById<android.view.View>(R.id.btn_demo)?.removeCallbacks(notesTick)
        findViewById<android.view.View>(R.id.btn_demo)?.postDelayed(notesTick, 1_500L)
    }

    override fun onStop() {
        findViewById<android.view.View>(R.id.btn_demo)?.removeCallbacks(notesTick)
        super.onStop()
    }

    /**
     * 按插件开关隐藏首页上的入口。
     *
     * 只做 GONE，不删 View：改回开的时候要能立刻回来，而重建整页会让
     * 状态栏文字和滚动位置一起重置。这几个控件都是"一次性搭好"的，
     * 隐藏/显示比 remove/add 便宜也安全。
     */
    private fun applyFeatureGates() {
        fun gate(id: Int, f: com.autoreply.app.core.Feature) {
            findViewById<android.view.View>(id)?.visibility =
                if (config.feature(f)) android.view.View.VISIBLE else android.view.View.GONE
        }
        gate(R.id.btn_ask, com.autoreply.app.core.Feature.DATA_QA)
        gate(R.id.btn_batch, com.autoreply.app.core.Feature.BATCH)
        gate(R.id.btn_demo, com.autoreply.app.core.Feature.DEMO)
        gate(R.id.btn_dump, com.autoreply.app.core.Feature.DUMP)
        gate(R.id.btn_copy, com.autoreply.app.core.Feature.DUMP)
        gate(R.id.btn_probe, com.autoreply.app.core.Feature.DUMP)
    }

    override fun onDestroy() {
        // 延迟回读的 runnable 必须撤掉：Activity 销毁之后再碰 View 会崩，
        // 而且是那种"偶尔才崩一次"的类型，很难复现。
        uiHandler.removeCallbacksAndMessages(null)
        super.onDestroy()
    }

    /**
     * 去系统的无障碍页，并告诉用户要做什么。
     *
     * 试过「直接落到 AutoReply 这一项」的详情页（`ACCESSIBILITY_DETAILS_SETTINGS`
     * + component extra），**普通 App 跳不过去** —— 实测 Android 14：
     * `SecurityException: requires android.permission.OPEN_ACCESSIBILITY_DETAILS_SETTINGS`，
     * 那是 system|signature 权限。全平台（SDK 34 的 android.jar 里这两个常量还是
     * @hide）也没有更细的公开入口，所以只能到列表页 + 一句话说清楚。
     *
     * 「未连接」真正要用户做的只有一件事：**把那一项关掉再打开**。
     * 系统 unbind 之后不会自己重绑（实测覆盖安装、被一键清理停过之后都是这样），
     * 而这个动作是唯一能让它重新绑定的手段。
     */
    private fun openAccessibilitySettings() {
        val stale = CaptureService.instance == null && isAccessibilityEnabled()
        startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
        // 只在"该操作"的时候提示：已连接的用户点进来只是想看看，不需要被教做事。
        if (stale) toast("把 AutoReply 那一项关掉，再重新打开一次 —— 只关不重开不会连上")
    }

    /**
     * 状态胶囊的配色：连上 = 浅绿底，没连 = 纸底描边。
     *
     * 只改外观，文字仍然由 [refresh] 里的 getString 决定 —— 判定逻辑一处都没动。
     * 为什么值得为这八行单开一个函数：状态原来是一行灰字，得逐字读才知道好没好；
     * 换成颜色之后扫一眼就够。这是"像不像成品"最便宜的差别。
     */
    /** 首次使用清单的一步。 */
    private data class SetupStep(
        val ok: Boolean,
        val name: String,
        val hint: String,
        val go: () -> Unit,
    )

    /**
     * 读屏服务在不在系统的那份白名单里。
     *
     * 不用 `CaptureService.instance != null`：那个只在服务**正在运行**时为真，
     * 用户刚开完权限还没被系统拉起来时会是 false，清单就会一直显示"没开"。
     */
    private fun isAccessibilityEnabled(): Boolean {
        val flat = Settings.Secure.getString(
            contentResolver, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES
        ) ?: return false
        return flat.contains(packageName + "/")
    }

    /**
     * 「还差几步就能用了」清单。
     *
     * 为什么需要它：这五项里任何一项没开，界面上都只是"没反应"——
     * 用户不知道是坏了还是没配。把"哪一步没绿 + 点这里"直接摆出来，
     * 比任何使用说明都管用；全绿时整块消失，不占地方。
     */
    private fun buildSetupChecklist() {
        val box = findViewById<android.widget.LinearLayout>(R.id.setup_box) ?: return
        val density = resources.displayMetrics.density
        fun dp(v: Int) = (v * density).toInt()

        val steps = listOf(
            SetupStep(
                isAccessibilityEnabled(), "读屏服务",
                "没开就看不到聊天页，也不会自动填",
            ) { startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) },
            SetupStep(
                isNotificationListenerEnabled(), "通知读取",
                "平台不发通知时，这是唯一能拿到她原话的途径",
            ) { startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)) },
            SetupStep(
                checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) ==
                    android.content.pm.PackageManager.PERMISSION_GRANTED,
                "麦克风",
                "只有「说话」用得上，不用语音可以跳过",
            ) { askMic() },
            SetupStep(
                com.autoreply.app.platform.TextWriter.isOurImeSelected(this), "输入法",
                "切到 AutoReply 才能往隐藏的输入框里写字",
            ) { findViewById<Button>(R.id.btn_ime).performClick() },
            SetupStep(
                config.llmApiKey.isNotBlank() && config.llmBaseUrl.isNotBlank(), "模型接口",
                "填 Key 和接口地址，否则生成不了回复",
            ) { startActivity(Intent(this, SettingsActivity::class.java)) },
        )

        val missing = steps.filter { !it.ok }
        if (missing.isEmpty()) {
            box.visibility = android.view.View.GONE
            return
        }
        box.visibility = android.view.View.VISIBLE
        box.removeAllViews()
        box.addView(TextView(this).apply {
            text = "还差 ${missing.size} 步就能用了"
            setTextAppearance(R.style.TextMono)
            setTextColor(getColor(R.color.ink))
            setPadding(0, 0, 0, dp(2))
        })
        missing.forEach { s ->
            box.addView(TextView(this).apply {
                text = "· ${s.name} —— ${s.hint}\n  点这里去开"
                textSize = 12f
                setTextColor(getColor(R.color.ink_soft))
                setBackgroundResource(R.drawable.bg_input)
                setPadding(dp(12), dp(10), dp(12), dp(10))
                layoutParams = android.widget.LinearLayout.LayoutParams(
                    android.widget.LinearLayout.LayoutParams.MATCH_PARENT,
                    android.widget.LinearLayout.LayoutParams.WRAP_CONTENT,
                ).apply { topMargin = dp(8) }
                setOnClickListener { runCatching { s.go() } }
            })
        }
    }

    /**
     * @param warn 白名单里有、实例却没有 —— 这不是"没开"，是"开了没生效"。
     *   用警示色而不是灰字：它需要用户动手，而灰字看起来像"还没开，等下再说"。
     */
    private fun styleChip(v: TextView, on: Boolean, warn: Boolean = false) {
        v.setBackgroundResource(if (on) R.drawable.bg_chip_on else R.drawable.bg_chip_off)
        v.setTextColor(
            when {
                on -> getColor(R.color.chip_on_text)
                warn -> getColor(R.color.warn)
                else -> getColor(R.color.ink_soft)
            }
        )
    }

    private fun refresh() {
        val accessibilityOn = CaptureService.instance != null
        val serviceListed = isAccessibilityEnabled()
        // 三种状态而不是两种：白名单里有、但服务实例为空 —— 覆盖安装（升级后进程被
        // 回收、系统没重新绑定）和"刚在设置里打开开关就跑回来"都会落在这里。
        // 之前一律显示「未开启」，用户去看系统开关却是开着的，于是以为程序坏了。
        // 说得准一点，用户才知道该"关一下再打开"，而不是重装。
        statusService.text = when {
            accessibilityOn -> getString(R.string.status_service_on)
            serviceListed -> getString(R.string.status_service_stale)
            else -> getString(R.string.status_service_off)
        }
        styleChip(statusService, accessibilityOn, warn = !accessibilityOn && serviceListed)

        // 「刚在系统设置里打开开关、马上就切回来」时，系统还没 bind 完 ——
        // 这时候判成 stale 是准的，但会停在 stale 上不动。实测覆盖安装后要
        // 20~45 秒才 bind 回来，所以挂一个 1.5 秒一次的补看循环（有上限）。
        if (!accessibilityOn && serviceListed) {
            if (!staleWatching) {
                staleTries = 0
                staleWatching = true
                uiHandler.removeCallbacks(staleRecheck)
                uiHandler.postDelayed(staleRecheck, STALE_EVERY_MS)
            }
        } else {
            staleWatching = false
            uiHandler.removeCallbacks(staleRecheck)
        }

        val notifyOn = isNotificationListenerEnabled()
        statusNotify.text = getString(
            if (notifyOn) R.string.status_notify_on else R.string.status_notify_off
        )
        styleChip(statusNotify, notifyOn)

        // 首次使用清单：每次回到首页都重算一次（用户可能刚去开了某个权限）
        buildSetupChecklist()

        // 自动处理的记录写在服务里（它跑在后台，界面上没人看），回到首页时带出最近几条。
        val notes = CaptureService.instance?.recentNotes().orEmpty()

        // 只统计"对方真收到"的条数：生成和填字都不算，
        // 否则反复调人设试十次就把额度用光了，而对方一条都没收到。
        val ps = PacerGuard(this, config).status()
        val nowMs = System.currentTimeMillis()
        val halted = ps.haltedUntil > nowMs
        val imeReady = TextWriter.isOurImeSelected(this)

        // 连点/演示按钮的文字要跟着服务里的状态走 —— 用户切回来看时得知道还在不在跑。
        // 演示期间 batchActive 也是 true（共用同一个心跳），所以要先判演示，
        // 否则两个按钮同时显示"停止"，分不清按下去停的是哪个。
        val demoActive = CaptureService.instance?.demoActive == true
        val batchActive = CaptureService.instance?.batchActive == true && !demoActive
        val demoBtn = findViewById<Button>(R.id.btn_demo)
        demoBtn.text = if (demoActive) {
            getString(R.string.btn_demo_stop)
        } else {
            getString(R.string.btn_demo)
        }
        findViewById<Button>(R.id.btn_batch).text = if (batchActive) {
            getString(R.string.btn_batch_stop)
        } else {
            getString(R.string.btn_batch, config.batchSize)
        }

        // ---- 01 结论行 ----
        //
        // 原来这六件事（档位/输入法/已发/版本/演练/最近处理×4）是同一段文字，
        // 找"到底在不在跑"必须读完全部。现在结论单独一行，其余降到 11sp 元信息里。
        val levelWord = when (config.level) {
            AppConfig.LEVEL_FILL_ONLY -> "只填不发"
            AppConfig.LEVEL_POLL -> "列表轮询"
            else -> "通知驱动"
        }
        // 熔断状态必须最先看到：演示遇到「操作频繁」会停 30 分钟并熔断，
        // 此时点「演示」会被闸门直接拒绝 —— 不写清楚，那个"点了没反应"就成了按钮坏了。
        val haltLine = if (halted) {
            val left = ((ps.haltedUntil - nowMs) / 60_000L).coerceAtLeast(1L)
            val why = PacerGuard(this, config).haltReason()
            "已熔断 · 还剩约 $left 分钟" + (if (why.isNotEmpty()) " · $why" else "")
        } else {
            ""
        }
        val head = when {
            halted -> haltLine
            demoActive -> "演示中 · $levelWord"
            batchActive -> "连点中 · $levelWord"
            // 白名单里有、服务实例为空：覆盖安装和"刚打开开关就跑回来"都落在这里。
            // 说得准一点，用户才知道该"关一下再打开"，而不是重装。
            !accessibilityOn && serviceListed -> "读屏开着，服务没连上（关一下再打开）"
            !accessibilityOn -> "未运行 · 读屏没开"
            else -> "运行中 · $levelWord"
        }
        // 输入法没切换 = 一半平台填不进去；演练模式 = 回复是假的。
        // 这两件都会让人把"程序的问题"看成"平台的问题"，所以挂在结论后面而不是藏进第三行。
        val tail = buildString {
            if (!imeReady) append(" · 输入法未切换")
            if (config.drillMode) append(" · 演练模式（回复是假的）")
        }
        statusVerdict.text = head + tail
        // 演练模式的提示留在文字里，但不给整行染色：那时程序其实跑得好好的，
        // 整行变橙会让人以为出了故障，于是先去排查一个不存在的问题。
        statusVerdict.setTextColor(
            getColor(if (halted || !accessibilityOn || !imeReady) R.color.warn else R.color.ink)
        )

        // ---- 01 元信息：压成一行等宽小字 ----
        //
        // 用 packageManager 读版本而不是 BuildConfig：AGP 8 默认关掉 buildConfig 特性，
        // 直接引 BuildConfig 会让 CI 编译失败。读 PackageInfo 反而更贴排查场景 ——
        // 它反映的是"真正装上的那一版"。
        val code = runCatching {
            val pi = packageManager.getPackageInfo(packageName, 0)
            @Suppress("DEPRECATION")
            if (android.os.Build.VERSION.SDK_INT >= 28) pi.longVersionCode else pi.versionCode.toLong()
        }.getOrNull()
        statusMeta.text = buildString {
            append('#').append(code ?: "?")
            append(" · 已发 ").append(ps.usedThisHour).append('/').append(ps.hourlyCap)
            append(" · 连续 ").append(ps.burstCount).append('/').append(ps.burstLimit)
            if (batchActive) append(" · 剩 ").append(CaptureService.instance?.batchLeft ?: 0).append(" 个")
        }

        // ---- 01 日志：只留最新一条，重复的折成"同上 ×N" ----
        //
        // 一条卡住会连报三次，每次一百多字，四条画出来就把真因挤出屏幕了。
        findViewById<View>(R.id.status_log_box).visibility =
            if (notes.isEmpty()) View.GONE else View.VISIBLE
        findViewById<Button>(R.id.btn_log_all).visibility =
            if (notes.size > 1) View.VISIBLE else View.GONE
        if (notes.isNotEmpty()) {
            val rows = notes.map { splitNote(it) }
            val newest = rows.first()
            statusLogLatest.text =
                if (newest.first.isEmpty()) newest.second else "${newest.first}　${newest.second}"
            val same = rows.drop(1).filter { it.second == newest.second }
            if (same.isEmpty()) {
                statusLogSame.visibility = View.GONE
            } else {
                statusLogSame.visibility = View.VISIBLE
                statusLogSame.text = "同上 ×" + same.size + " · " + same.joinToString(" / ") { it.first }
            }
        }

        // 停止键只在真跑着时出现：点它等于点下面那两个按钮（同一套停下逻辑，不另写一份）。
        val stopBtn = findViewById<Button>(R.id.btn_status_stop)
        if (demoActive || batchActive) {
            stopBtn.visibility = View.VISIBLE
            stopBtn.setOnClickListener {
                if (demoActive) demoBtn.performClick() else findViewById<Button>(R.id.btn_batch).performClick()
            }
        } else {
            stopBtn.visibility = View.GONE
        }
    }

    /**
     * "[11:09:07] 演示：……" → (时间, 正文)。
     *
     * 折"同上"靠的是**正文完全相同**，所以时间戳必须先剥掉 —— 不剥的话每条都不一样，
     * 重复计数永远是 1，日志仍会一行行铺满。
     */
    private fun splitNote(raw: String): Pair<String, String> {
        val m = Regex("^\\[(\\d{1,2}:\\d{2}(?::\\d{2})?)\\]\\s*").find(raw)
            ?: return "" to raw.trim()
        return m.groupValues[1] to raw.substring(m.range.last + 1).trim()
    }

    /** 「查看全部处理记录」：把服务里留的那几条摊开。完整按天日志在设置页导出。 */
    private fun showAllNotes() {
        val notes = CaptureService.instance?.recentNotes().orEmpty()
        if (notes.isEmpty()) {
            toast("还没有处理记录")
            return
        }
        AlertDialog.Builder(this)
            .setTitle("最近处理记录")
            .setMessage(notes.joinToString("\n\n"))
            .setPositiveButton("知道了", null)
            .setNeutralButton("去导出完整日志") { _, _ ->
                startActivity(Intent(this, SettingsActivity::class.java))
            }
            .show()
    }

    /**
     * 判断通知使用权是否已授予。
     *
     * 不用 NotificationManagerCompat（要引 androidx），直接读系统设置里的
     * 已授权服务列表。这是系统写进去的，稳定可用。
     */
    private fun isNotificationListenerEnabled(): Boolean {
        val flat = Settings.Secure.getString(
            contentResolver, "enabled_notification_listeners"
        ) ?: return false
        return flat.contains(packageName)
    }

    private fun toast(msg: String) {
        Toast.makeText(this, msg, Toast.LENGTH_SHORT).show()
    }

    /**
     * 要麦克风权限（只有「说一句」用得上）。
     *
     * 语音识别用系统自带的 SpeechRecognizer：音频只在系统服务里处理，
     * 我们不录音、不落盘、不发给自己的服务器。
     */
    private fun askMic() {
        val granted = checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) ==
            android.content.pm.PackageManager.PERMISSION_GRANTED
        if (granted) {
            toast("麦克风已授权 —— 回输入法点「说一句」")
            return
        }
        requestPermissions(arrayOf(android.Manifest.permission.RECORD_AUDIO), reqMic)
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != reqMic) return
        val ok = grantResults.firstOrNull() ==
            android.content.pm.PackageManager.PERMISSION_GRANTED
        toast(
            if (ok) "已授权 —— 回输入法点「说一句」"
            else "没授权就用不了语音；也可以点「换键盘」自己打"
        )
    }
}
