package com.autoreply.app.core.persona

import android.content.Context
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.llm.ReplyEngine
import org.json.JSONObject

/**
 * 声音体检：把「像不像人」拆成六个能数的数，**在手机上直接看**。
 *
 * ## 为什么搬进 App
 *
 * 这套判据原来只有 PC 上的 `tools/voice_profile.py`（网页工坊里另有一份 JS）。可是
 * 改示范句这件事本来就在手机上做 —— 人设页的「问答样例」就是，改完却要开电脑才能
 * 知道声音有没有跑偏。要跨设备的检查，最后都会没人跑。
 *
 * ## 为什么 App 这份是真源，不是第三份抄件
 *
 * PC 侧那份只能从 `.kt` 源码用正则抽词表、再复刻判定（`load_rules`）。抽错了就是
 * 假绿灯 —— `verify_studio_sync.py` 第一版就读到了注释里的常量，把代码里的值改错
 * 也照样报 ok。这里不需要抽：直接调 [Emotion.moodOf]（对方这句话什么情绪）和
 * [ReplyEngine.oocOf]（这句会不会被自己拦下重写）。所以**对账不一致时，先怀疑
 * 基线，不是怀疑 App**。
 *
 * 基线在 `assets/voice_golden.json`，由 `tools/export_voice_golden.py` 生成；
 * 报告最后一行会把它和这里算的逐项比一遍。这不是单元测试的替代品（本机没有 JDK，
 * Kotlin 一行都编译不了），但它有个测试没有的好处：用户点一下就能看到。
 *
 * ## 它只回答一件事
 *
 * **声明和示范是否一致**，不是「回复好不好」。模型学的是 `few_shot` / `dialogues`
 * 里那几十条示范，不是 `emoji:18` 这种整数；两者打架时示范永远赢。所以「声明了
 * 偶尔带表情、示范一条没有」才是要修的地方 —— 而人本能会去把数字调大。
 */
object VoiceCheck {

    enum class Level { BAD, WARN, OK, INFO }

    class Issue(val level: Level, val text: String)

    data class Report(
        val name: String,
        val samples: Int,
        val lenMean: Double,
        val lenMedian: Int,
        val lenP90: Int,
        val lenMax: Int,
        val qPct: Double,
        val moodPer100: Double,
        val topMood: String,
        val emojiPct: Double,
        val exclaimPct: Double,
        val wavePct: Double,
        val ellipsisPct: Double,
        val periodPct: Double,
        /** 没有 dialogues 时量不到连发，为 null */
        val burstSinglePct: Double?,
        val burstMaxRun: Int?,
        val oocDirty: Int,
        val issues: List<Issue>,
        /** 与命令行基线的对账结果；不是内置人设时为 null */
        val golden: String? = null,
    ) {
        val bad: Int get() = issues.count { it.level == Level.BAD }
        val warn: Int get() = issues.count { it.level == Level.WARN }

        /** 给人看的整屏文字。刻意分行、不列表格 —— 手机上横向空间不够。 */
        fun text(): String = buildString {
            appendLine("$name · $samples 条我方示范")
            // 结论先给，数字在下面 —— 反过来人只会看到一堆百分比，不知道要不要改
            val badN = issues.count { it.level == Level.BAD }
            val warnN = issues.count { it.level == Level.WARN }
            val warnDesc = if (warnN > 0) "另有 $warnN 处提示" else "没有其他提示"
            when {
                badN > 0 -> appendLine("✕ $badN 处必现降质，$warnDesc")
                warnN > 0 -> appendLine("· $warnN 处提示，没有必现降质")
                else -> appendLine("✓ 声明和示范对得上，没有发现问题")
            }
            appendLine()
            appendLine("句长   均 ${n1(lenMean)} · 中位 $lenMedian · p90 $lenP90 · 最长 $lenMax")
            val single = burstSinglePct
            if (single == null) {
                appendLine("分段   （没有多轮对话切片，量不到连发）")
            } else {
                appendLine("分段   单发 ${p0(single)} · 最长连发 ${burstMaxRun ?: 0} 条")
            }
            appendLine("问句   ${p0(qPct)}")
            val moodDesc = if (topMood.isEmpty()) "（一个都没有）" else "（$topMood）"
            appendLine("语气词 ${n1(moodPer100)} 个/百字$moodDesc")
            appendLine("表情   ${p0(emojiPct)} · 叹号 ${p0(exclaimPct)}")
            appendLine("标点   波浪 ${p0(wavePct)} · 省略 ${p0(ellipsisPct)} · 句号收尾 ${p0(periodPct)}")
            appendLine()
            for (i in issues) {
                appendLine(mark(i.level) + i.text)
            }
            val note = golden
            if (note != null) {
                appendLine()
                appendLine(note)
            }
        }
    }

