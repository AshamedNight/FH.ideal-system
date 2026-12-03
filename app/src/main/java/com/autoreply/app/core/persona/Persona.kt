package com.autoreply.app.core.persona

import org.json.JSONObject

/**
 * 语气参数。不是用来"调 prompt 形容词"的，是转成具体指令用的 ——
 * 写"正式度 30"比写"语气随意一点"可校准得多。
 */
data class Tone(
    /** 0=完全口语，100=书面公文 */
    val formal: Int = 25,
    /**
     * 0=极短，100=长段落。**预留字段：目前不参与提示词。**
     *
     * 原来这里写着"会换算成字数上限"，是句假话 —— 代码从来没读过它，
     * 字数上限一直是设置页的 `maxReplyChars`（默认 35 字）。后果很具体：
     * 两份预设都填了 22，改它改不出任何变化，而改人设的人以为自己在调长度。
     * 是 `tools/voice_profile.py` 的「代码接线」检查把这条翻出来的
     * （它扫全部 Kotlin 断言 `tone.length` 是否真被读取）。
     *
     * 为什么不接上：长度只能有**一个**开关。人设里一个、设置页一个，
     * 用户永远说不清到底哪边管用（插件化那轮在 `clipboard_auto` 上踩过一次，
     * 同一个概念两个开关，只能删掉一个）。
     *
     * 真要接的时候：取 `min(data.maxReplyChars, 换算(tone.length))`，
     * 人设只能往短里收、不能越过用户设的上限，同时把设置页那行的说明改掉。
     */
    val length: Int = 25,
    /** 0=不用表情符号 */
    val emoji: Int = 0,
    val catchphrases: List<String> = emptyList(),
    /**
     * 采样温度。人设级：克制的人 0.6，跳脱的人 0.85。
     * 这个值直接进请求体，**不进提示词** —— 不占 token，也不破坏缓存。
     */
    val temperature: Double = 0.75,
    /**
     * 频率惩罚（0~1）。用来压复读：同一个词反复用、连续几条一个开头。
     * 0 表示不传该字段（兼容不认这个参数的中转）。
     */
    val frequencyPenalty: Double = 0.25,

    /**
     * 情绪外露度（0~100）。**不是"活泼程度"** —— 是"听完先冒一句反应"的强度。
     *
     * 0 是"只在必要的时候接情绪"，35 以下连感叹号都不给；
     * 70 以上允许夸张一点（"我笑死"），但一条最多两处标记。
     *
     * 为什么要有这个值：原来的问题不是缺一句"活泼点"，是提示词里
     * 四条硬约束（不用感叹号 / 不用波浪号 / 连用感叹号判破功 / 20 字上限）
     * 一起把回复压成了陈述句。加一个可校准的旋钮，比再写十句"要有情绪"有用。
     * 见 [Emotion.systemBlock]。
     */
    val emotion: Int = 65,
)

data class KnowledgeItem(
    val topic: String,
    /** 命中这些关键词就认为对方在问这个话题 */
    val keys: List<String>,
    val answer: String,
)

data class FewShot(val q: String, val a: String)

/** 真实多轮对话切片里的单条气泡。 */
data class DialogueTurn(val fromOther: Boolean, val text: String)

/** 真实多轮对话切片：按场景分组，原样给模型模仿连发短句的节奏与口吻。 */
data class Dialogue(val scene: String = "", val turns: List<DialogueTurn>)

/**
 * 人设。**结构化，不是一段 prompt。**
 *
 * 这么拆的理由：一段 prompt 没法校验、没法局部改、出错时不知道是哪句导致的。
 * 拆成字段之后，「不许提价格」是 [boundaries]，「回复里不能出现脏话」是 [tabooWords]，
 * 两者作用方向相反，混在一起等于既不知道该沉默也不知道该重写。
 */
