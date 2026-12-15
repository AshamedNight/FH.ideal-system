package com.autoreply.app.core.guard

import android.content.Context

/**
 * BOSS「搜索并打招呼」的岗位去重账本。
 *
 * 老项目 JobPilot 的 `JobStore` 同源：**按「职位名 + 公司名」记账**，打过一次招呼的岗位
 * 之后不再点开。为什么必须落盘而不是只记在内存：
 * 演示一停（到点、手动停止、App 被杀）再开，内存里的记录就没了 —— 同一批岗位会被
 * 再点一遍「立即沟通」。那一方面是重复骚扰招聘方，另一方面平台侧会当成刷量。
 *
 * 用独立 SharedPreferences 文件（和 `features` / `reply_dedup` 分开），
 * 清它不会影响其他配置。
 */
class BossSearchStore(context: Context) {

    private val sp = context.getSharedPreferences("boss_search_jobs", Context.MODE_PRIVATE)

    fun isDone(key: String): Boolean = sp.getBoolean("done_$key", false)

    fun markDone(key: String) {
        if (key.isEmpty()) return
        sp.edit().putBoolean("done_$key", true).apply()
    }

    fun count(): Int = sp.all.keys.count { it.startsWith("done_") }

    companion object {
        /** 指纹：职位名 + 公司名（全角分隔符避免两栏内容互相拼接撞车）。 */
        fun keyOf(title: String, company: String): String =
            (title.trim() + "\u241F" + company.trim()).hashCode().toString()
    }
}