    /**
     * 算一份体检。没有任何我方示范时返回 null —— 那时候六个维度全是 0/0，
     * 报出来只会让人以为自己坏了。
     */
    fun of(ctx: Context, persona: Persona): Report? {
        val lines = samplesOf(persona)
        if (lines.isEmpty()) return null

        val cfg = AppConfig(ctx)
        val cap = cfg.maxReplyChars
        val n = lines.size

        // ---- 六维 ----
        val lens = lines.map { it.length }  // Kotlin 的 String.length 就是 UTF-16 单元数
        val sorted = lens.sorted()
        val p90 = sorted[p90Index(n)]
        val mean = lens.sum().toDouble() / n

        val qCount = lines.count {
            Q_END.containsMatchIn(it) || Q_STRONG.containsMatchIn(it) || Q_WEAK.containsMatchIn(it)
        }
        val emojiCount = lines.count { hasEmoji(it) }
        val exclaimCount = lines.count { it.contains('！') || it.contains('!') }
        val waveCount = lines.count { it.contains('~') || it.contains('～') }
        val ellipsisCount = lines.count { it.contains("…") || it.contains("...") }
        val periodCount = lines.count { it.trimEnd().endsWith("。") }

        val moodTotal = lens.sum()
        var moodHits = 0
        val counts = ArrayList<Pair<String, Int>>()
        for (w in MOOD_WORDS) {
            val c = countOf(lines, w)
            if (c > 0) counts.add(w to c)
            moodHits += c
        }
        counts.sortWith(compareByDescending<Pair<String, Int>> { it.second }.thenBy { it.first })
        val topMood = counts.take(3).joinToString(" ") { "${it.first}×${it.second}" }

        val moodPer100 = if (moodTotal == 0) 0.0 else 100.0 * moodHits / moodTotal
        val pEmoji = 100.0 * emojiCount / n
        val pExclaim = 100.0 * exclaimCount / n
        val pWave = 100.0 * waveCount / n
        val pEllipsis = 100.0 * ellipsisCount / n
        val pPeriod = 100.0 * periodCount / n
        val pQ = 100.0 * qCount / n

        val burst = burstOf(persona)

        // ---- 检查项 ----
        val issues = ArrayList<Issue>()

        // C1 唯一判「必现降质」的一条：超了会被 ReplyEngine 截断，先掉的是尾句的语气词
        if (p90 > cap) {
            issues.add(Issue(Level.BAD, "示范句 p90 $p90 字 > 上限 $cap 字：学到的长句会被截断，语气先丢"))
        } else {
            issues.add(Issue(Level.OK, "字数上限 $cap 字：示范 p90 $p90 字，装得下"))
        }

        // C2 表情的声明档位 vs 示范率。区间刻意放松：说「偶尔一两个」的人，
        // 示范里 3%~35% 都算说得到做得到；声明「可以自然带点」却一条都没有才是问题。
        val band = persona.emojiBand()
        val lo: Double
        val hi: Double
        if (band.contains("不用")) {
            lo = 0.0; hi = 0.0
        } else if (band.contains("偶尔")) {
            lo = 3.0; hi = 35.0
        } else {
            lo = 15.0; hi = 100.0
        }
        if (pEmoji <= hi && (pEmoji >= lo || persona.tone.emoji <= 10)) {
            issues.add(Issue(Level.OK, "表情：声明「$band」（${persona.tone.emoji}），示范 ${p0(pEmoji)}"))
        } else {
            issues.add(
                Issue(Level.WARN, "表情：声明「$band」（${persona.tone.emoji}），示范 ${p0(pEmoji)} —— 模型照抄示范，声明落不了地"),
            )
        }

        // C3 情绪档位开了、示范里却一条情绪标记都没有
        if (persona.allowsExclaim() && exclaimCount == 0) {
            issues.add(
                Issue(Level.WARN, "情绪：emotion=${persona.tone.emotion} 允许夸张，但示范里 0 条带感叹号（靠 Emotion 段兜底）"),
            )
        } else {
            issues.add(Issue(Level.OK, "情绪：emotion=${persona.tone.emotion}，示范带感叹号 ${p0(pExclaim)}"))
        }

        // C4 口头禅写了却几乎不出现 —— 口头禅是声音的锚点，示范里没有就学不到
        val catch = persona.tone.catchphrases.filter { it.isNotEmpty() }
        if (catch.isNotEmpty()) {
            val hit = lines.count { line -> catch.any { line.contains(it) } }
            val pct = 100.0 * hit / n
            if (pct < 10) {
                issues.add(
                    Issue(Level.WARN, "口头禅：声明 ${catch.size} 条，示范只覆盖 ${p0(pct)}（模型会当成没用的话）"),
                )
            } else {
                issues.add(Issue(Level.OK, "口头禅：声明 ${catch.size} 条，示范覆盖 ${p0(pct)}"))
            }
        }

        // C5 真人在微信里几乎不打句号，句号收尾比例高是「AI 味」最直接的来源之一
        if (pPeriod > 25) {
            issues.add(Issue(Level.WARN, "句末句号 ${p0(pPeriod)} —— 真人聊天很少这么整齐"))
        } else {
            issues.add(Issue(Level.OK, "句末句号 ${p0(pPeriod)}（像人打的字）"))
        }

        // ---- 情绪覆盖：对方这句话带什么情绪，有没有一条示范教怎么接 ----
        // 判据直接用 [Emotion.moodOf]，和真机同一条分支，不另抄词表。
        val moodCounts = LinkedHashMap<Emotion.Mood, Int>()
        val moodExamples = LinkedHashMap<Emotion.Mood, MutableList<String>>()
        for (f in persona.fewShot) {
            // 空问题也计入（落到 NEUTRAL），和 PC 那份一个口径 —— 不然少了空行的人设
            // 会算出不同的 NEUTRAL 条数，对账时莫名其妙报不一致。
            val m = Emotion.moodOf(f.q)
            moodCounts[m] = (moodCounts[m] ?: 0) + 1
            if (f.q.isNotBlank()) moodExamples.getOrPut(m) { ArrayList() }.add(f.q)
        }
        if (persona.fewShot.size < 8) {
            issues.add(Issue(Level.INFO, "只有 ${persona.fewShot.size} 条问答，样本太少，覆盖检查跳过"))
        } else {
            val labels = listOf(
                Emotion.Mood.TIRED to "累/忙",
                Emotion.Mood.ANNOYED to "烦/气",
                Emotion.Mood.SAD to "难受/委屈",
                Emotion.Mood.HAPPY to "高兴",
                Emotion.Mood.COLD to "回得很淡",
            )
            for ((m, human) in labels) {
                val got = moodCounts[m] ?: 0
                // 「必须有一条」跟 needsComfort 走，另加 HAPPY：
                // 光会接坏情绪、不会跟着高兴，是另一种不像人。
                val must = Emotion.needsComfort(m) || m == Emotion.Mood.HAPPY
                if (got > 0) {
                    val eg = moodExamples[m].orEmpty().take(2).joinToString("、") { "「$it」" }
                    issues.add(Issue(Level.OK, "$human  $got 条  例：$eg"))
                } else if (must) {
                    issues.add(Issue(Level.WARN, "$human  0 条 —— 这种时候该先接住，但没有一条示范"))
                }
            }

            // 该接住的时候示范却在盘问。这条查的不是「示范好不好」，是
            // **示范有没有和机制相反** —— needsComfort 的语义是「不给建议、不提问」。
            for (f in persona.fewShot) {
                val m = Emotion.moodOf(f.q)
                if (!Emotion.needsComfort(m)) continue
                val qs = f.a.count { it == '？' || it == '?' }
                if (qs >= 2) {
                    val who = humanOf(m)
                    issues.add(Issue(Level.WARN, "$who「${f.q}」→「${f.a}」：这种时候连问 $qs 个问题"))
                }
            }
        }

        // ---- 示范句 vs App 自己的破功检测 ----
        // 示范句不是发给对方的，是模型模仿的对象。示范里写波浪号，模型就学波浪号，
        // 而 oocOf 见波浪号无条件打回 —— 于是每条生成多花一次重写，重写那版还更拘谨。
        val engine = ReplyEngine(cfg, persona)
        val dirty = ArrayList<String>()
        for (x in lines) {
            val why = engine.oocOf(x, "", burst = true)
            if (why != null) dirty.add("「$x」：$why")
        }
        if (dirty.isEmpty()) {
            issues.add(Issue(Level.OK, "${lines.size} 条示范都过得了破功检测"))
        } else {
            for (d in dirty.take(3)) {
                issues.add(Issue(Level.WARN, "$d —— 示范教了这个写法，真机每条都要多花一次重写"))
            }
            if (dirty.size > 3) {
                issues.add(Issue(Level.WARN, "另有 ${dirty.size - 3} 条同类"))
            }
        }

        val base = Report(
            name = persona.name,
            samples = n,
            lenMean = mean,
            lenMedian = sorted[n / 2],
            lenP90 = p90,
            lenMax = sorted[n - 1],
            qPct = pQ,
            moodPer100 = moodPer100,
            topMood = topMood,
            emojiPct = pEmoji,
            exclaimPct = pExclaim,
            wavePct = pWave,
            ellipsisPct = pEllipsis,
            periodPct = pPeriod,
            burstSinglePct = burst?.first,
            burstMaxRun = burst?.second,
            oocDirty = dirty.size,
            issues = issues,
        )
        return base.copy(golden = goldenNote(ctx, persona, base, moodCounts))
    }

