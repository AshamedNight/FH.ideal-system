package com.autoreply.app.ime

import android.inputmethodservice.InputMethodService
import android.view.View
import android.view.inputmethod.EditorInfo
import android.widget.FrameLayout
import android.widget.ScrollView
import android.widget.TextView
import android.view.Gravity
import android.widget.LinearLayout
import com.autoreply.app.R
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.llm.SceneMode
import com.autoreply.app.core.llm.TalkStyle
import com.autoreply.app.core.llm.TopicBank
import com.autoreply.app.core.persona.PersonaPresets

/**
 * 一个只做写入的输入法。
 *
 * ## 为什么非要有它
 *
 * 「输入框对无障碍不可见」这类平台（同城夜聊），`ACTION_SET_TEXT` 拿不到节点，
 * `findFocus` 也拿不到可编辑对象。但**它能弹出系统键盘** —— 说明这个输入框
 * 有 `InputConnection`。输入法正是通过这条通道和输入框通信的，
 * 而这条通道**不经过无障碍树**。
 *
 * 也就是说：无障碍看不见的输入框，输入法能看见。这是两条不同的路，
 * 不是"更高级的无障碍"。
 *
 * ## 它的形态
 *
 * 刻意做成一块极窄的条，不提供按键 —— 这里不需要打字，只需要把
 * 现成的一句话送进去。真正的键盘由用户自己的输入法提供。
 *
 * 所以它的定位是"**只在需要写入草稿时占用默认输入法**"，
 * 平时用键盘上那个"切换键盘"按钮切回用户自己的输入法。
 * （想做到全自动切换需要 `WRITE_SECURE_SETTINGS`，普通 App 拿不到，
 * 只能靠一次 adb 授权 —— 见 README 里的说明。）
 */
class AutoReplyImeService : InputMethodService() {

    private var statusView: TextView? = null

    /** 最近一次 [setStatus] 的文案（= 面板把手行的瞬时状态）。 */
    private var lastStatus = ""
    /** 上次刷到把手行上的运行问题（避免每 1.5 秒都 setText 一遍）。 */
    private var lastRunProblem = ""
    /** 面板是否处于展开态（收起时把手行只显示「AutoReply 输入」）。 */
    private var panelExpanded = false

    /**
     * 顶栏轮询：每 1.5 秒读一次读屏服务那边的运行告警 [CaptureService.runProblemNote]。
     *
     * 用户 2026-12-22：卡住之后要切回 App 看日志才知道为什么停 ——
     * 把「最近一条运行问题（停下的原因 / 卡在哪一步）」挪到输入法展开面板的左边，
     * 停在聊天/招聘 App 里就能看到。只在有内容时**顶到**把手行上；清了就还原成
     * 最后一次 setStatus 的文案（没有就回到默认标题）。
     */
    private val runProblemTick = object : Runnable {
        override fun run() {
            refreshRunProblem()
            mainHandler.postDelayed(this, RUN_PROBLEM_POLL_MS)
        }
    }

    /**
     * 上一次**我们自己**写进输入框的那段话。
     *
     * 存在的理由：`commitText` 是**在光标处插入**，不是覆盖。
     * 连点三次「生成并填入」而每次内容又一样，输入框里就变成
     * 「怎么说怎么说怎么说」—— 真机截图确认过。
     *
     * 只有记住"上次写的是哪段"，才能在下次写入前精准地把它擦掉；
     * 直接 `deleteSurroundingText(120,120)` 会连用户自己打的字一起删，
     * 那是不可接受的（设计上明确不覆盖用户的输入）。
     */
    private var lastCommitted: String? = null

    /** 上一次 [replaceAll] 覆盖前，是否把原来的内容备份进了剪贴板（状态行要说清）。 */
    private var lastFillBackedUp = false

    /**
     * 当前绑定的输入框属于哪个 App。
     *
     * 为什么需要：`commitText` 只会写进"当前绑定的那个 InputConnection"。
     * 我们的面板 / 首页浮在目标 App 上面时，这个连接可能还连着**上一个**输入框 ——
     * 于是草稿写进了别处，目标 App 的框里还是旧内容，
     * 而日志一路报"已写入"。用户看到的就是"生成和下层日志对不上"。
     *
     * 空串 = 还不知道（没收到 onStartInputView），这时不做校验，保持旧行为。
     */
    @Volatile
    private var boundPkg: String = ""

    private val mainHandler = android.os.Handler(android.os.Looper.getMainLooper())

    // ---- 模拟打字（Feature.TYPING_SIM）状态 ----
    //
    // 整句一次 commitText 上屏对平台是"瞬间出现一整段"；这里改成把一句话切成
    // 1~3 个字的小段，每段隔 90~260ms 再 commit，标点后多停一拍。
    // 写完后 lastCommitted 仍是整句，清除/回读/防重放逻辑完全复用原来那套。
    @Volatile
    private var typingActive: Boolean = false

    /** 面板/浮签的「生成」正在跑：连点两次不并发两次写入（会各写一遍同一句）。 */
    @Volatile
    private var generateBusy: Boolean = false

    /** 正在打的这段是给哪个 App 的（用于中途切 App 时立刻收手）。 */
    @Volatile
    private var typingPkg: String = ""

    private var typingFull: String = ""
    private var typingTyped: String = ""
    private var typingChunks: List<String> = emptyList()
    private var typingChunkIndex: Int = 0
    private var typingRunnable: Runnable? = null

    /**
     * 输入法是不是正在分段落字（还没打完）。
     *
     * 给演示用：`commit()` 变得"提前返回 true"（字还在一段段上屏），
     * 演示若不等它打完就看输入框，会看到第一段就点发送，发出去半句话。
     */
    fun isTyping(pkg: String? = null): Boolean =
        typingActive && (pkg.isNullOrEmpty() || typingPkg.isEmpty() || typingPkg == pkg)

    /**
     * 简输入侧剪贴板监听（Android 10+ / 小米 MIUI 兜底）：
     * 后台无障碍服务读取剪贴板常被系统静默返回空，而当前激活的输入法拥有合法的前台级读取权。
     * 这里读出原始剪贴板文本后直接交给 CaptureService 统一去重、合并与触发。
     */
    private val imeClipListener = android.content.ClipboardManager.OnPrimaryClipChangedListener {
        val raw = com.autoreply.app.platform.ClipboardPeerText.readRaw(this)
        if (raw.isNotEmpty()) {
            com.autoreply.app.capture.CaptureService.instance?.handleClipboardChange(raw)
        }
    }
    private var imeClipListenerOn = false

    override fun onCreate() {
        super.onCreate()
        instance = this
        val cm = runCatching {
            getSystemService(android.content.ClipboardManager::class.java)
        }.getOrNull()
        if (cm != null) {
            runCatching {
                cm.addPrimaryClipChangedListener(imeClipListener)
                imeClipListenerOn = true
            }
        }
        // 顶栏运行问题轮询：输入法进程活着期间一直跑（没绑定输入框也要能显示，
        // 因为用户是停在聊天/招聘 App 里等结果，不会切回 App 看日志）
        mainHandler.removeCallbacks(runProblemTick)
        mainHandler.postDelayed(runProblemTick, RUN_PROBLEM_POLL_MS)
    }

    override fun onDestroy() {
        if (imeClipListenerOn) {
            val cm = runCatching {
                getSystemService(android.content.ClipboardManager::class.java)
            }.getOrNull()
            runCatching { cm?.removePrimaryClipChangedListener(imeClipListener) }
            imeClipListenerOn = false
        }
        mainHandler.removeCallbacks(runProblemTick)
        runCatching { recognizer?.destroy() }
        recognizer = null
        instance = null
        super.onDestroy()
    }

    /**
     * 键盘视图：一条提示 + 一个"切换键盘"按钮，没有字母键。
     *
     * 为什么必须给切换按钮：这个输入法不提供打字能力，用户一旦把它设为默认，
     * 打开任何 App 想打字时都会看到这条空洞的横条。没有切换入口的话，
     * 他只能去系统设置里改回来 —— 那等于把这个功能变成一次性用品。
     *
     * 也不做成全透明/零高度：用户需要知道"现在用的是哪个输入法"，
     * 否则只会觉得键盘坏了。
     */
    override fun onCreateInputView(): View {
        phraseSig = panelSig()
        return buildPanel()
    }

    /**
     * 上一次建面板时的状态签名（常用短语 + 插件开关）。
     *
     * 面板是建一次反复用的，不像 Activity 会重建 —— 用户在设置里改了短语，
     * 或在插件页开关了「早安 / 破冰 / 语音条 / 演练」后，不重建就要等系统杀掉
     * 输入法才看得到，表现为"改了没生效"。
     */
    private var phraseSig: String = ""

    /**
     * 读上下文期间的**临时折叠**（不改用户的展开偏好）。
     *
     * 跨线程读写：演示/生成链在无障碍回调线程上问，面板在主线程重建。
     */
    @Volatile
    private var tempCollapsed = false

    private fun panelSig(): String {
        val phrases = AppConfig(this).quickPhrases.joinToString("\u241F")
        val feats = com.autoreply.app.core.Feature.values()
            .joinToString("") { if (com.autoreply.app.core.Features.isOn(this, it)) "1" else "0" }
        // 当前绑定的包名也要算进签名：面板上有按平台变的格子
        //（读降级平台把「用开场白」换成「打招呼」），不算的话切到别的 App
        // 仍会看到上一位平台的按钮 —— 同一次输入法实例不会重建视图。
        return "$boundPkg\u241E$phrases\u241E$feats"
    }

    /**
     * 输入法面板。
     *
     * 折叠态只有一行（跟原来一样高）。展开态是**两页**，可以点上面的页签，
     * 也可以左右滑（见 [SlidePager]）：
     *   - 第 1 页「回复」：左边是「生成什么」，右边是「对输入框做什么」——
     *     这个分区是参考图里最值得学的一点，拇指不用在两种语义之间来回找
     *   - 第 2 页「风格」：演练模式 / 开场白库 / 说话风格 / 时段
     *
     * 刻意**没有**的东西（不是漏了）：
     *   - 发送按钮：**用各 App 自带的发送**。项目铁律是"发送永远由人点"，
     *     而且放在面板上会把"写入→发送"的时间差压到两次相邻点击，
     *     人来不及看对方刚说了什么
     *   - 连点 / 切换会话：跨会话批量动作是"脚本"最典型的形状，
     *     不能因为"顺手"就把它搬到输入法上
     *   - 风险档位：改档位要重启读屏服务才彻底生效，放在这里点一下没反应，
     *     比没有这个按钮更糟
     */
    private fun buildPanel(): View {
        val cfg = AppConfig(this)
        // **临时折叠**（见 [collapseForRead]）：读上下文的时候面板要收起来，
        // 但用户自己选的"展开"没变 —— 读完会立刻恢复，界面上看不出动过。
        val expanded = cfg.imePanelExpanded && !tempCollapsed
        // 打开/收起面板各记一拍，供 [runProblemTick] 判断把手行的形态
        panelExpanded = expanded
        lastRunProblem = ""
        // 每次重建都重新收集第 2 页的可选项，否则会给已经不在界面上的旧 View 着色
        chips.clear()
        chipOn.clear()

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(getColor(R.color.paper))
        }

        // ── 把手行：状态 + 展开/收起 + 切换键盘 ──
        val status = TextView(this).apply {
            text = context.getString(if (expanded) R.string.app_name else R.string.ime_label)
            textSize = 11f
            setTextColor(getColor(R.color.ink_soft))
            maxLines = 1
            ellipsize = android.text.TextUtils.TruncateAt.END
        }
        statusView = status

