package com.autoreply.app.core.persona

/**
 * 情绪层。
 *
 * ## 为什么单独一层，而不是在提示词里再加一句"要有情绪"
 *
 * 用户实测反馈："模仿得挺像，但说话太正经，没有情绪"。
 * 翻提示词就能看到根因 —— 不是缺一句"活泼一点"，而是**四条硬约束叠在一起**：
 *
 *   1. [Persona.styleRules] 写死「不用感叹号堆情绪」；
 *   2. 预设人设的 never_say 写死「绝不用感叹号」「绝不用波浪号」；
 *   3. [com.autoreply.app.core.llm.ReplyEngine] 的破功检测里，`!!` 直接判不合格重写；
 *   4. 字数上限 20~26 字 + "只输出一句话"。
 *
 * 四条都在往"短、平、正确"的方向压。压出来的结果是：语义完全正确，
 * 但每一条都是陈述句，读起来像客服话术。情绪不是"形容词不够多"，
 * 是**反应的位置不对** —— 真人先说"啊？真的假的"，再说内容；模型直接说内容。
 *
 * 所以这一层只做三件事：
 *   - 给"先反应再说话"这个**动作**（不是给台词，台词会被照抄）；
 *   - 把标点从"禁止"改成"有预算"（一条一个感叹号，不连用）；
 *   - 认对方这条的情绪，要求**同频**（她在喊累时给建议，等于没在听）。
 *
 * 注意：这里刻意**不写反例**。写"不要说『你在这约过我』"这种句子，
 * 模型会把那句话当模板抄进输出（见 [Persona.neverSay] 里的实测结论）。
 */
object Emotion {

    /** 对方最后一条的情绪。只用于"这一条怎么接"，不做长期画像。 */
    enum class Mood {
        NEUTRAL,

        /** 累、忙、加班、没睡 */
        TIRED,

        /** 烦、气、吐槽 */
        ANNOYED,

        /** 难受、委屈、想哭 */
        SAD,

        /** 高兴、分享好事 */
        HAPPY,

        /** 回得很淡：嗯、哦、随便 */
        COLD,
    }

    // 关键词尽量取"只在情绪句里出现"的词。
    // 宁可漏判（漏了只是回到原来的中性回复），也不要把「累」误判到
    // 「积累」「累积」这类词上 —— 误判会让模型对着平静的话加油添醋。
    private val SAD_WORDS = listOf(
        "难受", "想哭", "哭了", "委屈", "难过", "心累", "丧", "崩了", "郁闷", "心情不好",
    )
    private val ANNOYED_WORDS = listOf(
        "烦死", "烦人", "好烦", "气死", "无语", "麻了", "离谱", "上火", "恶心", "服了",
        "受不了", "摆烂", "被骂",
    )
    private val TIRED_WORDS = listOf(
        "累死", "好累", "太累", "累趴", "困死", "好困", "加班", "熬夜", "没睡", "没睡好",
        "忙死", "忙疯", "忙了一天", "上了一天班", "顶不住", "撑不住", "疲惫",
    )
    private val HAPPY_WORDS = listOf(
        "开心", "高兴", "太好了", "太棒", "笑死", "哈哈", "爽", "激动", "中奖", "发了工资", "放假",
    )
    // 冷淡只能**整条等于**这些词，不能用 contains：
    // 「好家伙」里有「好」，contains 会把它判成敷衍。
    private val COLD_WHOLE = setOf(
        "嗯", "嗯嗯", "哦", "哦哦", "好", "好的", "行", "行吧", "随便", "都行",
        "呵呵", "是吗", "是吧", "可以", "没事", "在忙", "忙",
    )

    /** 只看最后一条对方消息。判不出就 NEUTRAL —— 中性是最安全的默认。 */
    fun moodOf(text: String): Mood {
        val t = text.trim()
        if (t.isEmpty()) return Mood.NEUTRAL
        if (SAD_WORDS.any { t.contains(it) }) return Mood.SAD
        if (ANNOYED_WORDS.any { t.contains(it) }) return Mood.ANNOYED
        if (TIRED_WORDS.any { t.contains(it) }) return Mood.TIRED
        if (HAPPY_WORDS.any { t.contains(it) }) return Mood.HAPPY
        val bare = t.trim { it in "，。！？、～~… \t\n" }
        if (bare.length <= 3 && bare in COLD_WHOLE) return Mood.COLD
        return Mood.NEUTRAL
    }

