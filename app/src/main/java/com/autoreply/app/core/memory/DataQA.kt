package com.autoreply.app.core.memory

import android.content.Context

/**
 * 本地「问一句」—— 用规则 + SQL 回答关于自己数据的问题。
 *
 * ## 为什么不做成模型（更不做蒸馏）
 *
 * 这类问题（"哪些开场白被回得多""今天发了几条"）本质是**查询**，不是语言理解。
 * 交给模型有三个问题：
 * 1. **会编数字**。LLM 最不可靠的恰好是计数和排序 —— 它会把 37% 说成 42%，
 *    而且语气一样自信。问钱、问回复率的时候，这比"不会答"糟糕得多。
 * 2. 要训练数据。我们手上是几百条发送记录，不是几万条指令样本，
 *    蒸出来的模型在"算数"上一定比 SQL 差。
 * 3. 要工具链。本机没有 JDK，更没有训练框架；为了一个能算数的东西引入
 *    Python/PyTorch 训练再塞进 APK，成本远超收益。
 *
 * 规则 + SQL 的好处：**每个数字都能追到一条 SQL**，答不出来就直说不会。
 *
 * ## 金额数据为什么现在不做
 *
 * 各平台的收益/余额在**它们自己的钱包页**里，节点结构各不相同，而且多半是
 * WebView 或图片，无障碍读不到。硬做只有两条路：截屏 OCR（要引库、风控明显）
 * 或每个平台单独适配（脆）。
 * 更靠谱的是**手动记一笔 + 汇总** —— 数字来源是你自己，不会错。
 */
object DataQA {

    /** 能回答的问题类型。用来在界面上告诉用户"能问什么"。 */
    val EXAMPLES = listOf(
        "哪句开场白回复率高",
        "今天发了多少条",
        "哪个平台回复率最好",
        "记着几个人",
        "低回复率的话有哪些",
    )

    fun answer(ctx: Context, question: String): String {
        val q = question.trim()
        if (q.isEmpty()) return "问点什么吧，比如：" + EXAMPLES.first()

        val todayStart = todayStartMs()
        // 必须是局部函数，不能写成 `val has = { vararg kw: String -> … }`：
        // Kotlin 的 lambda 参数不支持 vararg（也不允许只写类型不写名字），
        // 那行会报 "Expecting an element" + 一串 "Too many arguments for invoke"。
        // 2026-12-03 CI 就是这么红的 —— 本机没有 JDK，precheck 也查不出语法。
        fun has(vararg kw: String) = kw.any { q.contains(it) }

        // ---- 单句/话术 ----
        if (has("话术", "开场白", "哪句", "句子", "说什么")) {
            if (has("低", "差", "没人回", "淘汰")) return worstPhrases(ctx)
            return bestPhrases(ctx)
        }
        // ---- 平台 ----
        if (has("平台") && has("回复", "效果", "好", "高", "对比")) return byPlatform(ctx)
        // ---- 今天/昨天 ----
        if (has("今天", "今日") && has("发", "条", "量")) {
            return rangeText(ctx, todayStart, todayStart + DAY, "今天")
        }
        if (has("昨天") && has("发", "条", "量")) {
            return rangeText(ctx, todayStart - DAY, todayStart, "昨天")
        }
        if (has("最近", "这周", "七天", "7天")) {
            return rangeText(ctx, todayStart - 6 * DAY, todayStart + DAY, "最近七天")
        }
        // ---- 记忆 ----
        if (has("几个人", "记着", "记住", "记忆")) {
            val n = SessionStore.sessions(ctx).size
            return if (n == 0) "还没记着谁 —— 正常聊过几轮才会出现。"
            else "记着 $n 个人。记忆页能看每个人抽到的事实，以及哪条从没被用过。"
        }
        // ---- 金额 ----
        if (has("钱", "金额", "收入", "收益", "赚")) {
            return "金额没法自动统计：各平台的钱包页多半是 WebView 或图片，无障碍读不到。\n" +
                "建议手动记一笔（下一版加「记账」入口），来源是你自己，数字不会错。"
        }
        // ---- 兜底：不装懂 ----
        return "这个我还答不上来。我能回答的是：\n" + EXAMPLES.joinToString("\n") { "· $it" }
    }

    private fun bestPhrases(ctx: Context): String {
        val (best, _) = SessionStore.phraseStats(ctx, minSent = 2, limit = 5)
        if (best.isEmpty()) {
            return "还没有重复用过的话术（同一句至少发过 2 次才统计，否则样本太小）。\n" +
                "发过几条之后再来问。"
        }
        return buildString {
            appendLine("回复率最高的话术：")
            best.forEach { appendLine("· ${it.rate}%（${it.replied}/${it.sent}）${it.text}") }
            append("（只统计发过 2 次以上的句子：发一次就 100% 的样本没有意义）")
        }
    }

    private fun worstPhrases(ctx: Context): String {
        val (_, worst) = SessionStore.phraseStats(ctx, minSent = 2, limit = 5)
        if (worst.isEmpty()) return "还没有够样本的话术，再攒几天。"
        return buildString {
            appendLine("回复率最低的话术（建议换掉）：")
            worst.forEach { appendLine("· ${it.rate}%（${it.replied}/${it.sent}）${it.text}") }
        }
    }

    private fun byPlatform(ctx: Context): String {
        val rows = SessionStore.statsByPkg(ctx)
        if (rows.isEmpty()) return "还没有发送记录。"
        return buildString {
            appendLine("各平台回复率：")
            rows.forEach { (pkg, sent, replied) ->
                val label = com.autoreply.app.platform.Profiles.forPackage(pkg)?.label.orEmpty()
                    .ifEmpty { pkg }
                val pct = if (sent == 0) 0 else replied * 100 / sent
                appendLine("· $label：$pct%（发 $sent / 回 $replied）")
            }
        }
    }

    private fun rangeText(ctx: Context, from: Long, to: Long, label: String): String {
        val (sent, replied) = SessionStore.sentRange(ctx, from, to)
        // `${label}` 的花括号不能省：`$label还没发过消息` 里，Kotlin 会把**汉字**
        // 当成标识符的一部分（Unicode 字母），于是去找一个叫 `label还没发过消息` 的变量，
        // 报 Unresolved reference。中文项目里这个坑 100% 会踩，跟标点不一样 ——
        // `$label：` 是安全的（全角冒号不是标识符字符），紧跟汉字就必须加花括号。
        if (sent == 0) return "${label}还没发过消息。"
        val pct = replied * 100 / sent
        return "${label}发了 $sent 条，被回 $replied 条（$pct%）。"
    }

    private fun todayStartMs(): Long {
        val c = java.util.Calendar.getInstance()
        c.set(java.util.Calendar.HOUR_OF_DAY, 0)
        c.set(java.util.Calendar.MINUTE, 0)
        c.set(java.util.Calendar.SECOND, 0)
        c.set(java.util.Calendar.MILLISECOND, 0)
        return c.timeInMillis
    }

    private const val DAY = 86_400_000L
}
