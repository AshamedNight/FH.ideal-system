package com.autoreply.app.core.guard

import android.content.Context
import java.util.Calendar

/**
 * 「多发开场白」发到第几条 —— **按会话持久化**。
 *
 * ## 它解决的那个真问题
 *
 * 原来这套三条只活在 [DraftQueue] 里（内存态）。你填第一条、发出去、退出 App，
 * 剩下两条就永远没了：队列随进程结束消失，而下次进这个会话时
 * 读屏能看到"我已经说过话"，`iSaidAlready` 直接为 true，
 * 那条分支根本不会再进。表现就是"设了三条只发一条"。
 *
 * ## 状态只有一个锚点：**上次填进去的原文**
 *
 * 程序永不代点发送，所以"发没发"只能靠读屏推断。这里存下上次填的原文，
 * 下次进来时和"最后一条我方消息"比：
 *
 * - 像 → 你确实发了（可能改了几个字），可以补下一条
 * - 不像，而且已经过了很久 → 你换成了自己的话，这套作废
 * - 不像，但刚填进去不久 → 你还没来得及发，什么都不做
 *
 * 第三种情况是这套设计里最容易搞错的地方：刚填完、还没点发送时进来一次
 * 界面变化事件，如果一律"不像就作废"，游标会被自己的填入动作清掉 ——
 * 所以 [MIN_GAP_MS] 之前一律不动，宁可等。
 *
 * ## 三条必须同时成立，少一条就变成连发
 *
 * 1. 上次那条确认发出（文本相似，[similar]）
 * 2. 对方还没回 —— 由调用方判断（最后一条是我方才进这里）
 * 3. 距上次 ≥ [MIN_GAP_MS] 且**同一天**
 *
 * 第 3 条是核心取舍。「对方不回就连甩三条」是整套行为里最像脚本的一种；
 * 但"隔了半小时你重新打开这个会话"和"3 秒后自动补一句"是两件完全不同的事。
 * 跨天也算一次明确的停止信号 —— 那时候该由破冰/回访接管，不该由开场白库补第二句。
 *
 * ## 一个明说的限制：同时只跟**一个**会话
 *
 * 后填的那个会覆盖前一个。所以"在 A 发了第 1 条、又去 B 发了第 1 条"之后，
 * A 的那套就不会续了。
 *
 * 这是刻意的：另一种做法是按会话存几十条游标，需要过期清理，而漏清的后果是
 * "回到某个旧会话，它突然自己补一句开场白" —— 那比少发一条难受得多。
 * 宁可少发。
 */
class GreetingProgress(context: Context) {

    private val sp = context.getSharedPreferences(SP_NAME, Context.MODE_PRIVATE)

    data class State(
        /** 会话标识。和 SentTracker.detectNewSent 用同一套算法（昵称，读不到时用会话首条消息）。 */
        val key: String,
        /** 下一条要填的索引（0 基）。等于 total 表示这套发完了。 */
        val next: Int,
        /** 这一套一共几条（填入时快照，之后改配置也不改它）。 */
        val total: Int,
        /** 上次填进去的原文，用来判断"有没有发出去"。 */
        val pending: String,
        /** 上次填进去的时刻（墙钟）。**冷却按它算，比按"发出时刻"更保守。** */
        val at: Long,
    )

    fun state(): State? {
        val key = sp.getString(KEY_KEY, "") ?: ""
        if (key.isEmpty()) return null
        val total = sp.getInt(KEY_TOTAL, 0)
        if (total <= 0) return null
        return State(
            key = key,
            next = sp.getInt(KEY_NEXT, 0),
            total = total,
            pending = sp.getString(KEY_TEXT, "") ?: "",
            at = sp.getLong(KEY_AT, 0L),
        )
    }

    /**
     * 记下"我刚把第 [filledIndex] 条写进了输入框"。
     *
     * `next` 推进到 `filledIndex + 1` —— **填入即推进**，不等确认发出。
     * 理由是"确认"这条信息只能从读屏拿，而读屏随时可能读不到（切走了、列表滚动）。
     * 如果非要等确认才推进，那些读不到的情况会让同一条被反复填进输入框。
     * 反过来（推进了但其实没发）也不会重发同一条：下次进来 `pending` 和
     * 最后一条我方消息对不上，按"没发"处理。
     */
    @Synchronized
    fun mark(key: String, total: Int, filledIndex: Int, text: String, now: Long) {
        // 自动填下一段那条路（fillNextSegment）不需要重新读树拿会话标识，
        // 沿用游标里已经记着的那个就行 —— 传空 = 沿用。
        val cur = state()
        val k = key.ifEmpty { cur?.key ?: return }
        val t = if (total > 0) total else (cur?.total ?: return)
        if (k.isEmpty() || t <= 0) return
        sp.edit()
            .putString(KEY_KEY, k)
            .putInt(KEY_TOTAL, t)
            .putInt(KEY_NEXT, filledIndex + 1)
            .putString(KEY_TEXT, text)
            .putLong(KEY_AT, now)
            .apply()
    }