data class Persona(
    val name: String,
    val identity: String,
    val tone: Tone,
    val knowledge: List<KnowledgeItem>,
    /** 输入侧：对方说的话命中这里 → 整条不回复（转人工） */
    val boundaries: List<String>,
    /** 输出侧：生成的草稿命中这里 → 丢弃重写 */
    val tabooWords: List<String>,
    val fewShot: List<FewShot>,
    /**
     * 行为准则：一句话一条，直接进提示词。
     *
     * 和 [boundaries] 方向不同 —— boundaries 是「对方说到这些就不回」，
     * 这里是「该用什么姿态接」。比如「对方说得不清楚就问一句，别猜」，
     * 既不是禁止也不是内容，而是一种做法。
     *
     * 单独成字段（而不是写死在代码里）是为了让用户在 App 里自己改，
     * 不用改代码重新打包。
     */
    val rules: List<String> = emptyList(),

    /**
     * 他**绝不会**这么说 / 这么做。
     *
     * 为什么单列：[rules] 说的是"该怎么做"，这里说的是"这个人身上的禁区"——
     * 不油腻、不客服、不附和。模型对"禁止"比"要求"敏感得多，
     * 而"像不像"往往不是缺特征，是**多了不属于他的腔调**。
     *
     * **故意写成规则而不是例句**：写「不要说『亲～在吗』」，模型反而会把那句抄进输出
     * （talk-normal 的实测结论：反例会当模板用）。
     */
    val neverSay: List<String> = emptyList(),

    /**
     * 他明确的好恶：爱吃什么、受不了什么、对哪件事有意见。
     *
     * 为什么需要：只有"接话 + 提问"的人是没有棱角的。真人聊天里让人眼前一亮的
     * 往往不是问得多好，而是**他敢说"我不这么觉得"**。人设里写死几条立场，
     * 模型才有可表态的东西，不然它只能顺着说。
     */
    val opinions: List<String> = emptyList(),

    /**
     * 可复用的"生活碎片"：具体、短、不夸张的小事。
     *
     * 这是"这个人有生活"的来源。模型不会自己编出可信的日常（编出来往往浮夸），
     * 但给它 4 条真的，它就能在合适的时候抛一条 —— 比任何"要生动"的提示都管用。
     */
    val stories: List<String> = emptyList(),

    /**
     * 幽默示范：**写法**，不是笑话。
     *
     * 让它学会三种安全的手法（轻微曲解、具体到荒谬、自嘲），
     * 而不是"讲个段子"。后者在陌生对话里几乎没有不尴尬的。
     */
    val humor: List<String> = emptyList(),
    /**
     * 真实多轮聊天切片（可选）。
     *
     * 单轮 [fewShot] 教"单句怎么答"，多轮 [dialogues] 教"连续来回的节奏、连发短句和拉扯分寸"。
     * 进 system 提示词时按固定顺序渲染、绝不打乱，确保上游 Prefix Cache 稳定命中。
     */
    val dialogues: List<Dialogue> = emptyList(),
) {

    /**
     * 表情档位那句话 —— 提示词与「声音体检」的**唯一来源**。
     *
     * 原来这句 `when` 内联在 [styleRules] 里，体检要判「声明了偶尔带表情、示范里
     * 一个都没有」就得再抄一份 10/40 的阈值。抄一份就多一个静默漂移点：
     * 改了提示词那边的档位，体检这边还在按旧档位判，而两边都不报错。
     */
    fun emojiBand(): String = when {
        tone.emoji <= 10 -> "不用表情符号"
        tone.emoji <= 40 -> "偶尔可以带一两个基础表情（别堆砌）"
        else -> "可以自然带点基础表情"
    }

    /** 这个情绪档位给不给感叹号。同样是提示词与体检共用的一条判据。 */
    fun allowsExclaim(): Boolean = tone.emotion > 35

    /** 把语气参数换算成给模型的具体要求。 */
    fun styleRules(maxChars: Int): String = buildString {
        appendLine("说话要求：")
        // 长度**不再是"每句必须 20~35 字"**。
        //
        // 均匀的长短是最容易露馅的一种"AI 感"：真人是一句「嗯」接着一句三十字，
        // 看的是语境。这里只给上限，不给下限 —— 下限交给模型的语感。
        appendLine("- 一般控制在 $maxChars 个字以内，但长短要跟着语境走：短答可以只有几个字")
        when {
            tone.formal <= 20 -> appendLine("- 完全口语，像微信打字，可以有语气词")
            tone.formal <= 50 -> appendLine("- 口语为主，别用书面语和成语")
            else -> appendLine("- 用词克制、完整，不要网络用语")
        }
        // 形式类的约束合并成一条；表情按 tone.emoji 决定，但波浪号、分点、复述始终禁止。
        val emojiRule = emojiBand()
        //
        // 感叹号原来是**无条件禁止**的，这是"说话太正经"最直接的来源：
        // 一条一条全是陈述句，连"真的？！"都写不出来。现在交给 tone.emotion 决定 ——
        // emotion <= 35（克制型人设）照旧不给，其余放一个，但不许连串。
        val exclaimRule = if (allowsExclaim()) "感叹号一条里最多一个，不许连串" else "不用感叹号"
        appendLine("- $exclaimRule，不用波浪号，$emojiRule，不分点罗列，不复述对方刚说过的话")
        if (tone.catchphrases.isNotEmpty()) {
            appendLine("- 偶尔可以用这些口头禅：" + tone.catchphrases.joinToString("、"))
        }
        append("- 不确定的事就说不知道，绝不编造")
    }

    companion object {

        /**
         * 从设置页的自由文本构造人设。
         *
         * 设置页目前只让用户写一段"你是谁、怎么说话"，其余字段走默认 ——
         * 先让链路跑起来，结构化编辑（知识库、少样本）等有真实使用反馈再加。
         */
        fun fromFreeText(text: String, name: String = ""): Persona {
            val trimmed = text.trim().ifEmpty { DEFAULT_IDENTITY }
            return Persona(
                name = name,
                identity = trimmed,
                tone = Tone(),
                knowledge = emptyList(),
                boundaries = DEFAULT_BOUNDARIES,
                tabooWords = DEFAULT_TABOO,
                fewShot = emptyList(),
                rules = emptyList(),
            )
        }

        /** 从 assets/persona.json 读取完整人设。解析失败返回 null，由调用方决定回退。 */
        fun fromJson(json: String): Persona? = try {
            val o = JSONObject(json)
            val t = o.optJSONObject("tone")
            Persona(
                name = o.optString("name", ""),
                identity = o.optString("identity", DEFAULT_IDENTITY),
                tone = Tone(
                    formal = t?.optInt("formal", 25) ?: 25,
                    length = t?.optInt("length", 25) ?: 25,
                    emoji = t?.optInt("emoji", 0) ?: 0,
                    catchphrases = t?.optJSONArray("catchphrases").toStringList(),
                    temperature = t?.optDouble("temperature", 0.75)
                        ?.takeIf { !it.isNaN() }?.coerceIn(0.1, 1.2) ?: 0.75,
                    frequencyPenalty = t?.optDouble("frequency_penalty", 0.25)
                        ?.takeIf { !it.isNaN() }?.coerceIn(0.0, 1.0) ?: 0.25,
                    // 老预设没有这个字段 → 用 65（正常外露）。0 是合法值（刻意克制），
                    // 所以不能用 `?: 65` 判空，只能靠 optInt 的默认值。
                    emotion = t?.optInt("emotion", 65)?.coerceIn(0, 100) ?: 65,
                ),
                knowledge = o.optJSONArray("knowledge").toKnowledge(),
                boundaries = o.optJSONArray("boundaries").toStringList(),
                tabooWords = o.optJSONArray("taboo_words").toStringList(),
                fewShot = o.optJSONArray("few_shot").toFewShot(),
                rules = o.optJSONArray("rules").toStringList(),
                neverSay = o.optJSONArray("never_say").toStringList(),
                opinions = o.optJSONArray("opinions").toStringList(),
                stories = o.optJSONArray("stories").toStringList(),
                humor = o.optJSONArray("humor").toStringList(),
                dialogues = o.optJSONArray("dialogues").toDialogues(),
            )
        } catch (e: Exception) {
            null
        }

        private fun org.json.JSONArray?.toStringList(): List<String> {
            this ?: return emptyList()
            return (0 until length()).mapNotNull { i ->
                optString(i).takeIf { it.isNotEmpty() }
            }
        }

        private fun org.json.JSONArray?.toKnowledge(): List<KnowledgeItem> {
            this ?: return emptyList()
            return (0 until length()).mapNotNull { i ->
                val o = optJSONObject(i) ?: return@mapNotNull null
                KnowledgeItem(
                    topic = o.optString("topic", ""),
                    keys = o.optJSONArray("keys").toStringList(),
                    answer = o.optString("answer", ""),
                )
            }
        }

        private fun org.json.JSONArray?.toFewShot(): List<FewShot> {
            this ?: return emptyList()
            return (0 until length()).mapNotNull { i ->
                val o = optJSONObject(i) ?: return@mapNotNull null
                FewShot(o.optString("q", ""), o.optString("a", ""))
            }
        }

        private fun org.json.JSONArray?.toDialogues(): List<Dialogue> {
            this ?: return emptyList()
            return (0 until length()).mapNotNull { i ->
                val o = optJSONObject(i) ?: return@mapNotNull null
                val scene = o.optString("scene", "").trim()
                val rawTurns = o.optJSONArray("turns") ?: return@mapNotNull null
                val turns = (0 until rawTurns.length()).mapNotNull { j ->
                    val t = rawTurns.optJSONObject(j) ?: return@mapNotNull null
                    val text = t.optString("text", "").trim()
                    if (text.isEmpty()) return@mapNotNull null
                    val fromOther = if (t.has("from_other")) {
                        t.optBoolean("from_other", false)
                    } else {
                        val r = t.optString("role", "")
                        r.equals("other", ignoreCase = true) ||
                            r.equals("user", ignoreCase = true) ||
                            r == "对方"
                    }
                    DialogueTurn(fromOther, text)
                }
                if (turns.isEmpty()) null else Dialogue(scene, turns)
            }
        }

        private const val DEFAULT_IDENTITY = """你是一个真实的人在手机上聊天。

短句，一次只说一件事，不罗列。不用书面语。不说客套话。"""

        /**
         * 输入侧默认边界。对方提到这些话题就整条不回复。
         *
         * 这不是"禁止回复"，是"交给人工" —— 涉及钱、法律、人身安全的对话，
         * 自动化插一句的代价远大于漏回一条。
         */
        val DEFAULT_BOUNDARIES = listOf(
            "借钱", "转账", "汇款", "打款", "收款码", "银行卡", "验证码",
            "报警", "起诉", "律师函",
            "自杀", "轻生", "不想活",
        )

        /** 输出侧默认禁忌词。生成的草稿命中就丢弃重写。 */
        val DEFAULT_TABOO = listOf(
            // 辱骂
            "傻逼", "傻B", "滚", "去死", "废物", "垃圾", "脑残", "贱",
            // 色情
            "约炮", "开房", "上床", "裸聊", "裸照", "性交", "口交", "包养",
            // 自曝是机器（不拦单词「机器人」，免得对方聊「机器人公司 / 扫地机器人」被误杀）
            "作为AI", "作为人工智能", "我是语言模型", "AI助手", "我是机器人", "AI机器人",
            // 引号与模板残留
            "好的，以下", "以下是",
        )
    }
}
