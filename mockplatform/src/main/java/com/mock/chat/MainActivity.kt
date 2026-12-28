package com.mock.chat

import android.app.Activity
import android.app.AlertDialog
import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import org.json.JSONArray
import org.json.JSONObject

/**
 * 假平台：一个只画界面的聊天 App，给主 App 当沙盒。
 *
 * ## 它为什么存在
 *
 * 主 App 的链路（读屏 → 生成 → 填入 → 演示代发 → 切会话 → 切平台）没法在
 * 电脑上验：它依赖真实的无障碍节点树。而拿真号去跑演示，等于用会被风控的动作
 * 去调试一个还没调通的程序。所以造一个**完全可控的对面**：
 *
 *   - 节点结构完全按 profiles.json 里登记的样子长（id 名、层级、文案）
 *   - 「发送」成功就清空输入框并把消息上屏 —— 这正是主 App 用来确认发出的判据
 *   - 可以随时切到「发送必失败」「被禁言」「发送中…」这些真平台偶发、但极难复现的状态
 *
 * ## 它刻意不像的地方
 *
 * 不连网、不发通知、不读通讯录。它只是一个带对话状态的界面，
 * 所以主 App 的「通知兜底」「剪贴板兜底」在这里验不到 —— 那两条仍要真机。
 *
 * ## 怎么用
 *
 *   1. 装 chatA / chatB 两个包（CI 产物 mock-platform-apk）
 *   2. 主 App 设置 → 目标应用填 `com.mock.chat.a,com.mock.chat.b`
 *   3. 首页点「演示」，条数 3、时长 5 分钟
 *   4. 长按顶栏标题 → 沙盒控制台，注入「对方回一句」「发送必失败」等
 */
class MainActivity : Activity() {

    private data class Msg(val mine: Boolean, val text: String, val quote: String?)

    private class Conv(val name: String, val msgs: MutableList<Msg>, var unread: Int)

    private val MATCH = ViewGroup.LayoutParams.MATCH_PARENT
    private val WRAP = ViewGroup.LayoutParams.WRAP_CONTENT

    private val main = Handler(Looper.getMainLooper())
    private val convs = ArrayList<Conv>()
    private var openIndex = -1

    // ---- 可注入的状态（沙盒控制台里切） ----
    private var failNext = false
    private var muted = false
    private var slow = false
    private var autoReply = false
    private var sending = false
    /** 发送键做成「自绘」的样子：无 id、无文案、无 desc，只剩一块矩形（同城的真身）。 */
    private var customSend = false
    private var hiddenSend = false
    /**
     * 「发送键和表情键同一格」—— 同城夜聊 2026-12-06 第三轮的真形态。
     *
     * 两份真机 dump 一比就能看出来（`dumps/同城聊天页.txt` / `-有字.txt`）：
     *   框里没字：`[输入框 135..915]` + `表情 [924..1044]`（贴屏幕右缘）—— **没有发送键**
     *   框里有字：`[输入框 135..756]` + `表情 [765..885]` + `发送`（画着，树里 0×0）
     *
     * 也就是说框里没字时点"右端那一格"弹的是表情面板。主 App 原来不知道这件事，
     * 空框也照点，还连点三次 —— 日志全绿、平台一条没收到。
     * 打开这个开关，那种错误在本机就能复现（`--ez swapSend true`）。
     */
    private var swapSend = false

    /**
     * 「写进去 200ms 就被清空，内容落到剪贴板」—— 2026-12-07 真机那个态。
     *
     * 真机表现：回复填进输入框，输入法 250ms 回读时发现框空了
     *（`AutoReplyImeService.verifyWritten` 的 `before.isEmpty()` 分支），
     * 我们顺手把草稿放进了剪贴板。主 App 当时以为"写好了"，照样去点发送 ——
     * 点的是空框；等 5~6 秒发现没上屏，跳过这个会话、**重新生成一条新话术**。
     *
     * 用户实测第二次写入能留住，所以正确处置是"把同一句重写"，不是再让模型说一遍。
     * 这里只清**第一次**：重放的第二次必须能留住 —— 否则本机验到的永远是
     * "两次都失败就停"，验不到"重放成功、继续发出去"这条主线。
     */
    private var clearOnce = false

    /**
     * 「本次进程要清空**前 N 次**写入」。
     *
     * `clearOnce` 只复刻第一次被清（第二次能留住 → 重放一次就发出去）。
     * 2026-12-07 真机是**连着清两次**：重放的第 1 次也被清，预算烧到 0，
     * 第三次写入其实留住了 —— 而主 App 在这个点上没人接下一步，
     * 界面停在一整句草稿上不动（用户：「无论输入框有没有内容，都会一直卡在这里」）。
     * 只有 N=2 能把这条死结在本机复现出来。
     */
    private var clearTimes = 0
    /** 还剩几次没清。 */
    private var clearLeft = 0

    /**
     * 「清掉之后又自己把草稿贴回输入框」。
     *
     * 真机截图（2026-12-07）：连着两次清空之后，输入框里**又出现了**那句完整的话，
     * 发送键亮着，而程序一动不动。平台的草稿库会把上一次输入恢复回来 ——
     * 而主 App 这时已经把这条"放弃"了，于是屏幕上有一整句、谁也不点发送。
     *
     * `> 0` = 最后一次清空之后再过 [restoreDraftMs] 毫秒把内容贴回去。只做一次。
     */
    private var restoreDraftMs = 0L
    private var restoreFired = false

    /**
     * 冷却复刻：发完第一条后先把「下一个未读」收起一会儿，再放回来。
     *
     * 真机上这是常态：这一轮做完了（对面还没回）→ 箭头消失；几分钟后对方回来 →
     * 箭头重新出现。主 App 原来在这个时候已经"演示结束"，于是新会话永远等不到自动切
     *（2026-12-07 用户报的就是这个）。
     *
     * `> 0` 表示"收起 [coolTestMs] 毫秒后再放回来"。只触发一次：
     * 第二次收起会把演示本来就短的寿命测成"一直在冷却"。
     */
    private var coolTestMs = 0L
    private var coolFired = false

