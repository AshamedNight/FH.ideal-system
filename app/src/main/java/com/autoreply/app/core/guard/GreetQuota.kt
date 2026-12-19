package com.autoreply.app.core.guard

import android.content.Context
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Date
import java.util.Locale
import java.util.TimeZone

/**
 * BOSS 直聘 / 58 同城 每天主动打招呼的硬上限（2026-12-19 用户要求，保护账号不被风控）。
 *
 * 规则：
 *   - BOSS 直聘「立即沟通」= 一个招呼；58 同城「申请职位」= 一次投递（用户同样按 50 算）；
 *   - **每天 50 个，写死、不受设置里演示条数/时长影响**；
 *   - 达到 50 后当天禁止再运行这个平台的全自动（演示）或半自动（连点），
 *     直到**次日 09:00** 刷新（不是 0 点：凌晨还在跑的会被算成新的一天）。
 *   - 计数按「9:00 起算的窗口 key」落盘：09:00 前仍归前一天，跨重启、跨场次都不丢。
 *
 * 只记「平台确认成功」的那一下（BOSS 点完「立即沟通」/ 58 看到「投递成功」），
 * 跳过、失败、看错按钮都不算 —— 和 `bossSearchGreeted` / `wubaApplied` 的计数点一致。
 */
object GreetQuota {

    const val BOSS_PKG = "com.hpbr.bosszhipin"
    const val WUBA_PKG = "com.wuba"

    /** 每天硬上限。无论设置里把演示条数/时长改成多少，都越不过这个数。 */
    const val DAILY_LIMIT = 50

    /** 刷新时间：每天 09:00（本地时区）。 */
    const val RESET_HOUR = 9

    private const val SP_NAME = "daily_greet_quota"
    private const val KEY_SEP = "|"

    private const val HOUR_MS = 60 * 60 * 1000L

    fun isQuotaPkg(pkg: String?): Boolean = pkg == BOSS_PKG || pkg == WUBA_PKG

    fun limitOf(pkg: String?): Int = if (isQuotaPkg(pkg)) DAILY_LIMIT else 0

    fun labelOf(pkg: String?): String = when (pkg) {
        BOSS_PKG -> "BOSS直聘"
        WUBA_PKG -> "58同城"
        else -> pkg.orEmpty()
    }

    /**
     * 9:00 起算的周期 key（yyyy-MM-dd）：`now - 9 小时` 的本地日期。
     * 08:59 → 仍是昨天的 key；09:00 → 变成今天的 key（自动清零，不需要定时任务）。
     */
    fun windowKey(nowMs: Long, tz: TimeZone = TimeZone.getDefault()): String {
        val f = SimpleDateFormat("yyyy-MM-dd", Locale.US)
        f.timeZone = tz
        return f.format(Date(nowMs - RESET_HOUR * HOUR_MS))
    }

    /** 下一次刷新时刻：严格晚于 now 的下一个本地 09:00。 */
    fun nextResetAt(nowMs: Long, tz: TimeZone = TimeZone.getDefault()): Long {
        val c = Calendar.getInstance(tz)
        c.timeInMillis = nowMs
        c.set(Calendar.HOUR_OF_DAY, RESET_HOUR)
        c.set(Calendar.MINUTE, 0)
        c.set(Calendar.SECOND, 0)
        c.set(Calendar.MILLISECOND, 0)
        if (c.timeInMillis <= nowMs) c.add(Calendar.DAY_OF_YEAR, 1)
        return c.timeInMillis
    }

    /** 给人看的刷新提示：「今天 9:00」或「明天 9:00」。 */
    fun resetHint(nowMs: Long = System.currentTimeMillis(), tz: TimeZone = TimeZone.getDefault()): String {
        val reset = Calendar.getInstance(tz).apply { timeInMillis = nextResetAt(nowMs, tz) }
        val now = Calendar.getInstance(tz).apply { timeInMillis = nowMs }
        val sameDay = reset.get(Calendar.YEAR) == now.get(Calendar.YEAR) &&
            reset.get(Calendar.DAY_OF_YEAR) == now.get(Calendar.DAY_OF_YEAR)
        return if (sameDay) "今天 9:00" else "明天 9:00"
    }

    /** 当天（当前 9:00 窗口）已成功的招呼数。 */
    fun used(ctx: Context, pkg: String?, nowMs: Long = System.currentTimeMillis()): Int {
        if (!isQuotaPkg(pkg)) return 0
        val sp = ctx.applicationContext.getSharedPreferences(SP_NAME, Context.MODE_PRIVATE)
        return sp.getInt(keyOf(pkg!!, windowKey(nowMs)), 0).coerceAtLeast(0)
    }

    /**
     * 记一次成功的招呼/投递，返回记账后的当天累计。
     *
     * 只支持这两个平台的包名：别的包名传进来直接返回 0，不会误记账。
     */
    fun record(ctx: Context, pkg: String?, nowMs: Long = System.currentTimeMillis()): Int {
        if (!isQuotaPkg(pkg)) return 0
        val sp = ctx.applicationContext.getSharedPreferences(SP_NAME, Context.MODE_PRIVATE)
        val curWindow = windowKey(nowMs)
        val key = keyOf(pkg!!, curWindow)
        val next = sp.getInt(key, 0).coerceAtLeast(0) + 1
        val e = sp.edit().putInt(key, next)
        // 清掉旧周期的键，prefs 不越积越大（只清本包名的，不动另一个平台）。
        sp.all.keys.filter { it.startsWith(pkg + KEY_SEP) && it != key }
            .forEach { e.remove(it) }
        e.apply()
        return next
    }

    fun remaining(ctx: Context, pkg: String?, nowMs: Long = System.currentTimeMillis()): Int {
        if (!isQuotaPkg(pkg)) return Int.MAX_VALUE
        return (DAILY_LIMIT - used(ctx, pkg, nowMs)).coerceAtLeast(0)
    }

    fun exhausted(ctx: Context, pkg: String?, nowMs: Long = System.currentTimeMillis()): Boolean =
        isQuotaPkg(pkg) && used(ctx, pkg, nowMs) >= DAILY_LIMIT

    private fun keyOf(pkg: String, window: String): String = pkg + KEY_SEP + window
}
