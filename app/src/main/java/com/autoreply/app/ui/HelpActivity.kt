package com.autoreply.app.ui

import android.app.Activity
import android.content.Intent
import android.graphics.Typeface
import android.os.Bundle
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.inputmethod.EditorInfo
import android.widget.Button
import android.widget.EditText
import android.widget.HorizontalScrollView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import com.autoreply.app.R
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.Feature
import com.autoreply.app.core.FeatureGroup
import com.autoreply.app.core.llm.LlmClient

/**
 * 内置问答助手：回答「这个数该调多少」「为什么没人回」这类问题。
 *
 * ## 为什么是独立页，而不是工坊里的浮层
 * 工坊那页的职责是编辑人设，浮层会跟"正在填的字段"抢屏幕；输入法面板只有
 * 一行 28 字，放不下答案。独立页还能一次给好几条建议，每条都带一个按钮。
 *
 * ## 为什么让模型输出 `@@SET key=value@@` 而不是 JSON
 * JSON 一旦格式错，整条回答就废了 —— 工坊那边刚踩过（max_tokens 撞顶，
 * 整份作废，用户等十几秒还花了钱）。标记法的失败代价低得多：解析不出来
 * 正文照样能看，只是少了按钮。用户要的是"那句话怎么说"，不是"一份结构
 * 正确的文档"。
 *
 * ## 白名单
 * 只允许改 [knobs] 里显式列出的标量（几个数字和开关）。不给它碰 apiKey、
 * 包名、人设 JSON 的能力，也**不自动改** —— 每条都要用户点一下。这段代码
 * 一旦能自动改，模型编错一个数就会静默写进配置，用户下次用时才发现
 * 「怎么变这样了」，而且完全不知道是助手改的。
 */
class HelpActivity : Activity() {

    private lateinit var config: AppConfig

    /** 除 system 之外的对话。上限见 [trimHistory]。 */
    private val msgs = ArrayList<LlmClient.Message>()

