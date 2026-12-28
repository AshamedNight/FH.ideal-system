package com.autoreply.app.ui

import android.content.ClipData
import android.content.ClipboardManager
import android.database.ContentObserver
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
import com.autoreply.app.platform.PlatformCatalog
import com.autoreply.app.platform.Profiles
import com.autoreply.app.platform.surface.ProfileFingerprint
import com.autoreply.app.platform.surface.ProfileFingerprintStore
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

    /**
     * 输入法切换后立刻重画首页。
     *
     * 系统「更改键盘」选择器是盖在 Activity 上的系统弹窗 —— 选完「简输入」
     * 不会走 onPause/onResume，首页就一直停在「输入法未切换 · 还差 1 步」上。
     * 原来只有用户离开再回来才会重算；监听系统默认输入法键值，选完当场刷新。
     */
    private val imeObserver = object : ContentObserver(uiHandler) {
        override fun onChange(selfChange: Boolean) {
            refresh()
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
        initialChecks = savedInstanceState?.getStringArrayList("initial_checks")?.toSet()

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

        findViewById<Button>(R.id.btn_open_target).setOnClickListener { openTargetSmart() }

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
        findViewById<Button>(R.id.btn_batch).setOnClickListener { toggleBatch() }
        findViewById<Button>(R.id.btn_demo).setOnClickListener { toggleDemo() }
    }

    /**
     * 「打开目标应用」：自动检测本机装了哪个内置平台，不用先背包名。
     *
     * 规则：
     *  - 设置里已经选了、且还装着的：直接打开（选了多个就打开第一个；
     *    其余平台在后台按无障碍/通知照常工作，不用手动依次打开）；
     *  - 一个都没选 / 选的全卸载了：自动检测已装的内置平台：
     *      只装了一个 → 自动选中并打开；
     *      装了多个   → 弹窗让人指定「运行一个」还是「运行多个」（多个时逐个勾选），
     *                   选完写回「目标应用」再打开第一个。
     * 全程只发启动 Intent，不点界面、不发送。
     */
    private fun openTargetSmart() {
        val usable = PlatformCatalog.usableTargets(this, config.targetPackages)
        if (usable.isNotEmpty()) {
            val first = usable.first()
            if (openPkg(first)) {
                if (usable.size > 1) {
                    toast("已打开「${PlatformCatalog.labelOf(this, first)}」（已选 ${usable.size} 个平台）")
                }
            } else {
                toast("打不开「${PlatformCatalog.labelOf(this, first)}」")
            }
            return
        }
        val installed = PlatformCatalog.installed(this)
        if (installed.isEmpty()) {
            toast("没检测到已安装的内置平台：确认目标 App 已装，或去设置手填包名")
            return
        }
        if (installed.size == 1) {
            val only = installed[0]
            config.targetPackages = listOf(only.pkg)
            toast("检测到已装「${only.label}」，已自动选中并打开")
            openPkg(only.pkg)
            return
        }
        choosePlatformsToRun(installed) { picked ->
            if (picked.isEmpty()) return@choosePlatformsToRun
            config.targetPackages = picked
            val first = picked.first()
            if (openPkg(first)) {
                toast("已选 ${picked.size} 个平台，先打开「${PlatformCatalog.labelOf(this, first)}」")
            } else {
                toast("打不开「${PlatformCatalog.labelOf(this, first)}」")
            }
        }
    }

    /** 只按包名发启动 Intent；拿不到启动 Intent（没装/被停用）返回 false。 */
    private fun openPkg(pkg: String): Boolean {
        val launch = packageManager.getLaunchIntentForPackage(pkg) ?: return false
        return runCatching { startActivity(launch); true }.getOrDefault(false)
    }

    /**
     * 检测到多个已装平台时，让用户指定「运行一个」还是「运行多个」：
     *  - 运行一个 → 单选列表，只把这个平台写进「目标应用」；
     *  - 运行多个 → 多选列表（默认全勾），勾中的一起写进去。
     * 回调收到空列表表示取消/一个没勾；不写配置、不启动。
     */
    private fun choosePlatformsToRun(installed: List<PlatformCatalog.Entry>, onPicked: (List<String>) -> Unit) {
        val labels = installed.map { "${it.label}（${it.pkg}）" }.toTypedArray()
        AlertDialog.Builder(this)
            .setTitle("检测到本机装了 ${installed.size} 个平台")
            .setMessage("只运行一个软件，还是多个一起运行？")
            .setPositiveButton("运行一个") { _, _ ->
                AlertDialog.Builder(this)
                    .setTitle("选一个要运行的平台")
                    .setSingleChoiceItems(labels, 0) { d, which ->
                        d.dismiss()
                        onPicked(listOf(installed[which].pkg))
                    }
                    .setNegativeButton("取消", null)
                    .show()
            }
            .setNeutralButton("运行多个") { _, _ ->
                val checked = BooleanArray(installed.size) { true }
                AlertDialog.Builder(this)
                    .setTitle("勾选要一起运行的平台")
                    .setMultiChoiceItems(labels, checked) { _, i, on -> checked[i] = on }
                    .setPositiveButton("一起运行") { _, _ ->
                        val picked = installed.filterIndexed { i, _ -> checked[i] }.map { it.pkg }
                        if (picked.isEmpty()) toast("一个都没勾，先不运行") else onPicked(picked)
                    }
                    .setNegativeButton("取消", null)
                    .show()
            }
            .setNegativeButton("取消", null)
            .show()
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
        sb.append("\n（原文复读，只验链路。要模型生成请等自动触发或开插件里的「全自动演示」）")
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
     * 首页「流动倒计时」：每秒只改倒计时那一行，不重建整页。
     *
     * 演示在跑时每 1 秒走一次字（等待 60~150 秒的间隔也看得出在动）；
     * 不在跑时降成 3 秒一次，发现服务已停就把它藏起来。
     */
    private val countdownTick = object : Runnable {
        override fun run() {
            val svc = CaptureService.instance
            val text = svc?.autoCountdownText().orEmpty()
            val view = findViewById<TextView>(R.id.status_countdown)
            if (view != null) {
                if (text.isEmpty()) {
                    if (view.visibility != android.view.View.GONE) {
                        view.visibility = android.view.View.GONE
                    }
                } else {
                    if (view.visibility != android.view.View.VISIBLE) {
                        view.visibility = android.view.View.VISIBLE
                    }
                    if (view.text.toString() != text) view.text = text
                }
            }
            val busy = svc?.demoActive == true || svc?.batchActive == true
            view?.postDelayed(this, if (busy) 1_000L else 3_000L)
        }
    }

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

    private var versionPrompt: AlertDialog? = null
    private var initialChecks: Set<String>? = null

    override fun onSaveInstanceState(outState: Bundle) {
        initialChecks?.let { outState.putStringArrayList("initial_checks", ArrayList(it)) }
        super.onSaveInstanceState(outState)
    }

    private fun offerInitialVersions() {
        val store = ProfileFingerprintStore
        if (versionPrompt != null) return
        val versions = store.pendingVersions(this)
        if (versions.isEmpty()) return
        val targets = config.targetPackages.toSet()
        val legacy = store.migrating(this)
        val packages = versions.keys.toList()
        val rows = packages.map { pkg ->
            val target = if (targets.isEmpty() || pkg in targets) "运行目标" else "非运行目标"
            val state = if (store.baseline(this, pkg).isBlank()) "未确认" else "版本已变化"
            "${PlatformCatalog.labelOf(this, pkg)} · ${versions.getValue(pkg)} · ${target} · ${state}"
        }.toTypedArray()
        val keys = packages.map { "$it:${versions.getValue(it)}" }
        val checked = BooleanArray(rows.size) { i ->
            initialChecks?.contains(keys[i]) ?: ProfileFingerprint.preselect(packages[i], targets, legacy)
        }
        fun rememberChecks() { initialChecks = keys.filterIndexed { i, _ -> checked[i] }.toSet() }
        fun finishSelection(selection: Set<String>) {
            if (!store.finishPrompt(this, versions, selection)) {
                toast("应用状态已变化，本次未确认，请重新核对")
            } else if (selection.isNotEmpty()) {
                toast("已确认 ${selection.size} 个应用版本")
            } else {
                toast("已跳过，可在设置 → 目标应用中确认")
            }
        }
        rememberChecks()
        val dialog = AlertDialog.Builder(this)
            .setCustomTitle(TextView(this).apply {
                val pad = (20 * resources.displayMetrics.density).toInt()
                setPadding(pad, pad, pad, pad / 2)
                text = "${rows.size} 个应用版本待确认\n确认后允许填入，不更改运行目标。已开启自动发送时可能发出消息。跳过后可在设置 → 目标应用中确认。"
            })
            .setMultiChoiceItems(rows, checked) { _, index, value -> checked[index] = value; rememberChecks() }
            .setNegativeButton("跳过") { _, _ -> finishSelection(emptySet()) }
            .setOnCancelListener { finishSelection(emptySet()) }
            .setNeutralButton("全选", null)
            .setPositiveButton("确认所选版本") { _, _ ->
                finishSelection(packages.filterIndexed { i, _ -> checked[i] }.toSet())
            }
            .setOnDismissListener { versionPrompt = null; initialChecks = null }
            .show()
        versionPrompt = dialog
        dialog.getButton(android.content.DialogInterface.BUTTON_NEUTRAL).setOnClickListener {
            for (i in checked.indices) {
                checked[i] = true
                dialog.listView.setItemChecked(i, true)
            }
            rememberChecks()
        }
    }

    override fun onResume() {
        super.onResume()
        // 从插件页回来，首页要立刻反映新配置 —— 否则用户关掉「连点」再回来，
        // 按钮还在，点了没反应，看起来就是坏了。
        applyFeatureGates()
        refresh()
        offerInitialVersions()
        seenNotes = CaptureService.instance?.notesVersion() ?: -1
        findViewById<android.view.View>(R.id.btn_demo)?.removeCallbacks(notesTick)
        findViewById<android.view.View>(R.id.btn_demo)?.postDelayed(notesTick, 1_500L)
        findViewById<TextView>(R.id.status_countdown)?.let {
            it.removeCallbacks(countdownTick)
            it.postDelayed(countdownTick, 300L)
        }
        runCatching {
            contentResolver.registerContentObserver(
                Settings.Secure.getUriFor(Settings.Secure.DEFAULT_INPUT_METHOD),
                false,
                imeObserver,
            )
        }
    }

    override fun onPause() {
        runCatching { contentResolver.unregisterContentObserver(imeObserver) }
        super.onPause()
    }

    override fun onStop() {
        findViewById<android.view.View>(R.id.btn_demo)?.removeCallbacks(notesTick)
        findViewById<TextView>(R.id.status_countdown)?.removeCallbacks(countdownTick)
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
        versionPrompt?.dismiss()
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
        // 倒计时先按当前值画一次（之后由 countdownTick 每秒走字）；停着就藏掉。
        val countdownText = CaptureService.instance?.autoCountdownText().orEmpty()
        findViewById<TextView>(R.id.status_countdown)?.let {
            it.text = countdownText
            it.visibility = if (countdownText.isEmpty()) View.GONE else View.VISIBLE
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
