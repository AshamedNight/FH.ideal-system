package com.autoreply.app.core.guard

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject

/**
 * BOSS「搜索并打招呼」的**场次续跑账本**（2026-12-22 用户需求）。
 *
 * ## 用户现场
 *
 * 「在某个环节卡住之后，重新点击演示会重新来一轮 30 个打招呼，不能继续回复
 *  已经打过招呼的消息。」
 *
 * 根因：`startDemo()` 一进来就 `bossSearchReset()`，把「本场已打招呼几个、
 * 哪些岗位的招呼在等回复、查回复查到哪了、已经处理过哪些会话」全部清零 ——
 * 于是重开演示 = 从第 1 个岗位重新搜、重新点「立即沟通」，已经打过招呼的
 * 那些会话反而没人回去看。
 *
 * ## 记什么（都是"本场"的进度，按 9:00 窗口算一天）
 *
 *  - `greeted`：本场点成功的「立即沟通」个数（`bossSearchGreeted`）
 *  - `checked`：本场查过回复时对应的招呼数（`bossReplyCheckedGreeted`）
 *  - `titles`：本场打过招呼的岗位标题（`bossReplyGreetedTitles`，`公司 | 职位`）
 *  - `doneKeys`：本场查回复时已经处理过的会话行（`bossReplyDoneKeys`）
 *  - `phase`：上次停在查回复的哪个阶段（`BOSS_REPLY_PHASE_*`），0 = 不在查回复
 *  - `window`：`GreetQuota.windowKey` —— 跨天（9:00 刷新）自动作废，不把昨天的账带进来
 *
 * ## 不记什么
 *
 *  - **不记岗位去重**：那是 [BossSearchStore] 的事（`done_<key>`，永久）。
 *    这里只记"本场打过招呼的岗位标题"，用于回到消息页时认得哪些会话是本场招呼的。
 *  - **不记关键词下标 / 卡片位置**：卡住后页面停在哪全看用户手动切到哪，
 *    关键词和结果列表从当前页重新认（不然会去点一张已经不在屏上的卡片）。
 */
class BossDemoStore(context: Context) {

    private val sp = context.applicationContext
        .getSharedPreferences(SP_NAME, Context.MODE_PRIVATE)

    /** 落盘的一份进度快照（全是本场的，session 空串 = 还没存过）。 */
    data class Progress(
        val greeted: Int,
        val checked: Int,
        val phase: Int,
        val titles: List<String>,
        val doneKeys: List<String>,
        val session: String,
    )

    /** 当天（9:00 窗口）还没查完的招呼数：到点该去消息页看回复了。 */
    fun leftToday(nowMs: Long = System.currentTimeMillis()): Int {
        val p = load(nowMs) ?: return 0
        return leftAfterResume(p.greeted, p.checked)
    }

    /**
     * 纯函数：这次重开演示能不能把上一场的进度接上（给 verify 判据模拟用）。
     *
     * 返回还有几个「打过招呼但没回查过回复」的招呼（`greeted > checked`）。
     * 只有 > 0 的上一场才值得回消息页看一遍；打满且查完/没打过的不算「卡住」，
     * 重开就从搜索结果页开始。
     */
    fun leftAfterResume(greeted: Int, checked: Int): Int = (greeted - checked).coerceAtLeast(0)

    /** 读当前窗口的进度；跨窗口/没存过 → null。 */
    fun load(nowMs: Long = System.currentTimeMillis()): Progress? {
        val raw = sp.getString(KEY_PROGRESS, "").orEmpty()
        if (raw.isEmpty()) return null
        val o = runCatching { JSONObject(raw) }.getOrNull() ?: return null
        if (o.optString("window", "") != GreetQuota.windowKey(nowMs)) return null
        return Progress(
            greeted = o.optInt("greeted", 0).coerceAtLeast(0),
            checked = o.optInt("checked", 0).coerceAtLeast(0),
            phase = o.optInt("phase", 0).coerceAtLeast(0),
            titles = strList(o.optJSONArray("titles")),
            doneKeys = strList(o.optJSONArray("doneKeys")),
            session = o.optString("session", ""),
        )
    }

    /** 存当前进度（跨场保留，直到跨天或显式清掉）。 */
    fun save(
        greeted: Int,
        checked: Int,
        phase: Int,
        titles: Collection<String>,
        doneKeys: Collection<String>,
        session: String,
        nowMs: Long = System.currentTimeMillis(),
    ) {
        val o = JSONObject()
            .put("window", GreetQuota.windowKey(nowMs))
            .put("greeted", greeted.coerceAtLeast(0))
            .put("checked", checked.coerceAtLeast(0))
            .put("phase", phase.coerceAtLeast(0))
            .put("titles", JSONArray().apply { titles.forEach { put(it) } })
            .put("doneKeys", JSONArray().apply { doneKeys.forEach { put(it) } })
            .put("session", session)
        sp.edit().putString(KEY_PROGRESS, o.toString()).apply()
    }

    /** 清空（跨天 / 本场彻底结束且确实没活可干了时用）。 */
    fun clear() {
        sp.edit().remove(KEY_PROGRESS).apply()
    }


    private fun strList(a: JSONArray?): List<String> {
        if (a == null) return emptyList()
        val out = ArrayList<String>(a.length())
        for (i in 0 until a.length()) {
            val s = a.optString(i, "")
            if (s.isNotEmpty()) out.add(s)
        }
        return out
    }

    companion object {
        private const val SP_NAME = "boss_demo_progress"
        private const val KEY_PROGRESS = "progress"

        // 上限：标题/已处理 key 列表不会无限涨（本场上限 200 个招呼，够；超了截尾）
        const val MAX_TITLES = 200
        const val MAX_DONE_KEYS = 200
    }
}
