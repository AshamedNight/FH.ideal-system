package com.autoreply.app.core.guard

/**
 * 断句后还没发出去的那几句。
 *
 * 存在的理由：一条回复可能被拆成 2~3 条（见 [SentenceSplitter]），
 * 但每次只能填一句 —— 填进去等你发，发完再填下一句。
 * 所以"还没轮到的那几句"必须有个地方暂存。
 *
 * 用单例 + synchronized 而不是传对象：它只有一份队列，
 * 内容在每次生成草稿时被整体重置（[reset]），不存在多会话并存的情况 ——
 * 换会话时会先 [clear]，避免把这句发给上一个会话的人。
 */
object DraftQueue {

    private val queue = ArrayDeque<String>()

    /**
     * 队列里下一条是「多发开场白」的第几条（0 基）；-1 = 这批不是开场白。
     *
     * 为什么要记：跨重启续发靠 [GreetingProgress] 的游标，而"自动填下一段"
     * 这条路（[com.autoreply.app.capture.CaptureService.fillNextSegment]）
     * 填完必须把游标推进。不推的话，退出 App 再进来会**把已经填过的那条再填一遍** ——
     * 因为游标还停在上一条，判据看到"上一条确实发出去了"，就补它自己。
     */
    private var greetNext = -1

    private var greetTotal = 0

    /** 一次生成后，把「还没发的」放进来。会覆盖上一次的残留。 */
    @Synchronized
    fun reset(remaining: List<String>, greetStart: Int = -1, greetTotal: Int = 0) {
        queue.clear()
        queue.addAll(remaining.filter { it.isNotBlank() })
        greetNext = if (queue.isEmpty()) -1 else greetStart
        this.greetTotal = if (queue.isEmpty()) 0 else greetTotal
    }

    /** 即将 [poll] 的那条是开场白的第几条。要在 poll **之前**读。 */
    @Synchronized
    fun greetingIndex(): Int = greetNext

    @Synchronized
    fun greetingTotal(): Int = greetTotal

    /** 取下一条待发的。没有就返回 null。 */
    @Synchronized
    fun poll(): String? {
        val v = queue.removeFirstOrNull() ?: return null
        if (greetNext >= 0) greetNext++
        return v
    }

    /** 换会话 / 停止连点时清空，绝不把上一段的第二句发给下一个人。 */
    @Synchronized
    fun clear() {
        queue.clear()
        greetNext = -1
        greetTotal = 0
    }

    @Synchronized
    fun size(): Int = queue.size
}
