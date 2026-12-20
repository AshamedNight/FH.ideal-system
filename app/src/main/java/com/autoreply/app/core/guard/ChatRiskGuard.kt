package com.autoreply.app.core.guard

import android.content.Context
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Date
import java.util.Locale
import java.util.TimeZone

/**
 * 交友 / 聊赚平台的防风控硬护栏（2026-12-19 欢友封号复盘后新增）。
 *
 * 两道不受设置页（demoMaxSends / demoMaxMinutes）影响的硬闸：
 *   1. **单平台每日自动回复硬上限**（9:00 刷新，与 [GreetQuota] 同周期口径）：
 *      - 高敏聊赚系（欢友 / 同城夜聊）：每天硬封顶 **40 条**；
 *      - 其余交友社交平台（心遇 / 爱聊 / 伊对 / Soul / 他趣 / 觅友）：每天硬封顶 **60 条**。
 *      达到上限后当天禁止该平台继续跑全自动演示（手动/半自动点发送仍由人决定）。
 *   2. **夜间静默时段（00:30–07:30）**：
 *      真人不会在凌晨连续自动回消息，这个时间窗内禁止启动或继续全自动演示。
 *
 * 沙盒假平台（`com.mock.*`）自动豁免，不影响模拟器回归测试。
 */
object ChatRiskGuard {

    /** 高敏聊赚系平台（带金币收益激励，客户端与服务端反外挂最严）。 */
    val HIGH_RISK_PKGS: Set<String> = setOf(
        "com.pangdaishu.huanyou", // 欢友
        "com.huwei.fox",          // 同城夜聊（同源 SDK）
    )

    /** 其余交友 / 陌生人社交平台。 */
    val SOCIAL_PKGS: Set<String> = setOf(
        "com.netease.moyi",          // 心遇
        "com.mosheng",               // 爱聊
        "me.yidui",                  // 伊对
        "cn.soulapp.android",        // Soul
        "com.xingjiabi.shengsheng",  // 他趣
        "com.jiaoliuqu.fengyue",     // 觅友
        "com.immomo.momo",           // 陌陌
    )

    /** 高敏聊赚系单日自动回复硬上限。 */
    const val HIGH_RISK_DAILY_LIMIT = 40

    /** 普通交友社交单日自动回复硬上限。 */
    const val SOCIAL_DAILY_LIMIT = 60

    /** 刷新时间：每天 09:00（本地时区）。 */
    const val RESET_HOUR = 9

    /** 夜间静默窗口：00:30 至 07:30（按当天 0 点起算的分钟数）。 */
    const val QUIET_START_MIN = 0 * 60 + 30
    const val QUIET_END_MIN = 7 * 60 + 30

    private const val SP_NAME = "chat_risk_quota"
    private const val KEY_SEP = "|"
    private const val HOUR_MS = 60 * 60 * 1000L

    fun isExemptPkg(pkg: String?): Boolean =
        pkg.isNullOrBlank() || pkg.startsWith("com.mock.")

    fun isHighRiskPkg(pkg: String?): Boolean = pkg != null && pkg in HIGH_RISK_PKGS

    fun isTrackedPkg(pkg: String?): Boolean =
        pkg != null && (pkg in HIGH_RISK_PKGS || pkg in SOCIAL_PKGS)

    fun limitOf(pkg: String?): Int = when {
        pkg == null -> 0
        pkg in HIGH_RISK_PKGS -> HIGH_RISK_DAILY_LIMIT
        pkg in SOCIAL_PKGS -> SOCIAL_DAILY_LIMIT
        else -> 0
    }

    fun labelOf(pkg: String?): String = when (pkg) {
        "com.pangdaishu.huanyou" -> "欢友"
        "com.huwei.fox" -> "同城夜聊"
        "com.netease.moyi" -> "心遇"
        "com.mosheng" -> "爱聊"
        "me.yidui" -> "伊对"
        "cn.soulapp.android" -> "Soul"
        "com.xingjiabi.shengsheng" -> "他趣"
        "com.jiaoliuqu.fengyue" -> "觅友"
        "com.immomo.momo" -> "陌陌"
        else -> pkg.orEmpty()
    }

    /** 当前是否处于夜间静默窗口（00:30–07:30）。 */
    fun isQuietHours(
        nowMs: Long = System.currentTimeMillis(),
        tz: TimeZone = TimeZone.getDefault(),
    ): Boolean {
        val c = Calendar.getInstance(tz).apply { timeInMillis = nowMs }
        val minOfDay = c.get(Calendar.HOUR_OF_DAY) * 60 + c.get(Calendar.MINUTE)
        return minOfDay in QUIET_START_MIN until QUIET_END_MIN
    }

    /** 夜间静默拦阻说明；非静默时段返回 null。 */
    fun quietBlockReason(
        nowMs: Long = System.currentTimeMillis(),
        tz: TimeZone = TimeZone.getDefault(),
    ): String? {
        if (!isQuietHours(nowMs, tz)) return null
        return "当前处于夜间静默时段（00:30–07:30），防风控暂停全自动演示，07:30 后再跑"
    }

    /** 9:00 起算的周期 key（yyyy-MM-dd）：`now - 9 小时` 的本地日期。 */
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

    fun resetHint(
        nowMs: Long = System.currentTimeMillis(),
        tz: TimeZone = TimeZone.getDefault(),
    ): String {
        val reset = Calendar.getInstance(tz).apply { timeInMillis = nextResetAt(nowMs, tz) }
        val now = Calendar.getInstance(tz).apply { timeInMillis = nowMs }
        val sameDay = reset.get(Calendar.YEAR) == now.get(Calendar.YEAR) &&
            reset.get(Calendar.DAY_OF_YEAR) == now.get(Calendar.DAY_OF_YEAR)
        return if (sameDay) "今天 9:00" else "明天 9:00"
    }

    fun used(ctx: Context, pkg: String?, nowMs: Long = System.currentTimeMillis()): Int {
        if (!isTrackedPkg(pkg)) return 0
        val sp = ctx.applicationContext.getSharedPreferences(SP_NAME, Context.MODE_PRIVATE)
        return sp.getInt(keyOf(pkg!!, windowKey(nowMs)), 0).coerceAtLeast(0)
    }

    /** 记一次演示确认发出的消息，返回记账后的当天累计。 */
    fun record(ctx: Context, pkg: String?, nowMs: Long = System.currentTimeMillis()): Int {
        if (!isTrackedPkg(pkg)) return 0
        val sp = ctx.applicationContext.getSharedPreferences(SP_NAME, Context.MODE_PRIVATE)
        val curWindow = windowKey(nowMs)
        val key = keyOf(pkg!!, curWindow)
        val next = sp.getInt(key, 0).coerceAtLeast(0) + 1
        val e = sp.edit().putInt(key, next)
        sp.all.keys.filter { it.startsWith(pkg + KEY_SEP) && it != key }
            .forEach { e.remove(it) }
        e.apply()
        return next
    }

    fun remaining(ctx: Context, pkg: String?, nowMs: Long = System.currentTimeMillis()): Int {
        val cap = limitOf(pkg)
        if (cap <= 0) return Int.MAX_VALUE
        return (cap - used(ctx, pkg, nowMs)).coerceAtLeast(0)
    }

    fun exhausted(ctx: Context, pkg: String?, nowMs: Long = System.currentTimeMillis()): Boolean {
        val cap = limitOf(pkg)
        return cap > 0 && used(ctx, pkg, nowMs) >= cap
    }

    private fun keyOf(pkg: String, window: String): String = pkg + KEY_SEP + window
}
