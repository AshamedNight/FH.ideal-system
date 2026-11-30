package com.autoreply.app.core.guard

/**
 * 「这句话是我们自己刚写出去的」——用一张内存环形表记着。
 *
 * ## 为什么需要它
 *
 * 气泡长短会骗人。心遇实测（1080 宽）：我方 11 字的气泡文字左边缘在 312（0.29），
 * 再长 2 个字就会跌破 0.26 的阈值，被当成"对方说的" —— 然后程序去回复自己刚说的话。
 *
 * 任何**基于位置**的判据都会在长消息上翻车，因为气泡会向左生长。
 * 但有一件事是确定的：**这段话是我们自己写进输入框/提交上去的**，
 * 只要它原样出现在消息列表里，那它就一定是我方消息。
 *
 * ## 为什么是内存表而不是持久化
 *
 * 它只需要覆盖"从写入到界面渲染出来"这几秒到几分钟。进程重启之后
 * 界面上的旧消息本来就靠位置判，不需要这张表。
 *
 * 只在内存里还有个好处：不落盘就没有隐私问题 —— 用户的话不会因为"防呆"被存下来。
 */
object EchoGuard {

    /** 只记最近 10 条：够覆盖"一句拆成几段发"和"刚填完又填一次"。 */
    private const val CAPACITY = 10

    /** 10 分钟。更久的多半是对方复述或界面重绘，误判成我方反而更糟。 */
    private const val TTL_MS = 10 * 60_000L

    private val items = ArrayDeque<Pair<String, Long>>()

    /** 我们往输入框写了什么（或提交了什么）。 */
    @Synchronized
    fun remember(text: String, now: Long = System.currentTimeMillis()) {
        val t = squash(text)
        if (t.isEmpty()) return
        trim(now)
        items.addLast(t to now)
        while (items.size > CAPACITY) items.removeFirst()
    }

    /** 这条文本是不是我们刚写出去的。 */
    @Synchronized
    fun isEcho(text: String, now: Long = System.currentTimeMillis()): Boolean {
        val t = squash(text)
        if (t.isEmpty()) return false
        trim(now)
        return items.any { it.first == t }
    }

    private fun trim(now: Long) {
        while (items.isNotEmpty() && now - items.first().second > TTL_MS) items.removeFirst()
    }

    /** 和 SentTracker 同一套归一化：只去空白，标点差异说明内容真的被改过。 */
    private fun squash(s: String): String = s.replace(Regex("\\s+"), "")
}