    // ---------------------------------------------------------------- 基线对账

    /**
     * 和 PC 侧的基线比一遍。
     *
     * 三份实现（Kotlin / Python / JS）必然漂，而漂了不报错，只会出现「手机说绿、
     * 命令行说红」，然后三边都不被信任。这里让它漂在明处。
     *
     * 不是内置人设、或基线文件缺失时返回 null（不假装对过账）。
     */
    private fun goldenNote(ctx: Context, persona: Persona, r: Report, moods: Map<Emotion.Mood, Int>): String? {
        val g = runCatching {
            val text = ctx.assets.open("voice_golden.json").bufferedReader().use { it.readText() }
            JSONObject(text).optJSONObject("personas")?.optJSONObject(persona.name)
        }.getOrNull() ?: return null

        val diff = ArrayList<String>()
        fun num(key: String, mine: Double) {
            if (!g.has(key)) return
            val want = g.optDouble(key, Double.NaN)
            if (want.isNaN()) return
            if (Math.abs(want - mine) > 0.06) diff.add("$key ${n1(mine)} vs ${n1(want)}")
        }
        fun whole(key: String, mine: Int) {
            if (!g.has(key)) return
            val want = g.optInt(key, -1)
            if (want != mine) diff.add("$key $mine vs $want")
        }

        num("len_mean", r.lenMean)
        whole("len_median", r.lenMedian)
        whole("len_p90", r.lenP90)
        whole("len_max", r.lenMax)
        whole("samples", r.samples)
        num("q_pct", r.qPct)
        num("mood_per100", r.moodPer100)
        num("emoji_pct", r.emojiPct)
        num("exclaim_pct", r.exclaimPct)
        num("wave_pct", r.wavePct)
        num("ellipsis_pct", r.ellipsisPct)
        num("period_pct", r.periodPct)
        whole("ooc_dirty", r.oocDirty)
        r.burstMaxRun?.let { whole("burst_max_run", it) }

        val gm = g.optJSONObject("moods")
        if (gm != null) {
            for (m in listOf(
                Emotion.Mood.TIRED, Emotion.Mood.ANNOYED, Emotion.Mood.SAD,
                Emotion.Mood.HAPPY, Emotion.Mood.COLD, Emotion.Mood.NEUTRAL,
            )) {
                val key = m.name
                val mine = moods[m] ?: 0
                val want = gm.optInt(key, 0)
                if (mine != want) diff.add("$key $mine vs $want")
            }
        }

        return if (diff.isEmpty()) {
            "· 与命令行基线一致（${r.samples} 条 / 均长 ${n1(r.lenMean)} / p90 ${r.lenP90}）"
        } else {
            "! 与命令行基线不一致：${diff.joinToString("、")}\n" +
                "  先怀疑基线：它是从 .kt 源码正则抽词表复刻的，这里调的是真函数。"
        }
    }

