package com.autoreply.app.core.llm

/**
 * 语义接地：对方这条问的是哪件事，我这条答的是不是那件事。
 *
 * ## 为什么需要这一层
 *
 * 真机反馈：「对方问天气，回答的是吃饭了」。查下来不是模型太笨，是两个原因叠在一起：
 *
 *   1. `buildSystem` 末尾曾有一句全局的「不要复述对方刚说的话…带一点自己的信息，
 *      或者问一个具体的小问题」。它本意是治「你好 → 你好啊」，但写在全局，
 *      于是对方**问了一件事**时，模型也在忙着"补充自己的信息"，问题本身没人回答。
 *   2. 人设里有 30 多条 `few_shot`，寒暄类占大头。弱模型（温度 0.75）遇到没见过的
 *      输入，容易做最近的样例照抄：问「今天冷吗」→ 命中「吃饭了吗」那一组 →
 *      答「还没，等会点个外卖」。语义完全不通，但语气一模一样，所以看着"很像人"。
 *
 * 第 1 条在提示词层修（把"带一点自己的信息"收进"对方只是打招呼"这一种情况）。
 * 第 2 条只能靠规则兜一道，因为改不了模型的检索行为。
 *
 * ## 为什么只覆盖四类话题
 *
 * 判「答没答上」需要语义，关键词匹配一定会误伤：
 * 「你做什么工作」答「电商运营」两个字都不沾「工作」，但它是满分回答。
 * 误伤的代价比漏判大 —— 一条好回复被拦下重写，会改坏语气，还要多花一次调用
 * （见 [com.autoreply.app.core.llm.ReplyEngine.oocOf] 里同样的话）。
 *
 * 所以只有**答案用词高度可枚举**的四类才判：天气、吃、时间、睡觉。
 * 这四类恰好也是聊天里最高频的寒暄，用户报的那个例子就在里面。
 * 工作、位置、年龄一律不判 —— 那些的正确答案太发散。
 *
 * 宁可漏判：漏了只是回到原来的行为，判错会把好句子改坏。
 */
object Grounding {

    /**
     * 一组话题：对方问句里出现 [triggers] 之一 → 这条回复必须沾上 [answerChars] 之一。
     *
     * [answerChars] 只收"答这件事时几乎一定会出现的字"，收宽了就成了假通过。
     */
    private data class TopicRule(
        val label: String,
        val triggers: List<String>,
        val answerChars: List<String>,
    )

    private val TOPICS = listOf(
        TopicRule(
            label = "天气",
            triggers = listOf("天气", "下雨", "气温", "冷不冷", "热不热", "降温", "台风"),
            answerChars = listOf(
                "热", "冷", "晴", "阴", "雨", "雪", "风", "晒", "凉", "闷", "潮",
                "雾", "降温", "升温", "太阳", "预报",
            ),
        ),
        TopicRule(
            label = "吃饭",
            triggers = listOf("吃饭", "吃了吗", "吃了没", "吃啥", "吃什么", "晚饭", "午饭", "早饭", "外卖"),
            answerChars = listOf(
                "吃", "饭", "饿", "饱", "外卖", "食堂", "炒", "煮", "菜", "垫",
            ),
        ),
        TopicRule(
            label = "几点",
            triggers = listOf("几点", "什么时候睡", "睡了吗", "还没睡", "下班了没"),
            answerChars = listOf("点", "睡", "醒", "晚", "钟"),
        ),
        TopicRule(
            label = "睡觉",
            triggers = listOf("睡得", "没睡", "困不困", "熬夜"),
            answerChars = listOf("睡", "困", "醒", "躺", "熬", "眯", "床"),
        ),
    )

    /**
     * 显式承认不知道。这类回复**不算跑题** —— 它就是在回答"我不知道"。
     *
     * 没有这一条的话，「天气咋样」答「没注意看」会被判成跑题，
     * 而那恰恰是本层最希望模型学会的写法。
     */
    private val AVOID = listOf(
        "不知道", "不清楚", "没注意", "没看", "说不准", "不好说",
        "不了解", "没关注", "没留意", "没出门", "没出去",
    )

    /** 疑问句尾 + 疑问词。判据偏宽：只要像在问，就按"要正面回答"处理。 */
    private val QUESTION_TAIL = listOf(
        "吗", "么", "呢", "咋样", "怎么样", "如何", "多少", "几点", "哪个", "哪儿", "哪里",
    )
    private val QUESTION_HEAD = listOf(
        "什么", "怎么", "为什么", "为啥", "是不是", "有没有", "要不要", "能不能", "会不会", "几",
    )

    /**
     * 「冷不冷」「热不热」「好不好」这类**正反问**：同一个字夹着「不」再说一遍。
     *
     * 不加这一条就会漏掉最常见的口语问法 —— 实测里「外面冷不冷」整句都判不出是提问，
     * 于是模型答了「今天上班上到九点」也拦不住。尾字判据（吗/呢/咋样）对它无效：
     * 「冷不冷」以「冷」收尾，疑问信息在中间。
     *
     * 必须排在纯招呼判定**之后**：「在不在」也符合这个形状，而它是招呼不是提问。
     */
    private val A_NOT_A = Regex("""([\u4e00-\u9fa5])不\1""")

    /** 这条是不是在问一件事（不是在打招呼、报事、自言自语）。 */
    fun isQuestion(text: String): Boolean {
        val t = text.trim()
        if (t.isEmpty()) return false
        if (t.contains('？') || t.contains('?')) return true
        // 招呼里的「在吗」不算提问：它没有要被回答的内容
        if (GreetingWords.any { t == it }) return false
        // 正反问放在招呼之后判，否则「在不在」会被当成提问
        if (A_NOT_A.containsMatchIn(t)) return true
        val bare = t.trimEnd('。', '，', '！', '!', '…', ' ')
        if (QUESTION_TAIL.any { bare.endsWith(it) }) return true
        return QUESTION_HEAD.any { bare.contains(it) }
    }

    /** 纯招呼。抽到这里是为了让「在吗」不被当成提问，也不被当成"要补充自己的信息"。 */
    private val GreetingWords = listOf(
        "在吗", "在么", "在不在", "你好", "您好", "嗨", "哈喽", "哈罗", "在干嘛", "干嘛呢",
    )

    /**
     * 这条回复有没有回答对方问的那件事。
     *
     * @return null = 没跑题 / 判不出来（判不出来就放行）；非 null = 给模型看的原因
     */
    fun offTopic(reply: String, peer: String): String? {
        if (reply.isBlank() || peer.isBlank()) return null
        if (!isQuestion(peer)) return null
        val topic = TOPICS.firstOrNull { r -> r.triggers.any { peer.contains(it) } } ?: return null
        if (topic.answerChars.any { reply.contains(it) }) return null
        if (AVOID.any { reply.contains(it) }) return null
        // 只发了一个反应（「啊？」「咋啦」）不算跑题：那是"没听清"，比编一个答案诚实
        val bare = reply.trim('，', '。', '！', '!', '？', '?', '…', ' ')
        if (bare.length <= 4) return null
        return "没回答对方问的${topic.label}这件事"
    }
}
