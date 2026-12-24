package com.autoreply.app.core.guard

/**
 * 话术风险分级。
 *
 * 判据只看**回复本身**，不看对方说了什么 —— 对方问价格，不代表可以报价。
 *
 * 出口不是"能不能自动发送"（我们永远不自动发送），而是"能不能自动填"：
 *   HIGH   → 不填，只提示"建议你手动回"。草稿一旦进了输入框，人多半顺手就点了发送，
 *            自动填高风险话术等于用界面设计诱导人犯错。
 *   MEDIUM → 填，但标注出来
 *   LOW    → 正常填
 */
object DraftRisk {

    enum class Level { HIGH, MEDIUM, LOW }

    data class Verdict(val level: Level, val hits: List<String>) {
        val fillable: Boolean get() = level != Level.HIGH
    }

    private val HIGH = listOf("包退", "包换", "包邮", "赔偿", "赔付", "担保", "代付", "垫付")
    private val MEDIUM = listOf("发货", "到货", "快递", "库存", "现货", "预售", "补货", "退款", "退货", "保证", "承诺")
    private val MONEY = Regex("""(?:[¥￥]\s*\d+)|(?:\d+(?:\.\d+)?\s*(?:元|块|[rR][mM][bB]))""")
    // 谈工资/饭钱或询问价格不等于报价；只拦有明确交易动作、承诺或索款的语句。
    private val TRANSFER = Regex("""(?:请|先|麻烦|需要|必须)(?:你|您)?(?:给我|给我们|向我)?(?:转账|付款|打款|汇款|交钱|支付|缴费)|(?:给我|给你|给您)(?:转账|打款|汇款)|(?:保证|承诺|保底).{0,8}(?:录用|入职|薪资|工资|月薪|收入|收益|退款)""")
    private val OFFER = Regex("""给(?:你|您).{0,5}(?:报价|算|便宜到)|(?:一口价|到手价|成交价|我卖|下单|定金|订金|转账|打款|付款|汇款|退款|退给|退回|缴费|收款)""")

    fun classify(draft: String): Verdict {
        val text = draft.trim()
        if (text.isEmpty()) return Verdict(Level.LOW, emptyList())

        val high = HIGH.filter { text.contains(it) }
        if (high.isNotEmpty()) return Verdict(Level.HIGH, high)

        if (TRANSFER.containsMatchIn(text)) return Verdict(Level.HIGH, listOf("付款或承诺"))
        if (MONEY.containsMatchIn(text) && OFFER.containsMatchIn(text)) {
            return Verdict(Level.HIGH, listOf("交易金额"))
        }

        val medium = MEDIUM.filter { text.contains(it) }
        if (medium.isNotEmpty()) return Verdict(Level.MEDIUM, medium)

        return Verdict(Level.LOW, emptyList())
    }
}