    // ---------------------------------------------------------------- 统计

    /** 我方输出样本：问答的答案 + 多轮切片里我方每一条。 */
    private fun samplesOf(p: Persona): List<String> {
        val out = ArrayList<String>()
        for (f in p.fewShot) {
            val a = f.a.trim()
            if (a.isNotEmpty()) out.add(a)
        }
        for (d in p.dialogues) {
            for (t in d.turns) {
                if (t.fromOther) continue
                val s = t.text.trim()
                if (s.isNotEmpty()) out.add(s)
            }
        }
        return out
    }

    /**
     * 连发习惯：「我方连续说了几条」。
     *
     * 最容易被忽略的一维 —— 一份示范全是「一问一答」的人设，模型就永远不会自己
     * 补一句，而真人经常把「嗯」「今天加班到九点」拆两条发。
     */
    private fun burstOf(p: Persona): Pair<Double, Int>? {
        val runs = ArrayList<Int>()
        for (d in p.dialogues) {
            var run = 0
            for (t in d.turns) {
                if (t.fromOther) {
                    if (run > 0) runs.add(run)
                    run = 0
                } else {
                    run++
                }
            }
            if (run > 0) runs.add(run)
        }
        if (runs.isEmpty()) return null
        val single = runs.count { it == 1 }
        return 100.0 * single / runs.size to (runs.maxOrNull() ?: 0)
    }

