package com.autoreply.app.ui

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.os.Bundle
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import com.autoreply.app.R
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.persona.FewShot
import com.autoreply.app.core.persona.KnowledgeItem
import com.autoreply.app.core.persona.PersonaLoader
import com.autoreply.app.core.persona.PersonaPresets
import com.autoreply.app.core.persona.PersonaStore
import com.autoreply.app.core.persona.VoiceCheck
import org.json.JSONArray
import org.json.JSONObject

/**
 * 话术管理：把「我是谁 / 我的情况 / 问答样例 / 行为准则」放在一页里改，
 * 四样一起跟着「人设预设」走，切换预设 = 换一整套人。
 *
 * ## 现在这一页就是人设的全部入口
 *
 * 2026-11-26 把设置页那两个大输入框（自由文本 + 人设 JSON）收掉了：它们改的和这里是
 * 同一份数据，分两处只会让人以为"改这边那边会变"。语气 / 边界 / 禁忌词留在
 * 「高级：人设 JSON」弹窗里 —— 偶尔改一次，不值得常驻半屏。
 *
 * ## 数据怎么存
 *
 * 内置那份在 assets/persona.json 当默认值，这里的覆盖存到 filesDir 下单独的
 * json（[PersonaStore]）。"恢复内置默认"就是删掉那个文件。
 */
class PersonaActivity : Activity() {

    private lateinit var shotList: LinearLayout
    private lateinit var ruleList: LinearLayout
    private lateinit var knowledgeList: LinearLayout
    private lateinit var presetList: LinearLayout
    private lateinit var identityInput: EditText
    private lateinit var titleView: TextView

    private class ShotRow(val q: EditText, val a: EditText, val container: LinearLayout)
    private class RuleRow(val text: EditText, val container: LinearLayout)

    private class KnowledgeRow(val topic: EditText, val answer: EditText, val container: LinearLayout)

    private val shots = ArrayList<ShotRow>()
    private val rules = ArrayList<RuleRow>()
    private val knowledge = ArrayList<KnowledgeRow>()

    /** 段落编号，和设置页一样自动递增。 */
    private var sectionIndex = 0