        root.addView(
            LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                setPadding(dp(12), dp(9), dp(6), dp(9))
                addView(
                    status,
                    LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f),
                )
                addView(linkText(if (expanded) "收起" else "展开") { togglePanel() })
                addView(linkText("键盘") { pickAnotherKeyboard() })
            }
        )

        if (!expanded) return root

        // 人设：只在展开时读一次。
        // 切换时不重新读文件（activePersonaId 就地更新）——
        // 否则每点一次面板都要读一遍 persona_presets.json，白费 IO。
        val presets = PersonaPresets.list(this)
        activePersonaId = PersonaPresets.activeId(this)
        personaRow.clear()
        if (presets.size <= 4) {
            personaRow.addAll(presets)
        } else {
            // 超了 4 个：优先保住当前生效那个，再按顺序补到 4 个。
            // 不这么做的话，切到第 6 个人设后，面板上连"我现在是谁"都看不出来。
            presets.firstOrNull { it.id == activePersonaId }?.let { personaRow.add(it) }
            presets.asSequence()
                .filter { it.id != activePersonaId }
                .take(4 - personaRow.size)
                .forEach { personaRow.add(it) }
        }

        // ── 常用短语：一排可横滑的小格，点一下直接替换输入框内容 ──
        //
        // 这是"我自己有话说"最快的入口，比语音还快：不用说话、不用等识别、
        // 不上传任何东西。放在草稿行上面，因为它是"我来说"，
        // 下面的草稿行是"模型说了什么"，两件事。
        val quick = AppConfig(this).quickPhrases
        if (quick.isNotEmpty()) {
            val strip = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                setPadding(dp(12), dp(8), dp(12), 0)
            }
            quick.take(12).forEach { p -> strip.addView(phraseChip(p) { insertPhrase(p) }) }
            root.addView(
                android.widget.HorizontalScrollView(this).apply {
                    isHorizontalScrollBarEnabled = false
                    addView(strip)
                }
            )
        }

        // ── 草稿预览：让用户知道框里现在是什么，不用切回聊天页确认 ──
        //
        // 右边那个「待发 N 段」是这一轮加的**真话**：断句后没发完的句子存在
        // DraftQueue 里，发完当前这条才填下一段。但界面上原来完全看不出队列是空的
        // 还是卡住了 —— 用户看到"发完没有下一条"，第一反应就是"又坏了"。
        val draft = TextView(this).apply {
            text = draftPreview()
            textSize = 11f
            setTextColor(getColor(R.color.ink))
            maxLines = 1
            ellipsize = android.text.TextUtils.TruncateAt.END
        }
        draftLine = draft
        val queueBadge = TextView(this).apply {
            textSize = 11f
            setTextColor(getColor(R.color.ink_faint))
            setPadding(dp(8), 0, 0, 0)
        }
        queueLine = queueBadge
        refreshDraftLine()
        root.addView(
            LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                setBackgroundColor(getColor(R.color.surface))
                setPadding(dp(12), dp(10), dp(12), dp(10))
                addView(
                    TextView(this@AutoReplyImeService).apply {
                        text = "草稿 "
                        textSize = 11f
                        letterSpacing = 0.08f
                        setTextColor(getColor(R.color.ink_faint))
                    }
                )
                addView(
                    draft,
                    LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f),
                )
                addView(queueBadge)
            }
        )

        // ── 页签：回复 / 风格。点得动，也滑得动 ──
        //
        // 只放文字页签、不做胶囊按钮：面板本来就只有 300dp，
        // 再加一排有底色的按钮会跟下面的网格抢注意力。
        val tabReply = tabLabel("回复") { showPage(0) }
        val tabScene = tabLabel("场景") { showPage(1) }
        val tabStyle = tabLabel("风格") { showPage(2) }
        val tabTopic = tabLabel("话题") { showPage(3) }
        tabs = listOf(tabReply, tabScene, tabStyle, tabTopic)
        root.addView(
            LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                addView(
                    tabReply,
                    LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f),
                )
                addView(
                    tabScene,
                    LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f),
                )
                addView(
                    tabStyle,
                    LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f),
                )
                addView(
                    tabTopic,
                    LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f),
                )
            }
        )
        root.addView(
            View(this).apply {
                setBackgroundResource(R.drawable.divider_solid)
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, dp(1)
                ).apply {
                    leftMargin = dp(12)
                    rightMargin = dp(12)
                }
            }
        )

        // ── 第一页：左网格（生成什么） + 右列（对输入框做什么） ──
        val left = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(rowOf(
                panelCard("生成下一条") { generate(clearFirst = false) },
                panelCard("换一句") { generate(clearFirst = true) },
            ))
            // 「破冰」按插件出现：「用开场白」归开场白库，「复制草稿」是最后手段，两者都常在。
            val actionCells = mutableListOf<android.view.View>()
            // 读不到聊天记录的平台（他趣/觅友）与需要主动打招呼的平台（Soul 空会话）都换成
            // 「打招呼」：不等上下文，直接出一句开场白（带本地已招呼去重），发送仍由人点。
            // 这两类平台上「用开场白」只是无去重地塞一句库里的句子，两条入口并存只会让人分不清。
            val greetMode = com.autoreply.app.platform.Profiles.forPackage(boundPkg)
                ?.let { it.readFallback || it.proactiveGreet } == true
            if (greetMode) {
                actionCells += panelCard("打招呼") { generate(clearFirst = true, greetOnly = true) }
            } else if (cfg.feature(com.autoreply.app.core.Feature.GREETING)) {
                actionCells += panelCard("用开场白") { useGreetingHook() }
            }
            // 破冰：对方沉默时主动换个话头。唯一会"在最后一句是我方时生成"的入口。
            if (cfg.feature(com.autoreply.app.core.Feature.REENGAGE)) {
                actionCells += panelCard("破冰") { generate(clearFirst = true, reengage = true) }
            }
            actionCells += panelCard("复制草稿") { copyCurrentDraft() }
            addView(rowOf(actionCells).apply { setPadding(0, dp(8), 0, 0) })
            // 会话列表行读不到文字的平台（Soul）：半自动「回列表 / 下一位」。
            // 只由人点，一次只切一个会话；不自动轮转、不盲点（行列表点顺序会因新消息变化）。
            // 配了主页私聊入口（Soul 的「私聊」）再加「私聊打招呼」：人点一次 → 点 App 的私聊 →
            // 等聊天页 → 按「打招呼」规则填草稿（不发送）。广场挑人那一步仍由人点。
            val hopProfile = com.autoreply.app.platform.Profiles.forPackage(boundPkg)
            val hopRow = mutableListOf<android.view.View>()
            if (hopProfile != null && hopProfile.chatBack.isNotEmpty() && hopProfile.convList.isNotEmpty()) {
                hopRow += panelCard("回列表") { hopList(advance = false) }
                hopRow += panelCard("下一位") { hopList(advance = true) }
            }
            if (hopProfile != null && hopProfile.profileChat.isNotEmpty()) {
                hopRow += panelCard("私聊打招呼") { profileChatGreet() }
            }
            if (hopRow.isNotEmpty()) {
                addView(rowOf(hopRow).apply { setPadding(0, dp(8), 0, 0) })
            }
            // 第三行两格：一个回 App 看判定链，一个手动换平台。
            //
            // 换平台从"连点自动切"改成"人点这一下" —— 切前台是整套流程里最显眼的动作，
            // 而"真的没有未读"和"按钮没认出来"代码里分不清，判错就会当着人来回弹。
            addView(
                rowOf(
                    panelCard("打开 App") { openApp() },
                    panelCard("切下一个平台") { switchPlatform() },
                ).apply { setPadding(0, dp(8), 0, 0) }
            )
            // 第四行两格，解决"模型没写对、我自己有话说"那个场景：
            //
            // 我们的输入法没有键位，想自己打字就得切回系统键盘 —— 而切一次要来回两趟。
            // 「换键盘」一键切过去（回来按地球图标）；「说一句」用系统语音识别，
            // 不离开这个输入框，说的话直接落进草稿位置。
            // 这两格按插件开关出现/消失，不是画上去再藏 —— 那一行的宽度是均分的，
            // 藏掉一格会留下一个空洞。「换键盘」永远在：它和语音无关，
            // 是"我想自己打字"的唯一出口。
            val voiceCells = mutableListOf<android.view.View>(
                panelCard("换键盘") { switchToOtherKeyboard() },
            )
            // 「说话」= 点一下、你开口说、识别结果**填成文字**。
            if (cfg.feature(com.autoreply.app.core.Feature.VOICE_TEXT)) {
                voiceCells += panelCard("说话") { startVoiceInput() }
            }
            // 「发语音」= 让平台自己"按住 说话"N 秒，松手就是一条语音条。
            // 录的是你真声（平台自己用麦克风录），不是合成的、也不是注入的音频。
            if (cfg.feature(com.autoreply.app.core.Feature.VOICE_BAR)) {
                voiceCells += panelCard("发语音") { sendVoiceMessage() }
            }
            addView(rowOf(voiceCells).apply { setPadding(0, dp(8), 0, 0) })
        }

        // 右列三格用自然高度：三格 × (10+10+行高) + 两道 8dp 间隙 ≈ 118dp，
        // 正好和左边三行网格等高。用 weight 或 MATCH_PARENT 反而有风险 ——
        // 父容器是 wrap_content，权重高度可能被算成 0（整列看不见）。
        val right = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        right.addView(
            keyText("粘贴") { pasteFromClipboard() },
            LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ),
        )
        right.addView(
            keyText("⌫") { backspace() },
            LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ).apply { topMargin = dp(8) },
        )
        right.addView(
            keyText("清空") { clearAll() },
            LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ).apply { topMargin = dp(8) },
        )
        // 右侧固定 52dp：比网格窄、比文字宽，拇指边缘刚好够到
        val rightLp = LinearLayout.LayoutParams(
            dp(52),
            LinearLayout.LayoutParams.WRAP_CONTENT,
        )
        rightLp.marginStart = dp(8)

        val pageReply = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(dp(12), dp(8), dp(12), dp(6))
            addView(
                left,
                LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f),
            )
            addView(right, rightLp)
        }

        // ── 第二页：场景 ──
        //
        // D1（2026-12-22）：场景从「风格」页的第 2 行拆出来单独成页 ——
        // 它管的是「这一轮想把对话推到哪」，和语气（风格页）是两件事；
        // 挤在同一页里时，六个场景 chip 和五个风格 chip 上下挨着，用户分不清哪行管什么。
        // 选项数量按 SceneMode.ALL 生成 —— 加场景不用改这里。
        val pageScene = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(12), dp(8), dp(12), dp(6))
            addView(
                TextView(this@AutoReplyImeService).apply {
                    text = "这一轮想让对话走到哪（日常 = 不加指令）"
                    textSize = 10f
                    setTextColor(getColor(R.color.ink_faint))
                    setPadding(dp(2), 0, dp(2), dp(6))
                }
            )
            addView(
                rowOf(SceneMode.ALL.map { s ->
                    chip(s.label, { cfg.sceneMode == s.id }) { cfg.sceneMode = s.id }
                })
            )
            addView(
                TextView(this@AutoReplyImeService).apply {
                    text = "只改收尾方式，不改人设事实和底线；演练模式下不生效"
                    textSize = 10f
                    setTextColor(getColor(R.color.ink_faint))
                    setPadding(dp(2), dp(10), dp(2), 0)
                }
            )
        }

        // ── 第三页：模式 / 风格 / 时段 ──
        //
        // 刻意凑成**三行**，和第一页同高：两页高度不一样的话，
        // 滑动时面板会整体跳一下，看起来像坏了。
        // 也因此这里不写小标题（"模式""风格"），靠选项本身和页签名认出来。
        val pageStyle = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(12), dp(8), dp(12), dp(6))
            // 这一行的四个 chip 里，「演练模式」和「开场白库」各自可能被插件关掉，
            // 所以先攒成 list 再 rowOf —— 均分宽度下漏掉一格会出现空位。
            val modeCells = mutableListOf<android.view.View>()
            if (cfg.feature(com.autoreply.app.core.Feature.DRILL)) {
                modeCells += chip("演练模式", { cfg.drillMode }) { cfg.drillMode = !cfg.drillMode }
            }
            if (cfg.feature(com.autoreply.app.core.Feature.GREETING)) {
                modeCells += chip("开场白库", { cfg.greetingEnabled }) {
                    cfg.greetingEnabled = !cfg.greetingEnabled
                }
            }
            // 连输入法都写不进去的场合，在这里一键切到剪贴板交付。
            // 面板上放这个开关，是为了不用来回切回 App 设置页。
            // 注意他趣不需要开：它读降级、写仍走输入法（点一下输入框就填）。
            modeCells += chip("剪贴板", { cfg.clipboardOnly }) { cfg.clipboardOnly = !cfg.clipboardOnly }
            // 回完是否主动提一个问题。放在这里，是因为它属于"这一阵怎么聊"，
            // 边聊边想改，不该逼人退回 App 设置页。插件关掉时连 chip 都不出现。
            if (cfg.feature(com.autoreply.app.core.Feature.ASK)) {
                modeCells += chip("提问", { cfg.askAfterReply }) { cfg.askAfterReply = !cfg.askAfterReply }
            }
            addView(rowOf(modeCells))
            addView(
                // 风格是 5 个，数量由 TalkStyle.ALL 决定 —— 不写死，加一种风格不用改这里
                rowOf(TalkStyle.ALL.map { s ->
                    chip(s.label, { cfg.talkStyle == s.id }) { cfg.talkStyle = s.id }
                }).apply { setPadding(0, dp(8), 0, 0) }
            )
            addView(
                // 场景已拆到第 2 页（pageScene），这里只留模式 / 风格 / 时段。
                rowOf(
                    chip("自动时段", { cfg.timeOfDay.isEmpty() }) { cfg.timeOfDay = "" },
                    chip("上午", { cfg.timeOfDay == "morning" }) { cfg.timeOfDay = "morning" },
                    chip("下午", { cfg.timeOfDay == "afternoon" }) {
                        cfg.timeOfDay = "afternoon"
                    },
                    chip("晚上", { cfg.timeOfDay == "evening" }) { cfg.timeOfDay = "evening" },
                    chip("深夜", { cfg.timeOfDay == "night" }) { cfg.timeOfDay = "night" },
                ).apply { setPadding(0, dp(8), 0, 0) }
            )
            // 人设：多个号、或者同一个人设换种性格，切换不该要求"先退出对话、回 App"。
            //
            // 最多显示 4 个：一行 5 格已是极限，再多字就挤没了。
            // 超出的话优先保住**当前生效的那个**，其余取前三个 ——
            // 否则切到第 6 个人设之后，面板上连"我现在是谁"都看不出来。
            //
            // 插件「人设」关掉时整行不建：它管的就是"多份人设之间切换"，
            // 只在设置页藏入口、面板照旧能切，等于那道闸只关了一半。
            if (personaRow.isNotEmpty() && cfg.feature(com.autoreply.app.core.Feature.PERSONA)) {
                addView(
                    rowOf(personaRow.map { p ->
                        chip(
                            shortName(p.name),
                            { activePersonaId == p.id },
                        ) { switchPersona(p) }
                    }).apply { setPadding(0, dp(8), 0, 0) }
                )
            }
        }

        // ── 第三页：找话题 ──
        //
        // 卡住的往往不是"不会回"，而是"没话可说"（对方回个「嗯」）。
        // 这一页给的是**能直接发出去的提问**，按类分好；点一下就走 replaceAll，
        // 和常用短语同一套语义（整框替换 + 覆盖前备份）。
        var topicCat = TopicBank.CATS.first()
        val topicList = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        fun fillTopics() {
            topicList.removeAllViews()
            TopicBank.of(topicCat).forEach { line -> topicList.addView(topicRow(line.text)) }
        }
        val pageTopics = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(12), dp(8), dp(12), dp(6))
            addView(
                rowOf(
                    TopicBank.CATS.map { c ->
                        chip(c, { topicCat == c }) {
                            topicCat = c
                            fillTopics()
                        }
                    }
                )
            )
            // 固定高度 + 内部滚动：这一页的行数不固定，跟着内容变会让面板上下跳。
            addView(
                ScrollView(this@AutoReplyImeService).apply {
                    isVerticalScrollBarEnabled = false
                    layoutParams = LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.MATCH_PARENT,
                        dp(118),
                    ).apply { topMargin = dp(6) }
                    addView(topicList)
                }
            )
        }
        fillTopics()

        // ── 四页装进可滑动容器：回复 / 场景 / 风格 / 话题 ──
        val p = SlidePager(this).apply {
            addView(
                pageReply,
                FrameLayout.LayoutParams(
                    android.view.ViewGroup.LayoutParams.MATCH_PARENT,
                    android.view.ViewGroup.LayoutParams.WRAP_CONTENT,
                ),
            )
            addView(
                pageScene,
                FrameLayout.LayoutParams(
                    android.view.ViewGroup.LayoutParams.MATCH_PARENT,
                    android.view.ViewGroup.LayoutParams.WRAP_CONTENT,
                ),
            )
            addView(
                pageStyle,
                FrameLayout.LayoutParams(
                    android.view.ViewGroup.LayoutParams.MATCH_PARENT,
                    android.view.ViewGroup.LayoutParams.WRAP_CONTENT,
                ),
            )
            addView(
                pageTopics,
                FrameLayout.LayoutParams(
                    android.view.ViewGroup.LayoutParams.MATCH_PARENT,
                    android.view.ViewGroup.LayoutParams.WRAP_CONTENT,
                ),
            )
            onPage = { idx ->
                currentPage = idx
                cfg.imePage = idx
                updateTabs()
                updateHint()
            }
        }
        pager = p
        root.addView(
            p,
            LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ),
        )

        // ── 早安入口 ──
        //
        // 场景：昨天聊过、今天一句话没说。这时候最自然的开场就是早上这一句。
        // **只填草稿**：我们从不代发，所以这里只挑一句填进输入框。
        // 名单 = 昨天活跃 + 今天还没有我方记录（见 SessionStore.morningPeers）。
        //
        // 位置在 pager **外面**（原来被写在 pageStyle 的 apply 块外，孩子找不到爹 ——
        // CI 报 Unresolved reference: addView）。放这里是刻意的：早上第一句话不该
        // 要求人先翻到某一页去找。
        if (cfg.feature(com.autoreply.app.core.Feature.MORNING)) {
            root.addView(
                TextView(this).apply {
                    text = "早安 · 昨天聊过还没说话的人"
                    textSize = 12f
                    setTextColor(getColor(R.color.ink))
                    setBackgroundResource(R.drawable.bg_input)
                    setPadding(dp(12), dp(10), dp(12), dp(10))
                    setOnClickListener { fillMorning() }
                },
                LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                ).apply { topMargin = dp(6) },
            )
        }

        // ── 底部：一句提醒。文案跟着页走，不额外占一行按钮位 ──
        val hint = TextView(this).apply {
            textSize = 11f
            setTextColor(getColor(R.color.ink_faint))
            setPadding(dp(12), 0, dp(12), dp(10))
        }
        hintView = hint
        root.addView(hint)

        currentPage = cfg.imePage.coerceIn(0, 3)
        p.select(currentPage, animate = false)
        updateTabs()
        updateHint()

        return root
    }

    // ---------------------------------------------------------------- 面板小件

    /** 一行等宽的可点文字（展开 / 收起 / 键盘 / 打开 App）。 */
    private fun linkText(text: String, onClick: () -> Unit): TextView = TextView(this).apply {
        this.text = text
        textSize = 11f
        setTextColor(getColor(R.color.ink))
        setPadding(dp(8), dp(6), dp(8), dp(6))
        setOnClickListener { onClick() }
    }

    /** 网格里的一格：白底细线。 */
    private fun panelCard(text: String, onClick: () -> Unit): TextView = TextView(this).apply {
        this.text = text
        textSize = 11f
        gravity = Gravity.CENTER
        setTextColor(getColor(R.color.ink))
        setBackgroundResource(R.drawable.bg_ime_card)
        setPadding(0, dp(10), 0, dp(10))
        setOnClickListener { onClick() }
    }

    /** 右侧操作列的一格：米底无边。 */
    private fun keyText(text: String, onClick: () -> Unit): TextView = TextView(this).apply {
        this.text = text
        textSize = 11f
        gravity = Gravity.CENTER
        setTextColor(getColor(R.color.ink))
        setBackgroundResource(R.drawable.bg_ime_key)
        setPadding(0, dp(10), 0, dp(10))
        setOnClickListener { onClick() }
    }

    /** 等宽横排，每一格均分。 */
    private fun rowOf(vararg cells: View): LinearLayout = LinearLayout(this).apply {
        orientation = LinearLayout.HORIZONTAL
        for ((i, v) in cells.withIndex()) {
            val lp = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            if (i > 0) lp.marginStart = dp(8)
            addView(v, lp)
        }
    }

    /**
     * 同上，但入口是 List。
     *
     * 变长的那一行（风格）数量由数据决定，用 vararg 得先 `toTypedArray()` 再 spread，
     * 多一层容易写错；`List<View>` 还能让 `List<TextView>` 直接传进来（协变）。
     */
    private fun rowOf(cells: List<View>): LinearLayout = rowOf(*cells.toTypedArray())

    /** 顶部页签：只有文字，选中态靠字重和颜色。 */
    private fun tabLabel(text: String, onClick: () -> Unit): TextView = TextView(this).apply {
        this.text = text
        textSize = 11f
        gravity = Gravity.CENTER
        letterSpacing = 0.1f
        setTextColor(getColor(R.color.ink_faint))
        setPadding(0, dp(7), 0, dp(7))
        setOnClickListener { onClick() }
    }

    /**
     * 第 2 页的一个可选项。
     *
     * @param isOn 读**当前的真值**，不是点下那一刻的快照 ——
     *   所以点完只要整体重刷一遍就够，不用逐个手动维护状态。
     */
    private fun chip(label: String, isOn: () -> Boolean, onClick: () -> Unit): TextView {
        val v = TextView(this).apply {
            text = label
            textSize = 10f
            gravity = Gravity.CENTER
            setPadding(0, dp(9), 0, dp(9))
            setOnClickListener {
                onClick()
                restyleChips()
            }
        }
        chips.add(v)
        chipOn.add(isOn)
        applyChipStyle(v, isOn())
        return v
    }

    /** 选中 = 白底细线（像一张卡），未选 = 米底无边（像一块纸）。 */
    private fun applyChipStyle(v: TextView, on: Boolean) {
        v.setBackgroundResource(if (on) R.drawable.bg_ime_card else R.drawable.bg_ime_key)
        v.setTextColor(getColor(if (on) R.color.ink else R.color.ink_soft))
        v.typeface = if (on) {
            android.graphics.Typeface.create("sans-serif-medium", android.graphics.Typeface.NORMAL)
        } else {
            android.graphics.Typeface.DEFAULT
        }
    }

    /**
     * 把所有可选项重新着色。
     *
     * 用两个平行的 List（View + 取值函数）而不是往 `View.tag` 里塞 lambda：
     * tag 是 `Any?`，取出来要强转，写错类型只会在运行时爆；平行 List 是编译期对齐的。
     */
    private fun restyleChips() {
        for (i in chips.indices) {
            applyChipStyle(chips[i], chipOn.getOrNull(i)?.invoke() ?: false)
        }
        // 演练模式一开，风格就不生效了 —— 提示语要立刻改口
        updateHint()
    }

    private fun updateTabs() {
        tabs.forEachIndexed { i, t ->
            val on = i == currentPage
            t.setTextColor(getColor(if (on) R.color.ink else R.color.ink_faint))
            t.typeface = if (on) {
                android.graphics.Typeface.create(
                    "sans-serif-medium", android.graphics.Typeface.NORMAL
                )
            } else {
                android.graphics.Typeface.DEFAULT
            }
        }
    }

    private fun updateHint() {
        val h = hintView ?: return
        val cfg = AppConfig(this)
        h.text = when {
            // 剪贴板模式下草稿根本不进输入框，提示语必须改口，
            // 否则用户会盯着空输入框等它自己出现（这个坑在 IME 通道踩过多次）。
            cfg.clipboardOnly && currentPage == 0 ->
                "草稿只进剪贴板 · 回聊天页长按输入框粘贴，自己点发送"
            // 面板上没有发送键，这句话是告诉用户"下一步去哪儿"
            currentPage == 0 -> "发送用 App 自带的按钮"
            // 话题页现在是第 3 页（场景页插在了第 1 位，风格顺延到第 2）
            currentPage == 3 -> "点一句就填进输入框（会替换掉框里现有的）"
            cfg.clipboardOnly -> "剪贴板模式：不写输入框，抓不到输入框的平台用它"
            // 演练模式读的是样例表，所以**人设生效、风格不生效** —— 这两件事别混着说
            cfg.drillMode -> "演练模式：风格不生效（人设仍然生效）"
            else -> "人设是整份替换，风格只改语气"
        }
    }

    private fun showPage(page: Int) {
        pager?.select(page, animate = true)
    }

    /** 面板上只放得下 4 个字，长的截断（完整名字在 App 里改）。 */
    private fun shortName(name: String): String =
        if (name.length <= 4) name else name.take(4)

    /**
     * 切人设。
     *
     * 这一下是**真的换人**：身份/语气和话术三件套一起换（见 [PersonaPresets]）。
     * 所以切完给一句状态，别让人以为只是换了个标签 ——
     * 之后生成的内容会明显不一样。
     */
    private fun switchPersona(p: PersonaPresets.Preset) {
        if (p.id == activePersonaId) return
        if (!PersonaPresets.activate(this, p.id)) {
            setStatus("切换人设失败：写不进 filesDir")
            return
        }
        activePersonaId = p.id
        setStatus("人设 → ${p.name}")
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    private var draftLine: TextView? = null
    /** 草稿行右侧的「待发 N 段」。队列空了就留白。 */
    private var queueLine: TextView? = null

    // ── 分页：0 = 回复动作，1 = 模式 / 风格 ──
    private var pager: SlidePager? = null
    private var tabs: List<TextView> = emptyList()
    /** 第 2 页所有可选项。点一下要整体重新着色，所以得留引用。 */
    private val chips = ArrayList<TextView>()
    /** 与 [chips] 一一对应的"我现在选不选中"，读的是配置当前值。 */
    private val chipOn = ArrayList<() -> Boolean>()
    private var hintView: TextView? = null
    private var currentPage = 0

    /** 第 2 页要显示的人设（最多 4 个）。只在展开时填。 */
    private val personaRow = ArrayList<PersonaPresets.Preset>()

    /** 当前生效的人设 id。就地更新，避免每点一次面板都读一遍档案柜。 */
    private var activePersonaId = ""

    /** 展开 / 收起。换掉整个 input view —— IME 没有"局部刷新"这种说法。 */
    private fun togglePanel() {
        val cfg = AppConfig(this)
        // 用户一动手，临时折叠当场作废：面板高度从此由他自己决定，
        // 不能再被"读完自动恢复"改回去（否则他刚展开就被收掉）。
        tempCollapsed = false
        cfg.imePanelExpanded = !cfg.imePanelExpanded
        setInputView(buildPanel())
    }

    /**
     * 读上下文期间，把面板临时收成一行。
     *
     * **为什么这件事必须做**（2026-12-13）：展开态面板占掉半屏 —— 人设行、
     * 常用短语、草稿预览、多排按钮全摊开时，Android 把聊天页 resize 之后，
     * 消息区常常只剩一两条。模型看到的就是「上下文 1 条」，
     * 于是每一条草稿都从破冰重新开始：点「换一句」「生成下一条」「破冰」
     * 三个入口全都一样，用户以为这三个功能一起坏了。
     *
     * 折叠只影响**这一次读取**：`imPanelExpanded` 这个用户偏好一个字都不改，
     * 读完由 [restoreAfterRead] 还原（收口在 ReplyRunner.finish）。
     *
     * @return 真收起来了（调用方据此决定要不要给平台一拍时间重新布局）
     */
    fun collapseForRead(): Boolean {
        if (tempCollapsed) return false
        if (!AppConfig(this).imePanelExpanded) return false
        tempCollapsed = true
        rebuildPanelNow()
        return true
    }

    /** 读完了，把面板还原成用户选的高度。没折叠过就什么都不做。 */
    fun restoreAfterRead() {
        if (!tempCollapsed) return
        tempCollapsed = false
        rebuildPanelNow()
    }

    /** 面板是否正被临时折叠着（日志/判据用）。 */
    fun isCollapsedForRead(): Boolean = tempCollapsed

    /**
     * 立刻按新的展开状态重建面板。
     *
     * 主线程直接建 —— `post` 会排在当前这条消息后面，而调用方紧接着
     * `SystemClock.sleep()` 等布局，主线程一睡，那个 post 就一起等，等于白收。
     */
    private fun rebuildPanelNow() {
        val apply = { runCatching { setInputView(buildPanel()) }; Unit }
        if (android.os.Looper.myLooper() == android.os.Looper.getMainLooper()) {
            apply()
        } else {
            mainHandler.post { apply() }
        }
    }

    private fun draftPreview(): String {
        val t = try {
            currentInputConnection?.getTextBeforeCursor(80, 0)?.toString().orEmpty()
        } catch (_: Exception) {
            ""
        }
        return t.ifEmpty { "（空）" }
    }

    private fun refreshDraftLine() {
        draftLine?.text = draftPreview()
        // 队列里有几句还没发，直接写出来。空着就留白 ——
        // 常驻一个「待发 0 段」比不显示更烦人。
        queueLine?.text = com.autoreply.app.core.guard.DraftQueue.size()
            .let { if (it > 0) "待发 $it 段" else "" }
    }

    /**
     * 输入框内容变了就刷新草稿预览。
     *
     * 为什么需要：以前只在「我们自己做了个动作」之后刷新。你点了发送、
     * App 把输入框清空、断句的下一段被填进来 —— 这些都不是我们的动作，
     * 面板上的草稿行就一直停在旧内容上。看起来就像"发完了没有下一条"。
     */
    override fun onUpdateSelection(
        oldSelStart: Int,
        oldSelEnd: Int,
        newSelStart: Int,
        newSelEnd: Int,
        candidatesStart: Int,
        candidatesEnd: Int,
    ) {
        super.onUpdateSelection(
            oldSelStart, oldSelEnd, newSelStart, newSelEnd, candidatesStart, candidatesEnd
        )
        refreshDraftLine()
    }

    private fun setStatus(s: String) {
        lastStatus = s
        // 有运行问题时把手行优先让给它（别被「已写入…」这类瞬时提示盖掉）；
        // 问题清了就还原成最后一条状态。
        statusView?.text = if (lastRunProblem.isNotEmpty()) lastRunProblem else s
    }

    /**
     * 把手行刷新成「最新一条运行问题」。
     *
     * 内容来自 [CaptureService.runProblemNote]：停下原因 / 最近的卡住告警 / 红色行；
     * 读屏服务没开时不显示（那不是「运行问题」，是服务没起）。
     * 返回空串时把手行还原：最后一次 setStatus 的文案，都没有就回默认标题。
     */
    private fun refreshRunProblem() {
        val svc = com.autoreply.app.capture.CaptureService.instance ?: return
        val note = runCatching { svc.runProblemNote() }.getOrDefault("")
        if (note == lastRunProblem) return
        lastRunProblem = note
        val v = statusView ?: return
        v.text = when {
            note.isNotEmpty() -> note
            lastStatus.isNotEmpty() -> lastStatus
            panelExpanded -> getString(R.string.app_name)
            else -> getString(R.string.ime_label)
        }
        // 运行问题用醒目色；没有问题时恢复把手行的常规颜色。
        v.setTextColor(
            if (note.isNotEmpty()) getColor(R.color.danger)
            else getColor(R.color.ink_soft)
        )
    }

    // ---------------------------------------------------------------- 面板动作

    /**
     * 生成草稿。
     *
     * @param clearFirst 「换一句」先把我们上次写的那段擦掉，否则会叠成
     *   「怎么说怎么说」—— 和自动写入走同一个 [clearOwnDraft]，不另写一套。
     */
    private fun generate(clearFirst: Boolean, reengage: Boolean = false, greetOnly: Boolean = false, toast: Boolean = false) {
        val svc = com.autoreply.app.capture.CaptureService.instance
        if (svc == null) {
            setStatus("读屏服务没开，读不到对话")
            if (toast) toastMsg("读屏服务没开，读不到对话")
            return
        }
        // 连点两次「生成 / 打招呼 / 换一句」：第一轮还在跑，第二次直接提示并丢掉。
        // 两轮都跑会在同一轮里各写一遍（Soul 自绘输入框尤其容易叠成两条一样的）。
        if (generateBusy) {
            setStatus("上一条还在生成，等它写完")
            if (toast) toastMsg("上一条还在生成，等它写完")
            return
        }
        generateBusy = true
        if (clearFirst) currentInputConnection?.let { clearOwnDraft(it) }
        setStatus(
            when {
                greetOnly -> "打招呼草稿生成中…"
                reengage -> "破冰草稿生成中…"
                clearFirst -> "换一句…"
                else -> "生成中…"
            }
        )

        val cfg = AppConfig(this)
        com.autoreply.app.platform.ReplyRunner(svc, cfg)
            .runOnce(manual = true, reengage = reengage, greetOnly = greetOnly) { r ->
            // 回调可能在后台线程，碰 View 必须回主线程
            mainHandler.post {
                generateBusy = false
                // 末尾带上"上下文 N 条"。草稿不对时，这是第一个要看的数：
                // 3 条 = 读少了（先长按复制对方那句再换一句）；12 条 = 读到了，问题不在上下文。
                val ctx = com.autoreply.app.capture.CaptureService.lastContextTurns
                val note = r.note.take(28).ifEmpty { "完成" }
                setStatus(if (ctx > 0) "$note · 上下文 $ctx 条" else note)
                refreshDraftLine()
                // commitText 的 selection 回调有时比我们的回调晚一拍，
                // 立刻刷会读到写入前的内容（面板写着旧草稿、框里其实是新的）。
                // 再补刷一次，成本接近零。
                mainHandler.postDelayed({ refreshDraftLine() }, 250L)
                if (toast) {
                    toastMsg(
                        when {
                            r.filled -> "已填入打招呼草稿（自己点发送）"
                            r.pending -> "正在把问候草稿写进输入框（未发送）"
                            r.copied -> "草稿已复制到剪贴板（未发送）：${r.draft.take(14)}"
                            else -> "打招呼：${r.note}"
                        }
                    )
                }
            }
        }
    }

    // ---------------------------------------------------------------- 自己打字 / 说话
    //
    // 这两个入口解决的是同一个场景：**模型写的不对，但我自己心里有句话**。
    // 我们这个输入法没有键位，原来的唯一出路是切回系统键盘、打完再切回来 ——
    // 一来一回两次切换，比打字本身还累。

    /**
     * 「话题」页的一行：整宽、可点。
     *
     * 和小格不同 —— 这些是完整句子（十来个字），横排会被截成"平时刷手机都…"，
     * 用户看不出要发什么，所以一列一行，宁可少显示几条。
     */
    /**
     * 「早安」：给昨天聊过、今天还没说话的人挑一句填进去。
     *
     * 三条刻意设计：
     * 1. **只填不发** —— 和其余所有入口一致；
     * 2. 当前会话不在名单里时，只报"昨天聊过 N 人"，让人自己切过去（不猜他想发谁）；
     * 3. 文案按 peer 哈希 + 当天日期轮换，同一个人隔天收到的不一样，
     *    但同一天反复点不会换 —— 否则你点两次会看到两条不同的早安，反而不知道该发哪条。
     */
    private fun fillMorning() {
        val svc = com.autoreply.app.capture.CaptureService.instance
        if (svc == null) {
            setStatus("读屏服务没开，读不到会话")
            return
        }
        val root = svc.targetRoot()
        val pkg = root?.packageName?.toString().orEmpty()
        val profile = if (pkg.isEmpty()) null else com.autoreply.app.platform.Profiles.forPackage(pkg)
        val peer = if (root != null && profile != null) {
            com.autoreply.app.platform.NodeQuery.peerName(root, profile)
        } else {
            ""
        }

        val cal = java.util.Calendar.getInstance()
        val todayStart = (cal.clone() as java.util.Calendar).apply {
            set(java.util.Calendar.HOUR_OF_DAY, 0)
            set(java.util.Calendar.MINUTE, 0)
            set(java.util.Calendar.SECOND, 0)
            set(java.util.Calendar.MILLISECOND, 0)
        }
        val today = todayStart.timeInMillis
        val yesterday = today - 86_400_000L
        val list = com.autoreply.app.core.memory.SessionStore
            .morningPeers(this, yesterday, today, today)

        val mine = list.firstOrNull { it.peer == peer && (pkg.isEmpty() || it.pkg == pkg) }
        if (mine == null) {
            setStatus(
                when {
                    list.isEmpty() -> "没有需要早安的人：昨天没聊过，或今天已经说过话"
                    else -> "昨天聊过 ${list.size} 人还没说话 —— 切到对应会话再点"
                }
            )
            return
        }

        val cfg = com.autoreply.app.core.AppConfig(this)
        val lines = cfg.morningLines.split('\n').map { it.trim() }.filter { it.isNotEmpty() }
        val text = if (lines.isEmpty()) {
            "早上好"
        } else {
            val seed = Math.floorMod(peer.hashCode() + todayStart.get(java.util.Calendar.DAY_OF_YEAR), lines.size)
            lines[seed]
        }
        val ok = replaceAll(text)
        setStatus(if (ok) "早安已填入：$text（自己点发送）" else "先点一下输入框，再点这里")
    }

    private fun topicRow(text: String): View = TextView(this).apply {
        this.text = text
        textSize = 12f
        setTextColor(getColor(R.color.ink))
        setBackgroundResource(R.drawable.bg_input)
        setPadding(dp(12), dp(10), dp(12), dp(10))
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT,
        ).apply { bottomMargin = dp(6) }
        setOnClickListener { insertPhrase(text) }
    }

    /**
     * 「发语音」：收起键盘 → 在平台的「按住 说话」上按住 N 秒 → 松手由平台自己发送。
     *
     * 为什么必须先收键盘：那个按钮在最底部，键盘弹着的时候被完全挡住，
     * 手势会落在键盘上而不是按钮上。
     *
     * 为什么是固定 N 秒：面板一收起就看不到任何"停止"按钮了。
     * 6 秒 ≈ 一句 12~18 个字的话，够用又不至于让对方等太久。
     */
    private fun sendVoiceMessage() {
        val svc = com.autoreply.app.capture.CaptureService.instance
        if (svc == null) {
            setStatus("读屏服务没开，发不出语音")
            return
        }

        // 两个模式是**互斥**的：有键盘就没有「按住 说话」；切到语音模式，输入法又收起来了。
        // 所以不能要求用户"先切模式再点按钮"——那时候面板已经不在了。
        // 只能由我们替他切：点一下输入框左边的模式切换键。
        val already = svc.isVoiceMode()
        if (!already) {
            svc.prepareVoiceMode()
            setStatus("正在切到语音模式，切好就开始说…")
        } else {
            setStatus("键盘要收起：现在开始说，${VOICE_HOLD_MS / 1000} 秒后自动发")
        }

        // 切换有动画，等 800ms；已在语音模式就直接收键盘
        mainHandler.postDelayed({
            runCatching { requestHideSelf(0) }
            mainHandler.postDelayed({
                if (!svc.isVoiceMode()) {
                    android.widget.Toast.makeText(
                        this,
                        "没能切到语音模式 —— 这个平台的输入框可能是长按式，手动点一下左边的麦克风再试",
                        android.widget.Toast.LENGTH_LONG,
                    ).show()
                    return@postDelayed
                }
                val ok = svc.holdToTalk(VOICE_HOLD_MS)
                if (!ok) {
                    android.widget.Toast.makeText(
                        this,
                        "按住失败（可能被窗口挡住）—— 再点一次「发语音」",
                        android.widget.Toast.LENGTH_LONG,
                    ).show()
                }
            }, if (already) 400L else 250L)
        }, if (already) 0L else 800L)
    }

    /** 常用短语的小格子：和设置页输入框同一个底，长句自动截断，不撑破一行。 */
    private fun phraseChip(text: String, onClick: () -> Unit): TextView = TextView(this).apply {
        this.text = text
        textSize = 11f
        maxLines = 1
        ellipsize = android.text.TextUtils.TruncateAt.END
        setTextColor(getColor(R.color.ink))
        setBackgroundResource(R.drawable.bg_input)
        setPadding(dp(10), dp(7), dp(10), dp(7))
        setOnClickListener { onClick() }
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT,
            LinearLayout.LayoutParams.WRAP_CONTENT,
        ).apply { marginEnd = dp(8) }
    }

    /**
     * 把一条常用短语插进输入框。
     *
     * 语义是**替换**，不是追加：这句话就是对"模型写的那句"的否决，
     * 接着写会变成「模型那句 + 我这句」连在一起 —— 那是最糟的结果。
     * `commit()` 内部会先擦掉我们自己上一次写的草稿，正好符合这个语义。
     */
    private fun insertPhrase(text: String) {        val ok = replaceAll(text)
        setStatus(
            when {
                !ok -> "先点一下输入框，再点这句"
                lastFillBackedUp -> "已替换（原内容在剪贴板）：${text.take(10)}"
                else -> "已插入：${text.take(14)}"
            }
        )
        refreshDraftLine()
        mainHandler.postDelayed({ refreshDraftLine() }, 250L)
    }

    /**
     * 切到系统里**另一个**输入法（也就是用户自己的键盘）。
     *
     * 用 [InputMethodService.switchInputMethod]（API 28+）直接切，不再弹选择框；
     * 27 及以下没有这个 API，退回系统选择器 —— 多一步，总比没有强。
     *
     * 回来怎么办：系统键盘上有地球/切换键，点了就能回到我们这儿（我们已注册为可用的输入法）。
     */
    private fun switchToOtherKeyboard() {
        val imm = getSystemService(android.view.inputmethod.InputMethodManager::class.java)
        val other = imm?.enabledInputMethodList?.firstOrNull { it.packageName != packageName }
        if (other == null) {
            setStatus("系统里没有别的键盘 —— 先装一个，或去设置里启用")
            return
        }
        val label = runCatching { other.loadLabel(packageManager).toString() }
            .getOrDefault("系统键盘")
        if (android.os.Build.VERSION.SDK_INT >= 28) {
            runCatching { switchInputMethod(other.id) }
                .onFailure { imm.showInputMethodPicker() }
        } else {
            imm.showInputMethodPicker()
        }
        setStatus("已切到 $label —— 打完按地球图标切回来")
    }

    /** 只在用户点「说话」时创建；用系统语音识别，不发音频给任何第三方。 */
    private var recognizer: android.speech.SpeechRecognizer? = null

    /**
     * 「语音没响应」的看门狗。
     *
     * 真机症状（2026-12-02，小米）：状态停在「正在启动语音…」不动，
     * 既没有 onReadyForSpeech 也没有 onError —— 有些 ROM 上
     * `startListening` 会**静默失败**，回调一个都不来，界面就永远卡在那句话上。
     *
     * 用户能做的只有"再点一次"或"换键盘"，所以超时后要主动把状态改成能操作的话，
     * 而不是让它一直转。
     */
    private var voiceWatchdog: Runnable? = null

    private fun clearVoiceWatchdog() {
        voiceWatchdog?.let { mainHandler.removeCallbacks(it) }
        voiceWatchdog = null
    }

    /** 释放识别器。**每次调用都换新实例** —— 失败过的实例在部分 ROM 上会假死。 */
    private fun destroyRecognizer() {
        clearVoiceWatchdog()
        runCatching { recognizer?.destroy() }
        recognizer = null
    }

    private val voiceListener = object : android.speech.RecognitionListener {
        override fun onReadyForSpeech(params: android.os.Bundle?) {
            clearVoiceWatchdog()
            setStatus("听着… 说完自动填进输入框")
        }

        override fun onBeginningOfSpeech() {}

        override fun onRmsChanged(rmsdB: Float) {}

        override fun onBufferReceived(buffer: ByteArray?) {}

        override fun onEndOfSpeech() {
            setStatus("识别中…")
        }

        override fun onError(error: Int) {
            // 5 = 没听清，6 = 语音服务忙，7 = 超时，9 = 缺权限。
            // 都给同一句可操作的提示 —— 用户能做的只有"再说一次"或"换键盘"。
            clearVoiceWatchdog()
            android.util.Log.w("AutoReplyIme", "SpeechRecognizer onError=$error")
            // 用完就释放：失败过的实例在部分 ROM 上会假死，下次 startListening 不回调
            destroyRecognizer()
            setStatus(if (error == 6 || error == 7) "语音服务没响应（$error）—— 再点一次，或换键盘的语音"
            else "没听清（$error）—— 再说一次，或点「换键盘」自己打")
        }

        override fun onResults(results: android.os.Bundle?) {
            clearVoiceWatchdog()
            val text = results
                ?.getStringArrayList(android.speech.SpeechRecognizer.RESULTS_RECOGNITION)
                ?.firstOrNull()?.trim().orEmpty()
            if (text.isEmpty()) {
                setStatus("没听清，再说一次")
                return
            }
            // 用户说的这句就是要替换掉框里原有的内容（包括模型那句），
            // 所以走 replaceAll 而不是"接着写"。
            val ok = replaceAll(text)
            setStatus(if (ok) "已填入，自己点发送：${text.take(10)}" else "先点一下输入框，再说一次")
            refreshDraftLine()
            mainHandler.postDelayed({ refreshDraftLine() }, 250L)
        }

        override fun onPartialResults(partialResults: android.os.Bundle?) {}

        override fun onEvent(eventType: Int, params: android.os.Bundle?) {}
    }

    /**
     * 语音转文字，直接落进输入框。
     *
     * 为什么用 SpeechRecognizer 而不是系统那个识别界面（ACTION_RECOGNIZE_SPEECH）：
     * 后者会拉起一个 Activity，把焦点从聊天框抢走 —— 输入法这时候已经没有
     * InputConnection 了，识别完根本写不回去，只能挂起等用户再点一次。
     * SpeechRecognizer 是我们自己起、自己收，不切界面，说话期间焦点一直在。
     *
     * 代价：要 RECORD_AUDIO 权限。没授权就跳去 App 里要一次，回来再点。
     */
    private fun startVoiceInput() {
        val need = checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) !=
            android.content.pm.PackageManager.PERMISSION_GRANTED
        if (need) {
            setStatus("语音需要麦克风权限 —— 去 App 里点一下授权")
            runCatching {
                startActivity(
                    android.content.Intent(this, com.autoreply.app.ui.MainActivity::class.java)
                        .addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)
                        .putExtra("ask_mic", true)
                )
            }
            return
        }
        if (!android.speech.SpeechRecognizer.isRecognitionAvailable(this)) {
            // 常见原因（跟机型强相关）：国产 ROM 往往只有"键盘自带的语音"，
            // 而没有系统级的识别服务 —— 键盘那个是自己接的云端，帮不了我们。
            //
            // 原来只提示"点「换键盘」"，等于让用户自己再走一步；现在直接送过去，
            // 因为这条路除此之外没有别的出口。
            setStatus("没有系统语音，已切到你的键盘 —— 按键盘上的麦克风说")
            runCatching { switchToOtherKeyboard() }
            return
        }
        // 每次都换一个新实例。
        //
        // 之前是"复用上一次的 recognizer"，在小米上踩到过：上一次失败之后
        // 实例进入假死状态，之后再点 startListening 一个回调都不来，
        // 状态就永远停在「正在启动语音…」。
        destroyRecognizer()
        val r = runCatching {
            android.speech.SpeechRecognizer.createSpeechRecognizer(this).also {
                it.setRecognitionListener(voiceListener)
                recognizer = it
            }
        }.getOrNull()
        if (r == null) {
            setStatus("语音启动失败 —— 换键盘自己打吧")
            return
        }
        setStatus("正在启动语音…")
        // 6 秒还没有任何回调 → 判定为静默失败，主动给一条能操作的提示
        voiceWatchdog = Runnable {
            voiceWatchdog = null
            android.util.Log.w("AutoReplyIme", "SpeechRecognizer 6s 无回调")
            setStatus("语音没响应 —— 再点一次；还不行就用「换键盘」里的语音")
            runCatching { r.cancel() }
            destroyRecognizer()
        }.also { mainHandler.postDelayed(it, 6_000L) }
        runCatching {
            r.startListening(
                android.content.Intent(android.speech.RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                    putExtra(
                        android.speech.RecognizerIntent.EXTRA_LANGUAGE_MODEL,
                        android.speech.RecognizerIntent.LANGUAGE_MODEL_FREE_FORM,
                    )
                    putExtra(android.speech.RecognizerIntent.EXTRA_LANGUAGE, "zh-CN")
                    putExtra(android.speech.RecognizerIntent.EXTRA_MAX_RESULTS, 1)
                }
            )
        }.onFailure { setStatus("语音启动失败 —— 换键盘自己打吧") }
    }

    /**
     * 「用开场白」：写一条开场白进输入框。
     *
     * 开了「多发开场白」时写第一条，并把后两条放进队列 ——
     * 你发出第一条，CaptureService 检测到之后自动填第二条，依此类推。
     * 仍然是"一条一条来"，不会一次全灌进输入框。
     */
    private fun useGreetingHook() {
        val cfg = AppConfig(this)
        val timeWord = currentTimeWord(cfg)
        // 面板里拿不到昵称/原话，但 {时段} 可以直接填；带 {昵称}/{原话} 的条由 GreetingHooks.fill 返回 null 自动跳过
        val multi = if (cfg.greetingMulti) {
            cfg.greetingMultiLines.map { it.trim() }
                .filter { it.isNotEmpty() }
                .mapNotNull {
                    com.autoreply.app.core.llm.GreetingHooks.fill(it, "", "", timeWord)
                }
        } else {
            emptyList()
        }
        if (multi.isNotEmpty()) {
            val first = multi.first()
            commitGreeting(first)
            val rest = multi.drop(1)
            if (rest.isEmpty()) return
            com.autoreply.app.core.guard.DraftQueue.reset(
                rest, greetStart = 1, greetTotal = multi.size,
            )
            com.autoreply.app.capture.CaptureService.instance?.let { svc ->
                svc.armGreetingBaseline(first, greetTotal = multi.size)
                svc.scheduleNextSegment()
            }
            setStatus("已写入第 1 条，发出后自动填下一条（共 ${multi.size} 条）")
            refreshDraftLine()
            return
        }

        val lines = cfg.greetingLines.ifEmpty {
            com.autoreply.app.core.llm.GreetingHooks.DEFAULT
        }
        val pick = lines
            .mapNotNull { com.autoreply.app.core.llm.GreetingHooks.fill(it, "", "", timeWord) }
            .randomOrNull()
        if (pick == null) {
            setStatus(
                if (cfg.greetingMulti) {
                    "多发的几条都带昵称/原话槽位、或者在手机面板里是空的 —— 这条填不上"
                } else {
                    "开场白库里没有可用的纯文本条目"
                }
            )
            return
        }
        commitGreeting(pick)
    }

    /** 和 ReplyEngine 同一套时段词，供面板「用开场白」填 {时段} 槽位。 */
    private fun currentTimeWord(cfg: AppConfig): String {
        val forced = when (cfg.timeOfDay) {
            "morning" -> "上午"
            "afternoon" -> "下午"
            "evening" -> "晚上"
            "night" -> "深夜"
            else -> null
        }
        if (forced != null) return forced
        val hour = java.util.Calendar.getInstance().get(java.util.Calendar.HOUR_OF_DAY)
        return when (hour) {
            in 0..5 -> "凌晨"
            in 6..8 -> "早上"
            in 9..11 -> "上午"
            in 12..13 -> "中午"
            in 14..17 -> "下午"
            in 18..22 -> "晚上"
            else -> "深夜"
        }
    }

    /** 清掉我们自己的草稿再写入，避免和上一次的句子叠在一起。 */
    private fun commitGreeting(text: String) {
        // 整框替换：点「用开场白」就是要发这条，框里原有的内容留在前面会变成口头禅叠句
        if (!replaceAll(text)) {
            setStatus("输入框没绑上，先点一下输入框")
            return
        }
        setStatus("已写入：${text.take(12)}")
        refreshDraftLine()
        mainHandler.postDelayed({ refreshDraftLine() }, 250L)
    }

    /** 「复制草稿」：把框里现有的内容放进剪贴板（带回读校验）。 */
    private fun copyCurrentDraft() {
        val t = try {
            currentInputConnection?.getTextBeforeCursor(200, 0)?.toString().orEmpty()
        } catch (_: Exception) {
            ""
        }
        if (t.isEmpty()) {
            setStatus("框里是空的")
            return
        }
        setStatus(if (copyDraft(t)) "已复制：${t.take(12)}" else "剪贴板没写进去")
    }

    private fun pasteFromClipboard() {
        val ic = currentInputConnection ?: return
        val cm = getSystemService(android.content.ClipboardManager::class.java) ?: return
        val text = cm.primaryClip
            ?.takeIf { it.itemCount > 0 }
            ?.getItemAt(0)
            ?.text
            ?.toString()
            .orEmpty()
        if (text.isEmpty()) {
            setStatus("剪贴板是空的")
            return
        }
        clearOwnDraft(ic)
        ic.commitText(text, 1)
        com.autoreply.app.core.guard.EchoGuard.remember(text)
        lastCommitted = text
        setStatus("已粘贴：${text.take(12)}")
        refreshDraftLine()
    }

    private fun backspace() {
        val ic = currentInputConnection ?: return
        cancelTyping()
        val selected = try {
            ic.getSelectedText(0)
        } catch (_: Exception) {
            null
        }
        if (!selected.isNullOrEmpty()) {
            ic.commitText("", 1)
        } else {
            ic.deleteSurroundingText(1, 0)
        }
        refreshDraftLine()
    }

    /** 「清空」：全清。这是用户明确点的，不区分"是不是我们写的"。 */
    private fun clearAll() {
        val ic = currentInputConnection ?: return
        cancelTyping()
        ic.deleteSurroundingText(200, 200)
        lastCommitted = null
        setStatus("已清空")
        refreshDraftLine()
    }

    /** 手动切到另一个平台（同城 ↔ 心遇）。一次点一下，不做自动轮转。 */
    private fun switchPlatform() {
        val svc = com.autoreply.app.capture.CaptureService.instance
        if (svc == null) {
            setStatus("读屏服务没开，切不了")
            return
        }
        setStatus(svc.switchToNextPlatform())
    }

    /**
     * 面板「回列表 / 下一位」：调 [com.autoreply.app.platform.ListHopper] 在后台线程跑一次。
     *
     * 只由人点 —— 和「生成」一样是手动动作，不接进自动触发 / 演示 / 连点，
     * 所以不会出现"程序自己在会话间跳"的形态。
     */
    private fun hopList(advance: Boolean) {
        val svc = com.autoreply.app.capture.CaptureService.instance
        if (svc == null) {
            setStatus("读屏服务没开，切不了")
            return
        }
        setStatus(if (advance) "回列表找下一位…" else "回消息列表…")
        Thread {
            val msg = try {
                com.autoreply.app.platform.ListHopper.hop(svc, advance)
            } catch (e: Throwable) {
                "切换出错：${e.message?.take(20) ?: e.javaClass.simpleName}"
            }
            mainHandler.post {
                setStatus(msg.take(28))
                refreshDraftLine()
            }
        }.start()
    }

    /**
     * 面板「私聊打招呼」：在对方主页点 App 自己的「私聊」进聊天页，再自动填一句打招呼草稿。
     *
     * 只由人点一次（不接自动触发 / 演示 / 连点）；进了聊天页才调 [generate]（greetOnly），
     * 只填不发、GreetedStore 去重；广场推荐流节点不可读，所以挑人这步不自动化。
     */
    private fun profileChatGreet() {
        val svc = com.autoreply.app.capture.CaptureService.instance
        if (svc == null) {
            setStatus("读屏服务没开，进不了私聊")
            return
        }
        val profile = com.autoreply.app.platform.Profiles.forPackage(boundPkg)
        if (profile == null || profile.profileChat.isEmpty()) {
            setStatus("这个平台没配主页私聊入口")
            return
        }
        setStatus("找主页「私聊」…")
        Thread {
            val r = try {
                com.autoreply.app.platform.ProfileChat.open(svc, profile)
            } catch (e: Throwable) {
                "进私聊出错：${e.message?.take(20) ?: e.javaClass.simpleName}"
            }
            mainHandler.post {
                if (r.startsWith("已进")) {
                    // 进聊天页了：接着走「打招呼」——只填草稿、不发送、本地已招呼去重。
                    generate(clearFirst = true, greetOnly = true)
                } else {
                    setStatus(r.take(28))
                    refreshDraftLine()
                }
            }
        }.start()
    }

    /** 主页浮签（主页没有输入框、面板打不开）入口：进聊天页后只填一句打招呼草稿。 */
    fun greetFromBubble() {
        generate(clearFirst = true, greetOnly = true, toast = true)
    }

    private fun toastMsg(msg: String) {
        runCatching {
            android.widget.Toast.makeText(this, msg.take(60), android.widget.Toast.LENGTH_SHORT).show()
        }
    }

    private fun openApp() {
        runCatching {
            startActivity(
                android.content.Intent().apply {
                    setClassName(packageName, "com.autoreply.app.ui.MainActivity")
                    addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)
                }
            )
        }.onFailure { setStatus("打不开主界面") }
    }


    /**
     * 让用户换一个键盘。
     *
     * **不能只用 `switchToNextInputMethod`**：它依赖"系统里确实还存在下一个已启用的
     * 输入法"，条件不成立时返回 false 且什么也不做 —— 表现就是"点了没反应"。
     *
     * 所以先试切换，失败就弹系统的输入法选择器。选择器是系统 UI，
     * 只要系统里启用了两个以上输入法就一定列得出来，比"切下一个"可靠得多。
     */
    private fun pickAnotherKeyboard() {
        val switched = try {
            switchToNextInputMethod(false)
        } catch (_: Exception) {
            false
        }
        if (switched) return

        try {
            val imm = getSystemService(android.content.Context.INPUT_METHOD_SERVICE)
                as android.view.inputmethod.InputMethodManager
            imm.showInputMethodPicker()
        } catch (_: Exception) {
            // 连选择器都弹不出来（极少数 ROM），至少给用户一句解释
            statusView?.text = "这台机器不允许程序切换输入法，请去系统设置里改"
        }
    }

    /**
     * 输入框获得焦点时系统会调这里。
     *
     * **这是最关键的时机**：用户点一下输入框 → 系统绑定输入法 → 这里被调用 →
     * 我们把挂起的草稿写进去。整个过程不需要任何点击注入。
     */
    override fun onStartInput(attribute: EditorInfo?, restarting: Boolean) {
        super.onStartInput(attribute, restarting)
        rememberEditorAction(attribute)
        // 延时 350ms 再写，不是立刻写。
        // 有些 App 在输入框获得焦点的同一帧里会先清空内容（`setText("")`），
        // 立刻 commit 进去的内容会被那次清空吞掉 —— 表现就是
        // 界面提示"已写入"，但输入框里空的，偶尔发生、很难复现。
        mainHandler.postDelayed({ flushPending() }, 350L)
    }

    override fun onStartInputView(info: EditorInfo?, restarting: Boolean) {
        super.onStartInputView(info, restarting)
        // 先记下"现在连的是哪个 App 的输入框"，commit 前要拿它做校验
        boundPkg = info?.packageName?.toString().orEmpty()
        rememberEditorAction(info)
        // 设置里改过常用短语或插件页改过开关 → 重建面板，否则要等输入法被系统重启才看得到
        val sig = panelSig()
        if (sig != phraseSig) {
            phraseSig = sig
            runCatching { setInputView(buildPanel()) }
        }
        flushPending()
    }

    override fun onFinishInputView(finishingInput: Boolean) {
        super.onFinishInputView(finishingInput)
        // 收键盘就当断开了：下一次绑定之前不该再往里写字
        if (finishingInput) {
            cancelTyping()
            boundPkg = ""
        }
    }

    /** 当前绑定的包名（可能是空串 = 未知）。给 TextWriter 判断"是不是写错地方了"。 */
    fun boundPackage(): String = boundPkg

    /**
     * 当前输入框自己声明的"回车键"是什么（`imeOptions` 的 action 位）。
     *
     * 记它是为了少一条瞎猜：聊天 App 十有八九把回车键声明成 actionSend，
     * 那时候"发送"是**编辑器动作**，不经过屏幕坐标、也不经过按钮的触摸逻辑。
     * 演示点不动那个自绘发送键时（同城 2026-12-06），这是唯一还没试过的通道。
     *
     * 别的动作一律不自己触发：多行输入框的默认回车是插入换行，
     * 我们替它按一下只会把草稿改坏。
     */
    private var editorAction: Int = EditorInfo.IME_ACTION_NONE

    /**
     * 输入框是不是多行（`TYPE_TEXT_FLAG_MULTI_LINE`）。
     *
     * 多行输入框的回车**是换行**，替他按一下就把草稿改坏了 ——
     * 所以 [canSendViaEditorAction] 里它是第一道闸，比"声明了哪个动作"优先。
     */
    private var inputMultiline: Boolean = false

    private fun rememberEditorAction(info: EditorInfo?) {
        // info 可能为空（有的 App 不给）。那时候**复位**，不保留上一个输入框的设置——
        // 否则会把上个 App 的"多行"或"GO"带到这个 App 上，判据就成了一句话两套来源。
        if (info == null) {
            editorAction = EditorInfo.IME_ACTION_NONE
            inputMultiline = false
            return
        }
        editorAction = info.imeOptions and EditorInfo.IME_MASK_ACTION
        inputMultiline =
            (info.inputType and android.text.InputType.TYPE_TEXT_FLAG_MULTI_LINE) != 0
    }

    /**
     * 这个输入框能不能用"编辑器动作"发送。
     *
     * 判据是**它自己声明的动作**，不是我挑一个塞进去：SEND / GO / DONE 三种在聊天 App 里
     * 都是"发送"（很多平台声明 GO 或 DONE，只认 SEND 等于把一半平台挡在外面——
     * 2026-12-13 720 那台就是这么停下的：「输入框也没声明『发送』动作」）。
     * SEARCH / NEXT / PREVIOUS 一律不碰：那些在聊天框里不表示发送。
     * 多行输入框一个都不碰（见 [inputMultiline]）。
     */
    fun canSendViaEditorAction(): Boolean {
        if (inputMultiline) return false
        return editorAction == EditorInfo.IME_ACTION_SEND ||
            editorAction == EditorInfo.IME_ACTION_GO ||
            editorAction == EditorInfo.IME_ACTION_DONE
    }

    /**
     * 替用户按一下"键盘上的发送"。
     *
     * 只有 [canSendViaEditorAction] 为真时才有效；否则直接返回 false。
     * **把输入框自己声明的那个 action 原样发回去**（不是硬写 SEND）——
     * 这才是"按了键盘上那个键"，平台认的也是它。
     *
     * 这一条之所以重要：它不经过屏幕坐标、也不经过按钮的触摸逻辑。
     * 发送键点不动（自绘、被键盘盖住、或者平台只认编辑器动作）时，这是唯一还剩的通道。
     */
    fun performSendAction(): Boolean {
        if (!canSendViaEditorAction()) return false
        val ic = currentInputConnection ?: return false
        val act = editorAction
        return runCatching { ic.performEditorAction(act) }.getOrDefault(false)
    }

    /**
     * 输入法面板占着屏幕哪一块（屏幕坐标，y 轴；没测到就是 -1）。
     *
     * **为什么留这一个数**：演示点发送走的是 `dispatchGesture` 的屏幕坐标，
     * 而输入法自己**也是一个窗口** —— 落点只要落在键盘上，触摸先到输入法，
     * App 一个字节都收不到，而 `dispatchGesture` 照样返回 true。
     * 症状正是这一年最难查的那种：手势派发成功、日志全绿、平台没反应。
     * 有了它，点之前可以先问一句"我这一下会不会打在自己身上"，
     * 而不是空点三次再停（2026-12-13 720 那台：能填字、点三次都不上屏）。
     */
    @Volatile
    private var imePanelTop: Int = -1

    @Volatile
    private var imePanelBottom: Int = -1

    /** 面板顶边在屏幕上的 y；没测到（键盘没显示/量不出来）返回 -1。 */
    fun panelTopY(): Int = imePanelTop

    /** 面板底边在屏幕上的 y；没测到返回 -1。 */
    fun panelBottomY(): Int = imePanelBottom

    /**
     * 把面板收起来。**只给「点发送」用**。
     *
     * 有的平台输入行贴在屏幕下半（同城/欢友在 2280 高的机器上是 y≈1750），
     * 而我们的面板顶在 980 —— 整行连发送键被盖住。坐标点击先落在我们窗口上，
     * 平台一个字节都收不到，`dispatchGesture` 却照样返回成功。
     *
     * **收起 ≠ 失焦**：commit 过的文字属于 App 的输入框，不会跟着消失；
     * 面板没了，那一格重新露出来，坐标才点得到。
     *
     * 返回 false = 面板本来就不在（或收不起来），调用方别指望它。
     */
    fun hidePanel(): Boolean {
        if (imePanelTop <= 0) return false
        return runCatching { requestHideSelf(0) }.isSuccess
    }

    override fun onWindowShown() {
        super.onWindowShown()
        imePanelTop = -1
        imePanelBottom = -1
        // 刚 show 的那一帧还没 layout，位置全是 0 —— 等一拍再量。
        mainHandler.postDelayed({ measurePanel() }, 150L)
    }

    override fun onWindowHidden() {
        super.onWindowHidden()
        // 键盘收起来了，这个 y 已经没有意义：留着会让下一次判断拿旧位置当证据。
        imePanelTop = -1
        imePanelBottom = -1
    }

    /**
     * 量一次面板在屏幕上的位置。
     *
     * 取的是输入法窗口的 decorView（包含输入视图的那一层），不是我们自己的
     * `root` —— root 的高度可能只占半个键盘（折叠态/候选栏），
     * 而"会被键盘吃掉"的范围是**整个输入法窗口**。
     */
    private fun measurePanel() {
        val v = runCatching { window?.window?.decorView }.getOrNull() ?: return
        if (!v.isShown || v.height <= 0) return
        val loc = IntArray(2)
        runCatching { v.getLocationOnScreen(loc) }.getOrNull() ?: return
        if (loc[1] <= 0) return
        imePanelTop = loc[1]
        imePanelBottom = loc[1] + v.height
    }

    private fun matchesEditor(ic: android.view.inputmethod.InputConnection, expected: String): Boolean =
        runCatching {
            val value = ic.getExtractedText(android.view.inputmethod.ExtractedTextRequest(), 0)
                ?: return@runCatching false
            DraftWriteGuard.matches(value.text, value.startOffset, value.partialStartOffset,
                value.selectionStart, value.selectionEnd, expected)
        }.getOrDefault(false)

    private fun rejectDraftWrite(): Boolean {
        pendingText = null
        pendingPkg = ""
        cancelTyping()
        statusView?.text = "草稿受保护或输入状态无法确认，已停止写入"
        return false
    }

    private fun flushPending() {
        val pending = pendingText ?: return

        // 过期就丢弃。这一行修的是一个真实事故：
        // 会话 A 里排了一份草稿但输入框没绑上；用户切到会话 B 点输入框，
        // B 的 onStartInput 一触发就把 A 的话写了进去 ——
        // 看起来像"粘贴到了另一个会话"，实际上是残留的 pending。
        if (System.currentTimeMillis() - pendingAt > PENDING_TTL_MS) {
            pendingText = null
            pendingPkg = ""
            statusView?.text = "草稿已过期（换过会话），丢弃"
            return
        }

        // 挂在 A 的草稿，不能因为 B 的输入框抢到焦点就写进 B。
        // 只有当两边都知道包名、而且对不上时才等 —— 未知时保持旧行为（照写）。
        val want = pendingPkg
        if (want.isNotEmpty() && boundPkg.isNotEmpty() && want != boundPkg) return

        if (want.isNotEmpty() && currentInputEditorInfo?.packageName != want) return
        val ic = currentInputConnection ?: return
        val wrotePkg = boundPkg.ifEmpty { pendingPkg }
        // 同一句已经正在分段上屏：不再清掉进度重打一遍（会多写一遍）。
        if (typingActive && typingFull == pending &&
            (typingPkg.isEmpty() || wrotePkg.isEmpty() || typingPkg == wrotePkg)
        ) {
            pendingText = null
            pendingPkg = ""
            return
        }
        // 重新绑定不能继承旧输入框的草稿所有权。只允许确认空框。
        if (!matchesEditor(ic, "")) {
            rejectDraftWrite()
            return
        }
        cancelTyping()
        pendingText = null
        pendingPkg = ""
        if (useTypedCommit(pending)) {
            startTyping(ic, pending, wrotePkg)
        } else {
            ic.commitText(pending, 1)
            lastCommitted = pending
            noteFallbackSelfWrite(pending, wrotePkg)
            statusView?.text = "已写入：${pending.take(16)}"
            verifyWritten(pending)
        }
    }

    /**
     * 写完 250ms 回读一次，确认内容真的留在输入框里。
     *
     * `commitText` 不抛异常只代表"调用成功"，不代表内容留住了 ——
     * 有些 App 在焦点建立的那一帧会清空输入框，我们写进去的就被吞掉。
     * 界面显示"已写入"但框里空的，就是这么来的。
     *
     * 回读用 `getTextBeforeCursor`：输入法这条通道**能读到自己写的内容**，
     * 这是它比无障碍强的地方（那边输入框压根不在无障碍树里）。
     *
     * 确认被清空时把草稿放进剪贴板 —— 至少用户手里有一份能粘。
     */
    private fun verifyWritten(text: String) {
        mainHandler.postDelayed({ readBackWritten(text, round = 0) }, 250L)
    }

    /**
     * 回读一次；空了**再等一轮**才判"被清空"。
     *
     * 为什么要两轮：有的平台提交后先清空、隔几百毫秒才把同一句重新贴回来
     * （或者回读要等它刷过一帧）。250ms 就判死，会把"其实已经写进去了"当成
     * "被清空" —— 之后整条链路（重放 → 等粘贴 → 跳过）都按空框走，界面上
     * 明明有一整句，程序却在等一个人来粘。2026-12-10 第二台设备上用户看到的
     * 「可以正常填入消息，但是无法发送」就是这条假警报带出来的。
     */
    private fun readBackWritten(text: String, round: Int) {
        val ic = currentInputConnection ?: return
        val before = try {
            ic.getTextBeforeCursor(text.length + 4, 0)?.toString()
        } catch (_: Exception) {
            null
        }
        when {
            // null = 这个输入框不支持回读，没法验证。不报错，只说明情况
            before == null -> statusView?.text = "已写入（无法回读验证）"
            before.isEmpty() && round < 1 -> {
                statusView?.text = "回读是空的，再等一轮确认"
                mainHandler.postDelayed({ readBackWritten(text, round + 1) }, 600L)
            }
            before.isEmpty() -> {
                // 交叉验证：输入法连接读回空，不代表框里真被清空。Soul 这类自绘输入框
                // 在无障碍树里看得到框内文字 —— 只要树里有字（整句或半句），就不能判
                // 成「被清空」去触发重放（重放+删不干净会变成一模一样的两遍）。
                val box = boxTextNow()
                if (!box.isNullOrEmpty()) {
                    statusView?.text = "已写入 ${text.take(12)}（回读通道未同步，树里有字）"
                    return
                }
                // 框里已经没了：我们记的那份也失效了，
                // 不清掉的话下次会拿它去比对、白删
                lastCommitted = null
                val ok = copyDraft(text)
                // 必须带上草稿开头：用户唯一能判断"这是不是刚写的那条"的依据。
                // 原来只说"草稿已放剪贴板"，粘出来是旧话术时完全没法分辨
                // 是没写进剪贴板、还是自己在历史里点错了。
                statusView?.text = if (ok) {
                    "被 App 清空了 · 剪贴板：${text.take(12)}"
                } else {
                    "被 App 清空了 · 剪贴板没写进去（被别的 App 占用？）"
                }
                // **光把草稿放剪贴板不够，必须把"没留住"这件事告诉服务。**
                //
                // 不通知的话，服务以为写进去了：演示照样去点发送（点的是空框），
                // 等 5~6 秒发现没上屏，再跳过这个会话、重新生成一条新话术 ——
                // 2026-12-07 真机用户看到的就是「卡住，最后重复生成了一次」。
                // 通知之后服务会撤回已排的发送，并把**同一句**原样重写。
                com.autoreply.app.capture.CaptureService.instance?.onImeDraftCleared(text)
            }
            else -> statusView?.text = "已写入 ${text.take(12)}"
        }
    }

    /**
     * 剪贴板里现在是什么（读不到返回 null）。
     *
     * 只给演示用：读不到输入框内容的平台（同城这类）上，用户"长按粘贴"进去的那句
     * 是没法从无障碍树里读出来的。剪贴板里还留着它 —— 而**默认输入法**是
     * 系统允许读剪贴板的少数角色之一，所以这条证据只在输入法这条路上拿得到。
     *
     * 拿它做什么：证明框里那句子**就是我们写的那句**（用户亲手粘的），
     * 这样才敢按输入行的形状点发送 —— 而不是替用户发一句他自己打了一半的话。
     */
    fun clipboardDraft(): String? = try {
        val cm = getSystemService(android.content.ClipboardManager::class.java)
        cm?.primaryClip
            ?.takeIf { it.itemCount > 0 }
            ?.getItemAt(0)
            ?.text
            ?.toString()
            ?.takeIf { it.isNotEmpty() }
    } catch (_: Exception) {
        null
    }

    /**
     * 写剪贴板并**回读校验**。
     *
     * 原来这里直接 `setPrimaryClip` 就当成功了。但失败是不抛异常的：
     * Android 10+ 限制后台应用写剪贴板；部分 ROM 的剪贴板历史满（150 条）后也会拒收。
     * 结果就是界面写着"草稿已放剪贴板"，用户长按粘出来的却是上一条旧话术 ——
     * 看起来像"改了设置不生效"，实际是这条草稿压根没进去。
     */
    private fun copyDraft(text: String): Boolean {
        val cm = getSystemService(android.content.ClipboardManager::class.java) ?: return false
        return try {
            cm.setPrimaryClip(android.content.ClipData.newPlainText("AutoReply", text))
            val back = cm.primaryClip
                ?.takeIf { it.itemCount > 0 }
                ?.getItemAt(0)
                ?.text
                ?.toString()
            val ok = back == text
            if (ok) AppConfig(this).lastClipboardDraft = text
            ok
        } catch (_: Exception) {
            false
        }
    }

    /**
     * 直接写入。返回是否成功。
     *
     * 如果当前没有绑定输入框（`currentInputConnection` 为空），
     * 就只把文本挂起，等 `onStartInput` 时再写 —— 也就是等用户点输入框。
     */
    /**
     * @param replaceFirst 断句续写时不跳过同文，但只能替换完整的自有草稿。
     *
     * 断句的第二段必须用它：`commitText` 是**在光标处插入**，不覆盖。
     * 上一次那段如果还留在输入框里（App 没清、或者清了但没刷新），
     * 直接 commit 就会变成「上一段 + 这一段」连在一起 ——
     * 真机现象：输入框里出现「突然有点想认识你。在吗？」，但上面已经发过一条了。
     */
    fun commit(text: String, replaceFirst: Boolean = false, expectedPkg: String? = null): Boolean {
        val ic = currentInputConnection
        // 绑定校验：只往"该写的那个 App"里写。
        // 绑在别处时**挂起而不是硬写** —— 写进去等于污染另一个输入框，
        // 而且目标框仍是旧内容，日志却报成功，这是最难自查的一类错。
        if (!expectedPkg.isNullOrEmpty() && boundPkg.isNotEmpty() && boundPkg != expectedPkg) {
            pendingText = text
            pendingPkg = expectedPkg
            pendingAt = System.currentTimeMillis()
            return false
        }
        if (ic == null) {
            pendingText = text
            pendingPkg = expectedPkg.orEmpty()
            pendingAt = System.currentTimeMillis()
            return false
        }
        val wrotePkg = boundPkg.ifEmpty { expectedPkg.orEmpty() }
        // 同一句正在分段输入：跳过第二次（清掉重打只会让同一句出现两遍/从头再打）。
        if (typingActive && typingFull == text &&
            (typingPkg.isEmpty() || wrotePkg.isEmpty() || typingPkg == wrotePkg)
        ) {
            statusView?.text = "这句正在输入，不重复写"
            return true
        }
        // 同一句已经完整在我们这边写完、而且框里确实还在：重复触发不再覆盖重写
        //（Soul 这类自绘输入框 InputConnection 回读不到内容，删不掉旧句 → 会叠成两遍）。
        if (!replaceFirst && lastCommitted == text && ownDraftStillThere(ic, text)) {
            statusView?.text = "已写入：${text.take(12)}"
            return true
        }
        // 普通写入和下一段都不能把“保留手输”误作“允许在其后追加”。
        val own = if (typingActive) typingTyped else lastCommitted.orEmpty()
        if (matchesEditor(ic, "")) {
            cancelTyping()
        } else {
            if (own.isEmpty() || !matchesEditor(ic, own)) return rejectDraftWrite()
            clearOwnDraft(ic)
            if (!matchesEditor(ic, "")) return rejectDraftWrite()
        }
        pendingText = null
        pendingPkg = ""
        if (useTypedCommit(text)) {
            startTyping(ic, text, wrotePkg)
        } else {
            ic.commitText(text, 1)
            lastCommitted = text
            noteFallbackSelfWrite(text, wrotePkg)
            verifyWritten(text)
        }
        return true
    }

    /**
     * 整框替换：不管框里原来是什么，都换成 [text]。
     *
     * 什么时候用：**用户亲手点的动作** —— 点常用短语、点「用开场白」、说一句。
     * 那一刻"我要发的是这句"是明确的，旧内容要是留在前面，就变成
     * 「11先聊两句吧，我这边不急」（真机截图确认过）。
     *
     * 什么时候**不能**用：自动填入 / 自动触发。那条路上框里可能是用户自己
     * 打了一半的话（或者平台预填的招呼），替他清掉是不可接受的 ——
     * 自动那条路仍然只走 [clearOwnDraft]。
     *
     * 覆盖前把原内容放进剪贴板：误点一下至少还能粘回来。
     */
    fun replaceAll(text: String): Boolean {
        // 上屏即记：之后在消息列表里看到这句，一律当我方（防"回自己"）
        com.autoreply.app.core.guard.EchoGuard.remember(text)
        val ic = currentInputConnection ?: run {
            pendingText = text
            pendingPkg = ""
            pendingAt = System.currentTimeMillis()
            return false
        }
        // 同一句正在分段上屏：不再取消重打（会重复一遍）。
        if (typingActive && typingFull == text &&
            (typingPkg.isEmpty() || boundPkg.isEmpty() || typingPkg == boundPkg)
        ) {
            statusView?.text = "这句正在输入，不重复写"
            return true
        }
        // 同一句已经写完且框里还在：重复点同一格不再清空重写（避免读不回来的框叠成两遍）。
        if (lastCommitted == text && ownDraftStillThere(ic, text)) {
            statusView?.text = "已写入：${text.take(12)}"
            return true
        }
        val before = try {
            ic.getTextBeforeCursor(2000, 0)?.toString().orEmpty()
        } catch (_: Exception) {
            ""
        }
        val after = try {
            ic.getTextAfterCursor(2000, 0)?.toString().orEmpty()
        } catch (_: Exception) {
            ""
        }
        var total = before.length + after.length
        var backupText = before + after
        // InputConnection 读不到框内文字（Soul 自绘输入框）：用无障碍树读到的框内文字兜底，
        // 否则 total=0 不删旧句，新句按段接在后面就是「一模一样的两遍」。
        var viaBox = false
        if (total == 0) {
            val box = boxTextNow()
            if (!box.isNullOrEmpty()) {
                total = box.length
                backupText = box
                viaBox = true
            }
        }
        // 正在模拟打字的半句先停掉：否则旧的定时器会在我们提交完整新句后
        // 继续把旧句的后半段插进来，变成两句粘一起。
        cancelTyping()
        // 原来的内容不是我们写的那段 → 先备份再覆盖（是我们自己的草稿就不用备份）
        val ours = lastCommitted?.let { backupText.endsWith(it) } == true
        lastFillBackedUp = total > 0 && !ours && copyDraft(backupText)
        if (total > 0) {
            if (viaBox) {
                // 不知道光标在哪：前后各删 total 个字符足以清完整框。
                runCatching { ic.deleteSurroundingText(total, total) }
            } else {
                runCatching { ic.setSelection(0, total) }
                    .onFailure { ic.deleteSurroundingText(before.length, after.length) }
            }
        }
        val wrotePkg = boundPkg
        pendingText = null
        pendingPkg = ""
        if (useTypedCommit(text)) {
            startTyping(ic, text, wrotePkg)
        } else {
            ic.commitText(text, 1)
            lastCommitted = text
            noteFallbackSelfWrite(text, wrotePkg)
            verifyWritten(text)
        }
        return true
    }

    /**
     * 读降级平台（他趣/觅友）我方写入自记账：
     * 面板点「用开场白」、点常用短语或语音上屏时，顺手记进读降级会话桶，
     * 避免下一轮模型不知道自己刚才通过简输入发了什么。
     */
    private fun noteFallbackSelfWrite(text: String, targetPkg: String) {
        val pkg = targetPkg.ifEmpty { boundPkg }
        if (pkg.isEmpty()) return
        val profile = com.autoreply.app.platform.Profiles.forPackage(pkg) ?: return
        if (!profile.readFallback && profile.message.isNotEmpty()) return
        val now = System.currentTimeMillis()
        val key = com.autoreply.app.core.llm.ConversationMemory.lastFallbackKey(pkg, now)
        com.autoreply.app.core.llm.ConversationMemory.recordFallbackSelf(key, text, now)
    }

    /**
     * 擦掉**上一次我们自己写的那段**，如果它还在框里。
     *
     * 判定刻意克制：光标前的内容必须以 [lastCommitted] 结尾才删。
     * 用户点了发送（App 把输入框清空）、或者他自己接着打了字，都不满足这个条件 ——
     * 那时候一个字都不会动。设计上的底线是"绝不覆盖用户自己打的字"，
     * 这条规则同时满足了它和"连点不要叠加"。
     */
    private fun clearOwnDraft(ic: android.view.inputmethod.InputConnection) {
        // 正在模拟打字时，"我们写的"只有已经打出来的那半句，不是 lastCommitted 的整句。
        // 按整句去找尾缀一定匹配不上，结果就是旧半句留在框里、新的一句接在后面。
        val inFlight = typingActive
        val mine = if (inFlight && typingTyped.isNotEmpty()) typingTyped else lastCommitted
        val last = mine?.takeIf { it.isNotEmpty() }
        if (last == null) {
            if (inFlight) cancelTyping()
            return
        }
        val before = try {
            ic.getTextBeforeCursor(last.length + 8, 0)?.toString()
        } catch (_: Exception) {
            null
        }
        if (!before.isNullOrEmpty()) {
            if (before.endsWith(last)) ic.deleteSurroundingText(last.length, 0)
        } else {
            // 输入法连接读不到内容（Soul 自绘输入框）：用无障碍树读框内文字兜底。
            // 只删「我们写的那段」尾巴；用户后打的字会让 endsWith 不成立，一个字都不动。
            val box = boxTextNow()
            if (!box.isNullOrEmpty() && box.endsWith(last)) {
                runCatching { ic.deleteSurroundingText(last.length, 0) }
            }
        }
        if (inFlight) cancelTyping()
    }

    /**
     * 输入框里现在的文字（走无障碍树；给 InputConnection 读不回来的自绘框兜底）。
     * null = 读不到（平台摘了树 / 不在前台）；空串 = 确认空框（占位文案算空）。
     */
    private fun boxTextNow(): String? {
        val svc = com.autoreply.app.capture.CaptureService.instance ?: return null
        val root = svc.targetRoot() ?: return null
        val pkg = root.packageName?.toString() ?: return null
        val profile = com.autoreply.app.platform.Profiles.forPackage(pkg) ?: return null
        return try {
            com.autoreply.app.platform.NodeQuery.inputText(root, profile)
        } catch (_: Exception) {
            null
        }
    }

    /** 我们刚写的那句/半句还在不在框里（先问 InputConnection，读不到再问无障碍树）。 */
    private fun ownDraftStillThere(ic: android.view.inputmethod.InputConnection, mine: String): Boolean {
        if (mine.isEmpty()) return false
        val before = try {
            ic.getTextBeforeCursor(mine.length + 8, 0)?.toString()
        } catch (_: Exception) {
            null
        }
        if (!before.isNullOrEmpty()) return before.endsWith(mine)
        val box = boxTextNow()
        return !box.isNullOrEmpty() && box.endsWith(mine)
    }

    // ------------------------------------------------------------ 模拟打字（分段上屏）

    /** 这次写入要不要分段模拟打字：开关开着、而且是超过一个字的句子。 */
    private fun useTypedCommit(text: String): Boolean {
        if (text.length <= 1) return false
        return AppConfig(this).feature(com.autoreply.app.core.Feature.TYPING_SIM)
    }

    /** 停掉正在进行的模拟打字（不发任何字，只清定时器与状态）。 */
    private fun cancelTyping() {
        typingRunnable?.let { mainHandler.removeCallbacks(it) }
        typingRunnable = null
        typingActive = false
        typingPkg = ""
        typingFull = ""
        typingTyped = ""
        typingChunks = emptyList()
        typingChunkIndex = 0
    }

    /**
     * 把一句话切成 1~3 个字的小段，模仿真实连打时的分段节奏。
     *
     * 标点跟着前一块走、且在这一块结束（后面会有更长的停顿）；
     * 按 code point 切，不会把 emoji 的代理对劈成两半。
     */
    private fun buildTypingChunks(text: String): List<String> {
        val out = ArrayList<String>()
        var i = 0
        while (i < text.length) {
            val want = 1 + kotlin.random.Random.nextInt(3)
            val sb = StringBuilder()
            var n = 0
            while (i < text.length && n < want) {
                val cp = text.codePointAt(i)
                val s = String(Character.toChars(cp))
                sb.append(s)
                i += Character.charCount(cp)
                n++
                if (s[0] in "，。！？…,.!?;；:：\n") break
            }
            if (sb.isNotEmpty()) out.add(sb.toString())
        }
        return out
    }

    /** 两小段之间停多久：普通 90~260ms，标点后多停一拍。 */
    private fun typingGapMs(chunk: String): Long {
        val base = 90L + kotlin.random.Random.nextLong(170L)
        return when (chunk.lastOrNull()) {
            '，', ',', '、', '；', ';', '：', ':' -> base + 120L + kotlin.random.Random.nextLong(160L)
            '。', '！', '？', '…', '!', '?', '.', '\n' -> base + 160L + kotlin.random.Random.nextLong(220L)
            else -> base
        }
    }

    /** 开始分段上屏；调用前必须已清掉旧草稿并拿到可用的连接。 */
    private fun startTyping(ic: android.view.inputmethod.InputConnection, text: String, wrotePkg: String) {
        // 同一句已经在分段输入：重复触发不再重启一轮（会多写一遍/从头再打）。
        if (typingActive && typingFull == text &&
            (typingPkg.isEmpty() || wrotePkg.isEmpty() || typingPkg == wrotePkg)
        ) return
        cancelTyping()
        val chunks = buildTypingChunks(text)
        if (chunks.size <= 1) {
            ic.commitText(text, 1)
            lastCommitted = text
            noteFallbackSelfWrite(text, wrotePkg)
            verifyWritten(text)
            return
        }
        typingActive = true
        typingPkg = wrotePkg
        typingFull = text
        typingTyped = ""
        typingChunks = chunks
        typingChunkIndex = 0
        statusView?.text = "正在输入…（0/${chunks.size} 段）"
        scheduleTypingStep(80L + kotlin.random.Random.nextLong(120L))
    }

    private fun scheduleTypingStep(delayMs: Long) {
        val r = Runnable { typingStep() }
        typingRunnable = r
        mainHandler.postDelayed(r, delayMs)
    }

    /** 打下一小段。打完最后一段才回读校验、记读降级自账。 */
    private fun typingStep() {
        typingRunnable = null
        if (!typingActive) return
        val conn = currentInputConnection
        if (conn == null || (typingPkg.isNotEmpty() && boundPkg.isNotEmpty() && boundPkg != typingPkg)) {
            // 焦点没了 / 切到别的 App：立刻收手，不把剩下的字写到别处。
            // 已经打出去的那半句记成 lastCommitted，下次清草稿还能按它精准删掉。
            val got = typingTyped
            cancelTyping()
            lastCommitted = got.ifEmpty { null }
            statusView?.text = "输入焦点已离开，停止分段输入"
            return
        }
        if (typingChunkIndex >= typingChunks.size) {
            finishTyping()
            return
        }
        // 首段延迟和段间等待期间用户均可能编辑，任何变化都停止。
        if (!matchesEditor(conn, typingTyped)) {
            rejectDraftWrite()
            return
        }
        val chunk = typingChunks[typingChunkIndex]
        try {
            conn.commitText(chunk, 1)
        } catch (_: Exception) {
            cancelTyping()
            return
        }
        typingTyped += chunk
        typingChunkIndex++
        statusView?.text = "正在输入…（${typingChunkIndex}/${typingChunks.size} 段）"
        if (typingChunkIndex >= typingChunks.size) {
            finishTyping()
        } else {
            scheduleTypingStep(typingGapMs(chunk))
        }
    }

    private fun finishTyping() {
        val text = typingFull
        val pkg = typingPkg
        typingRunnable = null
        typingActive = false
        typingPkg = ""
        typingFull = ""
        typingTyped = ""
        typingChunks = emptyList()
        typingChunkIndex = 0
        lastCommitted = text
        pendingText = null
        pendingPkg = ""
        noteFallbackSelfWrite(text, pkg)
        statusView?.text = "已写入：${text.take(12)}"
        verifyWritten(text)
        refreshDraftLine()
    }

    companion object {
        /** 顶栏轮询间隔：1.5 秒 —— 停下原因出现后，最多这么久就能在把手行看到。 */
        private const val RUN_PROBLEM_POLL_MS = 1_500L

        @Volatile
        var instance: AutoReplyImeService? = null
            private set

        /** 挂起待写入的文本。没有绑定输入框时先放这里。 */
        @Volatile
        var pendingText: String? = null

        /**
         * 这份 pending 是给哪个 App 的（空 = 不限制，保持旧行为）。
         *
         * 有了它，flushPending 才能拒绝"写进刚抢到焦点的另一个 App"——
         * 输入框之间串话比丢一条草稿严重得多。
         */
        @Volatile
        var pendingPkg: String = ""

        /** 挂起时刻。用来判断这份草稿是不是已经属于上一个会话了。 */
        @Volatile
        var pendingAt: Long = 0L

        /**
         * 挂起草稿的有效期。
         *
         * 90 秒足够用户从"切回目标 App"走到"点开输入框"；
         * 再久基本可以断定他换了会话，那份草稿不该再写出来。
         */
        private const val PENDING_TTL_MS = 90_000L

        /**
         * 「发语音」按住多久（毫秒）。
         *
         * 6 秒 ≈ 一句 12~18 个字。太短说不完，太长会让对方那段语音条明显偏长。
         * 短了可以重来，长了没法剪 —— 所以宁短勿长。
         */
        private const val VOICE_HOLD_MS = 6_000

        fun hasPending(): Boolean = pendingText != null
    }
}

