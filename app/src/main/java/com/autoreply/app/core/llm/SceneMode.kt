package com.autoreply.app.core.llm

/**
 * 「这一轮想达到什么」—— 场景模式。
 *
 * ## 为什么它和 [TalkStyle] 是两件事
 *
 * TalkStyle 管**语气**（温柔/俏皮/高冷/直接），说的是「这句话听起来什么调」；
 * SceneMode 管**目标**，说的是「这一轮你要把对话推到哪儿」。
 * 用户反馈「回复正经、死板」，根因不是缺形容词，而是每一轮都被要求
 * 「答完 + 抛一个问题」，于是所有轮次长成一个形状（接话 → 问）。
 * 场景模式把这一轮的目标换掉：邀约那轮就落到一个具体邀约上、聊开那轮允许说两句、
 * 寒暄那轮允许不提问。
 *
 * ## 放在哪、为什么这么放
 *
 * 同样放在 `buildUser()` 末尾、紧贴「请回最后这一条」之前：
 *   - `system` 一个字不变 → 上游 Prefix Cache 照常命中；
 *   - 处于模型注意力最强的文末位置 → 切场景立刻有体感；
 *   - 只加一段「目标 + 姿态」，**不碰字数、不改人设事实、不拆底线** —— 那些仍归
 *     `Persona.styleRules` / `never_say` / `boundaries` / `taboo` 管，且优先级更高。
 *
 * ## 一个必须说清的边界
 *
 * **只对真模型有效。** 演练模式（[com.autoreply.app.core.AppConfig.drillMode]）走本机假模型，
 * 不读提示词；面板/设置页文案里要写明，免得以为「切了没反应」是坏了。
 */
object SceneMode {

    /**
     * @param id 存进 SharedPreferences 的值，**改了就是数据迁移**，别改
     * @param label 面板上一格的两个字（超过 3 字会挤）
     * @param hint 追加到 user 提示词末尾的一段。**空串表示不加指令**
     */
    data class Item(
        val id: String,
        val label: String,
        val hint: String,
    )

    /**
     * 顺序就是面板上的顺序。
     *
     * `normal` 放第一位且 hint 为空：它是基线，不加指令就是人设原本的接法。
     * 五个场景按「关系阶段的推进顺序」排：寒暄 → 破冰 → 聊开 → 邀约 → 暧昧。
     */
    val ALL = listOf(
        Item("normal", "日常", ""),
        Item(
            "hangu", "寒暄",
            "这一轮是刚认识/刚开口的寒暄：轻松接住、带一点你自己的信息或状态，留个好接的钩子；不急着追问、不查户口、不自来熟；底线与禁语照旧。",
        ),
        Item(
            "buzou", "破冰",
            "这一轮对方话少、话题接不下去：从对方刚说过的词里抓一个具体细节轻问一句，或给个二选一让对方好接；不甩题库、不连问、不尬聊；底线与禁语照旧。",
        ),
        Item(
            "liao", "聊开",
            "这一轮已经能聊了：可以多讲一点自己的具体感受或小事，先接一句再补一句（两拍），自然带着追问；不油腻、不查户口；底线与禁语照旧。",
        ),
        Item(
            "yue", "邀约",
            "这一轮想往前推一步：顺着对方说的抛个轻邀约（一起做件小事/吃个东西），给两三个不同由头，时间地点留活口，也给台阶让对方好拒绝；不突然、不逼问；底线与禁语照旧。",
        ),
        Item(
            "lian", "暧昧",
            "这一轮想拉近一点：敢轻调侃、接梗、带点小暧昧的拉扯；不油腻、不土味情话、不越界、不发嗲、不刷屏；人设的底线与禁语照旧。",
        ),
    )

    /** 默认场景。和 [com.autoreply.app.core.AppConfig.sceneMode] 的默认值必须一致。 */
    const val DEFAULT_ID = "normal"

    /** 认不出来的 id 一律回落到默认，绝不返回 null —— 掉进默认总比崩掉好。 */
    fun byId(id: String): Item = ALL.firstOrNull { it.id == id } ?: ALL[0]

    fun hintOf(id: String): String = byId(id).hint
}
