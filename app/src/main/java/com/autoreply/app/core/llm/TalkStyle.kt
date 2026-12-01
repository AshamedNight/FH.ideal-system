package com.autoreply.app.core.llm

/**
 * 「这一阵子用哪种语气说话」。
 *
 * ## 为什么注入在 user 提示词末尾，而不是 system 头部
 *
 * 早期版本插在 `system` 的 `identity` 后面，实测暴露了两个问题：
 *   1. 后面压着 3000+ 字人设、知识库、24 条样例与多轮对话切片，30 字的语气指令几乎被稀释光，
 *      真机切换「温柔 / 俏皮 / 高冷 / 直接」体感微弱；
 *   2. `system` 只要变一个字就会击穿上游 Prefix Cache，每次切风格都白白重算整段人设。
 *
 * 现在改为注入在 `buildUser()` 末尾（紧贴「请回最后这一条」之前）：
 *   - `system` 保持字节级稳定，随时切语气零缓存损耗；
 *   - 处于模型注意力最强的文末位置，切换语气立刻有明显体感；
 *   - 选「高冷」时还会自动压住本轮主动追问，避免和「答完就停」互相打架。
 *
 * ## 一个必须说清的边界
 *
 * **风格只对真模型有效。** 演练模式（[com.autoreply.app.core.AppConfig.drillMode]）
 * 走的是本机假模型，按样例表和场景池拼句子，它不读提示词 ——
 * 在演练模式里点风格会发现"没有变化"，那不是坏了，是假模型的边界。
 * 输入法面板上会直接把这句话显示出来，免得以为是 bug。
 */
object TalkStyle {

    /**
     * @param id 存进 SharedPreferences 的值，**改了就是数据迁移**，别改
     * @param label 面板上显示的两个字，超过三个字会挤
     * @param hint 追加到 user 提示词末尾的一段。**空串表示不加任何指令**
     */
    data class Item(
        val id: String,
        val label: String,
        val hint: String,
    )

    /**
     * 顺序就是面板上的顺序。
     *
     * 「自然」放第一位且 hint 为空：它是基线，不加指令就是人设原本的说话方式。
     */
    val ALL = listOf(
        Item("natural", "自然", ""),
        Item(
            "soft", "温柔",
            "这一次语气明显温柔软和一点：多带点轻柔语气词（如「呀、呢、吧」），先接住对方情绪再顺着聊，态度亲切不怼人。",
        ),
        Item(
            "playful", "俏皮",
            "这一次语气明显俏皮调皮一点：带点轻松玩笑、轻调侃或自嘲接梗，保持灵动有趣但不油腻、不硬撩、不用网络烂词。",
        ),
        Item(
            "cool", "高冷",
            "这一次语气明显高冷克制一点：惜字如金、态度淡淡的，不主动讨好、不追问，对方问什么就简短答什么，答完就停。",
        ),
        Item(
            "direct", "直接",
            "这一次语气明显直爽干脆一点：有话直说、不绕弯子不客套铺垫，想问什么或表达什么直接说出来，但保持基本礼貌。",
        ),
    )

    /** 默认风格。和 [com.autoreply.app.core.AppConfig.talkStyle] 的默认值必须一致。 */
    const val DEFAULT_ID = "natural"

    /** 认不出来的 id 一律回落到默认，绝不返回 null —— 掉进默认总比崩掉好。 */
    fun byId(id: String): Item = ALL.firstOrNull { it.id == id } ?: ALL[0]

    fun hintOf(id: String): String = byId(id).hint
}