/**
 * 两页的横向滑动容器（零依赖的 ViewPager 替代品）。
 *
 * 为什么不用 `HorizontalScrollView`：它的页宽得自己按屏幕宽算，
 * 分屏 / 横屏下就对不齐，会露出下一页的一条边；而且它不会"吸附"到整页。
 * 这里每页就是 `MATCH_PARENT`，宽度由父容器实测，天然对齐。
 *
 * 为什么不做跟手位移：面板只有两页，跟手滑动给不了额外信息，
 * 反而要在每个 ACTION_MOVE 里改一次布局。松手换页足够。
 */
private class SlidePager(context: android.content.Context) : FrameLayout(context) {

    /** 换页后回调（页签着色、底部提示语都挂在这上面）。 */
    var onPage: ((Int) -> Unit)? = null

    /** 当前页号。外部只读 —— 换页必须走 [select]，否则动画和页签会脱节。 */
    var index: Int = 0
        private set

    private val slop = android.view.ViewConfiguration.get(context).scaledTouchSlop
    private var downX = 0f
    private var downY = 0f
    private var stealing = false

    fun select(page: Int, animate: Boolean = true) {
        val target = page.coerceIn(0, maxOf(childCount - 1, 0))
        if (target == index) {
            applyNow()
            return
        }
        val from = index
        index = target
        onPage?.invoke(target)
        // 还没测过宽度（第一次布局前）就没法算位移，直接切
        if (!animate || width == 0) {
            applyNow()
            return
        }
        val incoming = getChildAt(target)
        val outgoing = getChildAt(from)
        if (incoming == null || outgoing == null) {
            applyNow()
            return
        }
        val w = width * 0.55f
        val forward = target > from

        incoming.animate().cancel()
        outgoing.animate().cancel()

        incoming.translationX = if (forward) w else -w
        incoming.alpha = 0f
        incoming.visibility = VISIBLE
        incoming.animate().translationX(0f).alpha(1f).setDuration(160L).start()

        outgoing.animate()
            .translationX(if (forward) -w else w)
            .alpha(0f)
            .setDuration(160L)
            .withEndAction {
                outgoing.visibility = GONE
                outgoing.translationX = 0f
                outgoing.alpha = 1f
            }
            .start()
    }