    /**
     * 还能不能接着发下一条。
     *
     * @param lastSelfText 读屏里最后一条**我方**消息。用来确认上次那条真的发出去了。
     * @return 要填的索引（0 基），-1 表示不续发。
     */
    @Synchronized
    fun resumeIndex(key: String, lastSelfText: String, now: Long): Int {
        val s = state() ?: return -1
        if (s.key != key) return -1

        // 发完的游标留着只会让下次一进来就判一次、再清一次。直接收掉。
        if (s.next >= s.total) {
            clear()
            return -1
        }
        // 刚填进去不久：不管像不像，都别动 —— 你可能正准备发。
        if (now - s.at < MIN_GAP_MS) return -1
        // 上次那条对不上：要么没发出去，要么你换成了自己的话。这套到此为止。
        if (!similar(s.pending, lastSelfText)) {
            clear()
            return -1
        }
        // 跨天 → 不补。第二天该由破冰/回访接管，不该由开场白库自己接第二句。
        if (!sameDay(s.at, now)) {
            clear()
            return -1
        }
        return s.next
    }

    /** 对方回话了 / 你换了别的话 / 配置改了 —— 这套都该整体作废。 */
    @Synchronized
    fun clear() {
        sp.edit().clear().apply()
    }

    /**
     * 被拒时用的诊断文案。
     *
     * 不写这个的话，用户看到的是"我明明设了三条，它就是不补"，无从判断是哪条规则拦的。
     * 和面板上「这条已经处理过（30 分钟内不重复）」是同一类需求：**说清被谁拦的**。
     *
     * 只有"已经能看出不会再补了"的原因才返回文案；单纯"时间没到"返回 null ——
     * 那是正常等待，每 900ms 刷一行日志只会把有用的东西淹掉。
     */
    fun whyNot(key: String, lastSelfText: String, now: Long): String? {
        val s = state() ?: return null
        if (s.key != key) return null
        if (s.next >= s.total) return "这一套已经发完（${s.total} 条）"
        if (now - s.at < MIN_GAP_MS) return null
        if (!similar(s.pending, lastSelfText)) {
            return "上次那条没发出去（或你换成了自己的话），这套作废"
        }
        if (!sameDay(s.at, now)) return "隔天了，这套作废（想再开口请用破冰）"
        return null
    }

    companion object {
        // 不再 private：`similar` 现在有两个外部用户 —— 多发开场白的续发判据，
        // 和演示「这条到底发出去没有」的确认（靠文本比，不靠消息条数）。
        const val SP_NAME = "greeting_progress"
        const val KEY_KEY = "key"
        const val KEY_NEXT = "next"
        const val KEY_TOTAL = "total"
        const val KEY_TEXT = "text"
        const val KEY_AT = "at"

        /**
         * 两次之间至少隔 8 分钟。
         *
         * 为什么不是 30 秒（够用户切个 App 回来就行）：这套东西的存在意义是
         * "像同一个人分几次补话"，而**两次之间必须留出对方回话的机会**。
         * 30 秒就补一句，对方连打字的时间都没有 —— 那正是我们要避免的连发。
         * 8 分钟也足够长到"对方真在线早就回了"，所以这时候补是安全的。
         */
        const val MIN_GAP_MS = 8 * 60_000L

        /**
         * 两句话像不像。字符多重集 Dice 系数 ≥ 0.55。
         *
         * 为什么不逐字相等：用户复制出来之后常会顺手改一两个字、删个标点、加个表情 ——
         * 那些都是"这条确实发出去了"，逐字比会把它判成"没发"，于是整套作废。
         * 为什么不用"包含"：改得比较多时（三条里挑一条改写）会漏。
         *
         * 0.55 是压着"改几个字仍然过、换一句话一定不过"那条线取的：
         * 「在吗，今天上班累不累呀」和「在吗今天上班累不累」≈ 0.90，
         * 和「你好呀」≈ 0.13。
         */
        fun similar(a: String, b: String): Boolean {
            val x = a.filter { it.isLetterOrDigit() }
            val y = b.filter { it.isLetterOrDigit() }
            if (x.isEmpty() || y.isEmpty()) return false
            if (x == y) return true
            val pool = HashMap<Char, Int>()
            for (c in x) pool[c] = (pool[c] ?: 0) + 1
            var hit = 0
            for (c in y) {
                val n = pool[c] ?: 0
                if (n > 0) {
                    hit++
                    pool[c] = n - 1
                }
            }
            return 2.0 * hit / (x.length + y.length) >= 0.55
        }

        fun sameDay(a: Long, b: Long): Boolean {
            if (a <= 0L || b <= 0L) return false
            val ca = Calendar.getInstance().apply { timeInMillis = a }
            val cb = Calendar.getInstance().apply { timeInMillis = b }
            return ca.get(Calendar.YEAR) == cb.get(Calendar.YEAR) &&
                ca.get(Calendar.DAY_OF_YEAR) == cb.get(Calendar.DAY_OF_YEAR)
        }
    }
}