    /** 选人设文件（SAF）。数字随便取，只要和别的请求码不撞。 */
    private val reqImport = 7011

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(22), dp(20), dp(36))
        }

        // 顶栏与首页、设置页共用同一套骨架
        content.addView(mono("PERSONA · 话术管理"))
        content.addView(View(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(1)
            ).apply { topMargin = dp(8) }
            setBackgroundColor(getColor(R.color.ink))
        })
        titleView = title("话术管理")
        content.addView(titleView)
        content.addView(
            note(
                "这里改的东西立刻生效（下次生成就用），不用重新打包。\n" +
                    "「我是谁 / 我的情况 / 问答样例 / 行为准则」都是一份预设的一部分 —— " +
                    "换预设，这四样一起换。语气参数和禁忌词在下面的「高级」里，同样跟着预设走。"
            )
        )

        // ---- 人设预设 ----
        //
        // 放在最上面：切换预设是"换一个人"，比调某一条样例更靠前。
        // 同一时间只有一份生效 —— 界面上那个实心圆点画的就是"当前生效的那份"，
        // 真相存在档案柜里（PersonaPresets 的 active 字段），不是画在这里。
        content.addView(section("人设预设"))
        content.addView(
            note(
                "同一时间只有一份生效。切换会把那一份的「我是谁 / 情况 / 样例 / 准则」整份换上来 ——\n" +
                    "多个号、或者同一个人设换种性格，靠它切，不用每次手改。\n" +
                    "切换前会先保存当前这一页的改动，所以改完直接点另一份就行。"
            )
        )
        presetList = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        content.addView(presetList)
        content.addView(ghostButton("＋ 新建（复制当前这份）") { newPreset() })
        // 导入：一份 JSON 直接变成一份可用的预设，不用再回设置页粘。
        // 走 SAF，不申请存储权限 —— 和「导出聊天记录」同一套做法。
        content.addView(ghostButton("＋ 从文件导入 JSON") { pickPersonaFile() })
        content.addView(ghostButton("同步最新内置人设（免导入）") { confirmSyncBundled() })
        content.addView(
            note(
                "文件里带「我是谁」（identity）= 整套人设 → 新建一份预设并切过去。\n" +
                    "只带样例 / 情况 / 准则 = 话术包 → 会问你是替换还是追加到**当前**预设，身份不动。\n" +
                    "覆盖安装新包或设备无法选文件时，直接点「同步最新内置人设」即可，不丢 API Key 和记忆库。"
            )
        )

        // ---- 人设工坊（网页版）----
        //
        // 网页那份（tools/persona_studio.html）能一次看全七组内容、实时算声音指纹，
        // 手机上原来完全用不了：文件管理器点 html 报「无法打开」，浏览器敲 file://
        // 又被分区存储挡住。现在打包时带进 assets，这里直接打开。
        content.addView(section("人设工坊（网页版）"))
        content.addView(
            note(
                "一整页看完全部内容：身份锚点 / 生活碎片 / 态度 / 说话方式 / 情绪 / 准则，\n" +
                    "边改边算声音指纹和增量率，还支持「从聊天记录导入」（纯本地秒填，或按需调已配模型深度提炼）。\n" +
                    "第一次打开会带上你**现在用的那份**（之后打开接着上次改的继续）。\n" +
                    "改完点「下载」存成 JSON，再回到上面「从文件导入 JSON」——" +
                    "工坊和这一页是两套存储，它不会直接改这里的内容。"
            )
        )
        content.addView(ghostButton("打开人设工坊") { openStudio() })

        // ---- 我是谁 ----
        //
        // 放在预设下面、情况上面：换预设时第一件被换掉的就是"我是谁"。
        // 这一项原来只能去设置页粘 JSON，切预设换不掉 —— 而名字、年龄、职业
        // 恰恰是多个号之间最容易露馅的地方。
        content.addView(section("我是谁（跟着预设走）"))
        content.addView(
            note(
                "这段会原样进提示词最前面：叫什么、多大、哪人、在做什么、什么姿态说话。\n" +
                    "别写成业务介绍 —— 自我介绍和主动推销是两件事，后者更招人烦。\n" +
                    "填了以这里为准；清空并保存 = 回到这份预设的 JSON（或内置那份）。"
            )
        )
        identityInput = EditText(this).apply {
            hint = "你叫……，多大，哪人，在做什么，说话什么风格"
            textSize = 13f
            gravity = Gravity.TOP
            setTextColor(getColor(R.color.ink))
            setHintTextColor(getColor(R.color.ink_faint))
            setBackgroundResource(R.drawable.bg_input)
            setPadding(dp(10), dp(8), dp(10), dp(8))
            // 12 行：导入的人设常有三段（身份 / 性格 / 说话方式），
            // 8 行会把最后一段藏起来 —— 看着像"没导全"，实际是全的。
            maxLines = 12
            minHeight = dp(112)
            // 超过 12 行要能在框里自己滚，否则后面几段既看不到也划不动
            scrollableInside()
            inputType = android.text.InputType.TYPE_CLASS_TEXT or
                android.text.InputType.TYPE_TEXT_FLAG_MULTI_LINE
        }
        content.addView(identityInput)
        // 改单个信息（年级、年龄、城市、职业）的入口。
        //
        // 为什么需要：这类信息从来不是只写在「我是谁」里 —— 大二在身份里出现两次，
        // 在「情况」里有一条"06 年的，大二"，在样例里还有"06 的，今年大二"。
        // 手改一处必然漏，漏了就会在聊天里冒出来，且极难自查。
        content.addView(ghostButton("改一个到处都有的词（比如把「大二」换掉）") { showReplaceDialog() })
        // 语气（正式度 / 长度 / 表情 / 口头禅）、边界、禁忌词只存在 personaJson 里，
        // 没有单独输入框 —— 用这个弹窗改，避免又出现一个占半屏的大框。
        content.addView(ghostButton("高级：语气 / 边界 / 禁忌（人设 JSON）") { editPersonaJson() })

        // ---- 我的情况 ----
        content.addView(section("我的情况（模型能说的事实）"))
        content.addView(
            note(
                "模型只能用这里写的事实回话。这里太少，问什么它都只能绕着那几句 —— " +
                    "也就是「回复模板化」「总是拿同一个借口敷衍」。\n" +
                    "建议 8~12 条：工作、住哪、作息、爱吃什么、养不养宠物、最近在追什么、" +
                    "周末一般干嘛、家里人…\n" +
                    "写你真实的情况就行，不用编 —— 编的聊深了会露。"
            )
        )
        knowledgeList = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        content.addView(knowledgeList)
        content.addView(ghostButton("＋ 加一条情况") { addKnowledgeRow("", "") })

        // ---- 问答样例 ----
        content.addView(section("问答样例"))
        content.addView(
            note(
                "「对方说」配「我回」。同一句话可以有多条不同答法 —— " +
                    "模型会按语境挑一种，比一条死答案自然得多。\n" +
                    "样例管的是语气和内容，别写太长，一两句就够。"
            )
        )
        shotList = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        content.addView(shotList)
        content.addView(ghostButton("＋ 加一条问答") { addShotRow("", "") })
        // 体检放在这一栏下面，是因为它量的就是上面这些答案：改完一条就能立刻看数。
        // 以前只有电脑上的 tools/voice_profile.py 能看 —— 而要跨设备的检查最后都没人跑。
        content.addView(ghostButton("声音体检 · 数一数像不像人") { showVoiceCheck() })

        // ---- 行为准则 ----
        content.addView(section("行为准则"))
        content.addView(
            note(
                "一句话一条，直接进提示词。写的是「该怎么做」，不是「不能说什么」" +
                    "（禁忌词在「高级：人设 JSON」里）。\n" +
                    "比如「对方说得不清楚就问一句，别猜」——这种姿态靠样例很难教会，写一条最有效。"
            )
        )
        ruleList = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        content.addView(ruleList)
        content.addView(ghostButton("＋ 加一条准则") { addRuleRow("") })

        // ---- 底部操作 ----
        content.addView(space(12))
        // 顺序：破坏性的「恢复默认」在上面，落盘的「保存」在最后（拇指最容易够到）
        content.addView(ghostButton("恢复内置默认") { resetToDefault() })
        content.addView(primary("保存") { save() })
        content.addView(
            note(
                "「恢复内置默认」会删掉你所有改动，回到 APK 里带的那份。\n" +
                    "保存后回到首页跑一次自动回复或演示，能看提示词里有没有你新加的内容。"
            )
        )

        setContentView(ScrollView(this).apply {
            setBackgroundColor(getColor(R.color.paper))
            addView(content)
        })

        loadCurrent()
        // 把 assets/personas 里的内置人设装成预设。只装一次，而且不激活 ——
        // 装完列表里多几份可以点的，当前是谁还是谁。
        PersonaPresets.seedBundled(this)
        refreshPresets()
    }

    // ---------------------------------------------------------------- 数据

    private fun loadCurrent() {
        val persona = PersonaLoader.resolve(this, AppConfig(this)).persona

        // 显示的是**当前生效**的身份（可能来自覆盖、设置页 JSON 或内置）。
        // 保存时会和"外层那份"比对，一样就不写覆盖 —— 见 persist。
        identityInput.setText(persona.identity)

        knowledge.clear()
        knowledgeList.removeAllViews()
        persona.knowledge.forEach { addKnowledgeRow(it.topic, it.answer) }

        shots.clear()
        shotList.removeAllViews()
        persona.fewShot.forEach { addShotRow(it.q, it.a) }
        if (persona.fewShot.isEmpty()) addShotRow("", "")

        rules.clear()
        ruleList.removeAllViews()
        persona.rules.forEach { addRuleRow(it) }

        titleView.text = "话术管理（${persona.knowledge.size} 条情况 / ${persona.fewShot.size} 条样例 / ${persona.rules.size} 条准则）"
    }

    private fun save() {
        persist(exitAfter = true)
    }

    /**
     * 把这一页写盘。
     *
     * @param exitAfter true 表示是用户点「保存」；false 表示是"切换预设 / 新建"之前的顺手保存 ——
     *   那种时候不该弹"已保存"然后关页面，否则切个预设要闪两下。
     * @return 是否写成功。失败时调用方要**停下来**，不能接着切预设。
     */
    private fun persist(exitAfter: Boolean): Boolean {
        val fewShot = shots.mapNotNull {
            val q = it.q.text.toString().trim()
            val a = it.a.text.toString().trim()
            if (q.isEmpty() || a.isEmpty()) null else FewShot(q, a)
        }
        val ruleTexts = rules.mapNotNull {
            it.text.text.toString().trim().ifEmpty { null }
        }
        val identityText = identityInput.text.toString().trim()

        // 三样全空 = 等于把这个人清空了，拦一下。
        //
        // 原来只看到「样例 + 准则」，于是 **只有身份的人设（导入的 JSON 常见）会被判成空**：
        // 点保存失败、点另一个预设也失败 —— 表现就是"卡在这一份上，换不走"。
        // 身份也是人设的一部分，填了就说明这份是有效的。
        if (fewShot.isEmpty() && ruleTexts.isEmpty() && identityText.isEmpty()) {
            Toast.makeText(this, "身份、样例、准则都是空的，至少要留一样", Toast.LENGTH_LONG).show()
            return false
        }

        val items = knowledge.mapNotNull {
            val topic = it.topic.text.toString().trim()
            val answer = it.answer.text.toString().trim()
            if (topic.isEmpty() || answer.isEmpty()) null else KnowledgeItem(topic, listOf(topic), answer)
        }

        // 身份：只有**和外面不一样**才写进覆盖文件。
        //
        // 不比的话，第一次保存就把外层 JSON 的身份固化成本地覆盖，
        // 之后改设置页那份再也不生效 —— 用户会以为"设置页坏了"。
        // 清空输入框 = 回到外层那份（空串在 Override 里就是"没覆盖"）。
        val baseIdentity = PersonaLoader.base(this, AppConfig(this)).identity.trim()
        val identityOverride = if (identityText == baseIdentity) "" else identityText

        val ok = PersonaStore.save(this, fewShot, ruleTexts, items, identityOverride)
        if (!ok) {
            Toast.makeText(this, "保存失败：写不进 filesDir", Toast.LENGTH_LONG).show()
            return false
        }
        // 存进"当前预设"。不存的话档案柜里留的还是切换那一刻的快照，
        // 下次切回来会把这几轮改动全部还原。
        PersonaPresets.snapshotActive(this)

        if (exitAfter) {
            Toast.makeText(
                this,
                "已保存（${items.size} 条情况 / ${fewShot.size} 条样例 / ${ruleTexts.size} 条准则）",
                Toast.LENGTH_SHORT,
            ).show()
            finish()
        }
        return true
    }

    /**
     * 声音体检：量一遍现在这份人设的示范句。
     *
     * 先落盘再量 —— 否则改完一条还没保存，看到的是上一版的数据，
     * 而人只会记住"我明明改了，数字没动"。
     *
     * 它只回答一件事：**声明和示范是否一致**。模型学的是这里几十条示范，
     * 不是 `emoji:18` 这种整数；两者打架时示范永远赢。
     */
    private fun showVoiceCheck() {
        if (!persist(exitAfter = false)) return

        val persona = PersonaLoader.resolve(this, AppConfig(this)).persona
        val report = VoiceCheck.of(this, persona)
        if (report == null) {
            AlertDialog.Builder(this)
                .setTitle("声音体检")
                .setMessage(
                    "这份人设还没有「我回」的样例，没有东西可量。\n\n" +
                        "在上面填几组「对方说 / 我回」，或者换一份带样例的预设。",
                )
                .setPositiveButton("知道了", null)
                .show()
            return
        }

        AlertDialog.Builder(this)
            .setTitle("声音体检")
            .setMessage(report.text())
            .setPositiveButton("知道了", null)
            .show()
    }

    /**
     * 整份查找替换：把某个词从「我是谁 / 情况 / 样例 / 准则」所有位置一起换掉。
     *
     * 只改屏幕上这些输入框，**不直接写库** —— 换完还要点「保存」才生效，
     * 这样换错了还能返回退出、原样还在。
     */
    private fun showReplaceDialog() {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(6), dp(20), 0)
        }
        val find = EditText(this).apply {
            hint = "要改掉的词（例：大二）"
            textSize = 14f
            setPadding(dp(10), dp(8), dp(10), dp(8))
        }
        val to = EditText(this).apply {
            hint = "改成（例：大三 / 上班两年了）"
            textSize = 14f
            setPadding(dp(10), dp(8), dp(10), dp(8))
        }
        box.addView(find)
        box.addView(to)
        AlertDialog.Builder(this)
            .setTitle("整份替换")
            .setMessage(
                "会在四处一起换：我是谁、我的情况、问答样例、行为准则。\n" +
                    "换完**还要点「保存」**才生效（换错了退出不保存即可）。"
            )
            .setView(box)
            .setPositiveButton("替换") { _, _ ->
                doReplace(find.text.toString().trim(), to.text.toString())
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun doReplace(from: String, to: String) {
        if (from.isEmpty()) {
            Toast.makeText(this, "先填要换掉的词", Toast.LENGTH_SHORT).show()
            return
        }
        var count = 0

        fun fix(et: EditText) {
            val t = et.text?.toString().orEmpty()
            val hits = t.split(from).size - 1
            if (hits > 0) {
                count += hits
                et.setText(t.replace(from, to))
            }
        }

        fix(identityInput)
        knowledge.forEach { fix(it.topic); fix(it.answer) }
        shots.forEach { fix(it.q); fix(it.a) }
        rules.forEach { fix(it.text) }

        Toast.makeText(
            this,
            if (count == 0) "没找到「$from」" else "已替换 $count 处 —— 别忘了点「保存」",
            Toast.LENGTH_LONG,
        ).show()
    }

    private fun resetToDefault() {
        PersonaStore.clear(this)
        // 当前预设也跟着清空：否则下次切走再切回来，又会把改动"恢复"出来
        PersonaPresets.snapshotActive(this)
        Toast.makeText(this, "已恢复内置默认", Toast.LENGTH_SHORT).show()
        loadCurrent()
    }

    // ---------------------------------------------------------------- 人设预设

    /**
     * 重画预设列表。
     *
     * 用「● / ○」而不是 RadioButton：RadioButton 在点击时会自己翻转选中态，
     * 而我们希望"点当前生效那份"什么也不发生 —— 那一下翻转反倒会让界面和真相不一致。
     * 真相只有一个地方：PersonaPresets 里的 active 字段。
     */
    private fun refreshPresets() {
        presetList.removeAllViews()
        val list = PersonaPresets.list(this)
        val active = PersonaPresets.activeId(this)
        list.forEach { p ->
            val on = p.id == active
            val row = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
            }
            val label = TextView(this).apply {
                text = (if (on) "● " else "○ ") + p.name
                textSize = 13f
                setTextColor(getColor(if (on) R.color.ink else R.color.ink_soft))
                typeface = if (on) {
                    android.graphics.Typeface.create(
                        "sans-serif-medium", android.graphics.Typeface.NORMAL
                    )
                } else {
                    android.graphics.Typeface.DEFAULT
                }
                setPadding(0, dp(10), 0, dp(10))
                setOnClickListener { switchTo(p) }
            }
            row.addView(label, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            row.addView(inlineLink("重命名") { renamePreset(p) })
            row.addView(inlineLink("删除") { deletePreset(p) })
            presetList.addView(row)
        }
    }

    private fun switchTo(p: PersonaPresets.Preset) {
        if (p.id == PersonaPresets.activeId(this)) {
            refreshPresets()
            return
        }
        // 先落盘再切：不然"我刚改的东西"会在切换瞬间消失
        if (!persist(exitAfter = false)) return
        if (!PersonaPresets.activate(this, p.id)) {
            Toast.makeText(this, "切换失败：写不进 filesDir", Toast.LENGTH_LONG).show()
            return
        }
        // 重画整页最省事：样例/准则/情况三块都要换成另一份，逐个刷新容易漏
        recreate()
    }

    private fun newPreset() {
        val list = PersonaPresets.list(this)
        val input = EditText(this).apply {
            setText("人设 ${list.size + 1}")
            textSize = 14f
            setSelection(text.length)
        }
        AlertDialog.Builder(this)
            .setTitle("新建人设预设")
            .setMessage("内容是当前这份的副本，建好后再改。")
            .setView(input)
            .setPositiveButton("创建") { _, _ ->
                if (!persist(exitAfter = false)) return@setPositiveButton
                val name = input.text.toString().trim().ifEmpty { "未命名" }
                if (PersonaPresets.createFromCurrent(this, name) == null) {
                    Toast.makeText(this, "新建失败：写不进 filesDir", Toast.LENGTH_LONG).show()
                } else {
                    recreate()
                }
            }
            .setNegativeButton("取消", null)
            .show()
    }

    // ---------------------------------------------------------------- 导入

    /**
     * 选一份人设 JSON。
     *
     * 用 ACTION_OPEN_DOCUMENT（SAF）：用户自己选文件，不申请存储权限。
     * 不再传 EXTRA_MIME_TYPES：部分国产 ROM 会把 .json 识别成 application/octet-stream，
     * 传了 EXTRA_MIME_TYPES 会反过来覆盖通配 MIME 类型导致无法选择或读不到流；
     * 同时显式加 FLAG_GRANT_READ_URI_PERMISSION，失败时回退 ACTION_GET_CONTENT。
     */
    private fun pickPersonaFile() {
        val intent = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "*/*"
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        if (runCatching { startActivityForResult(intent, reqImport) }.isFailure) {
            val fallback = Intent(Intent.ACTION_GET_CONTENT).apply {
                addCategory(Intent.CATEGORY_OPENABLE)
                type = "*/*"
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            if (runCatching { startActivityForResult(fallback, reqImport) }.isFailure) {
                Toast.makeText(
                    this,
                    "这台设备没有文件选择器，可直接点「同步最新内置人设」",
                    Toast.LENGTH_LONG,
                ).show()
            }
        }
    }

    /**
     * 打开网页版工坊。
     *
     * 打不开时不能只 toast「打不开」——最可能的原因是构建时 assets 没同步进去
     * （本地直接跑 IDE、绕过了 preBuild 的 copy task），那时页面是一张白纸。
     * 所以失败文案要直接说出「重新构建一次」，否则用户只会反复点。
     */
    private fun openStudio() {
        // 带上当前人设的原文：不然工坊打开是内置示例，用户得先导出再导入才改得到自己那份。
        //
        // 取的是**预设原文**（config.personaJson，空则 assets/persona.json），
        // 不是合并后的 Persona —— 后者没有序列化方法，硬拼一份 JSON 反而会漏字段。
        // 代价：这一页里手改过的样例 / 准则不在里面。工坊那边只在"还没有内容"时
        // 才用它预填，所以不会盖掉工坊里改到一半的东西。
        val cfg = com.autoreply.app.core.AppConfig(this)
        val json = if (cfg.personaJson.isNotEmpty()) {
            cfg.personaJson
        } else {
            runCatching {
                assets.open("persona.json").bufferedReader().use { it.readText() }
            }.getOrDefault("")
        }
        val intent = Intent(this, StudioActivity::class.java)
            .putExtra(StudioActivity.EXTRA_PERSONA, json)
        if (runCatching { startActivity(intent) }.isFailure) {
            Toast.makeText(
                this,
                "打不开人设工坊。如果是本地构建的包，重新构建一次（网页在构建时复制进 assets）",
                Toast.LENGTH_LONG,
            ).show()
        }
    }

    /** 把 APK 内置的最新版本人设一键覆盖同步到同名预设（免卸载、免文件权限）。 */
    private fun confirmSyncBundled() {
        AlertDialog.Builder(this)
            .setTitle("同步最新内置人设")
            .setMessage(
                "会把 APK 里内置的最新人设（如「小陈大夫」「小张（淄博）」）更新到同名预设，缺失的会自动补齐。\n\n" +
                    "不会清空你的 API Key、设置和记忆库，其他自定义名字的预设也不受影响。"
            )
            .setPositiveButton("同步") { _, _ ->
                persist(exitAfter = false)
                val (updated, added) = PersonaPresets.syncBundled(this)
                if (updated + added == 0) {
                    Toast.makeText(this, "没有找到可同步的内置人设", Toast.LENGTH_SHORT).show()
                } else {
                    Toast.makeText(
                        this,
                        "已同步内置人设：更新 $updated 份，新增 $added 份",
                        Toast.LENGTH_LONG,
                    ).show()
                    recreate()
                }
            }
            .setNegativeButton("取消", null)
            .show()
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != reqImport || resultCode != RESULT_OK) return
        val uri = data?.data ?: return

        val readRes = runCatching {
            contentResolver.openInputStream(uri)?.use { it.bufferedReader().readText() }
        }
        val text = readRes.getOrNull()
        if (text.isNullOrBlank()) {
            val err = readRes.exceptionOrNull()?.let {
                "${it.javaClass.simpleName}: ${it.message.orEmpty()}"
            }?.take(60) ?: "文件为空或系统未授读取权限"
            Toast.makeText(
                this,
                "读不到文件内容（$err）；也可直接点「同步最新内置人设」",
                Toast.LENGTH_LONG,
            ).show()
            return
        }
        // 人设是纯文本，超过 200KB 基本是选错文件；先拦，别把主线程读死
        if (text.length > 200_000) {
            Toast.makeText(this, "文件太大（>200KB），这不像人设 JSON", Toast.LENGTH_LONG).show()
            return
        }
        val persona = PersonaPresets.parsePersonaText(text)
        if (persona == null) {
            Toast.makeText(
                this,
                "这份文件里没有可用人设：identity / few_shot / knowledge / rules 至少要有一样",
                Toast.LENGTH_LONG,
            ).show()
            return
        }
        // 先把这一页的改动存回当前预设。**不看返回值**：导入是整份替换，
        // 真存不下去的情况只有"整页是空的"，那种内容本来也没什么可保的；
        // 拦在这里只会让人看到"选了文件却什么都没发生"。
        persist(exitAfter = false)

        // 没有 identity = 这是一份「话术包」（只含样例 / 情况 / 准则）。
        // 那种文件不能当整套人设导入 —— 否则 identity 会回落成通用默认，
        // 名字、年龄、职业全没了。这里改成合并进当前预设，身份和语气不动。
        if (persona.optString("identity", "").trim().isEmpty()) {
            askTalkPack(persona)
            return
        }

        val name = persona.optString("name", "").trim().ifEmpty { "导入的人设" }
        // 覆盖层清空：这份 JSON 自己带着样例 / 准则 / 情况，留着旧的会串味
        val id = PersonaPresets.insert(this, name, persona.toString(2), JSONObject(), activate = true)
        if (id == null) {
            Toast.makeText(this, "导入失败：写不进 filesDir", Toast.LENGTH_LONG).show()
            return
        }
        // 把条数一起报出来：这是"导入成功、内容进对地方"最直接的证据 ——
        // 光一句"已导入"，用户还得自己去翻页面数条目才敢信。
        val kn = persona.optJSONArray("knowledge")?.length() ?: 0
        val sh = persona.optJSONArray("few_shot")?.length() ?: 0
        val ru = persona.optJSONArray("rules")?.length() ?: 0
        Toast.makeText(
            this,
            "已存成预设「$name」：$kn 条情况 / $sh 条样例 / $ru 条准则，现在是当前人设",
            Toast.LENGTH_LONG,
        ).show()
        recreate()
    }

    /**
     * 导入的是「话术包」（文件里没有 identity）时，问一句：替换还是追加。
     *
     * 为什么要区分：整套人设导入会新建一份预设；而"我只改了话术"这种文件
     * 如果也走新建，identity 会回落成通用默认（名字、年龄、职业全丢）。
     * 所以这类文件一律合并进**当前**预设，只动它带来的那几项。
     */
    private fun askTalkPack(pack: JSONObject) {
        val sh = pack.optJSONArray("few_shot")?.length() ?: 0
        val kn = pack.optJSONArray("knowledge")?.length() ?: 0
        val ru = pack.optJSONArray("rules")?.length() ?: 0
        if (sh + kn + ru == 0) {
            Toast.makeText(this, "文件里没有问题 / 情况 / 准则，没什么可导入的", Toast.LENGTH_LONG).show()
            return
        }
        AlertDialog.Builder(this)
            .setTitle("这是话术包，不是整套人设")
            .setMessage(
                "文件里没有「我是谁」，只有 $kn 条情况 / $sh 条样例 / $ru 条准则。\n\n" +
                    "替换：这几项用文件里的内容覆盖当前预设。\n" +
                    "追加：保留现有的，把文件里的接在后面（重复的自动去掉）。\n\n" +
                    "两种都不动身份和语气。"
            )
            .setPositiveButton("替换") { _, _ -> applyTalkPack(pack, append = false) }
            .setNeutralButton("追加") { _, _ -> applyTalkPack(pack, append = true) }
            .setNegativeButton("取消", null)
            .show()
    }

    /**
     * 把话术包写进当前预设的覆盖层。
     *
     * 直接改原始 JSON 而不是走 `PersonaStore.save(...)`：
     * 那个方法要求把四项都传齐，这里只想动文件里出现的那几项 ——
     * 没出现的（比如只给了样例、没给准则）应该原样保留。
     */
    private fun applyTalkPack(pack: JSONObject, append: Boolean) {
        val raw = PersonaStore.readRaw(this) ?: JSONObject()
        var fields = 0
        pack.optJSONArray("few_shot")?.let { add ->
            val cur = if (append) raw.optJSONArray("few_shot") ?: JSONArray() else JSONArray()
            raw.put("few_shot", mergeShots(cur, add))
            fields++
        }
        pack.optJSONArray("rules")?.let { add ->
            val cur = if (append) raw.optJSONArray("rules") ?: JSONArray() else JSONArray()
            raw.put("rules", mergeTexts(cur, add))
            fields++
        }
        pack.optJSONArray("knowledge")?.let { add ->
            val cur = if (append) raw.optJSONArray("knowledge") ?: JSONArray() else JSONArray()
            raw.put("knowledge", mergeKnowledge(cur, add))
            fields++
        }
        if (fields == 0) {
            Toast.makeText(this, "文件里没有可合并的字段", Toast.LENGTH_LONG).show()
            return
        }
        if (!PersonaStore.writeRaw(this, raw)) {
            Toast.makeText(this, "写入失败：filesDir 不可写", Toast.LENGTH_LONG).show()
            return
        }
        // 覆盖层变了要立刻存回当前预设，否则切走再切回来会还原
        PersonaPresets.snapshotActive(this)
        Toast.makeText(
            this,
            if (append) "已追加到当前预设" else "已用文件里的内容替换当前预设的话术",
            Toast.LENGTH_SHORT,
        ).show()
        recreate()
    }

    /** 问答样例：按「问 + 答」去重，同一句问话的不同答法都保留。 */
    private fun mergeShots(cur: JSONArray, add: JSONArray): JSONArray {
        val out = JSONArray()
        val seen = HashSet<String>()
        for (arr in arrayOf(cur, add)) {
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                val q = o.optString("q", "").trim()
                val a = o.optString("a", "").trim()
                if (q.isEmpty() || a.isEmpty()) continue
                // 分隔符用 U+241F：正文里不会出现，避免 "ab"+"c" 与 "a"+"bc" 撞车
                if (seen.add(q + "\u241F" + a)) out.put(JSONObject().put("q", q).put("a", a))
            }
        }
        return out
    }

    private fun mergeTexts(cur: JSONArray, add: JSONArray): JSONArray {
        val out = JSONArray()
        val seen = HashSet<String>()
        for (arr in arrayOf(cur, add)) {
            for (i in 0 until arr.length()) {
                val t = arr.optString(i, "").trim()
                if (t.isNotEmpty() && seen.add(t)) out.put(t)
            }
        }
        return out
    }

    /** 情况：同一个话题只留一条（追加时以现有那条为准，避免两套说法互相打架）。 */
    private fun mergeKnowledge(cur: JSONArray, add: JSONArray): JSONArray {
        val out = JSONArray()
        val seen = HashSet<String>()
        for (arr in arrayOf(cur, add)) {
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                val topic = o.optString("topic", "").trim()
                val answer = o.optString("answer", "").trim()
                if (topic.isEmpty() || answer.isEmpty()) continue
                if (seen.add(topic)) out.put(JSONObject().put("topic", topic).put("answer", answer))
            }
        }
        return out
    }

    /**
     * 编辑「当前预设」的整份人设 JSON。
     *
     * 为什么还要留这个入口：语气（formal / length / emoji / 口头禅）、边界、禁忌词
     * 在 personaJson 里，本页没有为它们各做一个控件 —— 但也不能因为设置页隐藏了
     * 那个框就没有入口。用弹窗而不是常驻大框：这些是偶尔改一次的东西。
     *
     * 校验只要求"是合法 JSON"：允许只写 tone（比如只想换口头禅），
     * 不像导入那样强制要有 identity / 样例。
     */
    private fun editPersonaJson() {
        val et = EditText(this).apply {
            setText(AppConfig(this@PersonaActivity).personaJson)
            textSize = 12f
            typeface = android.graphics.Typeface.MONOSPACE
            gravity = Gravity.TOP
            setPadding(dp(12), dp(12), dp(12), dp(12))
            maxLines = 16
            minHeight = dp(320)
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE
        }
        AlertDialog.Builder(this)
            .setTitle("人设 JSON（当前预设）")
            .setMessage("留空 = 回到内置那份。身份 / 情况 / 样例 / 准则请用上面的输入框，这里重复写会被上面的覆盖。")
            .setView(ScrollView(this).apply { addView(et) })
            .setPositiveButton("保存") { _, _ ->
                val text = et.text.toString().trim()
                if (text.isNotEmpty() && runCatching { JSONObject(text) }.isFailure) {
                    Toast.makeText(this, "这段不是合法 JSON，没有保存", Toast.LENGTH_LONG).show()
                    return@setPositiveButton
                }
                AppConfig(this).personaJson = text
                // 当前预设也跟着更新，否则切走再切回来会还原成旧的那份
                persist(exitAfter = false)
                recreate()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun renamePreset(p: PersonaPresets.Preset) {
        val input = EditText(this).apply {
            setText(p.name)
            textSize = 14f
            setSelection(text.length)
        }
        AlertDialog.Builder(this)
            .setTitle("重命名")
            .setView(input)
            .setPositiveButton("确定") { _, _ ->
                val name = input.text.toString().trim().ifEmpty { "未命名" }
                if (PersonaPresets.rename(this, p.id, name)) refreshPresets()
                else Toast.makeText(this, "重命名失败", Toast.LENGTH_SHORT).show()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun deletePreset(p: PersonaPresets.Preset) {
        if (PersonaPresets.list(this).size <= 1) {
            Toast.makeText(this, "至少保留一份人设", Toast.LENGTH_SHORT).show()
            return
        }
        val wasActive = p.id == PersonaPresets.activeId(this)
        AlertDialog.Builder(this)
            .setTitle("删除「${p.name}」")
            .setMessage(
                if (wasActive) "它是当前生效的那份，删掉后会自动切到另一份。"
                else "删掉后不可恢复。"
            )
            .setPositiveButton("删除") { _, _ ->
                if (!PersonaPresets.remove(this, p.id)) {
                    Toast.makeText(this, "删除失败", Toast.LENGTH_SHORT).show()
                } else if (wasActive) {
                    // 生效内容变了，整页得重读
                    recreate()
                } else {
                    refreshPresets()
                }
            }
            .setNegativeButton("取消", null)
            .show()
    }

    // ---------------------------------------------------------------- 行

    private fun addShotRow(q: String, a: String) {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(3), 0, dp(3))
        }
        val qEt = rowInput(q, "对方说")
        val aEt = rowInput(a, "我回")
        val del = deleteButton {
            shots.firstOrNull { it.q === qEt }?.let { shots.remove(it) }
            shotList.removeView(row)
        }
        row.addView(qEt, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(aEt, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply { marginStart = dp(6) })
        row.addView(del, LinearLayout.LayoutParams(dp(36), ViewGroup.LayoutParams.WRAP_CONTENT))
        shotList.addView(row)
        shots.add(ShotRow(qEt, aEt, row))
    }

    private fun addKnowledgeRow(topic: String, answer: String) {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(3), 0, dp(3))
        }
        val topicEt = rowInput(topic, "哪方面（工作/住哪/爱吃）")
        val answerEt = rowInput(answer, "具体怎么说")
        val del = deleteButton {
            knowledge.firstOrNull { it.topic === topicEt }?.let { knowledge.remove(it) }
            knowledgeList.removeView(row)
        }
        row.addView(topicEt, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(answerEt, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 2f).apply { marginStart = dp(6) })
        row.addView(del, LinearLayout.LayoutParams(dp(36), ViewGroup.LayoutParams.WRAP_CONTENT))
        knowledgeList.addView(row)
        knowledge.add(KnowledgeRow(topicEt, answerEt, row))
    }

    private fun addRuleRow(rule: String) {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(3), 0, dp(3))
        }
        val et = rowInput(rule, "一句话一条", single = false)
        val del = deleteButton {
            rules.firstOrNull { it.text === et }?.let { rules.remove(it) }
            ruleList.removeView(row)
        }
        row.addView(et, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(del, LinearLayout.LayoutParams(dp(36), ViewGroup.LayoutParams.WRAP_CONTENT))
        ruleList.addView(row)
        rules.add(RuleRow(et, row))
    }

    // ---------------------------------------------------------------- UI 小工具
    //
    // 视觉 token 全部复用首页 / 设置页那一套（TextDisplay / TextNote /
    // PrimaryButton / OutlineButton / bg_input）。三页共用一组地基才像一个 App。

    private fun title(t: String) = TextView(this).apply {
        text = t
        setTextAppearance(R.style.TextDisplay)
        setPadding(0, dp(16), 0, dp(8))
    }

    /** 等宽小标签：11sp + 0.12 字距，和设置页的字段名同一套语气。 */
    private fun mono(text: String) = TextView(this).apply {
        this.text = text
        textSize = 11f
        typeface = android.graphics.Typeface.MONOSPACE
        letterSpacing = 0.12f
        setTextColor(getColor(R.color.ink_faint))
        includeFontPadding = false
    }

    /** 段落头：01 ──── 标题。编号自动递增。 */
    private fun section(t: String): ViewGroup {
        sectionIndex++
        return LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(28), 0, dp(10))
            addView(mono("%02d".format(sectionIndex)).apply {
                setTextColor(getColor(R.color.ink))
            })
            addView(View(this@PersonaActivity).apply {
                layoutParams = LinearLayout.LayoutParams(0, dp(1), 1f).apply {
                    marginStart = dp(10)
                    marginEnd = dp(10)
                }
                setBackgroundColor(getColor(R.color.rule))
            })
            addView(mono(t))
        }
    }

    private fun note(t: String) = TextView(this).apply {
        text = t
        textSize = 12f
        setTextColor(getColor(R.color.ink_soft))
        setLineSpacing(dp(3).toFloat(), 1f)
        setPadding(0, dp(2), 0, dp(8))
    }

    /** 名字沿用历史（原来是 borderless），视觉上已经是描边按钮。 */
    private fun ghostButton(label: String, onClick: () -> Unit) =
        Button(this, null, 0, R.style.OutlineButton).apply {
            text = label
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(38)
            ).apply { topMargin = dp(10) }
            setOnClickListener { onClick() }
        }

    /** 实心按钮：整页只有「保存」。 */
    private fun primary(label: String, onClick: () -> Unit) =
        Button(this, null, 0, R.style.PrimaryButton).apply {
            text = label
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(48)
            ).apply { topMargin = dp(24) }
            setOnClickListener { onClick() }
        }

    /** 删除：纸感体系里最弱的一级，纯文字，不给它按钮的重量。 */
    private fun deleteButton(onClick: () -> Unit) = TextView(this).apply {
        text = "×"
        textSize = 16f
        gravity = Gravity.CENTER
        setTextColor(getColor(R.color.ink_faint))
        setPadding(0, dp(8), 0, dp(8))
        setOnClickListener { onClick() }
    }

    /** 行内文字链（重命名 / 删除）：比按钮轻，但还有明确的可点区域。 */
    private fun inlineLink(label: String, onClick: () -> Unit) = TextView(this).apply {
        text = label
        textSize = 12f
        setTextColor(getColor(R.color.ink_soft))
        setPadding(dp(12), dp(10), 0, dp(10))
        setOnClickListener { onClick() }
    }

    /** 行内输入框：和设置页同一个底样式，否则来回切两页一眼就看出是两个人的活。 */
    private fun rowInput(value: String, hintText: String, single: Boolean = true) =
        EditText(this).apply {
            setText(value)
            hint = hintText
            textSize = 13f
            setTextColor(getColor(R.color.ink))
            setHintTextColor(getColor(R.color.ink_faint))
            setBackgroundResource(R.drawable.bg_input)
            setPadding(dp(10), dp(8), dp(10), dp(8))
            if (single) {
                setSingleLine()
            } else {
                maxLines = 3
                scrollableInside()
            }
        }

    /**
     * 让多行输入框在 ScrollView 里**自己滚**（和设置页同一套补丁）。
     *
     * 不补的话手指一落在框上，外层 ScrollView 就把滑动事件抢走 ——
     * 身份写了三段、或者框里内容超过可见高度时，既看不全也滑不动。
     * 只对多行框生效：单行框也这么干的话，整页会在那一行上卡住划不动。
     */
    private fun EditText.scrollableInside() = apply {
        isVerticalScrollBarEnabled = true
        scrollBarStyle = ScrollView.SCROLLBARS_INSIDE_INSET
        setOnTouchListener { view, e ->
            when (e.actionMasked) {
                android.view.MotionEvent.ACTION_DOWN ->
                    view.parent?.requestDisallowInterceptTouchEvent(true)
                android.view.MotionEvent.ACTION_UP,
                android.view.MotionEvent.ACTION_CANCEL ->
                    view.parent?.requestDisallowInterceptTouchEvent(false)
            }
            false
        }
    }

    private fun space(h: Int) = TextView(this).apply { height = dp(h) }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()
}