    /** 无动画地把当前页摆好（也是"两页只留一页可见"的唯一保证）。 */
    private fun applyNow() {
        for (i in 0 until childCount) {
            val v = getChildAt(i)
            v.animate().cancel()
            v.visibility = if (i == index) VISIBLE else GONE
            v.translationX = 0f
            v.alpha = 1f
        }
    }

    /**
     * 高度取**两页里更高的那个**，不管当前显示哪一页。
     *
     * 两页的行数不一样（第 2 页多一行「人设」）。按默认实现，切页时容器高度会跟着变，
     * 整个面板跟着跳一下 —— 手指下面的按钮也会移位，很容易点错。
     * 这里把隐藏的那页也量一遍，取较大值当自己的高度。
     */
    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        val w = android.view.View.MeasureSpec.getSize(widthMeasureSpec)
        val childW = (w - paddingLeft - paddingRight).coerceAtLeast(0)
        var maxH = 0
        for (i in 0 until childCount) {
            val c = getChildAt(i) ?: continue
            val was = c.visibility
            if (was != VISIBLE) c.visibility = VISIBLE
            c.measure(
                android.view.View.MeasureSpec.makeMeasureSpec(
                    childW, android.view.View.MeasureSpec.EXACTLY,
                ),
                android.view.View.MeasureSpec.makeMeasureSpec(
                    0, android.view.View.MeasureSpec.UNSPECIFIED,
                ),
            )
            if (c.measuredHeight > maxH) maxH = c.measuredHeight
            if (was != VISIBLE) c.visibility = was
        }
        setMeasuredDimension(
            resolveSize(w, widthMeasureSpec),
            resolveSize(maxH + paddingTop + paddingBottom, heightMeasureSpec),
        )
    }

    override fun onInterceptTouchEvent(ev: android.view.MotionEvent): Boolean {
        when (ev.actionMasked) {
            android.view.MotionEvent.ACTION_DOWN -> {
                downX = ev.x
                downY = ev.y
                stealing = false
            }
            android.view.MotionEvent.ACTION_MOVE -> {
                val dx = ev.x - downX
                val dy = ev.y - downY
                // 只在「明显横向」时才接管。竖划、斜着点、长按，
                // 一律还给子 View —— 否则网格里的按钮会变得点不动。
                if (!stealing &&
                    kotlin.math.abs(dx) > slop * 1.5f &&
                    kotlin.math.abs(dx) > kotlin.math.abs(dy) * 1.5f
                ) {
                    stealing = true
                    return true
                }
            }
            else -> Unit
        }
        return false
    }

    override fun onTouchEvent(ev: android.view.MotionEvent): Boolean {
        when (ev.actionMasked) {
            android.view.MotionEvent.ACTION_UP -> {
                // 按整段位移判定，不看松手瞬间的速度：
                // 输入法面板上的划动通常又短又快，速度阈值在真机上时灵时不灵。
                val dx = ev.x - downX
                if (stealing) {
                    if (dx < -slop * 2 && index < childCount - 1) {
                        select(index + 1)
                    } else if (dx > slop * 2 && index > 0) {
                        select(index - 1)
                    }
                }
                stealing = false
            }
            android.view.MotionEvent.ACTION_CANCEL -> stealing = false
            else -> Unit
        }
        return true
    }
}
