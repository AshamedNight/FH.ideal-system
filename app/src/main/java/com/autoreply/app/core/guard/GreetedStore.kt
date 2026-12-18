package com.autoreply.app.core.guard

import android.content.Context

/**
 * 「已打过招呼」的本地账本（只存本机，不上传）。
 *
 * 为什么要它：打招呼是**我们主动对外发第一句**。读降级平台（他趣/觅友）
 * 读不到聊天记录，也就看不出这个人是不是已经招呼过了 —— 同一句开场白
 * 隔一会儿又发一遍，比不回更糟：对方一眼就知道是机器。
 *
 * 判据分两档（键 = 平台 + 对方标识）：
 *   - 读得到昵称：同一个人 [KNOWN_TTL_MS] 内不再生成（默认 3 天）；
 *   - 读不到昵称（他趣/觅友 的常态）：只能按平台记最近一次，[UNKNOWN_COOLDOWN_MS]
 *     内拦第二次 —— 只够防手滑双击，换人隔几秒就能再点。
 *     **没昵称就做不到跨天按人去重**，这是平台摘树的限制，不是这里省了。
 *
 * 只回答「最近打没打过」，不做策略（拦不拦、提示什么都在 ReplyRunner）——
 * 和 PacerGuard 一样：护栏单独一处，出问题先看这里。
 */
object GreetedStore {

    private const val SP = "autoreply_greeted"
    private const val KEY_SEP = "|"
    private const val UNKNOWN = "*"

    /** 读得到对方昵称时，同一个人多久之内不再生成打招呼草稿。 */
    const val KNOWN_TTL_MS = 3 * 24 * 3_600_000L

    /** 读不到昵称时只拦「刚点过又点一下」：换人通常只有几秒，窗口不能长。 */
    const val UNKNOWN_COOLDOWN_MS = 6_000L

    /** 账本保留多久（只用于清理，不影响判定）。 */
    private const val KEEP_MS = 30 * 24 * 3_600_000L
    private const val MAX_ENTRIES = 300

    data class Hit(
        /** 上次填入草稿的时间。 */
        val at: Long,
        /** 上次填的那句（截断过）。 */
        val text: String,
        /** false = 对方昵称读不到，按平台短冷却拦的。 */
        val knownPeer: Boolean,
        /** 还要等多久（毫秒）。 */
        val leftMs: Long,
    )

    /** 空白昵称（读不到）落到同一个占位键上；大小写/首尾空白归一，避免同一个人两个键。 */
    fun keyOf(peer: String): String {
        val p = peer.trim().lowercase()
        return if (p.isEmpty()) UNKNOWN else p
    }

    /**
     * @return null = 可以打；非空 = 不该再打（何时打的、上次填了什么、还剩多久）。
     */
    fun check(
        ctx: Context,
        pkg: String,
        peer: String,
        now: Long = System.currentTimeMillis(),
    ): Hit? {
        if (pkg.isBlank()) return null
        val known = peer.isNotBlank()
        val ttl = if (known) KNOWN_TTL_MS else UNKNOWN_COOLDOWN_MS
        val raw = ctx.applicationContext
            .getSharedPreferences(SP, Context.MODE_PRIVATE)
            .getString(spKey(pkg, peer), null) ?: return null
        val at = raw.substringBefore(KEY_SEP).toLongOrNull() ?: return null
        val text = raw.substringAfter(KEY_SEP, "")
        val left = at + ttl - now
        // left > ttl：系统时钟被往回调过，这条记录不可信，当作可以打
        if (left <= 0L || left > ttl) return null
        return Hit(at = at, text = text, knownPeer = known, leftMs = left)
    }

    /** 草稿交付成功（已填入 / 已挂起 / 已复制到剪贴板）后调用，**不是发送成功**。 */
    fun record(
        ctx: Context,
        pkg: String,
        peer: String,
        text: String,
        now: Long = System.currentTimeMillis(),
    ) {
        if (pkg.isBlank()) return
        val sp = ctx.applicationContext.getSharedPreferences(SP, Context.MODE_PRIVATE)
        val ed = sp.edit()
        ed.putString(
            spKey(pkg, peer),
            "$now$KEY_SEP${text.replace('\n', ' ').take(60)}",
        )
        // 清过期 + 限量：这个账本只会越写越大，而判定只关心最近几天
        val expired = sp.all.entries
            .filter { (_, v) ->
                val at = (v as? String)?.substringBefore(KEY_SEP)?.toLongOrNull() ?: 0L
                now - at > KEEP_MS
            }
            .map { it.key }
        expired.forEach { ed.remove(it) }
        val live = sp.all.size - expired.size
        if (live >= MAX_ENTRIES) {
            sp.all.entries
                .filter { it.key !in expired && it.key != spKey(pkg, peer) }
                .sortedBy { (_, v) -> (v as? String)?.substringBefore(KEY_SEP)?.toLongOrNull() ?: 0L }
                .take(live - MAX_ENTRIES + 1)
                .forEach { ed.remove(it.key) }
        }
        ed.apply()
    }

    /** 清空账本（调试/测试用）。 */
    fun clear(ctx: Context) {
        ctx.applicationContext
            .getSharedPreferences(SP, Context.MODE_PRIVATE)
            .edit().clear().apply()
    }

    private fun spKey(pkg: String, peer: String): String = "$pkg$KEY_SEP${keyOf(peer)}"
}
