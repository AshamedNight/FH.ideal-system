package com.autoreply.app.core.guard

import android.content.Context

/**
 * 58 同城「搜索并投递」的岗位去重账本。
 *
 * 和 [BossSearchStore] 同构，但**分开一个 SharedPreferences 文件**：
 * 同一个「职位名 + 公司名」在 BOSS 上打过招呼，不代表在 58 同城投过简历；
 * 两边共用一本账会让 58 以为某个岗位"已经投过"而直接跳过。
 *
 * 为什么必须落盘：演示一停（到点、手动停止、App 被杀）再开，内存里的记录就没了 ——
 * 同一批岗位会被再投一遍，既打扰招聘方，平台侧也容易当成刷简历。
 *
 * 指纹同样是「职位名 + 公司名」（用全角分隔符，避免两栏内容互相拼接撞车）。
 */
class WubaApplyStore(context: Context) {

    private val sp = context.getSharedPreferences("wuba_apply_jobs", Context.MODE_PRIVATE)

    fun isDone(key: String): Boolean = sp.getBoolean("done_$key", false)

    fun markDone(key: String) {
        if (key.isEmpty()) return
        sp.edit().putBoolean("done_$key", true).apply()
    }

    fun count(): Int = sp.all.keys.count { it.startsWith("done_") }

    companion object {
        fun keyOf(title: String, company: String): String =
            (title.trim() + "\u241F" + company.trim()).hashCode().toString()
    }
}