    private fun countOf(lines: List<String>, w: String): Int {
        var total = 0
        for (s in lines) {
            var i = 0
            while (true) {
                val at = s.indexOf(w, i)
                if (at < 0) break
                total++
                i = at + w.length
            }
        }
        return total
    }

    /** 表情：基础表情 + 颜文字常用符号 + 变体选择符。按 code point 判，代理对不会被拆开。 */
    private fun hasEmoji(s: String): Boolean {
        var i = 0
        while (i < s.length) {
            val cp = s.codePointAt(i)
            if ((cp in 0x1F300..0x1FAFF) || (cp in 0x2600..0x27BF) ||
                (cp in 0x2190..0x21FF) || cp == 0xFE0F || cp == 0x2764
            ) {
                return true
            }
            i += Character.charCount(cp)
        }
        return false
    }

    /**
     * p90 的下标，和 Python 那份逐字对齐。
     *
     * Python 写的是 `int(round(n * 0.9)) - 1`，而 **Python 的 round 是"四舍六入五成双"**
     * （n=5 时 round(4.5)=4），Kotlin 的 Math.round 是"五入"（=5）。这个差异只在
     * n*0.9 恰好落在 .5 上时出现 —— 也就是 n=5、15、25… 的少数人设，两边会差一格，
     * 然后对账报一个看不懂的 p90 不一致。
     */
    private fun p90Index(n: Int): Int {
        val x = n * 0.9
        val floor = Math.floor(x)
        val diff = x - floor
        val rounded = when {
            diff > 0.5 -> floor + 1.0
            diff < 0.5 -> floor
            else -> if (floor.toLong() % 2L == 0L) floor else floor + 1.0
        }
        return Math.min(n - 1, Math.max(0, rounded.toInt() - 1))
    }

    private fun humanOf(m: Emotion.Mood): String = when (m) {
        Emotion.Mood.TIRED -> "累/忙"
        Emotion.Mood.ANNOYED -> "烦/气"
        Emotion.Mood.SAD -> "难受/委屈"
        Emotion.Mood.HAPPY -> "高兴"
        Emotion.Mood.COLD -> "回得很淡"
        Emotion.Mood.NEUTRAL -> "陈述"
    }

    // ---------------------------------------------------------------- 显示

    private fun mark(l: Level): String = when (l) {
        Level.BAD -> "✕ "
        Level.WARN -> "! "
        Level.OK -> "✓ "
        Level.INFO -> "· "
    }

    private fun n1(x: Double): String {
        val v = Math.round(x * 10.0) / 10.0
        return if (v == Math.floor(v) && !v.isInfinite()) v.toInt().toString() else v.toString()
    }

    private fun p0(x: Double?): String {
        if (x == null) return "—"
        return Math.round(x).toString() + "%"
    }

    /** 语气词：口语指纹。一个都没有的示范，读起来就是书面语。 */
    private val MOOD_WORDS = listOf(
        "呀", "唉", "诶", "欸", "呗", "嘛", "啦", "哈", "嘿", "哦", "噢", "喔", "嗯", "唔",
    )

    // 与 tools/voice_profile.py / persona_studio.html 同一套正则，改一处要改三处。
    private val Q_END = Regex("[?？]\\s*$")
    private val Q_STRONG = Regex(
        "(吗|嘛|么|啥|咋|怎么|怎么样|什么|哪[里儿个]?|多少|几点|多久|为什么|为啥|是不是|有没有|行不行|好不好)\\s*[?？]?\\s*$",
    )
    private val Q_WEAK = Regex("(呢|吧)\\s*[?？]?\\s*$")
}