    private lateinit var list: LinearLayout
    private lateinit var scroll: ScrollView
    private lateinit var input: EditText
    private lateinit var send: Button
    private var busy = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        config = AppConfig(this)

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(16), dp(18), dp(16), dp(10))
        }

        root.addView(mono("HELP · 问答助手"))
        root.addView(View(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(1)
            ).apply { topMargin = dp(8) }
            setBackgroundColor(getColor(R.color.ink))
        })
        root.addView(TextView(this).apply {
            text = "问答助手"
            setTextAppearance(R.style.TextDisplay)
            setPadding(0, dp(14), 0, 0)
        })
        root.addView(TextView(this).apply {
            text = "按你当前的设置回答。改配置要你点一下才生效，它不会自作主张。"
            setTextAppearance(R.style.TextNote)
            setPadding(0, dp(6), 0, dp(10))
        })

        root.addView(symptomRow())

        // 对话区：weight=1 把输入框顶到底部，键盘弹出时也还在
        scroll = ScrollView(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f
            ).apply { topMargin = dp(8) }
            isFillViewport = true
        }
        list = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        scroll.addView(list)
        root.addView(scroll)

        root.addView(bottomBar())

        setContentView(root)

        if (config.helpEffectiveKey.isBlank() || config.helpEffectiveBaseUrl.isBlank()) {
            addBubble(
                "还没配模型。去「设置 → 问答助手」填一个接口地址和 Key；" +
                    "不想单独配就留空，会自动用生成回复那一套。",
                mine = false,
            )
        } else {
            addBubble(
                "问吧。下面几个是最常被问的 —— 也可以直接说「我这种情况该怎么调」。",
                mine = false,
            )
        }
    }

    // ---------------------------------------------------------------- 骨架

    /** 顶部六个症状按钮。比"给一句提示让用户自己想怎么问"有用得多。 */
    private fun symptomRow(): View = HorizontalScrollView(this).apply {
        isHorizontalScrollBarEnabled = false
        addView(LinearLayout(this@HelpActivity).apply {
            orientation = LinearLayout.HORIZONTAL
            listOf(
                "没人回我",
                "回复太长太像AI",
                "第二句等很久",
                "开场白不发",
                "人设怎么改",
                "填不进输入框",
            ).forEach { label ->
                addView(Button(this@HelpActivity, null, 0, R.style.OutlineButton).apply {
                    text = label
                    textSize = 12f
                    layoutParams = LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.WRAP_CONTENT, dp(34)
                    ).apply { marginEnd = dp(8) }
                    minWidth = 0
                    setPadding(dp(14), 0, dp(14), 0)
                    setOnClickListener { ask(label) }
                })
            }
        })
    }

    private fun bottomBar(): View = LinearLayout(this).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.BOTTOM
        setPadding(0, dp(8), 0, 0)

        input = EditText(this@HelpActivity).apply {
            hint = "问点什么，比如「间隔调到几秒合适」"
            textSize = 14f
            setTextColor(getColor(R.color.ink))
            setHintTextColor(getColor(R.color.ink_faint))
            setBackgroundResource(R.drawable.bg_input)
            setPadding(dp(12), dp(10), dp(12), dp(10))
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_CAP_SENTENCES
            maxLines = 4
            imeOptions = EditorInfo.IME_ACTION_SEND
            setOnEditorActionListener { _, actionId, _ ->
                if (actionId == EditorInfo.IME_ACTION_SEND) {
                    ask(text.toString())
                    true
                } else {
                    false
                }
            }
        }
        addView(input, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))

        send = Button(this@HelpActivity, null, 0, R.style.PrimaryButton).apply {
            text = "问"
            layoutParams = LinearLayout.LayoutParams(dp(56), dp(44)).apply { marginStart = dp(8) }
            setOnClickListener { ask(input.text.toString()) }
        }
        addView(send)
    }

    private fun addBubble(text: String, mine: Boolean): View {
        val tv = TextView(this).apply {
            this.text = text
            textSize = 14f
            setLineSpacing(dp(4).toFloat(), 1f)
            setTextColor(getColor(if (mine) R.color.paper else R.color.ink))
            setBackgroundResource(if (mine) R.drawable.bg_btn_primary else R.drawable.bg_input)
            setPadding(dp(12), dp(9), dp(12), dp(9))
        }
        val wrap = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = if (mine) Gravity.END else Gravity.START
            setPadding(0, dp(3), 0, dp(3))
            addView(tv)
        }
        list.addView(wrap)
        scrollDown()
        return wrap
    }

    private fun scrollDown() {
        scroll.post { scroll.fullScroll(View.FOCUS_DOWN) }
    }

    // ---------------------------------------------------------------- 提问

    private fun ask(question: String) {
        if (busy) return
        val q = question.trim()
        if (q.isEmpty()) return
        if (config.helpEffectiveKey.isBlank() || config.helpEffectiveBaseUrl.isBlank()) {
            addBubble("还没配模型 —— 去「设置 → 问答助手」填接口地址和 Key。", mine = false)
            return
        }
        val base = config.helpEffectiveBaseUrl.trim()
        if (base.equals("mock", ignoreCase = true)) {
            addBubble("模型地址是 mock（演练模式），它不会真的回答。先把设置里的地址改成真实的。", mine = false)
            return
        }

        addBubble(q, mine = true)
        msgs.add(LlmClient.Message("user", q))
        input.setText("")
        busy = true
        send.isEnabled = false
        val thinking = addBubble("正在想…", mine = false)

        Thread {
            val result = try {
                val client = LlmClient(
                    baseUrl = base,
                    apiKey = config.helpEffectiveKey,
                    model = config.helpEffectiveModel,
                    proxyUrl = config.llmProxy,
                    timeoutMs = 45_000,
                )
                val payload = ArrayList<LlmClient.Message>()
                payload.add(LlmClient.Message("system", systemPrompt()))
                // 从最近 16 条里取，且**必须从 user 开始** ——
                // 切到 assistant 开头时有些中转会 400（要求首条是 user）。
                payload.addAll(msgs.takeLast(16).dropWhile { it.role != "user" })
                val r = client.chat(payload, maxTokens = 700, temperature = 0.3)
                if (r is LlmClient.Result.Ok && !client.isMock) {
                    config.recordUsage(r.inputTokens, r.outputTokens)
                }
                r
            } catch (e: Throwable) {
                LlmClient.Result.Err(e.message ?: e.javaClass.simpleName)
            }

            runOnUiThread {
                busy = false
                send.isEnabled = true
                list.removeView(thinking)
                when (result) {
                    is LlmClient.Result.Err -> addBubble(result.reason, mine = false)
                    is LlmClient.Result.Ok -> {
                        renderAnswer(result.text)
                        msgs.add(LlmClient.Message("assistant", result.text))
                        trimHistory()
                    }
                }
            }
        }.start()
    }

    /** 只留最近 20 条：再长就是拿旧话题占额度，而助手不需要那么长的记忆。 */
    private fun trimHistory() {
        while (msgs.size > 20) msgs.removeAt(0)
        while (msgs.isNotEmpty() && msgs[0].role != "user") msgs.removeAt(0)
    }

    /**
     * 把回答拆成「正文」和「建议改动」两半。
     *
     * 标记行不进正文 —— 用户看到 `@@SET burstGapSeconds=3@@` 只会觉得程序坏了。
     */
    private fun renderAnswer(raw: String) {
        val actions = ArrayList<Pair<String, String>>()
        val body = StringBuilder()
        for (line in raw.split("\n")) {
            val m = ACTION_RE.find(line.trim())
            if (m != null) {
                actions.add(m.groupValues[1] to m.groupValues[2])
            } else {
                body.append(line).append("\n")
            }
        }
        val text = body.toString().trim()
        if (text.isNotEmpty()) addBubble(text, mine = false)
        for ((key, value) in actions) addActionCard(key, value)
        if (text.isEmpty() && actions.isEmpty()) addBubble("（它没说话，再问一次试试）", mine = false)
    }

    private fun addActionCard(key: String, rawValue: String) {
        val knob = knobs.firstOrNull { it.key == key }
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundResource(R.drawable.bg_card)
            setPadding(dp(12), dp(10), dp(12), dp(10))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(4); bottomMargin = dp(8) }
        }
        box.addView(mono("建议改动"))

        val title = if (knob == null) {
            "「$key」不在可改清单里，只能你自己去设置里改"
        } else {
            "${knob.label}：${knob.now()} → ${rawValue.trim()}"
        }
        box.addView(TextView(this).apply {
            text = title
            textSize = 13f
            setTextColor(getColor(R.color.ink))
            setLineSpacing(dp(3).toFloat(), 1f)
            setPadding(0, dp(4), 0, dp(8))
        })

        val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }

        if (knob != null) {
            val btnApply = Button(this, null, 0, R.style.PrimaryButton).apply {
                text = "改一下"
                textSize = 13f
                layoutParams = LinearLayout.LayoutParams(0, dp(38), 1f)
                setOnClickListener { applyKnob(knob, rawValue, this, row) }
            }
            row.addView(btnApply)
        }

        // 先取到局部再判空：`knob?.section` 非空虽然逻辑上意味着 knob 非空，
        // 但编译器不一定替我们推这一步，写成局部变量就不依赖它推。
        val sec = knob?.section
        if (sec != null) {
            row.addView(Button(this, null, 0, R.style.OutlineButton).apply {
                text = "看设置"
                textSize = 13f
                layoutParams = LinearLayout.LayoutParams(0, dp(38), 1f).apply { marginStart = dp(8) }
                setOnClickListener { openSettings(sec) }
            })
        }
        box.addView(row)
        list.addView(box)
        scrollDown()
    }

    private fun applyKnob(knob: Knob, rawValue: String, btn: Button, row: LinearLayout) {
        val err = knob.exec(config, rawValue)
        if (err != null) {
            toast(err)
            return
        }
        btn.text = "已改为 ${knob.now()}"
        btn.isEnabled = false
        // 改完把另一个按钮也挪走：这一步已经做完，留着「看设置」反而像还有事没办。
        // 但保留一个入口更安全 —— 用户可能想接着调同一段的其他项。
        if (row.childCount > 1) {
            (row.getChildAt(1) as? Button)?.text = "去这一段的设置"
        }
    }

    private fun openSettings(section: String?) {
        if (section == null) {
            startActivity(Intent(this, SettingsActivity::class.java))
            return
        }
        startActivity(
            Intent(this, SettingsActivity::class.java).putExtra(SettingsActivity.EXTRA_FOCUS, section)
        )
    }

    // ---------------------------------------------------------------- 知识源

    /**
     * 拼给模型的"说明书"。
     *
     * 素材全部从代码里现取 —— 插件十四条的三句（做什么 / 关掉后怎样）就是
     * [Feature] 的字段，当前值就是 `config`。**不另写一份 FAQ**：
     * 两份必然漂，而这个项目里"网页说绿、命令行说红"已经踩过好几次。
     */
    private fun systemPrompt(): String = buildString {
        appendLine("你是这个安卓 App 的内置助手。用户是普通使用者，不是开发者。")
        appendLine("回答要求：")
        appendLine("1. 中文，口语，短。150 字以内能说完就别写 300 字。不要用「首先/其次/总之」这种结构词。")
        appendLine("2. 只谈这个 App 的事。问到无关的事，一句话带过并拉回来。")
        appendLine("3. 不确定就说不确定，不许编设置项 —— 下面没列出来的开关就是不存在的。")
        appendLine("4. 需要改配置时，在回答最后单独一行写 `@@SET 键=值@@`，一行一个，最多两个。正文里不要提这个标记。")
        appendLine("5. 只能改下面「可改的键」里的东西。人设正文、开场白内容、Key、包名都不能改，那些只能引导用户自己去对应页面。")
        appendLine()

        appendLine("## 这个 App 在做什么")
        appendLine("安卓无障碍读屏 → 模型生成回复 → 填进聊天输入框。**默认不替你点发送**，发送是人点的。")
        appendLine("唯一的例外是「全自动演示」：那个开关会替用户点发送，所以它默认关、要二次确认、" +
            "有「最多发几条」和「最长跑几分钟」两道闸。问到它时按这个说，别再说\"它永远不会代发\"。")
        appendLine("演示发完一条 → 切下一个会话是 **4~10 秒随机**，**不受**下面「两条之间最短间隔」约束" +
            "（那个值是给连点和自动回复用的风控参数，最低 30 秒）。")
        appendLine("所以「没发出去」要先分清三种：没生成（对方没回 / 重复 / 等冷却）、" +
            "生成了但没填进输入框（读屏或输入法问题）、填了但没人点发送。")
        appendLine()

        appendLine("## ${Feature.values().size} 个插件开关（插件页，只管用不用）")
        for (g in FeatureGroup.values()) {
            appendLine("### ${g.label} —— ${g.note}")
            for (f in Feature.values()) {
                if (f.group != g) continue
                val on = if (config.feature(f)) "开" else "关"
                appendLine("- ${f.title}［现在$on］${f.desc}关掉后：${f.offNote}")
            }
        }
        appendLine()

        appendLine("## 可改的键（@@SET 只能用这些）")
        for (k in knobs) appendLine("- ${k.key}：${k.label}，${k.range}，现在是 ${k.now()}。${k.why}")
        appendLine()

        appendLine("## 当前这套配置")
        appendLine("- 风险档位：${config.level}（0 只填不发 / 1 通知驱动 / 2 列表轮询）")
        appendLine("- 回复最长：${config.maxReplyChars} 字（人设自带节奏时每条按更短的那个算）；分条概率 ${config.burstChance}%，最多 ${config.burstMax} 条，间隔 ${config.burstGapSeconds} 秒")
        appendLine("- 追问概率：${config.askChance}%，最短间隔 ${config.askGapMinutes} 分钟")
        appendLine("- 节奏：每条间隔 ${config.minGapSeconds} 秒，每小时上限 ${config.hourlyCap} 条，连发 ${config.burstLimit} 条后冷却 ${config.cooldownMinutes} 分钟")
        appendLine("- 开场白：${if (config.greetingEnabled) "开" else "关"}，库里 ${config.greetingLines.size} 条，多发 ${if (config.greetingMulti) "开" else "关"}")
        val loaded = com.autoreply.app.core.persona.PersonaLoader.resolve(this@HelpActivity, config)
        appendLine("- 人设：" + loaded.persona.name.ifBlank { "默认" } + "（" + loaded.source +
            "）；目标平台 " + config.targetPackages.size + " 个")
        appendLine()

        // ---- 现场：读屏服务自己的状态 + 最近的操作记录 ----
        //
        // 这一段是"它为什么显得不聪明"的关键。没有它，模型只能背通用排查顺序；
        // 有了它，「上次为什么停」就能指着具体那一行回答。
        // 全部现读，不缓存 —— 用户可能刚在另一个页面改过配置。
        appendLine("## 现在的现场（每次提问现读，可以直接引用）")
        val svc = com.autoreply.app.capture.CaptureService.instance
        if (svc == null) {
            appendLine("读屏服务没在跑（用户可能还没开无障碍，或者刚被系统杀掉）。")
        } else {
            appendLine(svc.liveSnapshot())
            val notes = svc.noteHistory(20)
            if (notes.isEmpty()) {
                appendLine("最近没有任何操作记录 —— 说明它还没读到过消息，或者刚启动。")
            } else {
                appendLine("最近的操作记录（新 → 旧，最多 20 条）：")
                for (n in notes) appendLine("- $n")
            }
        }
        appendLine("引用这些记录时要具体：说「16:20 那次停在\"找不到发送按钮\"」，" +
            "不要笼统说\"可能是配置问题\"。记录里没有的事就说不确定，别猜。")
        appendLine()

        appendLine("## 常见症状的排查顺序（按这个答，别跳步）")
        appendLine("- 没人回：先看回复字数（默认 35 字）是不是太长 → 再看追问概率是不是太高 → 再看开场白有没有真的发出去")
        appendLine("- 太像 AI：这是人设问题，不是设置问题。引导去「人设 → 话术管理」，让人自己改两三条口头禅和一句示例")
        appendLine("- 第二句等很久：把 burstGapSeconds 调小（2~3 秒），它只在「你还没发第一句」时等，不会覆盖你正在改的字")
        appendLine("- 开场白不发：三个原因 —— 会话里已经有说过话、对方第一句不是招呼、或者库里那几条被判定为空。前两个是故意的")
        appendLine("- 填不进输入框：某些平台输入框对无障碍不可见。开「剪贴板交付」或切到简输入法")
    }

    // ---------------------------------------------------------------- 白名单

    /**
     * 能一键改的东西。
     *
     * [range] 只是给模型看的说明，真正的边界在 [apply] 里再夹一次 ——
     * 模型完全可以给一个合理范围外的数（它不知道 [AppConfig] 在 setter 里
     * 也夹了），两边都夹才不用赌哪边先失效。
     */
    private class Knob(
        val key: String,
        val label: String,
        val range: String,
        val why: String,
        /** 跳到设置页哪一段，值是那段标题的原文。null = 不去。 */
        val section: String?,
        val now: () -> String,
        val exec: (AppConfig, String) -> String?,
    )

    /** 数字型：读到 Int 才认，越界夹住，返回 null 表示成功。 */
    private fun intKnob(
        key: String,
        label: String,
        range: String,
        why: String,
        section: String?,
        lo: Int,
        hi: Int,
        read: (AppConfig) -> Int,
        write: (AppConfig, Int) -> Unit,
    ) = Knob(
        key, label, range, why, section,
        now = { read(config).toString() },
        exec = { cfg, raw ->
            val v = raw.trim().toIntOrNull()
            when {
                v == null -> "「$raw」不是数字"
                v < lo || v > hi -> "$label 只能是 $lo~$hi"
                else -> {
                    write(cfg, v)
                    null
                }
            }
        },
    )

    private fun boolKnob(
        key: String,
        label: String,
        why: String,
        section: String?,
        read: (AppConfig) -> Boolean,
        write: (AppConfig, Boolean) -> Unit,
    ) = Knob(
        key, label, "开/关", why, section,
        now = { if (read(config)) "开" else "关" },
        exec = mk@{ cfg, raw ->
            val v = when (raw.trim().lowercase()) {
                "1", "true", "开", "on", "yes" -> true
                "0", "false", "关", "off", "no" -> false
                // 必须用**显式标签**。原来写的是 `return@boolKnob`，想当然地
                // 以为"传给 boolKnob 的 lambda 就归它管"—— 但这个 lambda 是
                // 传给 `Knob(...)` 的 exec 参数的，根本不存在名为 boolKnob 的
                // 标签，于是被当成"从 boolKnob 函数返回"，而它返回 Knob、
                // 这里给的是 String，CI 报两条：
                //   'return' is not allowed here
                //   inferred type is HelpActivity.Knob but String was expected
                else -> return@mk "「$raw」不是开或关"
            }
            write(cfg, v)
            null
        },
    )

    private val knobs: List<Knob> by lazy {
        listOf(
            intKnob(
                "burstGapSeconds", "分条间隔（秒）", "2~120",
                "发出上一句后最快几秒填下一句。第二句久就调小到 2~3。", "禁止出现的内容",
                2, 120, { it.burstGapSeconds }, { c, v -> c.burstGapSeconds = v },
            ),
            intKnob(
                "burstChance", "分条概率（%）", "0~100",
                "这次回复拆成 2~3 条的概率。0 = 不分条。", "禁止出现的内容",
                0, 100, { it.burstChance }, { c, v -> c.burstChance = v },
            ),
            intKnob(
                "burstMax", "最多分几条", "2~3", "再多就像刷屏。", "禁止出现的内容",
                2, 3, { it.burstMax }, { c, v -> c.burstMax = v },
            ),
            intKnob(
                "maxReplyChars", "回复最长字数", "20~300",
                "太短答不完，太长像念稿。真人一条十几个字。", "禁止出现的内容",
                20, 300, { it.maxReplyChars }, { c, v -> c.maxReplyChars = v },
            ),
            intKnob(
                "askChance", "追问概率（%）", "0~100",
                "回复末尾带问题的概率。被嫌查户口就调小。", "回完主动提一个问题",
                0, 100, { it.askChance }, { c, v -> c.askChance = v },
            ),
            intKnob(
                "askGapMinutes", "两次追问最短间隔（分钟）", "0~240",
                "光有概率不够，这是硬闸门。0 = 不限。", "回完主动提一个问题",
                0, 240, { it.askGapMinutes }, { c, v -> c.askGapMinutes = v },
            ),
            intKnob(
                "minGapSeconds", "每条之间基础间隔（秒）", "30~300",
                "太密像脚本。实际会乘 0.7~1.8 的随机数。", "节奏护栏",
                30, 300, { it.minGapSeconds }, { c, v -> c.minGapSeconds = v },
            ),
            intKnob(
                "hourlyCap", "每小时最多几条", "1~100",
                "超过就停到下个小时，不攒着补发。", "节奏护栏",
                1, 100, { it.hourlyCap }, { c, v -> c.hourlyCap = v },
            ),
            intKnob(
                "cooldownMinutes", "连续处理后的冷却（分钟）", "3~120",
                "连发若干条后强制歇一会儿。", "节奏护栏",
                3, 120, { it.cooldownMinutes }, { c, v -> c.cooldownMinutes = v },
            ),
            intKnob(
                "level", "风险档位", "0~2",
                "0 只填不发、1 通知驱动、2 列表轮询。任何档位都不会替你点发送。", "风险档位",
                0, 2, { it.level }, { c, v -> c.level = v },
            ),
            boolKnob(
                "greetingEnabled", "启用开场白", "开了才会用库里那几句起头。", "开场白（钩子库）",
                { it.greetingEnabled }, { c, v -> c.greetingEnabled = v },
            ),
            boolKnob(
                "askAfterReply", "回完追问", "关掉后不会再主动提问。", "回完主动提一个问题",
                { it.askAfterReply }, { c, v -> c.askAfterReply = v },
            ),
            boolKnob(
                "greetingMulti", "固定多发开场白", "连发几条招呼，不花 token。", "开场白（钩子库）",
                { it.greetingMulti }, { c, v -> c.greetingMulti = v },
            ),
            boolKnob(
                "clipboardOnly", "剪贴板交付", "只放进剪贴板，你自己长按粘贴。填不进输入框时用。", "剪贴板交付（抓不到输入框时用）",
                { it.clipboardOnly }, { c, v -> c.clipboardOnly = v },
            ),
            boolKnob(
                "chatLogEnabled", "记录聊天日志", "留着才能复盘和调人设。", "本机记录",
                { it.chatLogEnabled }, { c, v -> c.chatLogEnabled = v },
            ),
        )
    }

    // ---------------------------------------------------------------- 小工具

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    private fun mono(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 11f
        typeface = Typeface.MONOSPACE
        letterSpacing = 0.12f
        setTextColor(getColor(R.color.ink_faint))
        includeFontPadding = false
    }

    private fun toast(msg: String) = Toast.makeText(this, msg, Toast.LENGTH_SHORT).show()

    private companion object {
        /** `@@SET 键=值@@`，一行一个。故意挑了个人类不会自然打出来的记号。 */
        val ACTION_RE = Regex("""@@SET\s+([A-Za-z_]+)\s*=\s*([^\s@]+)\s*@@""")
    }
}