    private lateinit var title: TextView
    private lateinit var listHolder: LinearLayout
    private lateinit var chatHolder: LinearLayout
    private lateinit var listScroll: ScrollView
    private lateinit var chatScroll: ScrollView
    private lateinit var inputRow: LinearLayout
    private lateinit var input: EditText
    private lateinit var emojiBtn: TextView
    private lateinit var sendBtn: TextView
    private lateinit var muteBar: TextView
    private lateinit var nextBtn: TextView

    /** 按 dump 重建的那一屏；开启时盖住整个界面，节点树里只剩它（原界面 GONE）。 */
    private lateinit var sceneHolder: FrameLayout
    private lateinit var contentCol: LinearLayout
    private var sceneOn = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // 用 am start --ez customSend true 直接起成「自绘发送键」，省一次长按调控制台。
        // 这条只给本机联调用，不进任何判据。**要落盘**：演示切平台时会对这个 App
        // 再 am start 一次，点不持久的话那一轮就退回"有 id 的发送键"，测了个空。
        // getBooleanExtra 缺 key 时返回 false，**不是 null** —— 用 ?: 兜底永远兜不到，
        // 于是「按 prefs 记住」这条等于没写（第一版就这么栽的：开关明明开着，
        // 重启后又变成有 id 的发送键，锚点那条路一次都没被走过）。
        customSend = if (intent?.hasExtra("customSend") == true) {
            intent.getBooleanExtra("customSend", false)
        } else {
            prefs().getBoolean("custom_send", false)
        }
        hiddenSend = if (intent?.hasExtra("hiddenSend") == true) {
            intent.getBooleanExtra("hiddenSend", false)
        } else {
            prefs().getBoolean("hidden_send", false)
        }
        swapSend = if (intent?.hasExtra("swapSend") == true) {
            intent.getBooleanExtra("swapSend", false)
        } else {
            prefs().getBoolean("swap_send", false)
        }
        clearOnce = if (intent?.hasExtra("clearOnce") == true) {
            intent.getBooleanExtra("clearOnce", false)
        } else {
            prefs().getBoolean("clear_once", false)
        }
        // 注入值也要落盘：演示中途会重新 am start 这个 App（切平台 / 切会话），
        // 不落盘的话第二段就退回"不清空"，测了个空（swap_send 踩过同一个坑）。
        if (intent?.hasExtra("clearOnce") == true) {
            prefs().edit().putBoolean("clear_once", clearOnce).apply()
        }
        // 清空前几次写入。`--ei clearTimes 2` = 连着清两次（真机那个死结）。
        // 注意：`--ez` 只能传 boolean，计数必须用 `--ei`，写错会静默取 0。
        clearTimes = if (intent?.hasExtra("clearTimes") == true) {
            intent.getIntExtra("clearTimes", 0)
        } else {
            prefs().getInt("clear_times", if (clearOnce) 1 else 0)
        }
        if (intent?.hasExtra("clearTimes") == true) {
            prefs().edit().putInt("clear_times", clearTimes).apply()
        }
        clearLeft = clearTimes
        // 草稿恢复：`--el restoreDraft 600`（毫秒；0 = 关）。long 必须用 `--el`，
        // 写成 `--ei/--ez` 会静默取 0（和 coolTest 同一个坑）。
        restoreDraftMs = if (intent?.hasExtra("restoreDraft") == true) {
            intent.getLongExtra("restoreDraft", 0L)
        } else {
            prefs().getLong("restore_draft_ms", 0L)
        }
        if (intent?.hasExtra("restoreDraft") == true) {
            prefs().edit().putLong("restore_draft_ms", restoreDraftMs).apply()
        }
        coolTestMs = if (intent?.hasExtra("coolTest") == true) {
            intent.getLongExtra("coolTest", 0L)
        } else {
            prefs().getLong("cool_test_ms", 0L)
        }
        if (intent?.hasExtra("coolTest") == true) {
            prefs().edit().putLong("cool_test_ms", coolTestMs).apply()
        }
        // 场景重建用的是 dump 的**绝对屏幕坐标**（Soul 聊天页输入框在 y=2093~2183）。
        // 默认主题的 ActionBar + 状态栏会把整屏往下顶约 300px，输入框直接被顶出屏幕、
        // 无障碍树里也就没有它（主 App 报「找不到可写入的输入框」）。Soul 场景单独去标题全屏。
        if (Skin.SCENE_ASSET == "cn_soulapp_android") {
            requestWindowFeature(android.view.Window.FEATURE_NO_TITLE)
            window.setFlags(
                android.view.WindowManager.LayoutParams.FLAG_FULLSCREEN,
                android.view.WindowManager.LayoutParams.FLAG_FULLSCREEN,
            )
            // 目标是让内容区从 (0,0) 开始、铺满整屏：场景坐标就是 dump 的绝对屏幕坐标。
            // 只加 FLAG_FULLSCREEN 不够：targetSdk 34 仍会给内容区留状态栏/挖孔 inset，
            // 整屏被往下推 136px，输入框（y=2093~2183）掉到容器外被裁 → 无障碍树里没有它。
            // API 30 才引入 setDecorFitsSystemWindows；模块 minSdk 26 上直接调会 NoSuchMethodError。
            if (android.os.Build.VERSION.SDK_INT >= 30) {
                window.setDecorFitsSystemWindows(false)
            }
            window.attributes = window.attributes.apply {
                layoutInDisplayCutoutMode =
                    android.view.WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
            }
        }
        setContentView(buildUi())
        // Ephemeral fixtures: do not overwrite the operator's saved sandbox chats.
        if (intent.getBooleanExtra("p0Ime", false)) {
            convs.add(Conv("小鹿", mutableListOf(Msg(false, "今天去哪散步", null)), 1))
            convs.add(Conv("小林", mutableListOf(Msg(false, "明天几点见", null)), 1))
            val history = mutableListOf(Msg(false, "上页的消息", null))
            // Keep the peer bubble above the viewport even on a 2340 px display after IME collapse.
            repeat(3) { i -> history.add(Msg(true, List(10) { "历史记录 $i" }.joinToString("\n"), null)) }
            convs.add(Conv("小雨", history, 1))
            openIndex = 0
        } else load()
        if (convs.isEmpty()) seed()
        if (openIndex !in convs.indices) openIndex = -1
        renderAll()
        if (openIndex >= 0) openChat(openIndex) else openList()
        if (intent.getBooleanExtra("p0Ime", false)) {
            input.requestFocus()
            window.setSoftInputMode(android.view.WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE or
                android.view.WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_VISIBLE)
        }
        // `am start --ez scene true`：直接把「按真实 dump 重建」的场景层打开，
        // 省一次长按标题（场景层开启后标题 GONE，只能长按场景退出来）。
        if (intent?.getBooleanExtra("scene", false) == true && !sceneOn) toggleScene()
    }

    override fun onPause() {
        save()
        super.onPause()
    }

    @Suppress("DEPRECATION")
    override fun onBackPressed() {
        if (openIndex >= 0) openList() else super.onBackPressed()
    }

    // ------------------------------------------------------------------
    // 界面。全部用代码搭：这个项目不引 androidx，也不引 RecyclerView，
    // 一个 ScrollView + LinearLayout 足够画对话。
    // ------------------------------------------------------------------

    private fun buildUi(): View {
        val root = FrameLayout(this)
        val col = LinearLayout(this)
        contentCol = col
        col.orientation = LinearLayout.VERTICAL
        root.addView(col, FrameLayout.LayoutParams(MATCH, MATCH))

        // 顶栏：左边「‹ 会话」，中间标题（长按出控制台）
        val header = LinearLayout(this)
        header.orientation = LinearLayout.HORIZONTAL
        header.gravity = Gravity.CENTER_VERTICAL
        header.setPadding(dp(10), dp(10), dp(10), dp(10))
        header.setBackgroundColor(Color.parseColor("#F1F1F1"))

        val back = TextView(this)
        back.text = "‹ 会话"
        back.textSize = 15f
        back.setPadding(dp(6), dp(4), dp(10), dp(4))
        back.setOnClickListener { openList() }
        header.addView(back, LinearLayout.LayoutParams(WRAP, WRAP))

        title = TextView(this)
        title.id = Skin.titleId
        title.textSize = 17f
        title.typeface = Typeface.DEFAULT_BOLD
        title.isSingleLine = true
        // 控制台挂在长按上，页面上就不必放一个「这是假的」的大按钮 ——
        // 界面越像真平台，越能发现"我们以为能读到的其实是猜的"。
        title.setOnLongClickListener { showConsole(); true }
        header.addView(title, LinearLayout.LayoutParams(0, WRAP, 1f))
        col.addView(header, LinearLayout.LayoutParams(MATCH, WRAP))

        val body = FrameLayout(this)
        col.addView(body, LinearLayout.LayoutParams(MATCH, 0, 1f))

        listHolder = LinearLayout(this)
        listHolder.orientation = LinearLayout.VERTICAL
        listScroll = ScrollView(this)
        listScroll.isFillViewport = true
        listScroll.addView(listHolder, ViewGroup.LayoutParams(MATCH, WRAP))
        body.addView(listScroll, FrameLayout.LayoutParams(MATCH, MATCH))

        // 消息列表的 id 打在 **ScrollView** 上而不是里面的 LinearLayout：
        // 主 App 读消息前会 performAction(ACTION_SCROLL_FORWARD) 把列表滚到底，
        // 打在不可滚动的 LinearLayout 上，那个动作恒为 false，滚动这条路就永远没被验过。
        chatHolder = LinearLayout(this)
        chatHolder.orientation = LinearLayout.VERTICAL
        chatHolder.setPadding(dp(10), dp(10), dp(10), dp(10))
        chatScroll = ScrollView(this)
        chatScroll.id = Skin.listId
        chatScroll.isFillViewport = true
        chatScroll.addView(chatHolder, ViewGroup.LayoutParams(MATCH, WRAP))
        body.addView(chatScroll, FrameLayout.LayoutParams(MATCH, MATCH))

        muteBar = TextView(this)
        muteBar.text = "你已被禁言，暂时不能发言"
        muteBar.textSize = 13f
        muteBar.setTextColor(Color.parseColor("#B00020"))
        muteBar.setPadding(dp(12), dp(8), dp(12), dp(8))
        muteBar.visibility = View.GONE
        col.addView(muteBar, LinearLayout.LayoutParams(MATCH, WRAP))

        inputRow = LinearLayout(this)
        inputRow.orientation = LinearLayout.HORIZONTAL
        inputRow.gravity = Gravity.CENTER_VERTICAL
        inputRow.setPadding(dp(10), dp(8), dp(10), dp(8))
        inputRow.setBackgroundColor(Color.parseColor("#FAFAFA"))

        input = EditText(this)
        input.id = Skin.inputId
        input.hint = Skin.INPUT_HINT
        input.textSize = 15f
        input.maxLines = 3
        inputRow.addView(input, LinearLayout.LayoutParams(0, WRAP, 1f))
        // 框里有没有字，直接改这一排的形状（见 swapSend 的说明）。
        input.addTextChangedListener(object : android.text.TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) = Unit
            override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) = Unit
            override fun afterTextChanged(s: android.text.Editable?) {
                applyRowState()
                // 「平台把刚写上来的字清掉」的复刻。
                //
                // 清**前 [clearLeft] 次**写入：真机上重放的第二次有时也留不住，
                // 连着清两次之后第三次才留住 —— 而主 App 的重放预算只有 2 次，
                // 于是"最后一次留住了却没人点发送"这个死结只在 N≥2 时出现。
                val t = s?.toString().orEmpty()
                if (clearLeft > 0 && t.length >= 2) {
                    clearLeft--
                    // 200ms < 输入法 250ms 的回读窗口：必须让那次回读看到空框，
                    // 否则主 App 的"被清空"分支根本不会触发（那就测了个空）。
                    input.postDelayed({
                        val now = input.text?.toString().orEmpty()
                        if (now.isEmpty()) return@postDelayed
                        // 平台这一下不只是清空：内容得留在剪贴板里 —— 真机上
                        // 用户就是在剪贴板里发现那句话的。
                        getSystemService(android.content.ClipboardManager::class.java)
                            ?.setPrimaryClip(
                                android.content.ClipData.newPlainText("mock-cleared", now)
                            )
                        input.setText("")
                        applyRowState()
                        android.util.Log.i("MockChat", "clearTimes: 清空输入框并放进剪贴板（还剩 $clearLeft 次）")
                        // 最后一次清完，过一会儿把草稿**自己贴回去**（平台的草稿库会这么干）。
                        // 主 App 那一刻已经把这条放弃了 —— 屏幕上就剩一整句没人发。
                        if (clearLeft == 0 && restoreDraftMs > 0L && !restoreFired) {
                            restoreFired = true
                            input.postDelayed({
                                if (!input.text.isNullOrEmpty()) return@postDelayed
                                input.setText(now)
                                applyRowState()
                                android.util.Log.i("MockChat", "restoreDraft: 把草稿贴回输入框")
                            }, restoreDraftMs)
                        }
                    }, 200L)
                }
            }
        })

        // 「表情键」—— 真机输入区是 输入框 | 表情 | 加号 | 发送，
        // 离输入框最近的**永远是表情键**。主 App 的落点判据必须是"贴右缘的最右那个"，
        // 否则点下去弹的是这个面板（2026-12-06 真机就是这么丢掉一整轮演示的）。
        // 留着它，是为了让"取最近"这条错路在本机就能暴露出来。
        emojiBtn = TextView(this)
        emojiBtn.text = "\uD83D\uDE0A"
        emojiBtn.textSize = 15f
        emojiBtn.gravity = Gravity.CENTER
        emojiBtn.minWidth = dp(48)
        emojiBtn.minHeight = dp(40)
        emojiBtn.setPadding(dp(8), dp(12), dp(8), dp(12))
        emojiBtn.isClickable = true
        emojiBtn.setOnClickListener {
            title.text = "表情面板（点错了）"
            input.requestFocus()
        }
        inputRow.addView(emojiBtn, LinearLayout.LayoutParams(WRAP, WRAP))

        sendBtn = TextView(this)
        sendBtn.textSize = 15f
        sendBtn.gravity = Gravity.CENTER
        sendBtn.setTextColor(Color.WHITE)
        sendBtn.setBackgroundColor(Color.parseColor("#FF6B81"))
        sendBtn.setPadding(dp(16), dp(12), dp(16), dp(12))
        // 自绘态下没有文案撑宽高，得自己给一个最小尺寸 —— 真机上那块矩形是 40dp 见方
        sendBtn.minWidth = dp(56)
        sendBtn.minHeight = dp(40)
        sendBtn.isClickable = true
        sendBtn.isFocusable = true
        // 用 OnTouchListener 而不是 OnClickListener —— OnClick 会把 clickable 打开，
        // 而 `hiddenSend` 恰好要一个"不宣称可点"的控件（见 applySendLook）。
        sendBtn.setOnTouchListener { _, e ->
            if (e.actionMasked == MotionEvent.ACTION_UP) doSend()
            true
        }
        // `hiddenSend` 时把上报给无障碍的矩形改成 0×0 —— 这是同城「框里有字」的**真形态**：
        // 那块「发送」在屏幕上照画、照点，节点树里却只剩 `View [0,0,0,0] hidden`。
        //
        // 为什么非要在**矩形**上做手脚：主 App 的 `sendAnchor` 靠"矩形失效就丢掉"
        // 把这类节点排掉（`right <= left`），排完才是「屏幕右缘那一行」那条路。
        // 只要矩形是真的，锚点就总能命中，`sendEdgePoint` 在沙盒里永远走不到 ——
        // 而那条路正是真机上唯一能用的那条，不验一遍等于没写。
        //
        // 放在 delegate 里而不是改可见性：可见性一变控件就不画了，
        // 而真机那块按钮是**在的**，只是它不告诉无障碍自己在哪。
        sendBtn.accessibilityDelegate = object : View.AccessibilityDelegate() {
            override fun onInitializeAccessibilityNodeInfo(
                host: View,
                info: android.view.accessibility.AccessibilityNodeInfo,
            ) {
                super.onInitializeAccessibilityNodeInfo(host, info)
                // swapSend 下"框里有字"时也要报 0×0：真机那一份 dump 里发送键就是这么没的
                // （`View [0,0,0,0] hidden`）。少了这一条，主 App 的锚点会直接命中它，
                // 于是 `sendEdgePoint` 那条真机唯一的活路在沙盒里永远走不到。
                if (hiddenSend || (swapSend && !input.text.isNullOrEmpty())) {
                    info.setBoundsInScreen(android.graphics.Rect(0, 0, 0, 0))
                }
            }
        }
        applySendLook()
        inputRow.addView(sendBtn, LinearLayout.LayoutParams(WRAP, WRAP))
        col.addView(inputRow, LinearLayout.LayoutParams(MATCH, WRAP))

        // 悬浮的「下一个未读」。真平台本来就有这个入口（同城右下角那颗 `>>` 球），
        // 主 App 的会话轮转**只会**点它 —— 没有它，演示只能在一个会话里打转。
        //
        // **位置必须是右下角。** 2026-12-06 用户指出：真机上这颗球永远浮在
        // 输入区上方、屏幕右侧（同一位置还会轮播广告）；原来沙盒把它摆在右上角，
        // 于是"按位置找它"这条在沙盒里永远验不出来。
        nextBtn = TextView(this)
        nextBtn.id = Skin.nextId
        nextBtn.text = Skin.NEXT_TEXT
        nextBtn.contentDescription = Skin.NEXT_DESC
        nextBtn.textSize = 13f
        nextBtn.setTextColor(Color.WHITE)
        nextBtn.setBackgroundColor(Color.parseColor("#37474F"))
        nextBtn.setPadding(dp(12), dp(8), dp(12), dp(8))
        nextBtn.isClickable = true
        nextBtn.setOnClickListener { openNextUnread() }
        val np = FrameLayout.LayoutParams(WRAP, WRAP)
        // 右下角、压在输入区上方 —— 和真机那颗球同一片区域
        np.gravity = Gravity.BOTTOM or Gravity.END
        np.bottomMargin = dp(160)
        np.rightMargin = dp(10)
        root.addView(nextBtn, np)

        // 场景层放最后 = 在最上面。它可见时原界面整体 GONE，
        // 所以无障碍树里不会同时出现"假界面的节点"和"真界面的节点"。
        sceneHolder = FrameLayout(this)
        sceneHolder.visibility = View.GONE
        // 场景层盖住原界面后，标题也跟着 GONE，控制台就再也叫不出来了 ——
        // 所以退出通道挂在场景层自己身上：长按任意处退回。用长按而不是加一个按钮，
        // 是因为按钮会进无障碍树，多出一个节点，污染"节点数一致"这条判据。
        sceneHolder.setOnLongClickListener {
            if (sceneOn) toggleScene()
            true
        }
        root.addView(sceneHolder, FrameLayout.LayoutParams(MATCH, MATCH))

        // 最后再摆这一排的形状：`applyRowState` 要动 nextBtn（箭头在框里有字时会消失），
        // 放在 nextBtn 建出来之前会直接 NPE。
        applyRowState()
        return root
    }

    // ------------------------------------------------------------------
    // 渲染
    // ------------------------------------------------------------------

    private fun renderAll() {
        renderList()
        renderChat()
        renderNext()
    }

    private fun renderList() {
        listHolder.removeAllViews()

        val hint = TextView(this)
        hint.text = "长按标题 → 沙盒控制台（注入对方回复 / 发送失败 / 禁言）"
        hint.textSize = 12f
        hint.setTextColor(Color.parseColor("#888888"))
        hint.setPadding(dp(12), dp(10), dp(12), dp(10))
        listHolder.addView(hint, LinearLayout.LayoutParams(MATCH, WRAP))

        for (c in convs) {
            val row = LinearLayout(this)
            row.orientation = LinearLayout.HORIZONTAL
            row.gravity = Gravity.CENTER_VERTICAL
            row.setPadding(dp(12), dp(12), dp(12), dp(12))
            row.isClickable = true
            // 资源 id，不是 generateViewId()：主 App 的 profiles 里要靠
            // `listItem: viewId=conv_row` 认出"这是会话列表里的一行"。
            row.id = R.id.conv_row
            // 人点它只是方便手动切换；主 App 只在**不在聊天页**时才点列表行
            // （见 NodeQuery.listUnreadRow 的说明），不会在聊天页里乱点。
            row.setOnClickListener { openChat(convs.indexOf(c)) }

            val texts = LinearLayout(this)
            texts.orientation = LinearLayout.VERTICAL

            val name = TextView(this)
            name.text = c.name
            name.textSize = 16f
            name.typeface = Typeface.DEFAULT_BOLD
            texts.addView(name, LinearLayout.LayoutParams(WRAP, WRAP))

            val preview = TextView(this)
            preview.text = c.msgs.lastOrNull()?.text ?: "（还没有消息）"
            preview.textSize = 13f
            preview.maxLines = 1
            preview.setTextColor(Color.parseColor("#666666"))
            texts.addView(preview, LinearLayout.LayoutParams(MATCH, WRAP))

            row.addView(texts, LinearLayout.LayoutParams(0, WRAP, 1f))

            if (c.unread > 0) {
                val badge = TextView(this)
                badge.text = c.unread.toString()
                badge.textSize = 12f
                badge.gravity = Gravity.CENTER
                badge.setTextColor(Color.WHITE)
                badge.setBackgroundColor(Color.parseColor("#FF3B30"))
                badge.setPadding(dp(6), dp(2), dp(6), dp(2))
                badge.id = R.id.unread_badge
                // 红点本身只是个圆，无障碍树里什么都没有 —— 真机上同城大概率也是这样，
                // 所以主 App 的判据里「纯数字角标」是**故意不认**的。这里给一条
                // contentDescription，才让"含未读"这条通用判据能命中，也顺手压住
                // 「只有图片元素没有描述」这类问题。
                badge.contentDescription = "${c.unread} 条未读"
                row.addView(badge, LinearLayout.LayoutParams(WRAP, WRAP))
            }

            listHolder.addView(row, LinearLayout.LayoutParams(MATCH, WRAP))

            val div = View(this)
            div.setBackgroundColor(Color.parseColor("#E8E8E8"))
            listHolder.addView(div, LinearLayout.LayoutParams(MATCH, dp(1)))
        }
    }

    private fun renderChat() {
        chatHolder.removeAllViews()
        val c = convs.getOrNull(openIndex) ?: return
        for (m in c.msgs) {
            // 外层容器的 id 就是「一条消息」。这是刻意的：主 App 的 message 选择器
            // 命中的是**容器**，它把这个容器里的所有文字读出来再挑正文 ——
            // 带引用框的气泡在这一层是「引用文 + 正文」两段，正是要验的形状。
            val wrap = LinearLayout(this)
            wrap.id = if (m.mine) Skin.bubbleRightId else Skin.bubbleLeftId
            wrap.orientation = LinearLayout.VERTICAL
            wrap.gravity = if (m.mine) Gravity.END else Gravity.START

            val bubble = LinearLayout(this)
            bubble.orientation = LinearLayout.VERTICAL
            bubble.setPadding(dp(10), dp(8), dp(10), dp(8))
            bubble.setBackgroundColor(
                Color.parseColor(if (m.mine) "#DCF8C6" else "#FFFFFF")
            )

            m.quote?.let { q ->
                val quoteView = TextView(this)
                quoteView.id = Skin.quoteId
                quoteView.text = q
                quoteView.textSize = 12f
                quoteView.setTextColor(Color.parseColor("#888888"))
                quoteView.setPadding(dp(6), dp(4), dp(6), dp(4))
                quoteView.setBackgroundColor(Color.parseColor("#EFEFEF"))
                bubble.addView(quoteView, LinearLayout.LayoutParams(MATCH, WRAP))
            }

            val body = TextView(this)
            body.id = if (m.mine) Skin.textRightId else Skin.textLeftId
            body.text = m.text
            body.textSize = 16f
            body.setPadding(dp(2), dp(4), dp(2), dp(2))
            bubble.addView(body, LinearLayout.LayoutParams(WRAP, WRAP))

            wrap.addView(bubble, LinearLayout.LayoutParams(WRAP, WRAP))
            val lp = LinearLayout.LayoutParams(MATCH, WRAP)
            lp.topMargin = dp(6)
            chatHolder.addView(wrap, lp)
        }
        scrollBottom()
    }

    /**
     * 「下一个未读」在不在。
     *
     * 它同时是主 App 判断「这个平台还有没有会话」的唯一依据 ——
     * 藏起来就等于告诉它"这个平台没有了，切下一个"。
     */
    private fun renderNext() {
        // **框里有字时，这颗球会消失** —— 同城真机两份 dump 的差值就是这个：
        // `#fastreplyview [754,1768,1050,1856]` → `[1050,1862,1050,1862] hidden`。
        // 主 App 有一条判据「找不到箭头 = 这一轮做完了」，而"我们的回复还留在框里没发出去"
        // 在画面上和它长得一模一样 —— 复刻这一条，才能逼着主 App 把两者分开说
        //（见 CaptureService 演示结束那段文案）。
        val hiddenByDraft = swapSend && !input.text.isNullOrEmpty()
        nextBtn.visibility =
            if (convs.any { it.unread > 0 } && !hiddenByDraft) View.VISIBLE else View.GONE
    }

    /**
     * 摆放输入行右端那几格 —— 只在 `swapSend` 下和真机不一样。
     *
     *   swapSend 关：输入框 | 表情 | 发送（三个都在，发送有 id 有文案）
     *   swapSend 开 + 框里没字：输入框 | **表情**（贴右缘，没有发送键）
     *   swapSend 开 + 框里有字：输入框 | 表情 | 发送（发送画着，树里 0×0）
     *
     * 这正是不打开它时验不出来的那种错：主 App 会在空框时去点"右端那一格"，
     * 而那一格是表情键 —— 屏幕上弹表情面板，日志里写着「已点发送」。
     */
    private fun applyRowState() {
        prefs().edit().putBoolean("swap_send", swapSend).apply()
        val hasText = !input.text.isNullOrEmpty()
        sendBtn.visibility = if (swapSend && !hasText) View.GONE else View.VISIBLE
        renderNext()
    }

    private fun renderMode() {
        muteBar.visibility = if (muted) View.VISIBLE else View.GONE
    }

    private fun scrollBottom() {
        chatScroll.post { chatScroll.fullScroll(View.FOCUS_DOWN) }
    }

    // ------------------------------------------------------------------
    // 页面切换
    // ------------------------------------------------------------------

    private fun openList() {
        openIndex = -1
        listScroll.visibility = View.VISIBLE
        chatScroll.visibility = View.GONE
        // 输入行必须真的 GONE：主 App 靠「输入框在不在」判断是不是聊天页，
        // 留着它只是 INVISIBLE 的话，列表页也会被当成聊天页去读消息。
        inputRow.visibility = View.GONE
        muteBar.visibility = View.GONE
        title.text = "会话"
        renderList()
        renderNext()
        save()
    }

    private fun openChat(i: Int) {
        if (i !in convs.indices) return
        openIndex = i
        convs[i].unread = 0
        listScroll.visibility = View.GONE
        chatScroll.visibility = View.VISIBLE
        inputRow.visibility = View.VISIBLE
        title.text = convs[i].name
        // 换会话就清空输入框。
        //
        // 真平台每个会话各有各的草稿（或者干脆是空的），不会把上一条会话
        // 里没发出去的字带到下一条。假平台原来复用同一个 EditText，
        // 于是「上一条填过、没发」的残留会一直挂在那里 ——
        // 而主 App 有一条「输入框已有内容就不覆盖」的守卫（防止覆盖用户自己打的字），
        // 结果是第二个会话起全部跳过，看起来像演示循环坏了，其实是对面不像真的。
        input.text?.clear()
        renderChat()
        renderList()
        renderMode()
        renderNext()
        save()
    }

    private fun openNextUnread() {
        if (convs.isEmpty()) return
        val n = convs.size
        for (k in 1..n) {
            val i = (((openIndex + k) % n) + n) % n
            if (convs[i].unread > 0) {
                openChat(i)
                return
            }
        }
        // 一个未读都没有了：退回列表页。这一步让主 App 看到"界面真的变了"，
        // 而不是原地不动 —— 它把"点了没换会话"当成失败，会停下来说清楚。
        openList()
    }

    // ------------------------------------------------------------------
    // 发送：成功就清空输入框并把消息上屏（主 App 的确认判据全在这里）
    // ------------------------------------------------------------------

    private fun doSend() {
        if (sending) return
        if (muted) {
            Toast.makeText(this, "你已被禁言，不能发送", Toast.LENGTH_SHORT).show()
            return
        }
        val t = input.text?.toString()?.trim().orEmpty()
        if (t.isEmpty()) {
            Toast.makeText(this, "不能发送空白内容", Toast.LENGTH_SHORT).show()
            return
        }
        // 发送失败：**不清空输入框、不上屏**。
        // 这是故意留给主 App 的负样本 —— 它必须能识别"填了但没发出去"，不能算一条。
        if (failNext) {
            Toast.makeText(this, "网络异常，请稍后重试", Toast.LENGTH_SHORT).show()
            return
        }
        if (slow) {
            sending = true
            // hiddenSend 时不能往上写文案：一有字它就又变成"重要节点"、
            // 又回到无障碍树里 —— 那个开关立刻失效，主 App 又走回锚点那条路。
            if (!hiddenSend) sendBtn.text = "发送中…"
            main.postDelayed({
                sending = false
                applySendLook()
                commitSend(t)
            }, 3_000L)
            return
        }
        commitSend(t)
    }

    private fun commitSend(text: String) {
        val c = convs.getOrNull(openIndex) ?: return
        input.text?.clear()
        c.msgs.add(Msg(true, text, null))
        renderChat()
        renderList()
        save()
        armCoolTest()
        if (autoReply) scheduleAutoReply()
    }

    /**
     * 发完第一条后复刻「箭头消失一阵子再回来」。
     *
     * 收箭头要等 1.5 秒：主 App 刚点完发送，正在读消息区确认"这句上屏了没有" ——
     * 立刻收会让它读到一个还没更新的界面，判成"没发出去"。
     */
    private fun armCoolTest() {
        if (coolTestMs <= 0L || coolFired) return
        coolFired = true
        main.postDelayed({
            for (c in convs) c.unread = 0
            renderList()
            renderNext()
            save()
            android.util.Log.i("MockChat", "cool: 箭头收起（模拟这一轮做完了）")
        }, 1_500L)
        main.postDelayed({
            // 当前会话不算未读：都设成 1 的话，点「下一个」会切回自己，
            // 主 App 会判"点了没换会话"并重试 —— 测的就不是冷却了。
            convs.forEachIndexed { i, c -> c.unread = if (i == openIndex) 0 else 1 }
            renderList()
            renderNext()
            save()
            android.util.Log.i("MockChat", "cool: 新的未读出现，箭头回来了")
        }, 1_500L + coolTestMs)
    }

    private fun scheduleAutoReply() {
        if (!autoReply) return
        val idx = openIndex
        main.postDelayed({
            // 只在还停在这个会话时回 —— 演示跑得快，6 秒后用户/程序可能已经切走了。
            if (idx == openIndex && idx in convs.indices) {
                convs[idx].msgs.add(Msg(false, "嗯嗯 我在的", null))
                renderChat()
                renderList()
                save()
            }
        }, 6_000L)
    }

    // ------------------------------------------------------------------
    // 沙盒控制台
    // ------------------------------------------------------------------

    private fun onOff(v: Boolean) = if (v) "开" else "关"

    /**
     * 发送键的两种长相。
     *
     * 正常态：有 id、有「发送」两个字 —— 主 App 的语义判据能直接命中。
     * 自绘态：**id 和文案都摘掉**，只剩一块矩形 —— 同城夜聊的真身就是这样，
     * `findSendButton` 一个候选都命中不了，只能靠"输入框右边那个方块"去找。
     * 留着这个开关，是因为那条路（NodeQuery.sendAnchor）没有别的地方能验证：
     * 它一旦退化回"写死的比例"，在假平台上照样能点中，只有真机才点空。
     */
    private fun applySendLook() {
        prefs().edit()
            .putBoolean("custom_send", customSend)
            .putBoolean("hidden_send", hiddenSend)
            .apply()
        // **对无障碍不可见** —— 同城"框里有字"时就是这样：屏幕上那块紫色
        // 「发送」明明在，节点树里只剩 `View [0,0,0,0] hidden`。
        // 主 App 对这种情况只能按屏幕右缘量（NodeQuery.sendEdgePoint）；
        // 没有这个开关，那条路在沙盒里永远走不到（节点在树里，锚点总能命中）。
        //
        // 具体做法在 sendBtn 的 accessibilityDelegate 里 —— 把上报的矩形报成 0×0。
        // 试过两条不管用的路，写在这里省下一次重复：
        //   · `importantForAccessibility = NO / NO_HIDE_DESCENDANTS` → 节点照样在树里；
        //   · 关掉 clickable、清空文案 → 也照样在。
        // 而主 App 的锚点真正的判据是"矩形失效就丢掉"，所以要在**矩形**上动手。
        sendBtn.isClickable = !hiddenSend
        sendBtn.isFocusable = !hiddenSend
        if (hiddenSend) customSend = true
        // 「发送和表情同一格」的平台发送键只能靠屏幕右缘量 —— 它必然也是自绘的
        //（无 id、无文案），不然主 App 的语义判据会直接命中，形状那条路永远走不到。
        if (swapSend) customSend = true
        if (customSend) {
            sendBtn.id = View.NO_ID
            sendBtn.text = ""
            sendBtn.contentDescription = null
        } else {
            sendBtn.id = Skin.sendId
            sendBtn.text = Skin.SEND_TEXT
            sendBtn.contentDescription = null
        }
    }

    private fun showConsole() {
        val items = arrayOf<CharSequence>(
            "对方现在回一句",
            "对方 8 秒后回一句",
            "自动回：${onOff(autoReply)}（切换）",
            "发送必失败：${onOff(failNext)}（切换）",
            "被禁言：${onOff(muted)}（切换）",
            "发送变慢（先显示「发送中…」）：${onOff(slow)}（切换）",
            "发一条带引用框的消息（引用我刚才那句）",
            "发一条「引用内容不存在」的消息",
            "所有会话重新置为未读",
            "恢复出厂种子（清掉全部会话）",
            "按真实 dump 重建界面：${onOff(sceneOn)}（切换）",
            "发送键无 id / 无文案（模拟同城自绘）：${onOff(customSend)}（切换）",
            "发送键对无障碍不可见（模拟同城「框里有字」）：${onOff(hiddenSend)}（切换）",
            "发送与表情同一格（空框时右端是表情，模拟同城）：${onOff(swapSend)}（切换）",
            "写入 200ms 后清空前 $clearTimes 次（内容落剪贴板，点一下 +1，3 之后归 0）：（切换）",
            "冷却复刻：发一条后箭头消失 12 秒再回来（模拟「对面几分钟后才回」）：${onOff(coolTestMs > 0L)}（切换）",
        )
        AlertDialog.Builder(this)
            .setTitle("沙盒控制台 · " + Skin.LABEL)
            .setItems(items) { _, which -> onConsole(which) }
            .setNegativeButton("关闭", null)
            .show()
    }

    private fun onConsole(which: Int) {
        when (which) {
            0 -> peerSay("嗯，刚忙完，你呢")
            1 -> main.postDelayed({ peerSay("刚看到你消息") }, 8_000L)
            2 -> autoReply = !autoReply
            3 -> failNext = !failNext
            4 -> {
                muted = !muted
                renderMode()
            }
            5 -> slow = !slow
            6 -> {
                val me = convs.getOrNull(openIndex)?.msgs?.lastOrNull { it.mine }?.text
                peerSayQuote("说的就是那个", if (me != null) "你：$me" else "你：上面那条")
            }
            7 -> peerSayQuote("这条引用的是已经删掉的消息", "[引用内容不存在]")
            8 -> {
                for (c in convs) c.unread = 1
                if (openIndex >= 0) convs[openIndex].unread = 1
                renderList()
                renderNext()
                save()
            }
            9 -> {
                convs.clear()
                openIndex = -1
                seed()
                openList()
            }
            10 -> toggleScene()
            11 -> {
                customSend = !customSend
                applySendLook()
            }
            12 -> {
                hiddenSend = !hiddenSend
                applySendLook()
                applyRowState()
            }
            13 -> {
                swapSend = !swapSend
                applySendLook()
                applyRowState()
            }
            14 -> {
                // 0 → 1 → 2 → 3 → 0。**切换一次就从头数**：这两个开关的语义都是
                // "本次进程清前几次"，不重置计数的话切了看起来像没生效。
                clearTimes = (clearTimes + 1) % 4
                clearLeft = clearTimes
                clearOnce = clearTimes > 0
                prefs().edit()
                    .putInt("clear_times", clearTimes)
                    .putBoolean("clear_once", clearOnce)
                    .apply()
            }
            15 -> {
                coolTestMs = if (coolTestMs > 0L) 0L else 12_000L
                // 切一次就从头发作：否则第二次演示永远等不到那次"箭头消失"
                coolFired = false
                prefs().edit().putLong("cool_test_ms", coolTestMs).apply()
            }
        }
    }

    /**
     * 场景层开关：把整屏换成「按真平台 dump 重建」的界面。
     *
     * 为什么需要它：沙盒原来的界面是手画的，id 和层级都是猜的 —— 于是它只能证明
     * "我们自己的链路能跑"，证明不了"真平台的选择器能命中"。切成场景层之后，
     * 主 App 读到的节点树就是真平台那一份（id 名、层级、文案都是真的），
     * 剩下的差异只有字体和颜色。
     */
    private fun toggleScene() {
        sceneOn = !sceneOn
        if (sceneOn) {
            contentCol.visibility = View.GONE
            nextBtn.visibility = View.GONE
            sceneHolder.visibility = View.VISIBLE
            val msg = SceneView.render(this, sceneHolder, Skin.SCENE_ASSET)
            android.widget.Toast.makeText(this, msg, android.widget.Toast.LENGTH_LONG).show()
        } else {
            sceneHolder.removeAllViews()
            sceneHolder.visibility = View.GONE
            contentCol.visibility = View.VISIBLE
            renderAll()
        }
    }

    private fun peerSay(text: String) {
        val i = if (openIndex >= 0) openIndex else 0
        if (i !in convs.indices) return
        convs[i].msgs.add(Msg(false, text, null))
        if (openIndex != i) convs[i].unread += 1
        renderChat()
        renderList()
        renderNext()
        save()
    }

    private fun peerSayQuote(body: String, quote: String) {
        val i = if (openIndex >= 0) openIndex else 0
        if (i !in convs.indices) return
        convs[i].msgs.add(Msg(false, body, quote))
        renderChat()
        renderList()
        save()
    }

    // ------------------------------------------------------------------
    // 种子与持久化
    //
    // 必须落盘：主 App 的「固定多发开场白跨重启续发」要看**重启之后**还认识同一个
    // 会话和同一条消息。沙盒每次冷启动都回到空白的话，那条验证根本没法做。
    // ------------------------------------------------------------------

    private fun seed() {
        convs.add(
            Conv(
                "小鹿",
                mutableListOf(Msg(false, "在干嘛呢", null)),
                1,
            )
        )
        convs.add(
            Conv(
                "阿May",
                mutableListOf(
                    Msg(false, "今天下班好晚", null),
                    // 引用框 + 正文：两段。上一版读屏就是在这里取到了引用框那段。
                    Msg(false, "所以现在才回你", "你：今天下班好晚"),
                ),
                1,
            )
        )
        convs.add(
            Conv(
                "七月",
                mutableListOf(
                    Msg(false, "你多高呀", null),
                    Msg(false, "上面那条引用的是已经删掉的消息", "[引用内容不存在]"),
                ),
                1,
            )
        )
        save()
    }

    private fun prefs() = getSharedPreferences("sandbox", MODE_PRIVATE)

    private fun save() {
        if (intent.getBooleanExtra("p0Ime", false)) return
        try {
            val arr = JSONArray()
            for (c in convs) {
                val o = JSONObject()
                o.put("name", c.name)
                o.put("unread", c.unread)
                val ms = JSONArray()
                for (m in c.msgs) {
                    val mo = JSONObject()
                    mo.put("mine", m.mine)
                    mo.put("text", m.text)
                    mo.put("quote", m.quote ?: JSONObject.NULL)
                    ms.put(mo)
                }
                o.put("msgs", ms)
                arr.put(o)
            }
            prefs().edit().putString("state", arr.toString()).putInt("open", openIndex).apply()
        } catch (_: Exception) {
            // 存不下就算了：沙盒丢了数据最多是重新开一次，不值得弹错误盖住界面。
        }
    }

    private fun load() {
        try {
            val s = prefs().getString("state", "") ?: ""
            if (s.isEmpty()) return
            val arr = JSONArray(s)
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                val ms = o.optJSONArray("msgs") ?: JSONArray()
                val list = ArrayList<Msg>()
                for (j in 0 until ms.length()) {
                    val mo = ms.optJSONObject(j) ?: continue
                    val quote = if (mo.isNull("quote")) null else mo.optString("quote", "")
                    list.add(
                        Msg(
                            mo.optBoolean("mine", false),
                            mo.optString("text", ""),
                            quote,
                        )
                    )
                }
                convs.add(Conv(o.optString("name", "谁"), list, o.optInt("unread", 0)))
            }
            openIndex = prefs().getInt("open", -1)
        } catch (_: Exception) {
            convs.clear()
            openIndex = -1
        }
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()
}