    /** 这条是不是"不能给建议、不能提问"的那几种。 */
    fun needsComfort(mood: Mood): Boolean =
        mood == Mood.SAD || mood == Mood.ANNOYED || mood == Mood.TIRED

    /**
     * system 段。**必须与对话无关** —— 只由 [Persona.Tone.emotion] 决定，
     * 所以同一个人设下这段永远一样，上游的前缀缓存照样命中。
     *
     * 分三档而不是给一个 0~100 的数字：数字模型读不懂（"情绪 65"是什么语气？），
     * 三句话它读得懂，而且切档只在用户主动改人设时发生，不会每轮都变。
     */
    fun systemBlock(level: Int): String {
        val lv = level.coerceIn(0, 100)
        return buildString {
            appendLine("# 你不是在答题，是听完有反应")
            appendLine("真人多数时候先冒一句话，再把内容接上。反应在前，信息在后：")
            appendLine("- 惊讶：啊？ / 真的假的 / 还有这种事 / 不是吧")
            appendLine("- 好笑：你这也太逗了 / 我笑死 / 你怎么想的")
            appendLine("- 心疼：别啊 / 至于吗 / 今天别硬撑了")
            appendLine("- 无语：行吧 / 我服了 / 你也是能忍")
            appendLine("- 认同：对对 / 就是这样 / 我也一样")
            appendLine("不用每条都套一个。她说了有情绪的话，这条必须有反应；她只是在说一件事，就正常接。")
            appendLine()
            appendLine("# 情绪靠什么落成字")
            appendLine("- 用反应，不用形容词。「我也想去」比「我很羡慕」像人。")
            appendLine("- 标点就是情绪：「？」是没听明白，「…」是话说一半，感叹号一条顶多一个。")
            appendLine("- 句子可以不完整：「我今天……算了」。")
            appendLine("- 可以有没用的词：「诶」「那个」「说白了」。")
            appendLine("- 别把情绪翻译成建议。「那你要早点休息」是客服在回话，不是人在回话。")
            appendLine()
            append(
                when {
                    lv <= 35 -> "你现在这个人偏安静：情绪收着，靠短句和语气词，不夸张、不用感叹号。"
                    lv <= 69 -> "你的情绪是正常外露的：该惊讶就惊讶，觉得好笑就说出来，不用刻意加码。"
                    else -> "你的情绪比较外放：惊讶就直说，好笑就笑出来。一条里最多两处，再多就假了。"
                }
            )
        }.trimEnd()
    }

    /**
     * user 段：这一条对方带着什么情绪。
     *
     * 放 user 不放 system —— 它每条都变，塞进 system 会让整段人设前缀缓存全失效。
     */
    fun userHint(mood: Mood): String = when (mood) {
        Mood.TIRED ->
            "# 她这条在喊累\n" +
                "她刚说的是累、忙、加班、没睡这类。先接住这口气（一句，心疼或者跟着说自己也累），再聊别的。\n" +
                "- 不要给建议（「早点休息」「多喝水」等于没听）\n" +
                "- 不要这时候递新话题，也别追问工作细节\n" +
                "- 这条不用在结尾抛问题，接住就行"
        Mood.ANNOYED ->
            "# 她这条带着气\n" +
                "她在吐槽、在骂人、在说烦。先站她这边一句，不用分析对错。\n" +
                "- 别急着劝（「别生气」最让人来气）\n" +
                "- 可以问一句谁惹的，让她接着说（这种问不算抛话头）"
        Mood.SAD ->
            "# 她这条是在难受\n" +
                "先别逗、别讲道理，也别连问两遍怎么了。\n" +
                "- 一句「你别吓我」或者「这确实挺难的」就够，然后等她往下说\n" +
                "- 这条不用在结尾抛问题"
        Mood.HAPPY ->
            "# 她这条是高兴的\n" +
                "跟着她高兴一点，别只回「挺好的」「不错」—— 那等于泼冷水。\n" +
                "- 可以问一句细节，让她接着说"
        Mood.COLD ->
            "# 她回得很淡\n" +
                "她在敷衍，或者这会儿不想聊。别加码热情、别连问。\n" +
                "- 回短一点，给她留个台阶，下次再来"
        Mood.NEUTRAL -> ""
    }
}
