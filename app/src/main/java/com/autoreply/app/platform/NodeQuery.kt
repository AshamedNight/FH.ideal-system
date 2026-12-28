package com.autoreply.app.platform

import android.graphics.PointF
import android.graphics.Rect
import android.os.Bundle
import android.os.SystemClock
import android.view.accessibility.AccessibilityNodeInfo
import com.autoreply.app.core.llm.EmojiTokens

/**
 * 「读到对方的话没有」最多往上翻几页。
 *
 * 一页 250ms，5 页 = 1.25 秒 —— 比「读不到上下文、这个会话跳过」的代价小得多。
 * 为什么不是 2 页：爱聊的新人会话里，视口从上往下依次是
 * 基本资料卡（415px）+ 折叠卡（355px）+ 两条系统灰框（各 111px），
 * 一屏 1728px 只装得下两三样，翻两页才刚够越过那堆卡。
 */
private const val PEER_SEARCH_PAGES = 5

/**
 * 节点查找与读取。全部是纯查询，**不持有跨调用的节点引用** ——
 * AccessibilityNodeInfo 在窗口切换后会失效，缓存它是崩溃的高发点。
 */
object NodeQuery {

    /** 上次把消息列表滚到底的时间。见 readMessages 里的 2 秒时间窗。 */
    private var lastScrollAt = 0L


    // 24 不够：2026-12-18 接 Soul 时，假平台按真机 dump 重建的聊天页里
    // #et_sendmessage 在实际无障碍树里是第 25 层（DecorView + 页容器比 dump 多几层），
    // firstEditable 遍历不到它 → 明明屏幕上有输入框却报「找不到可写入的输入框」。
    // 真机树也常有 25+ 层（嵌套 Compose/Skin 容器），放宽到 32。
    private const val MAX_DEPTH = 32

    /**
     * 深度优先遍历。最多下探 [maxDepth] 层，防止极端页面把栈打爆。
     *
     * 参数顺序有讲究：[maxDepth] 必须排在 [hit] 之前。
     * Kotlin 的 trailing lambda 只认最后一个参数，如果写成 (root, hit, maxDepth)，
     * 调用处 `collect(root) { ... }` 会把这个 lambda 当成 maxDepth（要 Int），
     * 报 "Type mismatch: inferred type is () -> Boolean but Int was expected"。
     */
    fun collect(
        root: AccessibilityNodeInfo,
        maxDepth: Int = MAX_DEPTH,
        hit: (AccessibilityNodeInfo) -> Boolean,
    ): List<AccessibilityNodeInfo> {
        val out = ArrayList<AccessibilityNodeInfo>()
        val stack = ArrayDeque<Pair<AccessibilityNodeInfo, Int>>()
        stack.addLast(root to 0)
        while (stack.isNotEmpty()) {
            val (node, depth) = stack.removeLast()
            if (hit(node)) out.add(node)
            if (depth >= maxDepth) continue
            for (i in 0 until node.childCount) {
                node.getChild(i)?.let { stack.addLast(it to depth + 1) }
            }
        }
        return out
    }

    fun firstMatch(root: AccessibilityNodeInfo, selectors: List<Selector>): AccessibilityNodeInfo? {
        for (sel in selectors) {
            val found = collect(root) { sel.matches(it) }
            if (found.isEmpty()) continue
            return if (sel.pick == "last") found.last() else found.first()
        }
        return null
    }

    /**
     * 找**真正能接收文字**的节点。
     *
     * 输入框在无障碍树里常常是"套娃"：外层 LinearLayout 有 id、有尺寸
     * （`#et_content_container`、`#all_et_content_container` 就是这种），
     * 真正的 EditText 在里面，或者干脆没暴露出来。
     *
     * 直接对外层容器 `ACTION_SET_TEXT` 会返回 true 但什么也不发生；
     * 更糟的是某些实现返回 false，让人以为"App 禁止写入"。
     * 所以命中后一律往里找可编辑节点，找不到才退回原节点。
     */
    fun firstEditable(root: AccessibilityNodeInfo, selectors: List<Selector>): AccessibilityNodeInfo? {
        for (sel in selectors) {
            val hits = collect(root) { sel.matches(it) }
            for (hit in hits) {
                if (hit.isEditable) return hit
                val inner = collect(hit, maxDepth = 8) {
                    it.isEditable || it.className?.toString() == "android.widget.EditText"
                }
                if (inner.isNotEmpty()) return inner.first()
            }
        }
        // 最后一道兜底：输入框常常对无障碍不可见（自绘，或 importantForAccessibility=no），
        // 常规遍历里一个 edit 节点都没有，但屏幕上确实能打字。
        // 这时"当前输入焦点"往往还拿得到 —— 用户点开过输入框就说明焦点在那儿。
        val focused = try {
            root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
        } catch (_: Exception) {
            null
        }
        if (focused != null && focused.isEditable) return focused
        return null
    }

    /** 页面是不是聊天页。pageHint 为空时视为"不做判断"。 */
    fun isChatPage(root: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        if (profile.pageHint.isEmpty() && profile.listItem.isEmpty()) return true
        // 树里有"会话列表行" → 这是列表页，不是聊天页。**必须排在 pageHint 之前**：
        // 同城的 pageHint 里有 `recyclerview`，而列表页也有同一个 id（2026-12-06 dump）。
        if (looksLikeConversationList(root, profile)) return false
        if (firstMatch(root, profile.pageHint) != null) return true
        // 有的平台把整棵树标成 importantForAccessibility=no（他趣就是这样，
        // 根节点 View [0,0,0] noimp，全树只剩 1 个节点），pageHint 永远找不到。
        // 但输入焦点仍能拿到那个 EditText —— 能拿到就说明在聊天页。
        return firstEditable(root, profile.input) != null
    }

    /**
     * 树里有没有"会话列表行"（`listItem`）。
     *
     * 这是**结构上**区分列表页和聊天页的唯一可靠判据：聊天页的消息气泡是
     * `#ccv_content` / `#tv_content`，没有 `#ll_root_view`。而 pageHint 里的
     * `recyclerview` 两边都有 —— 同城夜聊 2026-12-06 两份 dump 实测，
     * 列表页也是 `RecyclerView #recyclerview`。
     */
    private fun looksLikeConversationList(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
    ): Boolean {
        if (profile.listItem.isEmpty()) return false
        val rows = collect(root) { n -> profile.listItem.any { it.matches(n) } }
        if (rows.isEmpty()) return false
        // 再加一道：**列表行的子树里不该有消息气泡**。
        //
        // 心遇、同城用的是同一套 SDK（行容器都叫 `#ll_root_view`），现在聊天页
        // 里没有这个名字；但万一哪个平台在聊天页也用它包消息行，光看 id 就会
        // 把聊天页判成列表页 —— 后果是演示「点开一个未读会话」结果每轮都在
        // 原地打转。气泡（`ccv_content`）是聊天页独有的结构，用它排除最稳。
        return rows.any { row ->
            collect(row, maxDepth = 6) { n ->
                n.viewIdResourceName?.substringAfterLast('/').orEmpty() in CONTENT_BOX_IDS
            }.isEmpty()
        }
    }

    /**
     * 这个界面上**有没有输入区** —— 也就是"现在到底在不在聊天里"。
     *
     * 为什么不复用 [isChatPage]：它的 pageHint 里通常有 `recyclerview`，
     * 而**会话列表页也是 recyclerview**。同城夜聊真机 2026-12-05 就是这样：
     * 演示停在列表中，`isChatPage` 返回 true，于是把列表每行的"最后一条消息"
     * 当成会话内容读、按输入框算出来的坐标去点 —— 用户看到的是
     * 「草稿填了、没发出去，还直接退出了会话」。
     *
     * 判据只用 `input`（不要求 isEditable）：同城的输入框在无障碍树里从来没暴露过
     * EditText，但容器 id `et_content_container` 是有的，而列表页没有。
     *
     * **profile.input 为空 = 不做判断**（返回 true）。没有声明输入框的平台
     * 本来也填不进去，不能因为这一条把演示挡在门外。
     */
    fun hasComposer(root: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        if (profile.input.isEmpty()) return true
        if (firstMatch(root, profile.input) != null) return true
        // 搜索输入页（BOSS `#et_search` 等）：EditText 正拿着输入焦点，但不是聊天输入框 ——
        // 不分清的话它会被当成会话页，随后又因找不到 `#iv_back` 而停成「离开会话页回结果列表」。
        if (searchInputNode(root, profile) != null) return false
        if (firstEditable(root, profile.input) != null) return true
        // 第二道（结构）：树里有会话列表行 → 列表页。**必须排在 pageHint 之前** ——
        // 同城的 pageHint 含 `recyclerview`，那份声明在列表页同样命中，
        // 于是这一道变成永远返回 true（2026-12-06 用真机 dump 跑出来的假绿）。
        if (looksLikeConversationList(root, profile)) return false
        // 第三道：pageHint 里**按 id 声明的、且不是消息容器的锚点**（同城的 `#chat_input`）。
        // 加这一条是因为前两道都依赖"输入框自己还在树里" —— 同城改版把
        // `et_content_container` 换掉时，前两道会同时失效，演示就会误报
        // "你停在列表页"。而 `#chat_input` 是聊天页独有的。
        // **同时排除与 messageList 相同的选择器**：那是消息列表，列表页也有。
        val idHints = profile.pageHint
            .filter { it.by == "viewId" || it.by == "viewIdEnds" }
            .filter { h -> profile.messageList.none { it == h } }
        if (idHints.isEmpty()) return false
        return firstMatch(root, idHints) != null
    }

    /**
     * 会话指纹：用来判断"点了下一个未读，到底换没换会话"。
     *
     * 昵称能读到的时候，比昵称就够了。但**读不到昵称的平台（同城）这个校验形同虚设**：
     * 原来写的是 `afterPeer.isNotEmpty() && afterPeer == peer`，两个空串一起跳过 ——
     * 点了没反应也当成"切过去了"，接着在同一个会话里再生成一遍。
     *
     * 指纹取"最后一条消息的正文+方向 + 消息条数"。同一屏只有滚动位置不同时可能一样，
     * 但"换了会话"几乎不可能一样 —— 而这份判据只在**两个昵称都读不到**时才用，
     * 误判的代价是多做一次重试，不是乱发。
     */
    fun sessionPrint(root: AccessibilityNodeInfo, profile: PlatformProfile): String {
        val msgs = readMessages(root, profile, scrollToBottom = false)
        if (msgs.isEmpty()) return ""
        val tail = msgs.takeLast(2).joinToString("\u0001") { (if (it.fromOther) "T" else "M") + it.text }
        return "${msgs.size}#$tail"
    }

    fun messageScope(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo =
        firstMatch(root, profile.messageList) ?: root

    /**
     * 读出当前屏幕上的消息，按从上到下的顺序。
     *
     * 只读"可见的"：聊天记录是列表，滑上去的历史不在这里 —— 这符合我们的用法，
     * 因为需要回的是**最新一条**，翻历史反而会把旧消息当新的。
     *
     * 方向判定：先看 viewId 前缀（`left_` / `right_`，爱聊这类左右不同 id 的平台靠它），
     * 再看水平位置（气泡靠左 = 对方，靠右 = 自己）。
     * 位置是各聊天 App 最通用的信号，比"找头像在左还是右"稳 ——
     * 头像节点经常被 App 复用或隐藏，而气泡的横向对齐不会变。
     */
    fun readMessages(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        /**
         * 是否先尝试把消息列表滚到底。
         * 底部全被平台系统卡（家族推荐 / 缘分小助手）占满、需要向上翻回真实消息时传 false，
         * 否则刚往上翻出来又被滚回系统卡里。
         */
        scrollToBottom: Boolean = true,
        /**
         * 滚到底以后**不再因为「全是平台代发招呼」而回退到滚之前那一屏**。
         *
         * 只有 [readBottomTail] 传 true：它的用途恰好相反 —— 要确认的就是
         * 「列表最底下那条到底是谁说的」。回退的话，底部新到的那条招呼被丢掉，
         * 上面那条我方气泡成了末条，调用方就会得出「对方没回」这个错误结论。
         *
         * 真对话（上面一屏）不会因此丢：这一支会用 [mergeTail] 把尾部的招呼**接在**
         * 真实对话后面，而不是替换掉它。
         */
        keepTail: Boolean = false,
    ): List<ChatMessage> {
        if (profile.message.isEmpty()) return emptyList()

        // 先读一次当前画面：如果当前已经能看到真实消息，后面滚到底反而滚进了
        // 满屏系统提示（例如上午聊完、下午平台往底部塞了 3 张家族/缘分小助手卡），
        // 可以回退到这份真实消息，不至于"本来屏幕上就有、一滚反而读空"。
        val beforeScroll = extractMessages(root, profile)

        // 把消息列表滚到底：解决对方新发消息被压在视口外（负高度）导致读到旧消息的问题。
        // 加 2 秒时间窗避免频繁把正在翻历史的用户拽回底部。
        val nowElapsed = SystemClock.elapsedRealtime()
        var scrolled = false
        if (scrollToBottom && nowElapsed - lastScrollAt > 2_000L) {
            lastScrollAt = nowElapsed
            profile.messageList.firstOrNull()?.let { sel ->
                val list = firstMatch(root, listOf(sel))
                var guard = 0
                while (guard++ < 4 &&
                    list?.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD) == true
                ) {
                    scrolled = true
                }
            }
        }
        if (!scrolled) return beforeScroll
        val afterScroll = extractMessages(root, profile)
        return when {
            afterScroll.isEmpty() -> beforeScroll
            // 滚到底以后**只剩平台代发招呼** → 底部被招呼卡占满了，
            // 滚之前那份才有真实对话。不挡这一条，"下午平台往底部塞一张
            // 来自缘分小助手"就会把上午聊的整段顶掉（2026-12-05 引入
            // readableMessage 后的回归：以前那张卡被排掉、afterScroll 为空，
            // 自然回退到 beforeScroll；现在它可读，就变成"非空即采用"）。
            afterScroll.all { it.fromAssistant } && beforeScroll.any { !it.fromAssistant } ->
                if (keepTail) mergeTail(beforeScroll, afterScroll) else beforeScroll
            // 滚到底以后**一句对方的话都没有**，而滚之前有 → 这一滚滚进了底部那堆系统卡里。
            //
            // 灰框（爱聊 `#system_info`）和平台引导卡都**不匹配气泡 id**，却各占一条消息的高度；
            // 滚到底会把它们全塞进视口、把对方那句挤出去。此时 `afterScroll` 非空（我方气泡还在），
            // 上面两条判据都不成立，读数就回退不了 —— 上层拿到的是「读到了消息，但没有对方的话」，
            // 在自动链路里就是「读不到上下文，无法生成回复」（2026-12-12 复发）。
            // 这一条只做加法：只有「滚之前有对方的话」才回退，本来就没有的不受影响。
            afterScroll.none { it.fromOther } && beforeScroll.any { it.fromOther } -> beforeScroll
            else -> afterScroll
        }
    }

    /**
     * 把「滚到底才发现的那几条招呼」**接在**真实对话后面，而不是替换掉它。
     *
     * 只接 after 里 before 没有的（按「方向 + 正文」认人），最多两条 ——
     * 底部那一堆系统卡往往是同一张重复渲染，接五条只会把提示词撑爆。
     * 文本可能和上面的对话重复（对方连发两句一样的），这里不去重那一层：
     * 宁可多一句"嗯"，也不要把最新那条丢了。
     */
    private fun mergeTail(
        before: List<ChatMessage>,
        after: List<ChatMessage>,
    ): List<ChatMessage> {
        val seen = before.map { it.fromOther to it.text }.toHashSet()
        val tail = after.filter { (it.fromOther to it.text) !in seen }.takeLast(2)
        return if (tail.isEmpty()) before else before + tail
    }

    /**
     * 「末条是我方」时唯一还能下的结论前提：**真的在列表底部**。
     *
     * 2026-12-13 真机（新设备）：切进会话后程序上滑找过对方的话（[searchPeerWord]），
     * 或者平台自己把列表停在半路 —— 往下滑**没到底**就停住。这时读到的最新一条
     * 是我方那条，它下面还有一条平台代发的招呼（「来自缘分小助手」）没进视口。
     * 调用方于是得出「对方没回 / 已经回过」，把还能回的会话跳过去。
     *
     * 两个坑都得在这里挡掉：
     *  · **2 秒节流**：上滑刚刷新过 [lastScrollAt]，默认的 `scrollToBottom` 这次
     *    根本不滚，读数一模一样 —— 日志上看不出任何异常，只有把 `lastScrollAt`
     *    清零才真的会动；
     *  · **全招呼回退**：滚到底之后底部只有招呼卡时，[readMessages] 会回退到滚之前
     *    那屏（那是给"读上下文"用的），这里要的恰好相反，所以走 `keepTail`。
     *
     * @param freshRoot 滚完重取根节点：滚动后列表项会被回收，旧引用读到的还是滚之前那屏。
     */
    fun readBottomTail(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        freshRoot: () -> AccessibilityNodeInfo?,
    ): List<ChatMessage> {
        if (profile.message.isEmpty()) return emptyList()
        // 绕过 2 秒节流（见上）。这一行是这个函数存在的理由，删掉等于没写。
        lastScrollAt = 0L
        val atBottom = readMessages(root, profile, scrollToBottom = true, keepTail = true)
        val cur = freshRoot() ?: root
        if (cur === root) return atBottom
        val again = readMessages(cur, profile, scrollToBottom = false, keepTail = true)
        return if (again.size >= atBottom.size) again else atBottom
    }

    /**
     * 把消息列表向上滚一页（看更早的消息）。
     *
     * 真机场景（2026-11-30 同城夜聊）：上午聊过，下午平台往底部连塞家族卡、推荐提示、
     * 「来自缘分小助手」，叠加输入法占掉半屏，底部视口里 100% 都是被排除的系统提示。
     * 向上滚一两页把压在上面的真实消息拉回视口，再配合 `scrollToBottom = false` 读取。
     */
    fun scrollUpOnce(root: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        val list = firstMatch(root, profile.messageList) ?: return false
        val ok = list.performAction(AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD)
        if (ok) lastScrollAt = SystemClock.elapsedRealtime()
        return ok
    }

    /**
     * 一次「往上翻着找对方的话」的结果。
     *
     * [pages] 是实际翻了几页（0 = 当前这一屏就有），[hitTop] 是翻不动了
     * （到顶，或者这个平台的列表根本不吃滚动动作）。这两个数是日志里唯一能区分
     * 「上面真没有」和「我滑不动」的东西。
     */
    data class PeerSearch(
        val messages: List<ChatMessage>,
        val pages: Int,
        val hitTop: Boolean,
        val hasPeerWord: Boolean,
    )

    /**
     * 「这一屏没有对方的话」之后，往上翻着找。**全项目只有这一份实现。**
     *
     * 为什么必须是同一份：这条链有两个调用方 —— [ReplyRunner] 生成前、
     * CaptureService 演示主循环决定"要不要跳过这个会话"。各写一遍的话，
     * 一处改成 5 页、另一处还是 2 页，症状就是「点生成能回、演示照样跳」，
     * 而且两边日志都正常。
     *
     * 为什么是往上翻：爱聊/同城这套 SDK 把系统灰框和引导卡插在**列表尾部**，
     * 滚到底看的就是那堆卡；对方最新那句在它上面一屏。翻页判据只看
     * 「有没有真人说的话」（`fromOther && !fromAssistant`）——
     * 我方气泡和代发招呼都不算，否则一页旧的我方消息就能让它收工。
     *
     * @param initial 调用方已经读到的那一屏（不要重读，省一次遍历）
     * @param freshRoot 每翻一页重取根节点。滚动后列表项会被回收，
     *   拿旧引用读到的还是滚之前那屏 —— 这个坑的现形是「翻了很多页，读数一模一样」。
     */
    suspend fun searchPeerWord(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        initial: List<ChatMessage>,
        maxPages: Int = PEER_SEARCH_PAGES,
        freshRoot: suspend () -> AccessibilityNodeInfo?,
    ): PeerSearch? {
        var cur = root
        var best = initial
        var bestHasPeer = initial.any { it.fromOther && !it.fromAssistant }
        if (bestHasPeer) return PeerSearch(best, 0, false, true)
        var pages = 0
        var hitTop = false
        for (step in 1..maxPages) {
            if (!scrollUpOnce(cur, profile)) {
                hitTop = true
                break
            }
            pages = step
            cur = freshRoot() ?: return null
            val again = readMessages(cur, profile, scrollToBottom = false)
            if (again.count { it.fromOther && !it.fromAssistant } > 0) {
                best = again
                bestHasPeer = true
                break
            }
            // 只有代发招呼（或只有我方）：留着当兜底，但**接着往上翻** ——
            // 一页招呼卡不代表上面没有整段对话。
            if (again.isNotEmpty() && (best.isEmpty() || !best.any { it.fromOther })) {
                best = again
            }
        }
        return PeerSearch(best, pages, hitTop, bestHasPeer)
    }

    /**
     * 当前屏幕是不是「命中了消息节点，但全被当系统提示排掉了」（例如底部全是「来自缘分小助手」）。
     * 用来决定要不要自动上滑一页把被顶上去的真实消息找回来。
     */
    fun hasOnlyExcludedMessages(root: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        if (profile.message.isEmpty()) return false
        val scope = messageScope(root, profile)
        var matched = 0
        var excluded = 0
        for (sel in profile.message) {
            val nodes = collect(scope) { sel.matches(it) }
            for (n in nodes) {
                val t = normalizeMessageText(textOf(n))
                if (t.isEmpty()) continue
                matched++
                // 和读取走同一份判据：能被读出来的就不算"被排掉"
                if (readableMessage(n, profile) == null) excluded++
            }
            if (matched > 0) break
        }
        return matched > 0 && excluded == matched
    }

    private fun extractMessages(root: AccessibilityNodeInfo, profile: PlatformProfile): List<ChatMessage> {
        val scope = messageScope(root, profile)
        val rootRect = Rect()
        root.getBoundsInScreen(rootRect)

        // 聊天内容区的上下边界（可选，见 PlatformProfile.areaTop）。
        // 心遇改版后消息节点没有 id，只能按 TextView 类型找；
        // 用「顶栏容器」「输入区容器」这两个有 id 的锚点夹出中间那块，
        // 顶栏昵称和底部快捷语就被挡在外面了。
        var areaTop = 0
        var areaBottom = Int.MAX_VALUE
        profile.areaTop.firstNotNullOfOrNull { firstMatch(root, listOf(it)) }?.let {
            val b = Rect()
            it.getBoundsInScreen(b)
            if (b.height() > 0) areaTop = b.bottom
        }
        profile.areaBottom.firstNotNullOfOrNull { firstMatch(root, listOf(it)) }?.let {
            val b = Rect()
            it.getBoundsInScreen(b)
            if (b.height() > 0) areaBottom = b.top
        }
        // 方向判定不再用"左边缘三分点"——那个阈值在长消息上必然翻车
        // （我方 11 字 left=312/1080 已经贴着 0.26，多 2 字就成"对方"）。
        // 现在的五档判据见下面 for 循环里 fromOther 的注释。

        val raw = ArrayList<ChatMessage>()
        // 同一个 id 常常同时打在容器和文本节点上（抖音私信页的 #content_layout
        // 就是 LinearLayout 与 TextView 同名），两层都命中会重复。
        // 按「位置 + 文本」去重，只留一条。
        val seen = HashSet<String>()
        for (sel in profile.message) {
            val nodes = collect(scope) { sel.matches(it) }
            for (n in nodes) {
                // 「这条能不能读」只有这一份判据，见 readableMessage：
                // 代发招呼（来自缘分小助手）必须能读出来，平台广告必须读不出来。
                val read = readableMessage(n, profile) ?: continue
                val t = read.first
                val assistantGreeting = read.second
                val r = Rect()
                n.getBoundsInScreen(r)
                if (r.width() <= 0 || r.height() <= 0) continue
                // 落在「聊天区」之外的一律不算消息（顶栏昵称、底部快捷语）
                if (areaTop > 0 || areaBottom != Int.MAX_VALUE) {
                    if (r.top < areaTop || r.bottom > areaBottom) continue
                }
                // 快捷语横滑条 / 挂件 WebView 里的文字，长得跟消息一样但不是
                if (insideNoiseContainer(n)) continue
                val dedupKey = "${r.left},${r.top},${r.right},${r.bottom}|$t"
                if (!seen.add(dedupKey)) continue
                // 「位置+文本」只能挡住 id 完全相同的两个节点。
                // 更常见的是外层容器和内层文本各命中一次：文本一样，
                // 但容器 bounds 含内边距，位置差几十像素，去重键就不同了 ——
                // 表现是同一条消息被读成两条（x=408 / x=480）。
                // 再按「文本相同 且 垂直区间重叠过半」挡一次：
                // 真人连发两条一样的话（「哈哈」「好」）不会垂直重叠，不会误合并。
                val duplicated = raw.any { prev ->
                    prev.text == t &&
                        minOf(prev.rect.bottom, r.bottom) - maxOf(prev.rect.top, r.top) >
                        maxOf(1, r.height() / 2)
                }
                if (duplicated) continue
                // 方向判定，五档优先级（2026-11-30 增强）：
                //
                // 1. **id 前缀**（left_/right_）：布局语义，不随尺寸和气泡长短变化，最稳。
                // 2. **回声表**：这段文本刚从我们这边写出去过 → 一定是我方。
                // 3. **同行结构线索**：同城夜聊头像被标成 [0,0,0,0] hidden，导致 avatarOnLeft 返回 null；
                //    但对方行里挂着 `#fl_gold_text`（+0.93金币），且隐藏头像在内容容器之前（我方在之后）。
                //    内容容器是 `#ccv_content`（文字）或 `#fl_audio_to_text`（语音），两者结构相同。
                //    用结构线索判定，两行以上的宽 VIP 气泡（left=195, right=900）绝不会被误判成我方。
                // 4. **同行头像**：头像在左 = 对方，在右 = 我方。头像位置和气泡长短无关。
                // 5. **双边留白**：右留白 < 左留白 → 我方。
                val idName = n.viewIdResourceName?.substringAfterLast('/').orEmpty()
                val fromOther = if (assistantGreeting) true else when {
                    idName.startsWith("right_") || idName.startsWith("mine_") -> false
                    idName.startsWith("left_") || idName.startsWith("other_") -> true
                    com.autoreply.app.core.guard.EchoGuard.isEcho(t) -> false
                    else -> rowStructuralSide(n)
                        ?: avatarOnLeft(n, rootRect)
                        ?: doubleMarginIsOther(r, rootRect, profile)
                }
                // 代发招呼本身就是对方那边推过来的，方向不看气泡结构 ——
                // 全宽卡片会落到「双边留白」那档被判成我方，那样整条会被当成
                // "我刚说过话"，程序反而不会回。
                val fromAssistant = assistantGreeting || (fromOther && hasAssistantTagInRow(n, rootRect))
                raw.add(ChatMessage(t, fromOther, r, fromAssistant))
            }
            // 第一种选择器命中就够了；多条候选是给版本差异用的，不是用来叠加的
            if (raw.isNotEmpty()) break
        }

        // 补抓「无文字的大表情 / 表情包 / 贴图」行：
        // 平台大表情在无障碍树里只有 ImageView、没有 TextView 文字。
        // 不补抓的话，对方单发一个表情包会被跳过，导致系统误以为「最后一条还是我发的」而卡死。
        extractMediaPlaceholders(root, scope, rootRect, areaTop, areaBottom, profile, raw)

        // 把紧贴在对方气泡下方/上方的独立小助手来源标签（如「来自缘分小助手」）回挂到最近的气泡上。
        // 标签节点本身仍被 exclude / SYSTEM_SENDERS 丢弃，不会变成一条假消息。
        attachAdjacentAssistantTags(scope, areaTop, areaBottom, raw)

        // DFS 顺序不保证等于视觉顺序，按 top 排一次
        raw.sortBy { it.rect.top }
        return raw
    }

    /** 不可见格式字符（零宽空格/BOM），保留 `\u200D` 避免拆散组合表情。 */
    private val INVISIBLE_CHARS = Regex("[\u200B\u200C\uFEFF]+")

    /**
     * 规范化消息文本：
     *   1. 部分平台把内嵌小表情渲染成 Android ImageSpan，无障碍读出来只剩占位符 `\uFFFC`（￼）。
     *      全都是占位符时转成 `[表情]`，让下游去重、记忆和模型都能正确识别；
     *   2. 带正文文字但夹杂内嵌图标（如爱聊的 `[硬币图标] +0.18积分` → `\uFFFC+0.18积分`）时，
     *      剥离 `\uFFFC` 与零宽字符，避免前置占位符绕过积分结算正则或污染提示词。
     */
    fun normalizeMessageText(raw: String): String {
        val t = EmojiTokens.normalizeShortcodes(
            raw.replace('\u00A0', ' ').replace(INVISIBLE_CHARS, "").trim()
        )
        if (t.isEmpty()) return ""
        if (t.contains('\uFFFC') && t.replace("\uFFFC", "").isBlank()) {
            return "[表情]"
        }
        return t.replace("\uFFFC", "").trim()
    }

    /**
     * 补抓聊天列表里「只有图片/大表情、没有正文文字」的消息行。
     *
     * 严格防误判四道门槛（宁可漏抓一个贴图，也绝不能把礼物卡/系统条/资料卡当成对方说话）：
     *   1. 行必须完整落在聊天内容区（areaTop..areaBottom）内，且不在 WebView / 横滑条 / 悬浮广告里；
     *   2. 行不能与已读出的文字消息在垂直方向重叠（有文字的行本来就不是纯表情）；
     *   3. 行内剥离时间戳和平台积分/金币/已读小标签后，**不能残留任何文字**（礼物卡、资料卡、
     *      语音转文字、系统横幅全都有文字，会被这一条全部挡掉）；
     *   4. 行内必须同时具备「明确的左右归属线索（贴边头像 / #fl_gold_text / 左右容器）」和
     *      「尺寸合理的贴图气泡区域（70..520px）」。
     */
    private fun extractMediaPlaceholders(
        root: AccessibilityNodeInfo,
        scope: AccessibilityNodeInfo,
        rootRect: Rect,
        areaTop: Int,
        areaBottom: Int,
        profile: PlatformProfile,
        out: MutableList<ChatMessage>,
    ) {
        if (rootRect.width() <= 0) return
        val pkg = profile.pkg
        if (pkg != "com.netease.moyi" && pkg !in FLAT_ROW_PKGS) return

        val minRowWidth = (rootRect.width() * 0.9f).toInt()
        val candidateRows: List<AccessibilityNodeInfo> = when (pkg) {
            // 同城夜聊 / 爱聊 / 欢友：消息列表就是直接父容器，逐行看直接子节点最干净
            in FLAT_ROW_PKGS -> {
                if (scope === root) emptyList()
                else (0 until scope.childCount).mapNotNull { scope.getChild(it) }
            }
            // 心遇：新版消息列表无 id，扫描聊天区内的全宽叶子行容器
            else -> collect(scope, maxDepth = 16) { n ->
                if (insideNoiseContainer(n) || insideRefreshHeader(n)) return@collect false
                val r = Rect()
                n.getBoundsInScreen(r)
                if (r.width() < minRowWidth || r.height() !in 110..700) return@collect false
                if (areaTop > 0 && r.top < areaTop) return@collect false
                if (areaBottom != Int.MAX_VALUE && r.bottom > areaBottom) return@collect false
                // 只取最内层的全宽行容器（避免把整个列表容器当成一行）
                var hasFullWidthChild = false
                for (i in 0 until n.childCount) {
                    val ch = n.getChild(i) ?: continue
                    val cr = Rect()
                    ch.getBoundsInScreen(cr)
                    if (cr.width() >= minRowWidth && cr.height() >= 100) {
                        hasFullWidthChild = true
                        break
                    }
                }
                !hasFullWidthChild
            }
        }

        val screenW = rootRect.width()
        for (row in candidateRows) {
            if (insideNoiseContainer(row) || insideRefreshHeader(row)) continue
            val rowRect = Rect()
            row.getBoundsInScreen(rowRect)
            if (rowRect.width() < minRowWidth || rowRect.height() !in 90..720) continue
            if (areaTop > 0 && rowRect.top < areaTop) continue
            if (areaBottom != Int.MAX_VALUE && rowRect.bottom > areaBottom) continue

            // 已读出文字消息的行直接跳过
            val overlapsText = out.any { msg ->
                minOf(msg.rect.bottom, rowRect.bottom) - maxOf(msg.rect.top, rowRect.top) > 20
            }
            if (overlapsText) continue

            // 遍历整行，收集「正文类文字」「头像」「媒体气泡」「同城金币角标」
            var hasBlockingText = false
            var hasGoldBadge = false
            var avatarLeftSide: Boolean? = null
            var mediaNode: AccessibilityNodeInfo? = null
            var mediaRect: Rect? = null

            val stack = ArrayDeque<Pair<AccessibilityNodeInfo, Int>>()
            stack.addLast(row to 0)
            while (stack.isNotEmpty() && !hasBlockingText) {
                val (n, depth) = stack.removeLast()
                val cls = n.className?.toString().orEmpty()
                val id = n.viewIdResourceName?.substringAfterLast('/').orEmpty()
                if (id == "fl_gold_text" || id == "tv_gold_text") {
                    hasGoldBadge = true
                }
                val txt = n.text?.toString()?.trim().orEmpty()
                if (txt.isNotEmpty() && !isIgnorableRowLabel(txt, id)) {
                    hasBlockingText = true
                    break
                }
                val nr = Rect()
                n.getBoundsInScreen(nr)
                val nw = nr.width()
                val nh = nr.height()
                if (nw > 0 && nh > 0 && nr.top >= rowRect.top - 10 && nr.bottom <= rowRect.bottom + 10) {
                    val isAvatarId = id == "left_avatar" || id == "right_avatar" || id == "user_avatar_iv"
                    val isHuggingSquare = nw in 60..190 && nh in 60..190 &&
                        nw.toFloat() / nh in 0.7f..1.4f &&
                        (nr.left - rowRect.left <= 200 || rowRect.right - nr.right <= 200)
                    if (isAvatarId || isHuggingSquare) {
                        if (avatarLeftSide == null) {
                            avatarLeftSide = when {
                                id == "left_avatar" -> true
                                id == "right_avatar" -> false
                                else -> nr.centerX() < rootRect.centerX()
                            }
                        }
                    } else {
                        val isImageLike = cls.endsWith("ImageView") ||
                            cls.contains("Drawee", ignoreCase = true) ||
                            cls.contains("Lottie", ignoreCase = true) ||
                            cls.contains("Gif", ignoreCase = true) ||
                            cls.contains("Svga", ignoreCase = true) ||
                            id == "ccv_content" ||
                            id == "cl_container" ||
                            (pkg == "com.netease.moyi" && n.isClickable && cls.endsWith("ViewGroup"))
                        if (isImageLike &&
                            nw in 70..560 && nh in 70..560 &&
                            nr.left >= 150 && nr.right <= screenW - 150
                        ) {
                            // 避开贴在屏幕边缘的小挂件/角标，优先选面积更大的图片/表情气泡
                            if (mediaRect == null || nw * nh > mediaRect.width() * mediaRect.height()) {
                                mediaNode = n
                                mediaRect = nr
                            }
                        }
                    }
                }
                if (depth < 8) {
                    for (i in 0 until n.childCount) {
                        n.getChild(i)?.let { stack.addLast(it to depth + 1) }
                    }
                }
            }

            if (hasBlockingText) continue
            val bubble = mediaNode ?: continue
            val bubbleRect = mediaRect ?: continue

            val fromOther = when (pkg) {
                "com.huwei.fox" -> when {
                    hasGoldBadge -> true
                    else -> rowStructuralSide(bubble)
                        ?: avatarLeftSide
                        ?: doubleMarginIsOther(bubbleRect, rootRect, profile)
                }
                // 心遇 / 爱聊 / 欢友：必须有明确贴边头像（否则不冒充消息行）。
                // 欢友 2026-12-08 刚接入、还没有纯表情消息的 dump —— 先走这条保守的，
                // 最坏漏读一条表情，不会把礼物卡 / 加成卡当成对方说话。
                else -> avatarLeftSide ?: continue
            }

            out.add(ChatMessage("[表情]", fromOther, bubbleRect))
        }
    }

    /**
     * 一行消息里可以忽略的辅助标签（时间戳 / 积分角标 / 金币角标 / 已读未读）。
     * 除此之外只要出现任何文字（礼物卡、语音转文字、系统提示、资料卡），就不算纯表情行。
     */
    private fun isIgnorableRowLabel(text: String, id: String): Boolean {
        if (text.contains('\uFFFC') && text.replace("\uFFFC", "").isBlank()) return true
        val cleaned = normalizeMessageText(text)
        if (cleaned.isEmpty()) return true
        if (id == "tv_time" || id == "tv_gold_text" || id == "right_iv_text_readState_iv") return true
        if (TIME_ONLY.matches(cleaned) || DATE_ONLY.matches(cleaned)) return true
        if (PLUS_POINTS.containsMatchIn(cleaned) || BARE_REWARD.matches(cleaned)) return true
        if (cleaned == "未读" || cleaned == "已读") return true
        if (cleaned.contains("金币") && cleaned.length <= 14) return true
        if (SHORT_NOTICE_HINTS.any { cleaned.contains(it) } && cleaned.length < 14) return true
        return false
    }

    /** 只排除真正的下拉刷新头 / 加载更多条，不误伤外层包住整张消息列表的 `#refreshLayout`。 */
    private fun insideRefreshHeader(node: AccessibilityNodeInfo): Boolean {
        var cur: AccessibilityNodeInfo? = node
        var depth = 0
        while (cur != null && depth < 6) {
            val id = cur.viewIdResourceName?.substringAfterLast('/').orEmpty()
            if (id.startsWith("srl_") ||
                id.contains("fetch_more", ignoreCase = true) ||
                id.contains("load_more", ignoreCase = true)
            ) {
                return true
            }
            cur = cur.parent
            depth++
        }
        return false
    }

    /**
     * 取一个有意义的文本。
     *
     * 消息的锚点常常是**容器**而不是 TextView（豆包页的消息节点是 LinearLayout #dyl，
     * 它自己的 text 是 null，文字在它的子节点里）。所以命中容器时往下找，
     * 但只找 4 层 —— 再深就可能捞到别的东西。
     */
    private fun textOf(node: AccessibilityNodeInfo, depth: Int = 0): String {
        val own = node.text?.toString()?.trim().orEmpty()
        if (own.isNotEmpty()) return own
        if (depth >= 4) return ""
        // 引用消息（爱聊 2026-12-04）：容器里**第一个**子节点通常是引用块
        // （被引用者昵称 + `[引用内容不存在]`），真正的正文排在它后面。
        // 原来只取第一个非空子树 → 读到的是引用壳，正文被丢掉；
        // 更糟的是引用壳可能被当成"对方最新一句"，于是看上去「这条消息检测不到」。
        // 这里先把子文本收齐：只要有 `[引用…]` 标记，就取标记**之后**那段当正文。
        val childTexts = ArrayList<String>(node.childCount)
        for (i in 0 until node.childCount) {
            val child = node.getChild(i) ?: continue
            val t = textOf(child, depth + 1)
            if (t.isNotEmpty()) childTexts.add(t)
        }
        if (childTexts.isEmpty()) return ""
        val quoteIdx = childTexts.indexOfFirst { QUOTE_MARKER.containsMatchIn(it) }
        if (quoteIdx >= 0) {
            val body = childTexts.subList(quoteIdx + 1, childTexts.size)
                .joinToString("\n").trim()
            if (body.isNotEmpty()) return body
            // 正文和引用块挤在同一个子节点里（`昵称\n[引用…]\n正文`）→ 就地剥。
            // 剥完是空串 = 只有引用、对方没打字，返回空让调用方丢掉这条，
            // 否则会退回去把「昵称」当成对方说的话。
            return stripQuoteWrapper(childTexts[quoteIdx])
        }
        if (childTexts.size == 1) return childTexts[0]
        // ---- 多段、但**没有** `[引用…]` 占位符（2026-12-04 第二轮）----
        //
        // 引用的是**图片/表情**时，爱聊的引用框里只有昵称（`你`）和一张缩略图，
        // 没有任何文字占位符 → 上面那条 QUOTE_MARKER 分支根本命中不了，
        // 于是落到这里；而正文排在引用框**之后**。
        //
        // 老写法 `childTexts.first()` 于是拿到「你」两个字：它不是空串、也能过
        // isRealMessage，就这么成了一条"对方最新一句"。下游要么拿它去生成
        // （答非所问），要么方向判成我方 → 走到「对方还没回（最后一句是你发的）」
        // → 真机现象就是**一出现引用框就生成不出回复**。
        //
        // 改成从后往前挑，跳过气泡里的装饰（见 isBubbleDecoration）：
        //   - 时间戳 / 已读未读 / 积分角标 / 小助手来源，这些和正文挤在同一容器；
        //   - 引用框顶上那行昵称（`你` `对方`）。
        // 再把"我方回声"排到后面：引用框里装的往往**就是我方刚说过的那句**，
        // EchoGuard 认得出来。引用的是对方自己的原话时认不出，就退回最后一段 ——
        // 拿错一段正文也比拿昵称强。
        val candidates = ArrayList<String>(childTexts.size)
        for (i in childTexts.indices.reversed()) {
            if (isBubbleDecoration(childTexts[i])) continue
            candidates.add(childTexts[i])
        }
        if (candidates.isEmpty()) return childTexts.last()
        return candidates.firstOrNull { !com.autoreply.app.core.guard.EchoGuard.isEcho(it) }
            ?: candidates.first()
    }

    /**
     * 引用框顶上那行"谁说的"：`你` / `我` / `TA` / `对方`，可能带冒号。
     *
     * 只认这种**指代**，不按长度一刀切 —— 正文本来就可能是「嗯」「哈哈」
     * 这种两个字的话，用长度当判据会把正文一起跳掉。
     */
    private val QUOTE_NICK = Regex("^(你|我|TA|ta|他|她|对方)\\s*[:：]?$")

    /**
     * 气泡内部的装饰文字：时间戳、已读未读、积分/金币角标、小助手来源、引用框昵称。
     * 取"第几段才是正文"时必须先挑掉它们，否则会拿到「已读」或「你」。
     */
    private fun isBubbleDecoration(text: String): Boolean {
        val t = normalizeMessageText(text)
        if (t.isEmpty()) return true
        if (TIME_ONLY.matches(t) || DATE_ONLY.matches(t)) return true
        if (PLUS_POINTS.containsMatchIn(t) || BARE_REWARD.matches(t)) return true
        if (t == "已读" || t == "未读" || t == "送达" || t == "已送达") return true
        if (isAssistantAttributionTag(t)) return true
        if (QUOTE_NICK.matches(t)) return true
        return false
    }

    /**
     * 引用消息的标记：`[引用内容不存在]`、`[引用]`、`[引用消息]` 这类方括号短语。
     *
     * 只认方括号里的「引用」二字，不认单独的"引用" —— 正文里说"引用一下你的话"
     * 不该被剥掉半句。
     */
    private val QUOTE_MARKER = Regex("""\[引用[^\]]*\]""")

    /**
     * 剥掉引用外壳，只留真正的回复正文。
     *
     * 引用消息在无障碍树里可能被读成一整段多行文本：
     *
     *   会飞的咸鱼干
     *   [引用内容不存在]
     *   反正他都想要，面子里子
     *
     * 如果原样送去生成，模型会去接"引用内容不存在"；而如果这段被当成一条独立消息，
     * 真正的正文（最后一行）反而被顶掉。所以这里只保留标记之后的内容。
     *
     * 标记之后为空 → 这条只有引用、对方没写正文，返回空串让调用方丢弃它。
     * 没有标记 → 原样返回（普通消息不受影响）。
     */
    private fun stripQuoteWrapper(text: String): String {
        val m = QUOTE_MARKER.find(text) ?: return text
        val after = text.substring(m.range.last + 1).trim()
        if (after.isEmpty()) return ""
        // 标记和正文在同一行（`[引用] 正文`）→ 整段就是正文
        return after
    }

    private val TIME_ONLY =
        Regex("^(今天|昨天|前天|凌晨|早上|上午|中午|下午|晚上|深夜)?\\s*\\d{1,2}:\\d{2}$")
    private val DATE_ONLY =
        Regex("^(昨天|今天|前天|星期[一二三四五六日])$|^\\d{1,2}月\\d{1,2}日(\\s*\\d{1,2}:\\d{2})?$")

    /**
     * 节点是不是在「不承载聊天记录」的容器里。
     *
     * 心遇真机上踩到的两类干扰：
     *   - 底部快捷语（「哥哥，找到对象了吗？」）在 HorizontalScrollView 里，
     *     按类型抓 TextView 时会把它当成对方说的话 —— 回复会答非所问；
     *   - 挂件/活动是 WebView（「26感恩挂件」），文字同样会被读出来。
     * 聊天记录在主列表里，这两类容器几乎不承载消息，往上找 8 层命中就跳过。
     */
    private fun insideNoiseContainer(node: AccessibilityNodeInfo): Boolean {
        var cur: AccessibilityNodeInfo? = node
        var depth = 0
        while (cur != null && depth < 8) {
            val cls = cur.className?.toString().orEmpty()
            if (cls == "android.webkit.WebView" ||
                cls == "android.widget.HorizontalScrollView"
            ) {
                return true
            }
            cur = cur.parent
            depth++
        }
        return false
    }

    fun isRealMessage(text: String): Boolean {
        val t = normalizeMessageText(text)
        if (t.isEmpty()) return false
        // 纯时间戳不是消息：几乎每个聊天页都会把时间插在列表里
        if (TIME_ONLY.matches(t)) return false
        if (DATE_ONLY.matches(t)) return false
        // 平台自己的营销提示混在同一个列表里，长得跟消息一模一样
        if (looksLikeSystemNotice(t)) return false
        return true
    }

    /**
     * 「消息列表那一层 RecyclerView 的直接子节点就是消息行」的平台。
     *
     * 这三个包的 selector **并不相同**（爱聊是 `editText` / `left_iv_text`，同城和欢友是
     * `et_content_container` / `tv_content`），能归成一族只是因为 [extractMediaPlaceholders]
     * 补抓纯表情行时**逐行看直接子节点**这个动作对它们都成立、对心遇不成立
     * （心遇的消息列表整条分支都摘了 id，得在聊天区里扫全宽叶子行）。
     *
     * 同城夜聊（`com.huwei.fox`）与欢友（`com.pangdaishu.huanyou`）是**同一套 SDK**：
     * 2026-12-08 拿欢友的 dump 逐 id 对过，`recyclerview` / `ccv_content` / `cl_container` /
     * `tv_content` / `et_content_container` / `all_et_content_container` / `ll_edit_input` /
     * `chat_input` / `txt_top_center` / `tv_next` / `tv_unread_count` / `fastreplyview` 全对上，
     * 连 `fl_bannner` 双 n 的拼写错误都一样。
     *
     * 收成一个集合而不是逐个写 `pkg != "a" && pkg != "b"`：这个系列还有别的马甲，
     * 漏一处的症状是「文字消息读得到、纯表情消息全丢」——不报错，只是少几条。
     */
    // Soul（2026-12-19 普通聊天页 dump）：纯表情消息是 #item_root 下 #llExpression(desc="表情") > #image，无文字节点；不补抓的话对方最后一个表情会漏读、
    // 程序以为最后一句是我方，直接不回。行结构：#item_root → #layout_content → 贴边 #avatar(177px) + #container。
    private val FLAT_ROW_PKGS = setOf("com.huwei.fox", "com.mosheng", "com.pangdaishu.huanyou", "cn.soulapp.android")

    /**
     * 同城夜聊行内「内容容器」的 id：文字气泡 `#ccv_content`、语音正文 `#fl_audio_to_text`。
     * 用错一个的后果见 [rowStructuralSide] 的注释。
     */
    private val CONTENT_BOX_IDS = setOf("ccv_content", "fl_audio_to_text")

    /**
     * 同行结构线索判定方向（返回 true=对方，false=我方，null=不适用，交给下一档）。
     *
     * 专治「头像在无障碍树里是 [0,0,0,0] hidden、气泡变宽后双边留白反转」的平台
     * （真机 2026-11-30 同城夜聊：`[195, ..., 900]` 两行 VIP 气泡 leftMargin=195 > rightMargin=180，
     * 双边留白反判成我方 → 报「最后一条不是对方发的」）：
     *   1. 同城夜聊行内"内容容器"的父容器里：
     *      - 对方行带 `#fl_gold_text` / `#tv_gold_text`（+0.93金币），我方行绝没有；
     *      - 对方行的隐藏头像占位 `View [0,0,0,0]` 排在内容容器 **之前**，我方排在**之后**。
     *
     * ## 为什么内容容器不是只有一个 id
     *
     * 文字气泡是 `#ccv_content`，**语音消息（转文字）是 `#fl_audio_to_text`**，后者整行没有
     * ccv_content（2026-11-18 语音页 dump）。只认 ccv 的后果很具体：语音行落到
     * `doubleMarginIsOther`，而 `#tv_audio_to_text [195,...,909]` 左留白 195 > 右留白 171
     * → 对方的语音被判成「我方说的」。这类平台语音量大，等于大半段对话方向全反。
     */
    private fun rowStructuralSide(node: AccessibilityNodeInfo): Boolean? {
        // 往上最多找 6 层：文字行 `tv_content → cl_container → ccv_content` 是 2 层，
        // 语音行 `tv_audio_to_text → fl_audio_to_text` 是 1 层，留足余量
        // （层数和 tools/verify_dump_profile.py 的 row_structural_side 必须一致）
        var box: AccessibilityNodeInfo? = node
        var depth = 0
        while (box != null && depth < 6) {
            val id = box.viewIdResourceName?.substringAfterLast('/').orEmpty()
            if (id in CONTENT_BOX_IDS) break
            box = box.parent
            depth++
        }
        // 深度用完时 box 可能非空但 id 不在集合里 —— 必须再校验一次
        val contentBox = box ?: return null
        if (contentBox.viewIdResourceName?.substringAfterLast('/').orEmpty() !in CONTENT_BOX_IDS) {
            return null
        }

        val rowGroup = contentBox.parent ?: return null
        var boxIdx = -1
        var hiddenBefore = false
        var hiddenAfter = false
        for (i in 0 until rowGroup.childCount) {
            val child = rowGroup.getChild(i) ?: continue
            val cid = child.viewIdResourceName?.substringAfterLast('/').orEmpty()
            if (cid == "fl_gold_text" || cid == "tv_gold_text") return true
            if (cid in CONTENT_BOX_IDS) {
                boxIdx = i
                continue
            }
            val cr = Rect()
            child.getBoundsInScreen(cr)
            val isHiddenPlaceholder = cr.width() == 0 && cr.height() == 0
            if (isHiddenPlaceholder) {
                if (boxIdx < 0) hiddenBefore = true else hiddenAfter = true
            }
        }
        if (hiddenBefore && !hiddenAfter) return true
        if (hiddenAfter && !hiddenBefore) return false
        return null
    }

    /**
     * 同一行里有没有头像，它在左还是在右。
     *
     * 先向上找到"整行"（宽度接近根节点），再在这行里找**贴边的正方形**。
     * 为什么必须贴边：气泡里可能嵌着礼物小图标、表情缩略图，它们也是正方形，
     * 但不是头像 —— 头像一定靠在行的一端。
     *
     * 找不到返回 null，交给下一档判据（双边留白）。
     */
    private fun avatarOnLeft(node: AccessibilityNodeInfo, rootRect: Rect): Boolean? {
        val rowWidth = (rootRect.width() * 0.9f).toInt()
        var cur: AccessibilityNodeInfo? = node.parent
        // 7 层：心遇实测「文字节点 → 整行容器」隔了 **5 层**
        // （行容器 → 3 个 ViewGroup → 内边距容器 → TextView），
        // 原来写 4 层永远走不到顶，这个判据等于没生效，全靠双边留白兜着。
        var depth = 0
        while (cur != null && depth < 7) {
            val row = Rect()
            cur.getBoundsInScreen(row)
            if (row.width() >= rowWidth) {
                var found: AccessibilityNodeInfo? = null
                val stack = ArrayDeque<Pair<AccessibilityNodeInfo, Int>>()
                stack.addLast(cur to 0)
                while (stack.isNotEmpty() && found == null) {
                    val (n, d) = stack.removeLast()
                    if (n !== node) {
                        val r = Rect()
                        n.getBoundsInScreen(r)
                        val w = r.width()
                        val h = r.height()
                        val square = w in 60..190 && h in 60..190 && w.toFloat() / h in 0.7f..1.4f
                        // 贴边才算头像：离行左端/右端超过 200px 的方形图标不算
                        val hugging = r.left - row.left <= 200 || row.right - r.right <= 200
                        if (square && hugging) found = n
                    }
                    if (d < 3) {
                        for (i in 0 until n.childCount) n.getChild(i)?.let { stack.addLast(it to d + 1) }
                    }
                }
                val av = found ?: return null
                val ar = Rect()
                av.getBoundsInScreen(ar)
                return ar.centerX() < rootRect.centerX()
            }
            cur = cur.parent
            depth++
        }
        return null
    }

    /**
     * 双边留白兜底：左留白 < 右留白 → 对方。
     *
     * 我方气泡右缘贴屏幕右边，所以右边剩下的空白一定小于左边 ——
     * 消息越长，左留白越大、右留白越小，判据反而更准。
     * 这正是单边 left 阈值做不到的（长消息会把 left 撑到阈值以外）。
     * 两边接近时（居中布局）退回平台配置的比例阈值。
     */
    private fun doubleMarginIsOther(r: Rect, rootRect: Rect, profile: PlatformProfile): Boolean {
        val leftMargin = r.left
        val rightMargin = rootRect.width() - r.right
        val near = kotlin.math.abs(leftMargin - rightMargin) < rootRect.width() * 0.05f
        if (near && profile.mineMinLeftRatio > 0f) {
            return leftMargin < (rootRect.width() * profile.mineMinLeftRatio).toInt()
        }
        return leftMargin < rightMargin
    }

    /**
     * 是不是平台塞进来的系统/营销提示。
     *
     * ## 为什么不能只靠 profiles.json 的 exclude
     *
     * 那边是按**整句片段**匹配的，而平台文案天天改一字：
     * 配置里写「消息发出没有回复」，线上变成了「消息发出**还**没回复」；
     * 「别错过缘分，主动发一句消息可以加深他对你的印象」「2分钟内回复有效内容
     * 还有额外红包奖励哟！」更是从没进过词表。真机后果很具体：
     * 这些字被当成对方说的话（超过 12 字 → 走"长文本应答"），
     * 输入框里就出现「那挺不容易的」—— 对方根本没说话。
     *
     * 所以这里按**特征短语**兜一层。列表只放几乎不可能出现在真人聊天里的话
     * （"红包奖励""金币收益""试试热聊话题"这类），命中一个就丢 ——
     * 宁可漏判一句真人消息，也不要凭空生成一句答非所问的回复。
     */
    private fun looksLikeSystemNotice(text: String): Boolean {
        val t = normalizeMessageText(text)
        if (t.isEmpty()) return false
        // 系统发送者：这类**根本不看长度**，命中就丢。
        // 「缘分小助手」「爱聊猫」会以真人气泡的形式推一句招呼 —— 被当成对方说话时，
        // 程序会以为"对方第一次打招呼"，回一句开场白；而对方其实什么都没说。
        if (SYSTEM_SENDERS.any { t.contains(it) }) return true
        // 积分/金币结算行：不论前面是否带硬币图标/占位符或附带前后缀（如爱聊 `￼ +0.18积分`、
        // 心遇 `+0.80积分`、同城 `+0.93金币`），一律不看长度直接拦截；
        // 正常人聊「信用卡积分」「积分商城」不含 `[+＋]数字积分` 或 `获得数字积分`，不会误杀。
        if (PLUS_POINTS.containsMatchIn(t) || BARE_REWARD.matches(t)) return true
        // **再卡长度**：真人被这套规则误伤的典型是「你怎么还没回复我」（10 字），
        // 而平台文案基本都是完整的一句推销，很少短于 14 字。
        // 有了这个门槛，"还没回复""金币"这些词才敢放进词表。
        if (t.length < 14) {
            // 但**短的平台标签**要单独拦：心遇在每个对方气泡下面挂一行
            // 「回复赚积分」，只有 5 个字，长度门槛根本挡不住；
            // 而消息选择器在没有 id 时会退回 `className=TextView`，于是它被当成
            // 对方说的话，草稿就变成在回答"回复赚积分"（真机 2026-11-29）。
            // 这几个短语真人几乎不可能整句照抄，所以短句命中即丢。
            return SHORT_NOTICE_HINTS.any { t.contains(it) }
        }
        return SYSTEM_NOTICE_HINTS.any { t.contains(it) }
    }

    /**
     * 读空时，视口是不是被平台提示卡/引导条占满了。
     *
     * 真机（爱聊 2026-12-03）：新人会话里平台塞了一条「对方新人给你发消息固定5金币/条…
     * 祝遇有缘人」的引导卡，把真实消息顶到上一屏。它**不匹配任何气泡 id**，
     * 所以 `hasOnlyExcludedMessages` 命中数是 0、`emptyDiagnosis` 只会说"选择器一个都没命中"
     * —— 看起来像配置坏了，其实配置一点问题没有。这里单独认一次，
     * 让日志和界面都能说出"被卡挡住了"，而不是让人去改一份正确的配置。
     *
     * 判据刻意"宽进"：只要够宽（≥60% 屏宽）、够高（≥90px）、文案像平台推销就报。
     * 它只用于**解释**读空的原因，不参与"是不是消息"的判定，误报的代价只是多一句话。
     */
    fun noticeCoverHint(root: AccessibilityNodeInfo, profile: PlatformProfile): String? {
        val rootRect = Rect()
        root.getBoundsInScreen(rootRect)
        if (rootRect.width() <= 0) return null
        // 配了确定的选择器就先信它 —— 这是唯一"数得准"的路径。
        // 爱聊的 `#system_info` 就是这种：它不是气泡、文案也常常不含任何
        // 推销词（「🔷爱聊猫发现你俩今天很有缘~」「完成真人认证，获得优先推荐…」），
        // 靠下面的文案启发式能不能认全，全看当天平台写了什么。
        val exact = noticeNodes(root, profile)
        if (exact.isNotEmpty()) {
            val t = normalizeMessageText(textOf(exact.first()))
            return if (t.isEmpty()) "系统灰框 ${exact.size} 条"
            else "「${t.take(16)}…」等 ${exact.size} 条系统灰框"
        }
        val minWidth = (rootRect.width() * 0.6f).toInt()
        var bestText = ""
        var bestArea = 0
        for (n in collect(messageScope(root, profile), maxDepth = 16) { true }) {
            val t = normalizeMessageText(textOf(n))
            if (t.length < 12) continue
            if (!looksLikeSystemNotice(t)) continue
            val r = Rect()
            n.getBoundsInScreen(r)
            if (r.width() < minWidth || r.height() < 90) continue
            val area = r.width() * r.height()
            if (area > bestArea) {
                bestArea = area
                bestText = t
            }
        }
        return if (bestText.isEmpty()) null else "「${bestText.take(16)}…」"
    }

    /**
     * 配置里的「系统灰框」节点（爱聊 `#system_info`）。
     *
     * 只在**消息作用域内**找：顶栏/输入区也可能有同名 id，那些不是消息流的一部分，
     * 数进来只会让「这一屏被几张提示卡占着」这个判断虚高。
     * 空文案的节点不算：有的 ROM 会留一个占位节点，它不占高度。
     */
    private fun noticeNodes(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
    ): List<AccessibilityNodeInfo> {
        if (profile.notice.isEmpty()) return emptyList()
        val scope = messageScope(root, profile)
        val out = ArrayList<AccessibilityNodeInfo>()
        for (sel in profile.notice) {
            for (n in collect(scope) { sel.matches(it) }) {
                if (normalizeMessageText(textOf(n)).isEmpty()) continue
                if (out.any { it == n }) continue
                out.add(n)
            }
        }
        return out
    }

    /**
     * 当前视口里有几条系统灰框。**用于诊断和救援判断，不参与"是不是消息"**。
     *
     * 爱聊真机：灰框不匹配任何气泡 id，所以 `hasOnlyExcludedMessages` 命中数是 0、
     * 读空诊断只会说"选择器一个都没命中" —— 而真实原因是那几条灰框把消息顶出了视口。
     */
    fun noticeCount(root: AccessibilityNodeInfo, profile: PlatformProfile): Int =
        noticeNodes(root, profile).size

    /**
     * 视口里那几条系统灰框一共占了多少像素。
     *
     * 「几条」和「占多高」是两件事：一条「完成真人认证，获得优先推荐，助你快速脱单~」
     * 折两行就有 111px，三条就能吃掉小屏一整屏的一半。日志里只有条数时，看到
     * 「视口里有 2 条系统灰框」会以为问题不大，实际它已经把对方的话顶走了。
     * 和列表高度一起写出来，「这一屏还剩多少地方给消息」才是一眼可算的。
     */
    fun noticeHeight(root: AccessibilityNodeInfo, profile: PlatformProfile): Int {
        var h = 0
        for (n in noticeNodes(root, profile)) {
            val r = Rect()
            n.getBoundsInScreen(r)
            if (r.height() > 0) h += r.height()
        }
        return h
    }

    /**
     * 一次读消息的现场，压成一行。
     *
     * 这一行是为「读到了消息，却没有对方的话」准备的 —— 它是这一年里最难自证的一种失败：
     * 面板上只剩一句「读不到上下文」，而到底是选择器没命中、被灰框顶走、还是对方真没回，
     * 三种处置完全不同。把「列表找没找到 / 消息几条（对方几条、招呼几条）/ 灰框几条占多高 /
     * 顶栏写着几条未读」一起写出来，一张截图就能定案，不必再让用户复现一遍。
     */
    fun readScene(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        messages: List<ChatMessage>,
    ): String {
        val list = firstMatch(root, profile.messageList)
        val notices = noticeNodes(root, profile)
        val listRect = Rect()
        list?.getBoundsInScreen(listRect)
        val peer = messages.count { it.fromOther && !it.fromAssistant }
        val greet = messages.count { it.fromAssistant }
        val mine = messages.count { !it.fromOther }
        val unread = unreadLeft(root, profile)
        return buildString {
            append(if (list == null) "列表没找到" else "列表 ${listRect.width()}x${listRect.height()}")
            append("｜消息 ${messages.size} 条（对方 $peer / 代发招呼 $greet / 我方 $mine）")
            append("｜灰框 ${notices.size} 条占 ${noticeHeight(root, profile)}px")
            append("｜顶栏未读 ${unread ?: "没这个数"}")
        }
    }

    /** 平台挂在气泡旁边的小标签（3~8 个字，比正文短得多）。 */
    private val SHORT_NOTICE_HINTS = listOf(
        "回复赚积分", "回复领积分", "回复得积分", "回复可赚积分", "赚积分",
        "积分奖励", "获得积分", "积分到账", "已得积分", "奖励积分", "预计可得",
        "邀请合种", "爱情树", "爱情小树苗",
        "对方正在输入", "正在输入",
        // 心遇：对方超时未回时插一条「未及时回复,积分退回」（10 个字，左对齐、
        // 就在对方气泡下面），长得跟真人消息一样（2026-11-30 语音模式 dump）。
        "未及时回复", "积分退回",
        // 「下一个未读>>」是平台自己的按钮，位置落在聊天区内，会混进消息
        "下一个未读",
        "查看更多", "展开全文",
        // 爱聊新人会话顶上的引导条（5 个字，长度门槛挡不住；命中就丢）
        "祝遇有缘人",
    )

    /**
     * 平台挂在气泡旁边或下方的积分/金币结算行：
     *   - 心遇 / 爱聊：`+0.18积分`、`+0.80积分`、`+12积分`、`获得+0.18积分`、`积分+0.18`
     *   - 同城夜聊：`+0.93金币`、`获得0.93金币`
     */
    private val PLUS_POINTS = Regex(
        """(?:[+＋]\s*\d+(?:\.\d+)?\s*(?:积分|金币)|(?:获得|奖励|可得|已得|赚|返)\s*[+＋]?\s*\d+(?:\.\d+)?\s*(?:积分|金币)|(?:积分|金币)\s*[+＋]\s*\d+(?:\.\d+)?)"""
    )

    /** 剥离硬币图标后仅剩纯数字奖励标签：`0.18积分`、`15金币`。 */
    private val BARE_REWARD = Regex("""^\d+(?:\.\d+)?\s*(?:积分|金币)$""")

    /** 平台自己的发送者名。真人不会自称这些，所以不看长度直接丢。 */
    private val SYSTEM_SENDERS = listOf(
        "缘分小助手", "缘分天使", "丘比特", "爱聊猫", "系统消息", "平台助手",
    )

    /**
     * 附着在对方气泡同行或紧邻下方的「平台代发/小助手来源」短标签。
     *
     * 与整段居中推荐横幅（如心遇 29 字「缘分天使 发现你俩匹配度较高…」）不同，
     * 来源标签很短（3~18 字），用来标记「这一条对方气泡是系统帮对方打的招呼」。
     */
    private val ASSISTANT_ATTRIBUTION_TAGS = listOf(
        "来自缘分小助手", "来自缘分天使", "来自小助手", "来自丘比特", "来自爱聊猫",
        "缘分小助手", "自动打招呼", "系统打招呼", "系统代发",
    )

    internal fun isAssistantAttributionTag(text: String): Boolean {
        val t = normalizeMessageText(text)
        return t.length in 3..18 && ASSISTANT_ATTRIBUTION_TAGS.any { t.contains(it) }
    }

    /**
     * 这条文本是不是「平台替对方推过来的一句招呼」（来自缘分小助手 等）。
     *
     * @return 归一后的招呼标签（`来自缘分小助手`），不是代发招呼则 null。
     *
     * ## 为什么以前是整条丢掉，现在要读出来
     *
     * 2026-11-22 的处理是：命中 [SYSTEM_SENDERS] 一律丢。当时的症状是
     * 「已经聊过了，对方（或小助手）又发一句招呼，程序又回了一句开场白」——
     * 根因其实在演练模式查表（DrillReplier 只拿最后一句话查 few_shot），
     * 那次一并修掉了。丢掉之后暴露出更贵的代价：
     * 同城夜聊 / 爱聊 / 伊对这类平台，**新会话的入口几乎全是代发招呼**，
     * 整条丢掉 = 这个会话永远读空 = 永远「没读到消息」，用户只能干看着。
     *
     * 现在改成读出来、标 fromAssistant。下游 ReplyEngine 的 isJustGreeting
     * 认这个标签：没聊过就走开场白，聊过了就走「刚看到」「在呢」，
     * 不会把它当成正文去回。
     *
     * ## 为什么正文一律不要
     *
     * 卡片上的字是平台写的（「消息未读，回复领金币」这类）。原样喂给模型，
     * 得到的必然是答非所问。宁可少读一句平台文案，也不要让它去回答文案。
     *
     * 判据只认**开头**。宁可漏认一句变体的招呼（它退回原来的"整条丢掉"，不会更糟），
     * 也不能把真人说的「缘分小助手推荐的还行」改写成一句招呼 ——
     * 那会把对方真正说的话吞掉，比不读还难查。
     */
    internal fun assistantGreetingOf(text: String): String? {
        val t = normalizeMessageText(text)
        if (t.isEmpty()) return null
        return ASSISTANT_ATTRIBUTION_TAGS.firstOrNull { t.startsWith(it) }
    }

    /**
     * 节点 → 一条可回的消息。**判据只有这一份**。
     *
     * 读取（[extractMessages]）、读空诊断（[emptyDiagnosis]）、
     * 「是不是全被排掉了」（[hasOnlyExcludedMessages]）三处都走它。
     * 分开写必然给出互相矛盾的结论 —— 2026-11-23 踩过：诊断说「一个都没命中」，
     * 实际是命中 1 条后被规则排掉，处置方向完全相反。
     *
     * @return 正文 + 是否平台代发招呼；null 表示这条不该被当成消息。
     */
    private fun readableMessage(
        node: AccessibilityNodeInfo,
        profile: PlatformProfile,
    ): Pair<String, Boolean>? {
        val rawText = normalizeMessageText(textOf(node))
        if (rawText.isEmpty()) return null
        // 代发招呼走快速通道：它**不是**平台广告，而是对方那边推过来的一个招呼。
        // 所以既不受 exclude 影响（同城配了「来自缘分小助手」），
        // 也不受 SYSTEM_SENDERS 影响 —— 否则就是这次「跳过不读」的复发。
        assistantGreetingOf(rawText)?.let { return it to true }
        // 只有引用壳、对方没写正文 → 这条不是一条可回的消息，丢掉
        val t = stripQuoteWrapper(rawText)
        if (t.isEmpty()) return null
        if (!isRealMessage(t)) return null
        // 平台的安全提示混在同一个列表里，不排除会被当成"对方说的话"
        if (profile.exclude.any { t.contains(it) }) return null
        return t to false
    }

    /** 检查当前消息节点所在的单行容器内，是否同时存在「来自缘分小助手」等来源标签。 */
    private fun hasAssistantTagInRow(node: AccessibilityNodeInfo, rootRect: Rect): Boolean {
        val rowWidth = (rootRect.width() * 0.9f).toInt()
        val maxRowHeight = (rootRect.height() / 2).coerceAtLeast(300)
        var cur: AccessibilityNodeInfo? = node.parent
        var depth = 0
        while (cur != null && depth < 7) {
            val row = Rect()
            cur.getBoundsInScreen(row)
            if (row.width() >= rowWidth && row.height() in 1..maxRowHeight) {
                val stack = ArrayDeque<Pair<AccessibilityNodeInfo, Int>>()
                stack.addLast(cur to 0)
                while (stack.isNotEmpty()) {
                    val (n, d) = stack.removeLast()
                    if (n !== node && isAssistantAttributionTag(textOf(n))) return true
                    if (d < 4) {
                        for (i in 0 until n.childCount) n.getChild(i)?.let { stack.addLast(it to d + 1) }
                    }
                }
                return false
            }
            cur = cur.parent
            depth++
        }
        return false
    }

    /**
     * 有些平台把「来自缘分小助手」放在对方气泡紧邻的下一行（独立 item），
     * 这里把聊天区内的短来源标签回挂到垂直距离最近且属于对方的气泡上。
     */
    private fun attachAdjacentAssistantTags(
        scope: AccessibilityNodeInfo,
        areaTop: Int,
        areaBottom: Int,
        raw: MutableList<ChatMessage>,
    ) {
        if (raw.isEmpty()) return
        val tagNodes = collect(scope) { isAssistantAttributionTag(textOf(it)) }
        for (tn in tagNodes) {
            if (insideNoiseContainer(tn)) continue
            val tr = Rect()
            tn.getBoundsInScreen(tr)
            if (tr.width() <= 0 || tr.height() <= 0) continue
            if (areaTop > 0 || areaBottom != Int.MAX_VALUE) {
                if (tr.top < areaTop || tr.bottom > areaBottom) continue
            }
            val tagY = tr.centerY()
            var bestIdx = -1
            var bestDist = Int.MAX_VALUE
            for (i in raw.indices) {
                val mr = raw[i].rect
                if (tr.top < mr.top - 100 || tr.top > mr.bottom + 160) continue
                val dist = when {
                    tagY < mr.top -> mr.top - tagY
                    tagY > mr.bottom -> tagY - mr.bottom
                    else -> 0
                }
                if (dist < bestDist) {
                    bestDist = dist
                    bestIdx = i
                }
            }
            if (bestIdx >= 0 && raw[bestIdx].fromOther && !raw[bestIdx].fromAssistant) {
                raw[bestIdx] = raw[bestIdx].copy(fromAssistant = true)
            }
        }
    }

    private val SYSTEM_NOTICE_HINTS = listOf(
        "红包奖励", "金币收益", "金币", "额外红包",
        "积分奖励", "获得积分", "兑换现金", "牵线成功", "提高男生回复率", "提高回复率",
        "爱情树", "爱情小树苗", "邀请合种", "合种爱情树", "爱情树勋章",
        "分钟内回复", "有效内容",
        "试试热聊", "还没回复",
        "别错过缘分", "加深他对你的印象", "主动发一句",
        "搭讪礼物", "回赠礼物",
        "去录制", "录制交友宣言", "解锁", "领取",
        // 心遇的活动条：气泡区里插一条「再连续互聊1天，可点亮 火花标识 养火花拿奖励」，
        // 它左对齐、长度也够，长得和对方消息一模一样。
        "互聊", "亲密度", "养火花",
        // 同城夜聊：家族推荐卡、深聊红包任务卡
        "免费畅聊", "一键申请加入", "深聊红包",
        // 爱聊新人会话：列表顶上那张引导卡（2026-12-03）
        // 「对方新人给你发消息固定5金币/条，回复对方最高可得0.08元/条等值积分奖励，
        //   互相关注后对方发消息免费，祝遇有缘人」+「发布最新动态，分享生活的美~」
        // 它有两种出现形态：①列表里的一项（会占满视口、把真实消息顶出屏幕）；
        // ②盖在列表上面的浮层。两种都得认得出来，否则用户只能看到「没读到消息」。
        "等值积分", "新人给你发消息", "互相关注后", "发布最新动态", "分享生活的美",
    )

    /**
     * 把草稿写进输入框，**不点发送**。
     *
     * 三个刻意的行为：
     * 1. 输入框已经有内容时直接拒绝 —— 那是用户自己打的字，覆盖它是不可接受的
     * 2. 只做一次 ACTION_SET_TEXT，不重试、不硬写
     * 3. 不做任何"找不到发送按钮就怎么办"的处理，因为根本不去找
     */
    fun fillOnly(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        text: String,
        replaceExisting: Boolean = false,
    ): FillResult = fillOnly(listOf(root), profile, text, replaceExisting)

    /**
     * 同上，但接受多个候选根。
     *
     * 为什么需要：平台经常在聊天页顶上弹一个浮层（"平台倡导真实交友"、
     * "距离你只有 1.4km，快去看看吧"这类）。那层是**同一个包**的窗口，
     * `rootInActiveWindow` 会返回它 —— 而它里面没有输入框，
     * 于是「无障碍填不进去」。
     *
     * 把该 App 的所有窗口都当候选，谁有输入框就用谁。
     *
     * @param replaceExisting 断句的第二段必须传 true。走输入法时 `commitText`
     *   是插入不是覆盖，不清会变成两段粘一起；走无障碍这边原来干脆**拒绝**
     *   （"输入框已有内容，不覆盖"），于是第二段被推给输入法，
     *   而 `commit` 是乐观返回 —— 报"已写入"，字却没上屏，第二句永远发不出去。
     */
    fun fillOnly(
        roots: List<AccessibilityNodeInfo>,
        profile: PlatformProfile,
        text: String,
        replaceExisting: Boolean = false,
    ): FillResult {
        val input = roots.firstNotNullOfOrNull { firstEditable(it, profile.input) }
            ?: return FillResult.Unavailable(
                "找不到可写入的输入框（弹窗挡住了？输入框可能在另一个窗口里）"
            )

        val existing = input.text?.toString()?.trim().orEmpty()
        // 提示文案（"发消息..."）不算用户内容：EditText 的 hint 在部分实现里
        // 会出现在 text 上，所以内容与提示完全相同时也视为空。
        // 还有一类平台（Soul）空框把占位文案**直接 setText 进 text**、hintText 是空的，
        // 占位文案登记在 inputPlaceholder 里 —— 不认它会把空框当成已有草稿而拒绝写入。
        val hint = input.hintText?.toString()?.trim().orEmpty()
        val placeholder = existing.isNotEmpty() && profile.inputPlaceholder.any { it == existing }
        val hasText = existing.isNotEmpty() && existing != hint && !placeholder
        // 续段只能确认同文，不能仅凭 replaceExisting 就清掉来源不明的草稿。
        if (hasText && replaceExisting && input.text?.toString() == text) return FillResult.Ok
        if (hasText || (existing.isEmpty() && !input.text.isNullOrEmpty())) {
            return FillResult.Unavailable("输入框已有内容，不覆盖", draftProtected = true)
        }

        val ok = input.performAction(
            AccessibilityNodeInfo.ACTION_SET_TEXT,
            Bundle().apply {
                putCharSequence(
                    AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE,
                    text,
                )
            }
        )
        if (!ok) return FillResult.Unavailable("ACTION_SET_TEXT 被拒绝")

        // **回读校验。** ACTION_SET_TEXT 返回 true 只代表"请求被接受"，
        // 平台可以在 InputFilter / TextWatcher 里把它改掉或清空 ——
        // 那种情况下后面就会对着空框点发送。
        //
        // **必须 refresh 再读**：ACTION_SET_TEXT 之后这个节点对象里缓存的还是
        // 动作前的文本（空框时拿到的是占位文案），不刷新会把"写进去了"读成
        // "被 App 覆盖"。2026-12-26 模拟器实测：假平台A 的框里明明已经填上
        // 「那挺不容易的」，日志却是「无障碍写入被 App 覆盖（说点什么…）」→
        // 接着输入法那条路看到框里有字（正常拒绝）→ 最后停在
        // 「草稿受保护或输入状态无法确认，未自动写入」，一条草稿都没算写成。
        val want = text.trim()
        val back = if (input.text?.toString()?.trim().orEmpty() == want) {
            want
        } else {
            runCatching { input.refresh() }
            input.text?.toString()?.trim().orEmpty()
        }
        if (back != want) {
            return FillResult.Mismatch(back)
        }
        return FillResult.Ok
    }

    /**
     * 「为什么读不到消息」—— 只在读空时调一次。
     *
     * 界面明明有消息、程序却说没有，这是最难自己查的一种失败：
     * 可能选择器过时（App 改版）、可能页面不是聊天页、也可能整棵树被摘掉了。
     * 三个原因对应的处置完全不同，猜是猜不出来的。这里把树的样子一句话说出来。
     */
    fun emptyDiagnosis(root: AccessibilityNodeInfo, profile: PlatformProfile): String {
        if (profile.message.isEmpty()) return "这个平台没配消息选择器"

        // 「选择器没命中」和「命中了但被规则排掉」在界面上长得一模一样，
        // 处置却完全相反（加选择器 vs 放宽排除规则）。
        // 真机踩过：某个会话里只有一条「来自缘分小助手」，选择器命中了 1 条、
        // 又被 exclude 掉 —— 日志却写"一个都没命中"，直接把人带偏。
        var matched = 0
        var excluded = 0
        var badBounds = 0
        var sample = ""
        // 必须在**和读取相同的作用域**里数。老版本用整棵树，于是出现过
        // 「诊断说命中 1 条被排掉、读的时候一条都没看见」—— 两者差的就是作用域，
        // 而这段文字把人引去改一份没问题的配置。
        val scope = messageScope(root, profile)
        for (sel in profile.message) {
            val nodes = collect(scope) { sel.matches(it) }
            for (n in nodes) {
                val t = normalizeMessageText(textOf(n))
                if (t.isEmpty()) continue
                matched++
                // 代发招呼算「能读」：它现在会被当成一句招呼读进来
                if (readableMessage(n, profile) == null) {
                    excluded++
                    if (sample.isEmpty()) sample = t.take(14)
                    continue
                }
                val r = Rect()
                n.getBoundsInScreen(r)
                if (r.width() <= 0 || r.height() <= 0) badBounds++
            }
            // 和 readMessages 一样：第一条命中的选择器就够了，不做叠加
            if (matched > 0) break
        }

        return when {
            matched == 0 -> buildString {
                // 先看"是不是还没渲染出来"。心遇真机踩过：日志写「选择器一个都没命中」，
                // 而节点里明明有 #loading_text「正在加载中…」—— 那是页面还在拉数据，
                // 不是选择器坏了。把这两件事分开说，否则人会去改一份没问题的配置。
                loadingHint(root)?.let { append(it).append("；") }
                // 再看"是不是被平台卡挡住了"（爱聊新人引导条）：这一条同样长得像"配置坏了"。
                noticeCoverHint(root, profile)?.let {
                    append("视口被平台提示卡占满（").append(it).append("）；")
                }
                append("选择器一个都没命中；")
                // 作用域是哪一层：这一个数就能区分「选择器过时」和「messageList 锚错了」。
                // 后者更常见（同城/心遇的列表锚点一改版就指到空容器上），
                // 且表现完全一样 —— 都是"节点树里明明有字，程序说没有"。
                val scopeId = scope.viewIdResourceName?.substringAfterLast('/').orEmpty()
                append("作用域=").append(if (scopeId.isEmpty()) "整棵树" else "#$scopeId").append("；")
                append(treeSamples(root))
                // 改版的唯一线索：树上还剩哪些"看起来像消息"的 id
                candidateIds(root).takeIf { it.isNotEmpty() }?.let {
                    append("；可疑 id：").append(it)
                }
            }
            excluded == matched -> buildString {
                append("命中 $matched 条，但全被当系统提示排掉了（例如「$sample」）")
                // 灰框和真气泡可以同时在场：灰框本身占位，把真气泡挤到视口外。
                // 不把这一句带上，人会以为"选择器还在，只是文案碰巧命中"。
                noticeCount(root, profile).takeIf { it > 0 }?.let {
                    append("；另有 $it 条系统灰框占着消息区")
                }
            }
            badBounds > 0 && excluded + badBounds == matched ->
                "命中 $matched 条，但坐标全无效（可能不在可视区）"
            else -> "命中 $matched 条（排掉 $excluded 条），但一条都没读出来"
        }
    }

    /**
     * 页面上有没有"加载中"的痕迹。
     *
     * 返回一句给人看的话，没有则返回 null。
     * 判据刻意宽松（文本含「加载中」或 id 含 loading）：这类提示几乎只出现在
     * 列表还没渲染完的时候，误判的代价只是"多等一秒"，漏判的代价是
     * "让人去改一份本来正确的选择器"。
     */
    fun loadingHint(root: AccessibilityNodeInfo): String? {
        var hit = ""
        collect(root, maxDepth = 12) { n ->
            if (hit.isEmpty()) {
                val t = n.text?.toString()?.trim().orEmpty()
                val id = n.viewIdResourceName?.substringAfterLast('/').orEmpty()
                if (t.contains("加载中") || t.contains("正在加载") ||
                    id.contains("loading", ignoreCase = true)
                ) {
                    // **排除「加载更多」那种常驻转圈**。心遇的 #loading_text 挂在
                    // #fetch_more_container 里，是列表顶部的下拉加载提示 —— 消息早就
                    // 渲染完了它也一直在树上。不排除的话，用户会看到"明明有消息却提示
                    // 还在加载"（真机就是你截图那个现象）。
                    if (!insideLoadMore(n)) {
                        hit = if (t.isEmpty()) "#$id" else "「${t.take(12)}」"
                    }
                }
            }
            false
        }
        return if (hit.isEmpty()) null else "页面还在加载（$hit），等它渲染完"
    }

    /** 祖先里有"加载更多 / 下拉刷新"容器 → 那个转圈说的是"还有历史"，不是"没加载完"。 */
    private fun insideLoadMore(node: AccessibilityNodeInfo): Boolean {
        var cur: AccessibilityNodeInfo? = node.parent
        var depth = 0
        while (cur != null && depth < 8) {
            val id = cur.viewIdResourceName?.substringAfterLast('/').orEmpty()
            if (id.contains("fetch_more", ignoreCase = true) ||
                id.contains("load_more", ignoreCase = true) ||
                id.contains("refresh", ignoreCase = true) ||
                id.contains("footer", ignoreCase = true)
            ) {
                return true
            }
            cur = cur.parent
            depth++
        }
        return false
    }

    /** 树上带 message/content/text_body 的 id，最多 4 个 —— 改版后新锚点的线索。 */
    private fun candidateIds(root: AccessibilityNodeInfo): String {
        val ids = LinkedHashSet<String>()
        collect(root) { n ->
            if (ids.size < 4) {
                val id = n.viewIdResourceName?.substringAfterLast('/').orEmpty()
                if (id.isNotEmpty() &&
                    (id.contains("message", true) || id.contains("content", true) ||
                        id.contains("text_body", true))
                ) {
                    ids.add("#$id")
                }
            }
            false
        }
        return ids.joinToString(" ")
    }

    /** 全树概览，只在"选择器没命中"时才有意义 —— 用来发现改版后的新 id。 */
    private fun treeSamples(root: AccessibilityNodeInfo): String {
        var total = 0
        val samples = ArrayList<String>(3)
        collect(root) { n ->
            total++
            if (samples.size < 3) {
                val t = n.text?.toString()?.trim().orEmpty()
                if (t.isNotEmpty()) {
                    val id = n.viewIdResourceName?.substringAfterLast('/').orEmpty()
                    samples.add(if (id.isEmpty()) "「${t.take(10)}」" else "#$id「${t.take(10)}」")
                }
            }
            false
        }
        val eg = samples.joinToString(" / ").ifEmpty { "一个带文字的节点都没有" }
        return "全树 $total 个节点，例如 $eg"
    }

    /**
     * 回读输入框当前内容，用于填完之后校验。
     *
     * **空框要返回 ""，不能返回占位提示。** 输入框空着的时候，有的 App 的
     * `text` 读到的是 hint（「说点什么…」「发消息…」）——于是在上层看来
     * "框里已经有字了"，产生两个连锁误判：
     *   - 以为已有草稿，不再填入，直接点发送（其实什么都没填）
     *   - 点完发送回读还是"有字"，判定"那个按钮可能不是发送键"，演示直接停下
     * 演示/连点靠"输入框变空"确认发出，这一条错了整条确认链就崩。
     */
    fun inputText(root: AccessibilityNodeInfo, profile: PlatformProfile): String? {
        val node = firstEditable(root, profile.input) ?: return null
        val raw = node.text?.toString().orEmpty()
        // hintText 是 API 26 加的，本项目 minSdk = 26，可以直接读
        val hint = node.hintText?.toString()
        if (raw.isNotEmpty() && !hint.isNullOrEmpty() && raw == hint) return ""
        // 第二道：占位文案被**真的 setText 进去**的平台（BOSS 直聘）。
        // 空框读回来是「和Ta聊一聊~」而 hintText 是空的，上面那道放行 ——
        // 后果是上层以为"框里已有草稿"，直接去点发送（其实一个字都没填），
        // 或者反过来跳过填入。2026-12-10 三份 dump 实测就是这一句。
        val t = raw.trim()
        if (t.isNotEmpty() && profile.inputPlaceholder.any { it == t }) return ""
        return raw
    }

    /**
     * 消息区里**没被任何消息选择器命中**的文字节点。
     *
     * 用途单一：屏幕上明明有一条消息、程序说没读到，就把这里打出来。
     * 典型场景是"新气泡形态"——爱聊的引用回复，正文可能挂在另一套 id 上
     * （`xxx_quote` / `xxx_reply` 之类），选择器只认 `left_iv_text`，
     * 于是这条消息整条消失，看上去就是「检测不到」。
     *
     * 判据是**位置**而不是节点身份：只要某个文字节点的中心落在任一命中节点的
     * 矩形之外，就算"没被覆盖"。用位置是因为 `AccessibilityNodeInfo` 每次遍历
     * 都是新对象，靠 equals/hashCode 去集合里去重不稳。
     *
     * 返回空串 = 消息区里所有文字都被选择器覆盖了（那问题不在选择器上）。
     */
    fun unmatchedMessageTexts(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        limit: Int = 8,
    ): String {
        if (profile.message.isEmpty()) return ""
        val scope = messageScope(root, profile)
        val hit = ArrayList<Rect>()
        for (sel in profile.message) {
            for (n in collect(scope) { sel.matches(it) }) {
                val r = Rect()
                n.getBoundsInScreen(r)
                if (r.width() > 0 && r.height() > 0) hit.add(r)
            }
        }
        val lines = collect(scope) { n ->
            val own = n.text?.toString()?.trim().orEmpty()
            if (own.isEmpty()) return@collect false
            val r = Rect()
            n.getBoundsInScreen(r)
            if (r.width() <= 0 || r.height() <= 0) return@collect false
            val cx = r.centerX()
            val cy = r.centerY()
            hit.none { it.contains(cx, cy) }
        }.map { n ->
            val id = n.viewIdResourceName?.substringAfterLast('/').orEmpty()
            val t = n.text?.toString()?.trim()?.replace("\n", " ")?.take(16).orEmpty()
            (if (id.isEmpty()) "(无 id)" else "#$id") + "「$t」"
        }
        return lines.take(limit).joinToString("\n  ")
    }

    /**
     * 把最后几条消息气泡的子树摊平打出来（层级 / id / class / 文本）。
     *
     * 用途单一：引用气泡读错时，症状永远是「这条消息不存在」或「对方还没回」——
     * 光看结论猜不出树长什么样，只能靠人肉截图瞎猜。结构打出来后，
     * 一眼就能看出引用框、正文、已读标记各在哪一层、挂在哪个 id 上。
     *
     * 只在排查路径上调用（试填的 Silent 分支 / 自动回复的 Silent 日志），
     * 不进正常链路 —— 每层都要打 id 和 class，比读一条消息慢得多。
     */
    fun lastBubblesDump(root: AccessibilityNodeInfo, profile: PlatformProfile, limit: Int = 2): String {
        if (profile.message.isEmpty()) return ""
        val scope = messageScope(root, profile)
        var nodes: List<AccessibilityNodeInfo> = emptyList()
        for (sel in profile.message) {
            nodes = collect(scope) { sel.matches(it) }
            if (nodes.isNotEmpty()) break
        }
        if (nodes.isEmpty()) return "（一个消息节点都没命中）"
        val sb = StringBuilder()
        var first = true
        for (i in maxOf(0, nodes.size - limit) until nodes.size) {
            if (!first) sb.append('\n')
            first = false
            appendNodeDump(nodes[i], 0, sb)
        }
        return sb.toString()
    }

    /** [lastBubblesDump] 的递归体：每层一行，文本截到 20 字，总长封顶。 */
    private fun appendNodeDump(
        node: AccessibilityNodeInfo,
        depth: Int,
        sb: StringBuilder,
        maxDepth: Int = 3,
    ) {
        if (sb.length > 900) return
        val id = node.viewIdResourceName?.substringAfterLast('/').orEmpty()
        val cls = node.className?.toString()?.substringAfterLast('.').orEmpty()
        val txt = node.text?.toString()?.trim()?.replace("\n", "⏎")?.take(20).orEmpty()
        if (depth > 0) sb.append('\n').append("  ".repeat(depth)).append("└ ")
        sb.append(if (id.isEmpty()) "-" else id).append('/').append(if (cls.isEmpty()) "?" else cls)
        if (txt.isNotEmpty()) sb.append(" \"").append(txt).append('"')
        if (depth >= maxDepth) return
        for (i in 0 until node.childCount) {
            val c = node.getChild(i) ?: continue
            appendNodeDump(c, depth + 1, sb, maxDepth)
        }
    }

    /**
     * 当前会话的对方昵称。
     *
     * 用来区分"同一句文本在不同会话里" —— 交友平台大量新会话第一句都是「你好」，
     * 只按文本去重会把第二个会话直接锁死。读不到就返回空串，
     * 调用方要能接受（退回纯文本指纹）。
     */
    fun peerName(root: AccessibilityNodeInfo, profile: PlatformProfile): String {
        if (profile.peerName.isEmpty()) return ""
        val node = firstMatch(root, profile.peerName) ?: return ""
        return node.text?.toString()?.trim().orEmpty()
    }

    /**
     * 输入框不听话时，用一句话说清「卡在哪」。
     *
     * 填字失败有且只有三种原因，对应的处置完全不同，混在一起就会瞎试：
     *   1. 树里没有可编辑节点  → 输入框被排除在无障碍树外，只能走输入法或粘贴
     *   2. 有节点但焦点拿不到  → 切前台丢了焦点，需要"人停在页面里"的时机
     *   3. 有节点也有焦点      → 只是 SET_TEXT 不被接受，改用粘贴/输入法
     */
    fun diagnoseInput(root: AccessibilityNodeInfo, profile: PlatformProfile): String = buildString {
        append("输入框诊断")
        val editable = firstEditable(root, profile.input)
        if (editable == null) {
            append("\n  可编辑节点：无（整棵树里找不到，SET_TEXT 无从下手）")
        } else {
            append("\n  可编辑节点：")
            append(editable.className?.toString()?.substringAfterLast('.') ?: "?")
            append(" editable=").append(editable.isEditable)
        }
        val focus = try {
            root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
        } catch (_: Exception) {
            null
        }
        append("\n  当前输入焦点：")
        if (focus == null) {
            append("无（本 App 在前台时焦点会丢，这是测法的限制）")
        } else {
            append(focus.className?.toString()?.substringAfterLast('.') ?: "?")
            append(" editable=").append(focus.isEditable)
        }
    }

    /**
     * 找「发送」按钮。**只有演示模式会调用它。**
     *
     * 别的地方一律不点发送 —— 这是整套流程里唯一有对外后果、且撤不回来的动作。
     * 单独写成函数、名字直白，就是为了让"哪里会代发"一眼可见（另一处是
     * `clickNextUnread`，那个只切会话，不发消息）。
     *
     * 查找顺序：
     *   1. `profiles.json` 的 `send` —— 真机 dump 来的 id，最稳；
     *   2. 语义兜底：文案或无障碍描述**整个就是**「发送」/「send」。
     *
     * **刻意不做"输入框右边那个按钮"这类位置猜测。** 输入框右边通常是表情、加号、
     * 语音、图片，位置猜错就是给一堆人发一串表情。宁可停下来报"找不到发送按钮"。
     *
     * @return 命中的节点；该平台既没配 send 又没有语义线索时返回 null。
     */
    fun findSendButton(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
    ): AccessibilityNodeInfo? {
        if (profile.send.isNotEmpty()) {
            val hit = firstMatch(root, profile.send)
            if (hit != null && usableAsButton(hit)) return hit
        }

        val inputRect = firstEditable(root, profile.input)?.let { node ->
            Rect().also { node.getBoundsInScreen(it) }
        }
        val hits = collect(root) { n ->
            usableAsButton(n) && looksLikeSendButton(n) &&
                // 位置约束：发送键一定在输入框那一行（上下各半个输入框高度）。
                // 这一条是挡气泡的 —— 对方说「发送一下试试」时文本节点也在树里，
                // 光靠文案会命中，靠"和输入框同一行"就能排除掉。
                (inputRect == null || sameRow(r(n), inputRect))
        }
        if (hits.isEmpty()) return null

        if (inputRect == null) {
            // 读不到输入框（被无障碍摘掉的平台）→ 退回"最靠右下"，
            // 那是发送按钮在屏幕上的位置区间。
            return hits.maxWithOrNull(
                compareBy<AccessibilityNodeInfo>({ r(it).top }, { r(it).left })
            )
        }
        // 多个候选（「发送」和「发送文件」都在）时挑离输入框最近的那个。
        val cx = inputRect.exactCenterX().toDouble()
        val cy = inputRect.exactCenterY().toDouble()
        return hits.minByOrNull {
            val b = r(it)
            kotlin.math.hypot(
                b.exactCenterX().toDouble() - cx,
                b.exactCenterY().toDouble() - cy,
            )
        }
    }

    /**
     * 两个矩形是不是在"同一行"（垂直范围有交集，允许各自上下半个身位）。
     *
     * 输入框那种多行编辑框会很高，所以不用"中心点同高"这种硬判据 ——
     * 用户打了一长段字时输入框会撑到三四行，发送键仍然只对齐最下面那一行。
     */
    private fun sameRow(a: Rect, b: Rect): Boolean {
        val slack = (b.height() / 2).coerceAtLeast(24)
        return a.bottom >= b.top - slack && a.top <= b.bottom + slack
    }

    /** 节点的屏幕矩形。每次现算，不缓存 —— 节点在窗口切换后就失效了。 */
    private fun r(node: AccessibilityNodeInfo): Rect =
        Rect().also { node.getBoundsInScreen(it) }

    private fun usableAsButton(node: AccessibilityNodeInfo): Boolean {
        val b = r(node)
        if (b.width() <= 0 || b.height() <= 0) return false
        // 完全在屏幕外的不算（列表里滚出去的历史节点还挂在树上，
        // 它们的 bounds 是负数或者 0 尺寸）
        return b.bottom > 0 && b.right > 0
    }

    /**
     * 这个节点的文案**是不是整个就等于"发送"**。
     *
     * 用"整体等于"而不是"包含"，是因为气泡里随便一句话就能坑死演示模式：
     * 对方说「你发送一下试试」，文本节点里有"发送"两个字，contains 就命中了。
     * 那一类节点点下去是打开图片、播放语音 —— 而且它正好在消息区、
     * 不在输入框那一行（位置约束见 [sameRow]）。
     *
     * 允许的形态（去掉空格后的整体）：
     *   发送 / 发送消息 / 发送信息 / 送出 / send / sendmessage / sendnow
     *   发送(1) —— 平台给未发送数加角标的写法
     *
     * 排除「发送中」「发送失败」「重新发送」：前两个点不得，第三个会把上一条
     * **再发一遍** —— 真机演示里那就是"对方收到两条一模一样的"。
     */
    private fun looksLikeSendButton(node: AccessibilityNodeInfo): Boolean {
        val text = node.text?.toString()?.trim().orEmpty()
        val desc = node.contentDescription?.toString()?.trim().orEmpty()
        val label = listOf(text, desc).firstOrNull { it.isNotEmpty() } ?: return false
        // 先去掉空格再判长度：英文按钮常写成 "Send message"（12 字符），
        // 按原始长度会把它排掉；去空格后是 sendmessage，11 字符。
        val packed = label.replace(" ", "").replace("\u00A0", "")
        // 按钮文案不会长；长了就一定是句子。12 是 "sendmessage" 的余量。
        if (packed.length > 12) return false

        val lower = packed.lowercase()
        val negatives = listOf("发送中", "发送失败", "重新发送", "重发", "发送不出")
        if (negatives.any { lower.contains(it) }) return false

        if (lower in setOf("send", "sendmessage", "sendnow", "送出")) return true

        // 中文：必须**以"发送"开头**，后面只能是"消息/信息"，或者纯数字角标
        val rest = packed.removePrefix("发送")
        if (rest.isEmpty()) return true
        if (rest == "消息" || rest == "信息") return true
        return rest.isNotEmpty() && rest.all {
            it.isDigit() || it == '(' || it == ')' || it == '（' || it == '）'
        }
    }

    /**
     * 发送键的落点 + 一句人话（写进日志）。
     *
     * [label] 是给日志用的（"输入框右侧 FrameLayout [924,1928,1044,2042]"）。
     * 只有坐标没有名字，用户把日志发过来也看不出点的是哪儿 ——
     * 2026-12-06 那张真机截图就是这样：日志说"已点发送"，框里那句还在，
     * 谁都不知道它到底点到了什么。
     */
    data class SendTarget(
        val x: Float,
        val y: Float,
        val label: String,
        val node: AccessibilityNodeInfo? = null,
        /**
         * 命中它的矩形，和 [x]/[y] 出自**同一次**读取。
         *
         * 界面正在重排（键盘/表情面板弹起、消息上屏）时，同一个节点再读一次
         * 会拿到另一个位置 —— 真机日志里出现过 `[765,1655,885,1279]` 这种
         * top>bottom 的负矩形，点下去落在半屏之外。所以筛选用哪份坐标、
         * 点击就用哪份，一行里不许重读。
         */
        val rect: Rect = Rect(),
    )

    /**
     * 输入框**本体**的矩形 —— 发送键定位的基准。
     *
     * 为什么不能随手用 `firstMatch`：输入区那一行往往套着三层容器，
     * 最外面那层（同城的 `#ll_edit_input`）是**整行**，右缘就在屏幕边上。
     * 拿它当基准算 `right + dx*h`，点会落到屏幕右缘的夹紧位置 ——
     * 也就是输入框和发送键之间的空隙里。点下去什么都不会发生，也不报错，
     * 表现恰好是"能填入、不发送"。同理，`firstEditable` 返回的 EditText
     * 比容器窄（右边还有内边距），拿它当基准会差十几个像素。
     *
     * 判据：宽度 < 92% 屏宽的候选里取面积最大的那个；都不满足才退回全部候选。
     * 92% 是"排除整行容器"的界线 —— 输入框不会自己撑满一整行（右边还留着发送键）。
     */
    fun inputBox(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.input.isEmpty()) return null
        val screen = r(root)
        val cap = if (screen.width() > 0) screen.width() * 0.92f else Float.MAX_VALUE
        val hits = collect(root) { n -> usableAsButton(n) && profile.input.any { it.matches(n) } }
        val body = hits.filter {
            val b = r(it)
            b.width() <= cap
        }
        return (body.ifEmpty { hits }).maxByOrNull {
            val b = r(it)
            b.width().toLong() * b.height().toLong()
        } ?: firstEditable(root, profile.input)
    }

    /**
     * 输入框**右侧那个方块** —— 发送键在节点树里的真身。
     *
     * 同城的发送键是自绘 `FrameLayout`：没有 id、没有文案、没有 desc，
     * 语义判据（[findSendButton]）永远命中不了。但它**在树里是有坐标的**，
     * 而且就是输入框容器的兄弟节点：
     *
     *     ll_edit_input              [0,1895,1080,2045]
     *       all_et_content_container [135,1925,915,2030]   ← 输入框
     *       FrameLayout              [924,1928,1044,2042]  ← 发送键
     *
     * 所以"按位置猜"根本不用写死 0.66/0.07 这种比例：把这个兄弟找出来、
     * 点它的中心就行。分辨率变了、表情键多一个、发送键由图标变成"发送"两个字，
     * 都不用改配置 —— 比例是靠一张 dump 量出来的，兄弟关系是每次现读的。
     *
     * 往上走 3 层找兄弟：输入框自己常被套两层（`et_content_container` 外面
     * 还有 `all_et_content_container`），只搜第一层一个都找不到。
     *
     * **必须是"最右边那个"，不能是"离输入框最近那个"。**
     *
     * 输入区那一排通常是 `语音 | 输入框 | 表情 | 加号 | 发送`，
     * 离输入框最近的永远是表情键。2026-12-06 真机就是这么栽的：
     * 按下"点发送"，弹出的是**表情面板** —— 手势派发成功、日志一路绿灯、
     * 输入框里那句还在，平台一条消息都没收到。
     *
     * 发送键的位置特征只有一条是稳的：**它贴着屏幕右缘**（右边只剩一圈内边距，
     * 同城 dump 里 36px ≈ 3.3%），因为它是这一排的最后一个。
     * 所以判据是「在输入框右边 + 同一行 + 右边距 ≤ 10% 屏宽」，多个候选取最右。
     */
    fun sendAnchor(root: AccessibilityNodeInfo, profile: PlatformProfile): SendTarget? {
        val screen = r(root)
        val sw = screen.width()
        val edge = (sw * RIGHT_EDGE_RATIO).coerceAtLeast(24f)
        // 只认**贴屏幕右缘**那个 —— 表情键/加号键右边还排着东西，过不了这一条
        val hit = rightSideButtons(root, profile)
            .filter { sw - it.rect.right <= edge }
            .maxByOrNull { it.rect.right }
            ?: return null
        return SendTarget(
            hit.rect.exactCenterX(),
            hit.rect.exactCenterY(),
            "输入框右侧 ${hit.cls} [${hit.rect.left},${hit.rect.top},${hit.rect.right},${hit.rect.bottom}]",
            hit.node,
            hit.rect,
        )
    }

    /**
     * 输入行**右端那一格**现在是「发送」还是「表情」。
     *
     * 2026-12-06 第三轮真机，用户把这件事说穿了：同城的「发送」和「表情」是**同一格**——
     * 框里没字时那一格是表情键，框里一有字它才变成发送键（表情键被挤到左边）。
     * 两份 dump 的差值就是全部证据（1080 宽）：
     *
     *   空框：`#et_content_container [135,1925,915,2030]` + `FrameLayout [924,1928,1044,2042]`
     *         → 右端只有一个键，**右边距 36px（3.3%）**，贴屏幕边。这一排没有发送键。
     *   有字：`#et_content_container [135,1925,756,2030]` + `FrameLayout [765,1928,885,2042]`
     *         + `View [0,0,0,0]`（发送键，画着但不进树）
     *         → 那个表情键被挤到 **右边距 195px（18%）**，右端空出一格给发送键。
     *
     * 所以判据不是"输入框里有没有字"（这个平台的输入框压根不进无障碍树，读不到），
     * 而是**这一排的形状**：右端最后一个可见键贴不贴屏幕边。
     *   · 贴边 → 它是表情/加号，这一排没有发送键 → [InputRowTail.NO_SEND]
     *   · 不贴边（右边留出一格给画出来的发送键） → [InputRowTail.SEND]
     *   · 右端有两个以上可见键 → 发送键就在树里（第三个） → [InputRowTail.SEND]
     *
     * 只在 `sendEdgeTap` 的平台上有意义：别的平台发送键有 id/文案、输入框读得到内容，
     * 判"有没有字"根本不用看形状，返回 [InputRowTail.UNKNOWN] 让调用方走老路。
     */
    fun inputRowTail(root: AccessibilityNodeInfo, profile: PlatformProfile): InputRowTail {
        if (!profile.sendEdgeTap) return InputRowTail.UNKNOWN
        val buttons = rightSideButtons(root, profile)
        if (buttons.isEmpty()) return InputRowTail.UNKNOWN
        val sw = r(root).width()
        if (sw <= 0) return InputRowTail.UNKNOWN
        val edge = (sw * RIGHT_EDGE_RATIO).coerceAtLeast(24f)
        if (buttons.size >= 2) return InputRowTail.SEND
        val only = buttons.first().rect
        return if (sw - only.right <= edge) InputRowTail.NO_SEND else InputRowTail.SEND
    }

    /** 见 [inputRowTail]。 */
    enum class InputRowTail {
        /** 右端就是发送键（可能画着、不在树里）—— 可以点。 */
        SEND,

        /** 右端只有表情/加号，这一排**没有发送键** —— 点下去只会弹表情面板。 */
        NO_SEND,

        /** 判不了（没开 `sendEdgeTap`，或输入行认不出来）：按老办法处理。 */
        UNKNOWN,
    }

    /**
     * 输入框**右边**那一排按钮 —— [sendAnchor] 和 [inputRowTail] 共用的唯一一份扫描。
     *
     * 分成两份写就会给出相反结论（"锚点说右端有发送键、形状说没有"），
     * 所以过滤条件只在这里写一次；两边只在结果上各自挑。
     *
     * 往上走 3 层找兄弟：输入框自己常被套两层（`et_content_container` 外面
     * 还有 `all_et_content_container`），只搜第一层一个都找不到。
     * 哪一层先命中就返回哪一层 —— 再往上就是整行/整块容器，混进来只会认错。
     */
    private class RowButton(
        val node: AccessibilityNodeInfo,
        val rect: Rect,
        val cls: String,
    )

    private fun rightSideButtons(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
    ): List<RowButton> {
        val box = inputBox(root, profile) ?: return emptyList()
        val b = r(box)
        if (b.width() <= 0 || b.height() <= 0) return emptyList()

        val screen = r(root)
        val minSide = (screen.height() * 0.015f).coerceAtLeast(24f)
        val maxWidth = (screen.width() * 0.4f).coerceAtLeast(120f)

        var cursor: AccessibilityNodeInfo? = box
        var level = 0
        while (cursor != null && level <= 3) {
            val out = ArrayList<RowButton>()
            for (i in 0 until cursor.childCount) {
                val c = cursor.getChild(i) ?: continue
                if (c == box) continue
                val cb = r(c)
                // 正在重排的节点会报出 top>bottom 这种负矩形，点下去落在半屏外
                if (cb.right <= cb.left || cb.bottom <= cb.top) continue
                // 太小的是分隔线/角标，太大的是整行容器
                if (cb.width() < minSide || cb.height() < minSide) continue
                if (cb.width() > maxWidth) continue
                // 比输入框高太多的是整块区域，不是同一行的按钮
                if (cb.height() > b.height() * 1.6f) continue
                // 必须在输入框右边
                if (cb.right <= b.right) continue
                // 同一行：垂直至少有 60% 交集（按两者较矮的算）
                val overlap = minOf(cb.bottom, b.bottom) - maxOf(cb.top, b.top)
                if (overlap < minOf(cb.height(), b.height()) * 0.6f) continue
                val cls = (c.className?.toString() ?: "View").substringAfterLast('.')
                out.add(RowButton(c, cb, cls))
            }
            if (out.isNotEmpty()) return out
            cursor = cursor.parent
            level++
        }
        return emptyList()
    }

    /**
     * 演示点发送用哪一个点：**先找树里的方块 → 再退回"屏幕右缘那一行" → 最后才是旧的比例**。
     *
     * 顺序不能反。比例是"某一张 dump 上量出来的"，一旦这个平台换了按钮宽度
     * （空框时是图标、有字时是"发送"两个字），比例就偏了；而树里那个方块
     * 每次都是现读的，永远落在按钮上。同城 2026-12-06 就是这么栽的：
     * 框里一有字，输入行多出个表情键，输入框右缘从 915 缩到 756 ——
     * 0.66/dx 算出来的点正好挪到表情键中心上。
     *
     * 三档都拿不到才返回 null —— 那时候调用方会停，不会瞎点。
     */
    fun sendTarget(root: AccessibilityNodeInfo, profile: PlatformProfile): SendTarget? {
        // **框里没字就别点。**
        //
        // 同城那一格既是表情键又是发送键（见 [inputRowTail]）：框里没字时点右端，
        // 弹出来的是表情面板 —— 手势派发成功、日志写着「已点发送」，
        // 平台一条消息都没收到（2026-12-06 第三轮真机）。返回 null 让调用方
        // 停下来说清楚，比"点了但什么都没发生"好一百倍。
        if (inputRowTail(root, profile) == InputRowTail.NO_SEND) return null
        sendAnchor(root, profile)?.let { return it }
        sendEdgePoint(root, profile)?.let { return it }
        val off = profile.sendTapOffset ?: return null
        val point = sendTapPoint(root, profile) ?: return null
        return SendTarget(point.x, point.y, "画出来的点（sendTapOffset ${off.dx}/${off.dy}）")
    }

    /**
     * 「贴屏幕右缘」的界线：右边距 ≤ 屏宽的这个比例就算贴边。
     *
     * **只有一个数字，两个地方用**：`sendAnchor`（挑发送键）和 `inputRowTail`
     *（判右端那一格是发送还是表情）。同城两份 dump 的右边距是 36px / 195px（1080 宽），
     * 10% = 108px 正好夹在中间 —— 这个界线是那两份 dump 的全部证据，
     * 所以 `tools/verify_send_anchor.py` 会**从这个常量读**再去复算，
     * 改这里而没改判据（或者反过来）会当场红。
     */
    private const val RIGHT_EDGE_RATIO = 0.10f

    /** 屏幕右缘那一行的落点：x 取屏宽的 0.90，正好是 1080 宽下 (972, …)。 */
    private const val EDGE_TAP_X_RATIO = 0.90f

    /**
     * 屏幕右缘那圈内边距（占屏宽的比例）—— 只在 [sendEdgePoint] 里用一次。
     *
     * 两态 dump 量的：同城空框表情键右边距 36px、欢友 33px（都是 1080 宽），
     * 3.1% = 33.5px 夹在中间。这个数字只影响"发送键中心"偏右几像素，
     * 而发送键和表情键同宽 —— 偏 10px 也还在按钮里，所以不用更精确。
     */
    private const val EDGE_PAD_RATIO = 0.031f

    /**
     * 「发送键就在屏幕右缘、输入框那一行」的落点 —— 树里连方块都找不到时的最后一招。
     *
     * 完整来历见 [PlatformProfile.sendEdgeTap] 的说明。这里只说两条判据为什么稳：
     *   · **y 跟着输入框走**，不用屏幕比例 —— 键盘弹起、消息上屏都会挪动输入行，
     *     而输入框容器在树里、每次现读，所以这一半永远是对的。
     *   · **x 取屏幕右缘往左 10%**，因为发送键是那一排的最后一个，右边只剩内边距。
     *     框里有字时那个发送键的中心约 984（`[924,1928,1044,2042]` 那格的位置），
     *     972 落在它上面。
     *
     * **但这一招只在「框里有字」时才对。** 框里没字时同一格是**表情键**，
     * 点 972 就是弹表情面板（2026-12-06 第三轮真机：连续点了三次，平台一条没收到）。
     * 那道闸在 [sendTarget]（`inputRowTail == NO_SEND` 直接不给点），
     * 这个函数只管"给一个点"，不负责判断该不该点。
     *
     * 读不到输入框（整行都被摘掉的平台）就返回 null —— 那时候连"哪一行"都不知道，
     * 点屏幕右下角只是碰运气，宁可停下来说清楚。
     */
    fun sendEdgePoint(root: AccessibilityNodeInfo, profile: PlatformProfile): SendTarget? {
        if (!profile.sendEdgeTap) return null
        val screen = r(root)
        if (screen.width() <= 0 || screen.height() <= 0) return null
        val box = inputBox(root, profile) ?: return null
        val b = r(box)
        if (b.width() <= 0 || b.height() <= 0) return null
        val sw = screen.width()

        // **发送键和它左边那个键同宽、同一个右边距** —— 两态 dump 的全部差值就这一点：
        //
        //   同城空框 表情键 [924,1044]（右边距 36）；有字 表情键 [765,885]（右边距 195），
        //          发送键回到 [924,1044] 那一格（2026-12-06 真机点中过，中心 984）
        //   欢友空框 表情键 [963,1047]（右边距 33）；有字 表情键 [795,879]（右边距 201），
        //          右侧空出 201px（2026-12-08 两份 dump）
        //
        // 所以发送键中心 = 屏幕右缘 - 内边距 - 半个键宽。**内边距和键宽都是现读的**：
        // 键宽来自 dump，内边距只有一个 3.1% 的近似（1080 宽下 33px，同城 36 / 欢友 33）。
        //
        // 为什么不用死比例 0.90：它在欢友上算到 972，而那一格是 [963,1047] ——
        // **离按钮左缘只剩 9px**。按钮画成居中的圆形图标（半径 30）就点空了，
        // 而且点空没有任何症状（手势派发成功、日志全绿）。现读公式在同一份 dump 上
        // 给出 1004（格子中心 1005），同城给出 986（实测中心 984）。
        val x = run {
            val edge = (sw * RIGHT_EDGE_RATIO).coerceAtLeast(24f)
            val tail = rightSideButtons(root, profile).maxByOrNull { it.rect.right }
            if (tail != null && screen.right - tail.rect.right > edge) {
                // 右端那个键不贴边 = 右边空出一格给发送键（SEND 态）
                val pad = sw * EDGE_PAD_RATIO
                (screen.right - pad - tail.rect.width() / 2f)
                    .coerceIn(tail.rect.right + 1f, screen.right - 1f)
            } else {
                // 没有可参照的键（或它还贴着边）：退回屏幕右缘那个比例
                (screen.left + sw * EDGE_TAP_X_RATIO).coerceIn(screen.left + 1f, screen.right - 1f)
            }
        }
        val y = b.exactCenterY().coerceIn(screen.top + 1f, screen.bottom - 1f)
        return SendTarget(
            x,
            y,
            "屏幕右缘那一行 x=${x.toInt()} y=${y.toInt()}（树里没有发送键）",
            null,
            Rect(x.toInt() - 1, y.toInt() - 1, x.toInt() + 1, y.toInt() + 1),
        )
    }

    /**
     * 「发送格」的中心：从这一排最右那个键的右边缘，一直算到屏幕右缘。
     *
     * 为什么需要**第二个**落点：[sendEdgePoint] 的公式建立在"发送键和它左边那个键
     * 同宽、同一个右边距"上。1080 那台成立（空框右边距 33px、有字 201px），
     * 720 那台不成立 —— 它的输入行右边留下**一整格 160px 的空位**
     * （表情键 `[504,560]`，屏幕 720），发送键画在里面，而公式只算出 670：
     * 贴着按钮右缘过 8px，量偏一点、或者按钮画得窄一点，那一下就是空处。
     * 空处的症状是"手势派发成功、日志写已点发送、平台一条没收到"。
     *
     * 这个函数不看键宽、也不看内边距，只用这一格自己的两条边界取中点：
     * 720 那台算出 640（截图里那颗紫色「发送」的中心就是 640 上下），
     * 1080 有字时算出 979（同城实测中心 984）。
     *
     * 两个落点**都在按钮里面**，所以演示先用公式、点不动再点这个 ——
     * 两发都空才说明按钮不在这条横线上（那时才轮到输入法的「发送」动作）。
     */
    fun sendSlotPoint(root: AccessibilityNodeInfo, profile: PlatformProfile): SendTarget? {
        if (!profile.sendEdgeTap) return null
        val screen = r(root)
        if (screen.width() <= 0 || screen.height() <= 0) return null
        val box = inputBox(root, profile) ?: return null
        val b = r(box)
        if (b.width() <= 0 || b.height() <= 0) return null
        val tail = rightSideButtons(root, profile).maxByOrNull { it.rect.right } ?: return null
        // 右端那个键还贴着屏幕边 = 右边根本没留格子，"格里中心"无从谈起。
        // 这一条把 1080 空框那种形态挡在外面（表情键右边距 33px）。
        val edge = (screen.width() * RIGHT_EDGE_RATIO).coerceAtLeast(24f)
        if (screen.right - tail.rect.right <= edge) return null

        val x = ((tail.rect.right + screen.right) / 2f)
            .coerceIn(tail.rect.right + 1f, screen.right - 1f)
        val y = b.exactCenterY().coerceIn(screen.top + 1f, screen.bottom - 1f)
        return SendTarget(
            x,
            y,
            "发送格中心 x=${x.toInt()} y=${y.toInt()}" +
                "（这一格是 ${tail.rect.right}~${screen.right}）",
            null,
            Rect(x.toInt() - 1, y.toInt() - 1, x.toInt() + 1, y.toInt() + 1),
        )
    }

    /**
     * 屏幕上 (x,y) 压着的**最小**那个节点，只为写日志 —— 不参与任何判据。
     *
     * 为什么值这一个函数：点发送失败时，"点了哪个坐标"是不够的 ——
     * 2026-12-06 两次真机都只留下「已点发送」，谁也不知道那个点落在了
     * 表情键、广告位还是根本什么都没有。有了这一行，一眼就能看出点到了什么。
     */
    fun describeAt(root: AccessibilityNodeInfo, x: Float, y: Float): String {
        var best: AccessibilityNodeInfo? = null
        var bestArea = Long.MAX_VALUE
        for (n in collect(root, maxDepth = 40) { true }) {
            val b = r(n)
            if (b.width() <= 0 || b.height() <= 0) continue
            if (!b.contains(x.toInt(), y.toInt())) continue
            val area = b.width().toLong() * b.height().toLong()
            if (area < bestArea) {
                bestArea = area
                best = n
            }
        }
        val n = best ?: return "那个点上没有任何节点（平台自己画的）"
        return describeNode(n)
    }

    /** 一个节点的人话描述：`#id Class[l,t,r,b] "文案"`。日志专用。 */
    fun describeNode(node: AccessibilityNodeInfo): String {
        val b = r(node)
        val id = node.viewIdResourceName?.substringAfterLast('/').orEmpty()
        val cls = (node.className?.toString() ?: "View").substringAfterLast('.')
        val text = node.text?.toString()?.trim()?.replace("\n", " ")?.take(10).orEmpty()
        val desc = node.contentDescription?.toString()?.trim()?.take(10).orEmpty()
        val sb = StringBuilder(64)
        if (id.isNotEmpty()) sb.append('#').append(id).append(' ')
        sb.append(cls)
        sb.append(" [").append(b.left).append(',').append(b.top).append(',')
            .append(b.right).append(',').append(b.bottom).append(']')
        if (text.isNotEmpty()) sb.append(" 「").append(text).append('」')
        if (desc.isNotEmpty()) sb.append(" desc=").append(desc)
        return sb.toString()
    }

    /**
     * 按 [PlatformProfile.sendTapOffset] 算出发送键的位置；没配或读不到输入框返回 null。
     *
     * [sendAnchor] 的兜底：树里连一个"右边的方块"都找不到时（按钮是画在
     * 输入框同一个 View 里的），才按 dump 里量出来的相对位置点。
     *
     * 基准**只能是输入框本体**（[inputBox]）：同城的输入框对无障碍不可见
     * （子树里没有 EditText），`firstEditable` 返回 null，只有
     * `#et_content_container` 这个容器有 bounds；而整行容器
     * （`#ll_edit_input`）的右缘在屏幕边上，拿它算必然点空。
     */
    fun sendTapPoint(root: AccessibilityNodeInfo, profile: PlatformProfile): PointF? {
        val off = profile.sendTapOffset ?: return null
        val box = inputBox(root, profile)
            ?: firstMatch(root, profile.input)
            ?: return null
        val b = r(box)
        if (b.width() <= 0 || b.height() <= 0) return null

        val h = b.height().toFloat()
        val x = b.right + off.dx * h
        val y = b.exactCenterY() + off.dy * h

        // 夹到窗口内：偏移配大了会点出屏幕，dispatchGesture 直接失败，
        // 表现成"点了没反应"而不是"配置错了"。
        val screen = r(root)
        val maxX = if (screen.width() > 0) screen.right - 1f else x
        val maxY = if (screen.height() > 0) screen.bottom - 1f else y
        return PointF(
            x.coerceIn(1f, maxX),
            y.coerceIn(1f, maxY),
        )
    }

    /**
     * 页面上有没有**平台的风险提示**。有就返回那句话（最多 24 字），没有返回 null。
     *
     * 用于演示模式：真机被限流/被封的时候，界面上会出现「操作频繁」「请稍后再试」
     * 「发送失败」这类横幅。继续发只会把账号彻底做死，所以命中就整段熔断。
     *
     * **为什么必须限长度**：同城聊天页顶部常驻一条反诈提示
     * 「解锁联系方式后，不得以无法显示号码、图片显示违规、号码发送失败等理由欺骗男用户」——
     * 里面同时含「违规」和「发送失败」。只按包含判，一进聊天页就会熔断。
     * 真正的告警横幅都是短句（≤24 字），长提示语一律不是。
     */
    fun riskBanner(root: AccessibilityNodeInfo): String? {
        // **必须是整句**（去掉空格和句末标点后完全相等）。
        // 用"包含"会踩两类误报：
        //   1. 同城聊天页顶部常驻反诈提示（60+ 字）里同时有「违规」「发送失败」；
        //   2. 对方调侃「你操作太频繁了吧」。
        // 真正的告警横幅都是短句，整句匹配既够用，也不会把聊天内容当告警。
        val exact = setOf(
            "操作频繁", "操作过于频繁", "操作太频繁",
            "发送过于频繁", "发送太频繁", "发送失败", "消息发送失败",
            "请稍后再试", "稍后再试", "发送失败请稍后再试",
            "内容违规", "涉嫌违规", "账号异常", "账号存在风险",
            "请完成验证", "安全验证", "你已被禁言", "暂时无法发送",
            "滑块验证", "图形验证", "人机验证", "行为异常",
            "账号已被封", "账号已封禁", "封禁通知", "违规封禁",
            "限制发言", "限制聊天", "限制登录", "暂不可发送",
            "发送已达上限", "今日发送已达上限",
        )
        // 高置信风控短语（仍受 t.length <= 24 保护，不会命中 60 字常驻反诈提示或长聊天句）。
        val strongAlert = listOf(
            "滑块验证", "图形验证", "人机验证", "安全验证",
            "账号已被封", "账号已封禁", "封禁通知", "违规封禁",
            "你已被禁言", "限制发言", "限制聊天", "限制登录",
            "今日发送已达上限", "发送已达上限", "账号存在风险",
        )
        var hit: String? = null
        collect(root, maxDepth = 40) { n ->
            if (hit != null) return@collect false
            val t = (n.text?.toString() ?: n.contentDescription?.toString())
                ?.replace("\n", "")?.trim() ?: return@collect false
            if (t.isEmpty() || t.length > 24) return@collect false
            val packed = t.replace(" ", "").replace("\u00A0", "")
                .trimEnd('。', '！', '!', '.', '，', ',', '~')
            if (packed in exact || strongAlert.any { packed.contains(it) }) hit = t
            false
        }
        return hit
    }

    /**
     * 「屏幕上明明白白写着『发送』的那个键」—— 只给 `sendEdgeTap` 的平台用。
     *
     * 同城/欢友这一套 SDK 的发送键，有的版本是自绘 `FrameLayout`（无 id 无文案，
     * 只能按几何算），有的版本就是一个写着「发送」的 `TextView`。**同一台机器上，
     * 按文案点比按几何算准得多** —— 几何靠"发送键和左边那个键同宽"这种量出来的关系，
     * 换个机型、换个 ROM 的尺寸密度，公式就在按钮边沿上飘。
     *
     * 2026-12-12 新设备（OPPO R15 / 1080x2280 / ColorOS 7.1）就是这么栽的：
     * 截图里那个粉色键写着「发送」两个字，日志写着「已点发送」，框里那句原封不动。
     *
     * **为什么不直接复用 [findSendButton]**：它在读不到输入框时（正是这批平台的常态）
     * 会退回「最靠右下那个按钮」—— 而欢友右下角那个是「下一个未读 >>」箭头，
     * 点下去等于**切会话**，比点了没反应糟得多。所以这里把"必须有输入框"当硬条件：
     * 同一行 + 在输入框右边，两条都成立才收。
     *
     * 收不到就返回 null，调用方照旧走几何那一套 —— 这一条只做加法，不做替代。
     */
    fun sendTextButton(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
    ): AccessibilityNodeInfo? {
        val box = inputBox(root, profile) ?: return null
        val b = r(box)
        if (b.width() <= 0 || b.height() <= 0) return null
        val hits = collect(root) { n ->
            usableAsButton(n) && looksLikeSendButton(n) &&
                // 同一行：挡掉消息区里那句「发送一下试试」和下面的快捷回复条
                sameRow(r(n), b) &&
                // 在输入框右边：挡掉左边那个「语音」和表情面板里的同文案按钮
                r(n).left >= b.right
        }
        // 输入框右边第一个写着「发送」的（表情键在它左边，没有文案，不会混进来）
        return hits.minByOrNull { r(it).left }
    }

    /**
     * 点发送失败时的那一行「现场」：屏幕尺寸、输入框矩形、右端候选。
     *
     * 只写进日志，不参与任何判据。为什么值得单独一个函数：这一年里最难查的一类故障
     * 是「点了发送、平台没收到」，而事后能拿到的往往只有一句「已点发送」。
     * 有这一行，用户把日志发过来就能直接看出是**量错了**（坐标不在按钮里）还是
     * **点对了没生效**（坐标就在按钮上，那问题在平台/注入方式）。
     */
    fun sendScene(root: AccessibilityNodeInfo, profile: PlatformProfile): String {
        val screen = r(root)
        val box = inputBox(root, profile)?.let { r(it) }
        val tail = rightSideButtons(root, profile)
            .sortedBy { it.rect.left }
            .joinToString(" ") { "${it.cls}[${it.rect.left},${it.rect.right}]" }
        val label = sendTextButton(root, profile)?.let { r(it) }?.let {
            "[${it.left},${it.top},${it.right},${it.bottom}]"
        } ?: "没有"
        return "屏幕 ${screen.width()}x${screen.height()}" +
            "｜输入框 ${box?.let { "[${it.left},${it.top},${it.right},${it.bottom}]" } ?: "读不到"}" +
            "｜右侧键 ${tail.ifEmpty { "无" }}" +
            "｜文案发送键 $label"
    }

    /**
     * 找不到发送按钮时，把候选打出来给人看。
     *
     * 只列**有文案或有 id、且有尺寸**的节点，带坐标 —— 用户在日志里一眼就能认出
     * 哪个是发送键（通常在输入框右边，y 坐标和输入框差不多）。
     * 拿到 id 之后照抄进 `profiles.json` 的 `send` 就行，下次就不会再找不到了。
     */
    fun sendCandidatesDump(root: AccessibilityNodeInfo, profile: PlatformProfile): String {
        val inputRect = firstEditable(root, profile.input)?.let { r(it) }
        val rows = ArrayList<String>()
        collect(root, maxDepth = 40) { n ->
            if (rows.size >= 24) return@collect false
            val b = r(n)
            if (b.width() <= 0 || b.height() <= 0) return@collect false
            if (inputRect != null) {
                // 只看输入框上下各两行范围内的：发送键一定在这一带
                val limit = inputRect.height() * 3
                if (b.bottom < inputRect.top - limit || b.top > inputRect.bottom + limit) {
                    return@collect false
                }
            }
            val id = n.viewIdResourceName?.substringAfterLast('/').orEmpty()
            val cls = n.className?.toString()?.substringAfterLast('.').orEmpty()
            val txt = n.text?.toString()?.trim()?.replace("\n", "⏎")?.take(12).orEmpty()
            val desc = n.contentDescription?.toString()?.trim()?.take(12).orEmpty()
            if (id.isEmpty() && txt.isEmpty() && desc.isEmpty()) return@collect false
            rows.add(
                "${if (id.isEmpty()) "-" else id}/${cls.ifEmpty { "?" }}" +
                    " @${b.left},${b.top}" +
                    (if (txt.isNotEmpty()) " \"$txt\"" else "") +
                    (if (desc.isNotEmpty()) " [$desc]" else "") +
                    (if (n.isClickable) " 可点" else "")
            )
            false
        }
        if (rows.isEmpty()) return "（输入框附近没有任何带文字的节点）"
        return rows.take(24).joinToString(" ｜ ")
    }

    /**
     * 点一下平台自带的「下一个未读」。
     *
     * **这是整个项目里唯一会主动点击业务按钮的方法。** 刻意单独放在这里、
     * 命名直白，就是为了让"哪里有自动点击"一眼可见，不需要翻整棵树才发现。
     *
     * 先用 `ACTION_CLICK`（不产生触摸事件流，与本 App 的无障碍工具身份一致），
     * 失败再走坐标手势。**必须有这个兜底**：这类列表里的按钮常常是自定义 View，
     * `ACTION_CLICK` 返回 true 但界面纹丝不动 —— 用户看到的就是"点了没反应"。
     *
     * @param tap 坐标点击的实现（由调用方注入，避免 platform 层直接依赖服务）
     */
    /**
     * 同上，但把该 App 的**所有窗口**都当候选。
     *
     * 为什么需要：`targetRoot()` 只返回它先找到的那一个窗口。真机上踩过 ——
     * 按钮在屏幕上明明看得见，这里却一直"找不到"，因为它挂在同一个 App 的
     * 另一个窗口里（浮层、悬浮按钮、通栏横幅）。输入框那条路早就在用
     * `allTargetRoots()` 了，点按钮这条路当时漏了。
     */
    fun clickNextUnread(
        roots: List<AccessibilityNodeInfo>,
        profile: PlatformProfile,
        tap: ((AccessibilityNodeInfo) -> Boolean)? = null,
        onNote: ((String) -> Unit)? = null,
    ): Boolean {
        for (r in roots) {
            if (clickNextUnread(r, profile, tap, onNote)) return true
        }
        return false
    }

    /**
     * 只判断「下一个未读」在不在，**不点**。
     *
     * 给连点收工后的"观察期"用：界面上每次变化都看一眼这个按钮 ——
     * 在就说明来了新的未读会话。真正点它仍然由 batchStep 去点，
     * 因为那里有"点了之后会话到底有没有换"的校验，不能绕过。
     */
    /**
     * 会话列表（不是聊天页）里**最上面那条未读会话**的行节点。
     *
     * 为什么必须有这条：不是每个平台都有「下一个未读」按钮。同城夜聊、心遇
     * 这些的真实入口是"回列表 → 点带红点的那一行"。演示原来只会点
     * 「下一个未读」，在列表页上找不到按钮就判`没有未读了` ——
     * 用户看到的是「还有 4 个红点，它说没未读了」（2026-12-05 真机）。
     *
     * 判据刻意保守：只认 contentDescription / text 里含「未读」，或者
     * `listUnread` 明确配了选择器。**不认"纯数字小角标"** —— 那会命中
     * 年龄、时间、金币数，点错一行就是当着人跳进一个不相干的会话。
     * 宁可不动、让演示停下来问，也不要乱点。
     */
    fun listUnreadRow(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.listItem.isEmpty()) return null
        val rows = collect(root) { n -> profile.listItem.any { it.matches(n) } }
        if (rows.isEmpty()) return null
        // 按屏幕顺序取最上面那个：和「下一个未读」走的方向一致，
        // 也避免同一屏里每次都点"最后一个"（看起来像在列表里乱跳）。
        val ordered = rows.sortedBy { n ->
            val r = Rect()
            n.getBoundsInScreen(r)
            r.top
        }
        return ordered.firstOrNull { rowHasUnreadMark(it, profile) }
    }

    /**
     * 列表里**最上面那一行**，不看红点。
     *
     * 只给「红点不进无障碍树」的设备兜底（2026-12-11 那台 720x1600 实测：
     * 列表行 `cl_content` 一行行都命中，但 `tv_unread_count` 在树里一个都没有
     * → [listUnreadRow] 恒 null → 一旦页面退到列表，程序就再也进不去会话，
     * 表现是「发完一条就停」）。
     *
     * **调用方必须自己限次数。** 最上面那行可能是已读的：进去 → 不用回 →
     * 又回列表 → 又点同一行，会原地空转（见 CaptureService 的 listFallbackTry）。
     * 尺寸不在这里筛：0 宽高的行交给 clickListRow 判，它本来就返回 false。
     */
    fun listFirstRow(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.listItem.isEmpty()) return null
        val rows = collect(root) { n -> profile.listItem.any { it.matches(n) } }
        if (rows.isEmpty()) return null
        return rows.minByOrNull { n ->
            val r = Rect()
            n.getBoundsInScreen(r)
            r.top
        }
    }

    private fun rowHasUnreadMark(row: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        if (profile.listUnread.isNotEmpty()) {
            val hits = collect(row, maxDepth = 6) { n -> profile.listUnread.any { it.matches(n) } }
            if (hits.any { rowUnreadMarkHasContent(it) }) return true
        }
        // 通用「红点」兜底（BOSS 2026-12-18 dump）：`#badge_view` 每一行**恒在**，已读行是空容器
        // （或者整行 hidden），未读行里面才挂可见的未读条数（TextView "1"/"2"…）。
        // 所以不能把 `#badge_view` 直接写进 listUnread（verify_platform_profiles 钉过会整页当未读），
        // 要再要求「角标里真的有可见的非空文案 / 描述」才算红点。
        val badges = collect(row, maxDepth = 6) { n ->
            if (!n.isVisibleToUser) return@collect false
            val id = n.viewIdResourceName?.substringAfterLast('/').orEmpty().lowercase()
            if (!id.contains("badge") && !id.contains("unread")) return@collect false
            rowUnreadMarkHasContent(n)
        }
        if (badges.isNotEmpty()) return true
        return collect(row, maxDepth = 6) { n ->
            val cd = n.contentDescription?.toString().orEmpty()
            val t = n.text?.toString().orEmpty()
            cd.contains("未读") || t.contains("未读")
        }.isNotEmpty()
    }

    /**
     * 角标节点里有没有「真的未读」的证据：自身文案/描述非空，或子树里有可见的非空文字。
     *
     * BOSS 的 `#badge_view` 已读时是 150×150 的空 FrameLayout（可见但没有文字），
     * 只看节点在不在、可不可见会把整页都判成未读；红点里的数字/文案才是判据。
     * 隐藏的旧行即使还留着 "2" 也不算（`isVisibleToUser` 必须成立）。
     */
    private fun rowUnreadMarkHasContent(node: AccessibilityNodeInfo): Boolean {
        if (!node.isVisibleToUser) return false
        val self = node.text?.toString()?.trim().orEmpty().isNotEmpty() ||
            node.contentDescription?.toString()?.trim().orEmpty().isNotEmpty()
        if (self) return true
        return collect(node, maxDepth = 4) { c ->
            c.isVisibleToUser && (c.text?.toString()?.trim().orEmpty().isNotEmpty() ||
                c.contentDescription?.toString()?.trim().orEmpty().isNotEmpty())
        }.isNotEmpty()
    }

    /**
     * 顶栏那个「还剩几条未读」。读不到返回 null（= 这个平台没有这个数字）。
     *
     * **它是唯一能拆开「没有未读」和「我没找到入口」的东西。**
     * 2026-12-05 真机：同城的「下一个未读」是个悬浮球（`#tv_next` 挂在
     * `#fastreplyview` 里），平台觉得该给你快捷回复时才挂上去；可顶栏的
     * `#tv_unread_count` 一直写着「2」。程序只认按钮，于是报「暂时没有未读会话」——
     * 用户对着 4 个红点，只能认为程序坏了。
     *
     * 解析：`"2"` → 2，`"99+"` → 99（"至少 99"，不需要精确），读不到数字 → null。
     */
    fun unreadLeft(root: AccessibilityNodeInfo, profile: PlatformProfile): Int? {
        if (profile.unreadCount.isEmpty()) return null
        // **同城那个 id 在两处复用**：列表页每行红点、聊天页顶栏总未读，
        // 都叫 `#tv_unread_count`（2026-12-06 dump 实测）。只看不在 listItem
        // 里的那一个，否则在列表页会把"第一行有 1 条"读成"总共还剩 1 条" ——
        // 数字看着正常、结论完全相反，是这份代码里最贵的一类错。
        val nodes = collect(root) { n -> profile.unreadCount.any { it.matches(n) } }
        for (node in nodes) {
            if (insideListItem(node, profile)) continue
            val raw = node.text?.toString()?.trim().orEmpty()
            val digits = raw.takeWhile { it.isDigit() }
            if (digits.isEmpty()) continue
            return digits.toIntOrNull()
        }
        return null
    }

    /** 这个节点是不是挂在某个会话列表行里面（用来拆"同名不同义"的 id）。 */
    private fun insideListItem(node: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        if (profile.listItem.isEmpty()) return false
        var cur: AccessibilityNodeInfo? = node.parent
        var depth = 0
        while (depth < 8) {
            val p = cur ?: break
            if (profile.listItem.any { it.matches(p) }) return true
            cur = p.parent
            depth++
        }
        return false
    }

    /**
     * 列表页上"还有几个带红点的会话"。
     *
     * 顶栏未读数只在聊天页存在；停在列表页时，这个数才能回答
     * 「是真没有未读了，还是我没找到入口」。数不出来返回 null（不编 0）。
     */
    fun listUnreadCount(root: AccessibilityNodeInfo, profile: PlatformProfile): Int? {
        if (profile.listItem.isEmpty()) return null
        val rows = collect(root) { n -> profile.listItem.any { it.matches(n) } }
        if (rows.isEmpty()) return null
        return rows.count { rowHasUnreadMark(it, profile) }
    }

    /** 列表行上的昵称，只用于日志（"点开的是谁"）。读不到返回空串。 */
    fun listRowName(row: AccessibilityNodeInfo, profile: PlatformProfile): String {
        if (profile.listName.isEmpty()) return ""
        return firstMatch(row, profile.listName)?.text?.toString()?.trim().orEmpty()
    }

    fun hasNextUnread(root: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        if (profile.nextUnread.isEmpty()) return false
        return firstMatch(root, profile.nextUnread) != null
    }

    fun clickNextUnread(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        tap: ((AccessibilityNodeInfo) -> Boolean)? = null,
        /** 排查用：这条路走不通时说一句，免得只能看到"没反应"。 */
        onNote: ((String) -> Unit)? = null,
    ): Boolean {
        if (profile.nextUnread.isEmpty()) return false
        val node = firstMatch(root, profile.nextUnread) ?: return false

        // **先按坐标点（真实触摸），再退回 performAction。**
        //
        // 顺序原来是反的，真机踩到了：同城那个 `#tv_next` 是自定义 View，
        // `performAction(ACTION_CLICK)` 返回 **true**（框架确实把点击派发出去了），
        // 但界面纹丝不动 —— 会话没换。程序于是以为切过去了，
        // 接着在同一个会话里再生成一遍，用户看到的就是"点了不往下走、还重复"。
        //
        // 真实触摸是真人天天在做的动作，也绕开了"自定义 View 不响应无障碍点击"这类坑。
        // 这个按钮是全项目唯一主动点击的东西，值得用最可靠的那条路。
        if (tap?.invoke(node) == true) return true
        // 走到这里说明真实触摸没能派发出去。最常见的原因是
        // accessibility_service_config 里的 canPerformGestures 没生效
        //（改了配置之后必须把读屏服务关掉再打开一次）。
        onNote?.invoke("触摸派发失败（手势权限没生效？）—— 改用无障碍点击，它多半点了没反应")

        // 触摸不可用（没开手势权限、坐标落在别处）时，退回无障碍点击。
        var cur: AccessibilityNodeInfo? = node
        var depth = 0
        while (cur != null && depth < 5) {
            if (cur.isClickable && cur.performAction(AccessibilityNodeInfo.ACTION_CLICK)) {
                return true
            }
            cur = cur.parent
            depth++
        }
        return false
    }

    // ---- 交换微信：三个落点 + 各自的"这是那个按钮吗" ----
    //
    // 这三下是这个项目里**唯一会动到用户社交账户东西**的点击（其余最重的是"发一句话"）。
    // 所以每个函数都是"先核对、再返回节点"，核对不过就返回 null ——
    // 调用方拿到 null 只会写一行日志，绝不会乱点。
    //
    // 落点全部来自 2026-12-14 两份真机 dump（`dumps/boss交换微信*.txt`）：
    //   · 顶部那一排   `#mTextView "换微信"` [351,371,459,420]（**自己不可点，父容器可点**）
    //   · 弹窗确认     `TextView "确认"` [564,1439,927,1571] click（**没有 id**）
    //   · 对方请求卡片 `#tv_dialog_btn_right "同意"` [558,1890,888,2001] click

    /**
     * 点「换微信」要按的那个节点：命中 [PlatformProfile.exchangeAsk] 的节点
     * **或它最近的可点祖先**（BOSS 那个 TextView 自己不收点击）。
     *
     * 只有一个候选时直接返回；命中多个（列表里滚动露出来的重复条目）返回 null ——
     * 分不清是哪一个的时候，宁可不点。
     */
    fun exchangeAskNode(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        val hit = uniqueMatch(root, profile.exchangeAsk) ?: return null
        return clickableAnchor(hit)
    }

    /**
     * 弹窗里那个「确认」。
     *
     * 三道核对，缺一不点：
     *   1. 全窗口里出现 [PlatformProfile.exchangeConfirmHint]（「确定与对方交换微信吗」）——
     *      BOSS 里「确认」这个文案到处都有，光按文案找会点到改简历/投递的确认框；
     *   2. 弹窗里同时还有一个「取消」（有取消才是一个"要不要做"的确认框，
     *      而不是"知道了"的单按钮提示）；
     *   3. 命中的「确认」唯一。
     *
     * 第 2 条按文案现找，不写进配置：取消按钮在每个平台的写法只会更乱，
     * 而"确认框一定有取消"这件事本身是稳的。
     */
    fun exchangeConfirmNode(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.exchangeConfirm.isEmpty()) return null
        if (!containsAnyText(root, profile.exchangeConfirmHint)) return null
        if (!containsExactText(root, "取消")) return null
        val hit = uniqueMatch(root, profile.exchangeConfirm) ?: return null
        return clickableAnchor(hit)
    }

    /**
     * 对方请求卡片上的「同意」。
     *
     * 同卡片里还有「拒绝」，两个只差 id 和文案 —— 所以：
     *   · 只用 id 选择器命中（配置里 [PlatformProfile.exchangeAccept] 写的是 `tv_dialog_btn_right`）；
     *   · 从命中节点往上找 6 层，**必须有一个容器里含 [PlatformProfile.exchangeAcceptHint]**
     *     （「我想要和您交换微信」）—— 这一条把"别处的同意按钮"全挡在外面；
     *   · 唯一致命的一点：容器里同时有「拒绝」时也算对（那正是那张卡片）。
     */
    fun exchangeAcceptNode(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.exchangeAccept.isEmpty()) return null
        val hit = uniqueMatch(root, profile.exchangeAccept) ?: return null
        if (!ancestorContains(hit, profile.exchangeAcceptHint)) return null
        return clickableAnchor(hit)
    }

    /** 这一屏上有没有那张卡片（只用于日志：说清"看见了但没点"）。 */
    fun exchangeRequestShown(root: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        if (profile.exchangeAccept.isEmpty()) return false
        return collect(root) { n -> profile.exchangeAccept.any { it.matches(n) } }.isNotEmpty()
    }

    /**
     * 弹窗里的「取消」。
     *
     * 用途只有一个：**我们自己把弹窗点出来了，却没认出「确认」**——
     * 那时屏幕上留着一个盖住一切的模态框，后面的每一步都会在它下面空转。
     * 点掉它比让它挂在那儿安全（不点它 = 演示从此卡死，而用户以为是程序死了）。
     *
     * 只认**唯一**且文案**整句等于**「取消」的可点节点；多一个都不点。
     */
    fun exchangeCancelNode(root: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        val hits = collect(root) { n -> n.text?.toString()?.trim() == "取消" }
        return hits.singleOrNull()?.let { clickableAnchor(it) }
    }

    /** 命中多个 = 分不清点哪个 = 不点。返回 null 让调用方写日志。 */
    private fun uniqueMatch(
        root: AccessibilityNodeInfo,
        selectors: List<Selector>,
    ): AccessibilityNodeInfo? {
        if (selectors.isEmpty()) return null
        val all = collect(root) { n -> selectors.any { it.matches(n) } }
        return all.singleOrNull()
    }

    /**
     * 最近的、**尺寸正常的**可点祖先。节点自己可点就返回自己。
     *
     * 为什么要挑尺寸：BOSS 顶部那一排外面还套着一层 `#fl_tip`，它 hidden、高度 0，
     * 点它等于什么都没发生（`performAction` 照样返回 true）。
     * 一个尺寸正常的祖先都没有时退回原节点 —— 调用方会改用按坐标点它的中心。
     */
    private fun clickableAnchor(node: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        var cur: AccessibilityNodeInfo? = node
        var depth = 0
        var anyClickable: AccessibilityNodeInfo? = null
        while (cur != null && depth < 5) {
            if (cur.isClickable) {
                val box = r(cur)
                if (box.width() > 0 && box.height() > 0) return cur
                if (anyClickable == null) anyClickable = cur
            }
            cur = cur.parent
            depth++
        }
        return anyClickable ?: node
    }

    private fun containsAnyText(root: AccessibilityNodeInfo, needles: List<String>): Boolean {
        if (needles.isEmpty()) return true
        return collect(root) { n ->
            val t = n.text?.toString().orEmpty()
            t.isNotEmpty() && needles.any { t.contains(it) }
        }.isNotEmpty()
    }

    private fun containsExactText(root: AccessibilityNodeInfo, text: String): Boolean =
        collect(root) { n -> n.text?.toString()?.trim() == text }.isNotEmpty()

    /** 从节点往上 6 层，任何一层子树里含这些字就算。卡片和按钮常差两三层。 */
    private fun ancestorContains(node: AccessibilityNodeInfo, needles: List<String>): Boolean {
        if (needles.isEmpty()) return false
        var cur: AccessibilityNodeInfo? = node
        var depth = 0
        while (cur != null && depth < 6) {
            val found = collect(cur) { n ->
                val t = n.text?.toString().orEmpty()
                t.isNotEmpty() && needles.any { t.contains(it) }
            }
            if (found.isNotEmpty()) return true
            cur = cur.parent
            depth++
        }
        return false
    }

    // ---- BOSS 搜索并打招呼 ----
    //
    // 选择器全部来自 2026-11-13 真机 dump（上层仓库 dump.txt 搜索结果页 /
    // dump-detail.txt 职位详情页；底部 tab 来自 dumps/boss消息列表.txt）。
    // **搜索输入页没抓到 dump**：那里走通用判据（可见可编辑节点，排掉聊天输入框
    // 和消息页那个「搜索联系人」的框），提交按文案整句「搜索」或键盘搜索键兜底。

    /** 结果页里的一张职位卡片。 */
    data class JobCard(
        val title: String,
        val company: String,
        /** 已往上找到的可点祖先：点它才是点开这张卡片。 */
        val node: AccessibilityNodeInfo,
    )

    /**
     * 搜索结果列表容器。58 同城有两套结果页布局：旧版 `#recycler_list`、新版（从首页搜索
     * 入口进来）`#recycleView`，两个都登记在 profile.jobList 里。
     */
    fun jobList(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.jobList.isEmpty()) return null
        return collect(root) { n -> n.isVisibleToUser && profile.jobList.any { it.matches(n) } }
            .firstOrNull()
    }

    /**
     * 这一屏是不是**搜索结果页**（按 [PlatformProfile.jobResults] 的页面标记认）。
     *
     * 不能只看 [jobList]：结果页刚提交、还在加载或没有命中职位时列表容器
     * （旧版 `#recycler_list` / 新版 `#recycleView`）可能还不在树里（整屏只剩顶栏），
     * 而旧版顶栏关键词框 `#sys_sach_search_hint` 本身是 EditText —— 只认列表会把
     * 结果页误判成搜索输入页，反复点搜索提交，页面永远停在加载中（2026-12-16 真机）。
     * 新版顶栏是 `#top_search_layout` + `#search_text`（2026-12-16 15:33 重抓的布局），
     * 所以 jobResults 同时登记两套布局各自独有的标记。
     */
    fun jobResultsPage(root: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        if (profile.jobResults.isEmpty()) return false
        return collect(root) { n ->
            n.isVisibleToUser && profile.jobResults.any { it.matches(n) }
        }.isNotEmpty()
    }

    /**
     * 这一屏**完整露出来**的职位卡片（按屏幕从上到下）。
     *
     * 两条过滤不能省（上层 BossRunner 真机踩过）：
     *   · 只看 [PlatformProfile.jobTitle] 命中且可见的节点 —— 空卡片、骨架卡片跳过；
     *   · 卡片底边不得超过列表底边 —— 半截卡片的中心可能落在 `#iv_improper`（举报）
     *     或者下一屏别的内容上；点歪到举报不可撤销。
     */
    fun jobCards(root: AccessibilityNodeInfo, profile: PlatformProfile): List<JobCard> {
        if (profile.jobTitle.isEmpty()) return emptyList()
        val list = jobList(root, profile)
        val listRect = r(list ?: root)
        val titles = collect(root) { n ->
            n.isVisibleToUser && profile.jobTitle.any { it.matches(n) }
        }
        val out = ArrayList<JobCard>()
        val seen = HashSet<String>()
        for (titleNode in titles) {
            val title = titleNode.text?.toString()?.trim().orEmpty()
            if (title.isEmpty()) continue
            val tb = r(titleNode)
            if (tb.width() <= 0 || tb.height() <= 0) continue
            if (tb.top < listRect.top || tb.bottom > listRect.bottom) continue
            val card = jobCardOf(titleNode, profile) ?: continue
            val cb = r(card)
            if (!card.isVisibleToUser || cb.width() <= 0 || cb.height() <= 0) continue
            if (cb.top < listRect.top || cb.bottom > listRect.bottom) continue
            val company = profile.jobCompany.firstNotNullOfOrNull { sel ->
                collect(card, maxDepth = 10) { sel.matches(it) }
                    .firstOrNull()?.text?.toString()?.trim()?.takeIf { it.isNotEmpty() }
            }.orEmpty()
            val key = "$title\u241F$company"
            if (!seen.add(key)) continue
            out.add(JobCard(title, company, card))
        }
        return out
    }

    /** 从职位名往上找到「卡片锚点」，再往上找尺寸正常的可点祖先。 */
    private fun jobCardOf(
        titleNode: AccessibilityNodeInfo,
        profile: PlatformProfile,
    ): AccessibilityNodeInfo? {
        var cur: AccessibilityNodeInfo = titleNode
        var anchor: AccessibilityNodeInfo? = null
        var depth = 0
        while (true) {
            // 用非空 val 进 lambda：`cur` 是可变局部变量，Kotlin 不允许在闭包里 smart cast。
            if (profile.jobCard.any { it.matches(cur) }) {
                anchor = cur
                break
            }
            if (depth >= 8) break
            val up = cur.parent ?: break
            cur = up
            depth++
        }
        var from: AccessibilityNodeInfo? = anchor ?: titleNode
        depth = 0
        while (from != null && depth <= 8) {
            if (from.isClickable) {
                val b = r(from)
                if (b.width() > 0 && b.height() > 0) return from
            }
            from = from.parent
            depth++
        }
        return anchor
    }

    /**
     * 职位详情页底部那颗按钮（`#btn_chat`）：文案「立即沟通」/「继续沟通」。
     *
     * 配置命中不到时按**文案**兜底：屏幕下方整句等于「立即沟通 / 继续沟通 / 立即打招呼」
     * 的可点节点。BOSS 一旦改掉 `#btn_chat` 这个 id，原判据会认不出详情页，
     * 随后 `#rv_list`（JD 滚动容器）会被当成结果列表空滑 —— 表现就是"打开职位、划两下 JD 就走"。
     */
    fun jobChatButton(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.jobChatButton.isNotEmpty()) {
            val hit = collect(root) { n ->
                n.isVisibleToUser && profile.jobChatButton.any { it.matches(n) }
            }.firstOrNull()
            if (hit != null) return hit
        }
        val screen = r(root)
        if (screen.width() <= 0 || screen.height() <= 0) return null
        val bottomStart = screen.top + screen.height() * 72 / 100
        return collect(root) { n ->
            if (!n.isVisibleToUser) return@collect false
            val t = n.text?.toString()?.trim().orEmpty()
            if (t != "立即沟通" && t != "继续沟通" && t != "立即打招呼" &&
                t != "申请职位" && t != "已申请"
            ) return@collect false
            val b = r(n)
            b.width() > 0 && b.height() > 0 && b.top >= bottomStart
        }.maxByOrNull { r(it).bottom }
    }

    /**
     * 详情页底部按钮上真正显示的文字。
     *
     * BOSS 的 `#btn_chat` 是 TextView，`text` 直接有「立即沟通 / 继续沟通」；
     * 58 同城的 `#job_detail_contact_apply_button` 是**可点 ViewGroup**，它自己的 `text`
     * 是空的，文案在子节点 `#job_detail_contact_apply_button_text "申请职位"` 里。
     * 不往里找的话，58 详情页会被判成「按钮文案不认识」直接返回，一个都投不出去。
     */
    fun jobButtonLabel(button: AccessibilityNodeInfo): String {
        val own = button.text?.toString()?.trim().orEmpty()
        if (own.isNotEmpty()) return own
        return collect(button, maxDepth = 3) { n ->
            n.isVisibleToUser && !n.text?.toString()?.trim().isNullOrEmpty()
        }.firstOrNull()?.text?.toString()?.trim().orEmpty()
    }

    /** 58 同城「投递成功」提示页（`#tvRecommendTitle` 等）。 */
    fun applySuccessPage(root: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        if (profile.applySuccess.isEmpty()) return false
        return collect(root) { n ->
            n.isVisibleToUser && profile.applySuccess.any { it.matches(n) }
        }.isNotEmpty()
    }

    /** 投递成功页右上角的关闭按钮（`#ivClose`）。 */
    fun applySuccessCloseNode(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.applySuccessClose.isEmpty()) return null
        val hit = collect(root) { n ->
            n.isVisibleToUser && profile.applySuccessClose.any { it.matches(n) }
        }.firstOrNull() ?: return null
        return clickableAnchor(hit)
    }

    /**
     * 这一屏是不是职位详情页（JD 正文节点可见；按钮还没加载/换 id 时也能认出来）。
     *
     * 58 同城的 jobDetail 只放 `#tv_desc`：新版结果页卡片上也有 `#tv_job_name`（和详情页
     * 同名），放进来会把结果页判成详情页 → 等 4 拍后去找返回键直接停演示。
     */
    fun jobDetailPage(root: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        if (profile.jobDetail.isEmpty()) return false
        return collect(root) { n ->
            n.isVisibleToUser && profile.jobDetail.any { it.matches(n) }
        }.isNotEmpty()
    }

    /** 详情页 / 会话页左上角的返回按钮（`#iv_back`）—— 用它回去，不用系统返回键。 */
    fun jobBackNode(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.jobBack.isEmpty()) return null
        val hit = collect(root) { n ->
            n.isVisibleToUser && profile.jobBack.any { it.matches(n) }
        }.firstOrNull() ?: return null
        return clickableAnchor(hit)
    }

    /** 底部导航里的「职位」tab（从消息页切回职位页用）。 */
    fun searchTabNode(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.searchTab.isEmpty()) return null
        val hit = collect(root) { n ->
            n.isVisibleToUser && profile.searchTab.any { it.matches(n) }
        }.firstOrNull() ?: return null
        return clickableAnchor(hit)
    }

    /**
     * 搜索结果页标签栏里的「找工作」tab（58 同城 `#tab_layout` > 可点 RelativeLayout >
     * `#tv_tab_title "找工作"`）。
     *
     * 58 搜索后默认落在「全部」页（带标签栏），那页不能投递；必须先点这个 tab 切到
     * 「找工作」结果页（#215 跑通的那页）。只在 [PlatformProfile.jobTabBar] 命中的容器里找，
     * 避免把页面别处的「找工作」文案当成 tab；返回可点祖先（真正 click 的是外层 RelativeLayout）。
     */
    fun jobTabNode(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.jobTab.isEmpty()) return null
        val scopes = if (profile.jobTabBar.isEmpty()) {
            listOf(root)
        } else {
            collect(root) { n -> n.isVisibleToUser && profile.jobTabBar.any { it.matches(n) } }
        }
        for (scope in scopes) {
            val hit = collect(scope, maxDepth = 12) { n ->
                n.isVisibleToUser && profile.jobTab.any { it.matches(n) }
            }.firstOrNull() ?: continue
            return clickableAnchor(hit) ?: hit
        }
        return null
    }

    /**
     * 「找工作」tab 当前是否已选中。isSelected 可能挂在文字节点、标签项容器或子布局上，
     * 也可能挂在外层；所以上下各看几层。都没有就是 false（调用方去点它切页）。
     */
    fun jobTabSelected(root: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        val tab = jobTabNode(root, profile) ?: return false
        var cur: AccessibilityNodeInfo? = tab
        var depth = 0
        while (cur != null && depth <= 3) {
            if (cur.isSelected) return true
            cur = cur.parent
            depth++
        }
        return collect(tab, maxDepth = 3) { n -> n.isSelected }.isNotEmpty()
    }

    /**
     * 结果页搜索条上显示的当前关键词（`#tv_search_hint`）。
     *
     * 新版搜索栏把关键词留在 `#et_search`（输入框自身）里、没有 `#tv_search_hint`：
     * 这里读不到提示节点就退回搜索输入框里的文字 —— 否则结果页必被当成"不是这个词的结果"，
     * 要么反复点搜索框重搜、要么把岗位划走。58 同城新版结果页（2026-12-16 15:33）
     * 的当前关键词在可点 TextView `#search_text` 里，也登记到 searchHint。
     */
    fun searchHint(root: AccessibilityNodeInfo, profile: PlatformProfile): String {
        if (profile.searchHint.isNotEmpty()) {
            val hit = collect(root) { n ->
                n.isVisibleToUser && profile.searchHint.any { it.matches(n) }
            }.firstOrNull()?.text?.toString()?.trim().orEmpty()
            if (hit.isNotEmpty()) return hit
        }
        return searchInputNode(root, profile)?.text?.toString()?.trim().orEmpty()
    }

    /**
     * 点开搜索输入页的那个入口：配置的 `searchEntry` 优先（结果页顶部的搜索条），
     * 找不到时按可见、可点、文案/描述含「搜索」兜底 —— 但**先排掉消息页那个
     * 「搜索联系人、公司、聊天记录」的框**（`searchInputIgnore`），那是搜聊天记录的。
     */
    fun searchEntryNode(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.searchEntry.isNotEmpty()) {
            // 按选择器声明顺序逐个试：同一块屏上可能命中多个容器（搜索条 / 顶栏图标组），
            // 先声明的更具体（dump 2026-12-15：职位页顶栏 `#ly_menu` 右边那颗才是放大镜）。
            for (sel in profile.searchEntry) {
                val hits = collect(root) { n ->
                    n.isVisibleToUser && sel.matches(n) && !looksLikeContactSearch(n, profile)
                }
                val hit = hits.firstOrNull() ?: continue
                return searchEntryAnchor(hit)
            }
        }
        val hit = collect(root) { n ->
            if (!n.isVisibleToUser || looksLikeContactSearch(n, profile)) return@collect false
            val t = n.text?.toString().orEmpty() + " " + n.contentDescription?.toString().orEmpty()
            t.contains("搜索")
        }.minByOrNull { r(it).top } ?: return topRightSearchIcon(root, profile)
        return clickableAnchor(hit)
    }

    /**
     * 搜索入口的可点锚点：命中的若是「一排可点图标的容器」（BOSS 职位页 `#ly_menu`
     * 左边「+」、右边放大镜，两个都是无 id 的 RelativeLayout），取**最右**那颗 ——
     * 搜索图标在右边，左边的「+」是发布岗位。
     */
    private fun searchEntryAnchor(hit: AccessibilityNodeInfo): AccessibilityNodeInfo {
        if (!hit.isClickable) {
            val kids = collect(hit, maxDepth = 3) { n ->
                n.isVisibleToUser && n.isClickable && r(n).width() > 0 && r(n).height() > 0
            }
            if (kids.isNotEmpty()) {
                val right = kids.maxByOrNull { r(it).left }
                if (right != null) return clickableAnchor(right) ?: right
            }
        }
        return clickableAnchor(hit) ?: hit
    }

    /**
     * 职位页右上角那个**没有文案、没有 desc 的放大镜图标**（2026-12-15 真机截图）。
     *
     * 为什么留这条形状兜底：`searchEntry` 里的 viewId / contentDesc 判据都依赖节点带
     * 「search / 搜索」，而改版后的职位页顶栏只有一颗纯 ImageView 图标。这里按形状找：
     * 可见、位于屏幕上沿（顶栏高度以内）、靠右、近似正方形、不是聊天输入框/消息页搜索框。
     *
     * 只作为配置都命中不到时的最后一步 —— 能认出 id/文案时永远走不到这里。
     */
    private fun topRightSearchIcon(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
    ): AccessibilityNodeInfo? {
        val screen = r(root)
        if (screen.width() <= 0 || screen.height() <= 0) return null
        val topLimit = screen.top + screen.height() * 12 / 100
        val rightStart = screen.left + screen.width() * 65 / 100
        val maxSize = screen.width() * 16 / 100
        // 节点本身可能是不可点的 ImageView（点击落在父 RelativeLayout 上，2026-12-15 dump），
        // 所以先取 clickableAnchor，再按「近似正方形 + 顶栏右上角」筛，最后取最右那颗。
        val hits = collect(root) { n ->
            if (!n.isVisibleToUser || looksLikeContactSearch(n, profile)) return@collect false
            if (profile.jobBack.any { it.matches(n) }) return@collect false
            if (profile.input.any { it.matches(n) }) return@collect false
            val b = r(n)
            if (b.width() <= 0 || b.height() <= 0) return@collect false
            if (b.top > topLimit || b.left < rightStart) return@collect false
            if (b.width() > maxSize || b.height() > maxSize) return@collect false
            val anchor = clickableAnchor(n) ?: return@collect false
            val ab = r(anchor)
            if (ab.width() <= 0 || ab.height() <= 0) return@collect false
            if (ab.width() > maxSize * 2 || ab.height() > maxSize * 2) return@collect false
            val w = ab.width().toFloat()
            val h = ab.height().toFloat()
            kotlin.math.abs(w - h) <= kotlin.math.max(w, h) * 0.35f
        }.mapNotNull { clickableAnchor(it) }
        return hits.maxByOrNull { r(it).right }
    }

    /**
     * 消息页底部「消息」tab（`#cl_tab_3`；2026-12-15 加，用来从搜索流程切去查回复）。
     */
    fun messageTabNode(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.messageTab.isEmpty()) return null
        val hit = collect(root) { n ->
            n.isVisibleToUser && profile.messageTab.any { it.matches(n) }
        }.firstOrNull() ?: return null
        return clickableAnchor(hit)
    }

    /**
     * 消息列表页顶部的「全部」分类标签（BOSS `#contact_tab_view` 里的 `#tv_title "全部"`）。
     *
     * 只在 [PlatformProfile.convTabBar] 命中的容器里找 [PlatformProfile.convTabAll]，
     * 返回可点祖先（真正 click 的是外层 FrameLayout）—— 页面上别处也可能出现「全部」文案。
     * 2026-12-18 真机 dump：消息页停在「新招呼」分类时，可见页里全是对方主动打招呼的会话；
     * 查回复前先点「全部」才能看到本场打过招呼的岗位会话。
     */
    fun convAllTabNode(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.convTabAll.isEmpty()) return null
        val scopes = if (profile.convTabBar.isEmpty()) {
            listOf(root)
        } else {
            collect(root) { n -> n.isVisibleToUser && profile.convTabBar.any { it.matches(n) } }
        }
        for (scope in scopes) {
            val hit = collect(scope) { n -> n.isVisibleToUser && profile.convTabAll.any { it.matches(n) } }
                .firstOrNull() ?: continue
            return clickableAnchor(hit) ?: hit
        }
        return null
    }

    /**
     * 现在是不是 BOSS 的**消息列表页**。
     *
     * 消息列表 dump（2026-12-10 / 2026-12-18）的特征：底部有 tab 栏、顶部有分类标签
     * `#contact_tab_view`、会话行锚点 `#tv_name`；聊天页有输入框（[hasComposer]）先排掉，
     * 结果页有 `#recyclerView_list`/`#rv_list`、详情页有 `#btn_chat`、搜索输入页有可编辑
     * 搜索框也都排掉。
     *
     * **不要用 `firstMatch(root, profile.messageList)` 认消息列表页**：BOSS 的
     * `messageList` 是聊天页的消息容器 `#mRecycleView`，消息列表页的列表叫
     * `#recyclerView`（2026-12-18 dump）—— 在消息页上 `mRecycleView` 恒不命中。
     */
    fun messageListPage(root: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        if (hasComposer(root, profile)) return false
        if (jobList(root, profile) != null) return false
        if (jobChatButton(root, profile) != null) return false
        if (searchInputNode(root, profile) != null) return false
        if (profile.messageTab.isNotEmpty()) {
            val tabShown = collect(root) { n ->
                n.isVisibleToUser && profile.messageTab.any { it.matches(n) }
            }.isNotEmpty()
            if (!tabShown) return false
        }
        val hasRow = profile.listItem.isNotEmpty() && collect(root) { n ->
            n.isVisibleToUser && profile.listItem.any { it.matches(n) }
        }.isNotEmpty()
        if (hasRow) return true
        if (profile.searchInputIgnore.isNotEmpty()) {
            val hasContactSearch = collect(root) { n ->
                if (!n.isVisibleToUser) return@collect false
                val t = listOf(
                    n.text?.toString().orEmpty(),
                    n.hintText?.toString().orEmpty(),
                    n.contentDescription?.toString().orEmpty(),
                ).joinToString(" ")
                t.isNotEmpty() && profile.searchInputIgnore.any { t.contains(it) }
            }.isNotEmpty()
            if (hasContactSearch) return true
        }
        return firstMatch(root, profile.messageList) != null
    }

    /** 消息列表里的一行会话（BOSS：裸 ViewGroup 行，用 `#tv_name` 当锚点）。 */
    data class ConvRow(
        val name: String,
        val position: String,
        val last: String,
        val status: String,
        /** 这一行有没有「红点」（对方发了还没读的消息）。查回复只点带红点的会话。 */
        val unread: Boolean,
        /** 可点的那一行容器。 */
        val node: AccessibilityNodeInfo,
        val key: String,
    )

    /**
     * 消息列表页上可见的会话行（按屏幕从上到下）。
     *
     * 行容器没有 id（裸 ViewGroup），从 `#tv_name` 往上找最近的 clickable 祖先；
     * 职位名 / 最后一条 / 状态分别按 `convPosition` / `convLast` / `convStatus` 读。
     */
    fun convRows(root: AccessibilityNodeInfo, profile: PlatformProfile): List<ConvRow> {
        if (profile.listItem.isEmpty()) return emptyList()
        val names = collect(root) { n -> n.isVisibleToUser && profile.listItem.any { it.matches(n) } }
        val out = ArrayList<ConvRow>()
        val seen = HashSet<String>()
        val screen = r(root)
        for (nameNode in names) {
            val name = nameNode.text?.toString()?.trim().orEmpty()
            if (name.isEmpty()) continue
            val row = convRowOf(nameNode) ?: continue
            val rb = r(row)
            if (!row.isVisibleToUser || rb.width() <= 0 || rb.height() <= 0) continue
            if (screen.height() > 0 && (rb.bottom <= screen.top || rb.top >= screen.bottom)) continue
            // 横向也要挡：BOSS 消息页是 ViewPager（全部/新招呼/仅沟通…，隔壁页在 ±屏宽）。
            // 隔壁页的行即使被 a11y 报成可见，点它也不会换页 —— 表现是「点开没反应」。
            if (screen.width() > 0 && (rb.right <= screen.left || rb.left >= screen.right)) continue
            val position = nodeTextIn(row, profile.convPosition)
            val last = nodeTextIn(row, profile.convLast)
            val status = nodeTextIn(row, profile.convStatus)
            val key = "$name\u241F$position"
            if (!seen.add(key)) continue
            out.add(ConvRow(name, position, last, status, rowHasUnreadMark(row, profile), row, key))
        }
        return out.sortedBy { r(it.node).top }
    }

    /**
     * 消息列表页里装会话行的 RecyclerView（给「查回复」往下翻屏找带红点的会话）。
     *
     * 不用 `profile.messageList`：BOSS 的 `messageList` 是聊天页消息容器 `#mRecycleView`，
     * 消息页的列表叫 `#recyclerView`（2026-12-18 dump）。从第一行 `#tv_name` 往上
     * 找最近的 RecyclerView 祖先最稳。
     */
    fun convListRecycler(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.listItem.isEmpty()) return null
        val hit = collect(root) { n -> n.isVisibleToUser && profile.listItem.any { it.matches(n) } }
            .firstOrNull() ?: return null
        var cur: AccessibilityNodeInfo? = hit
        var depth = 0
        while (cur != null && depth <= 8) {
            if (cur.className?.toString().orEmpty().contains("RecyclerView")) return cur
            cur = cur.parent
            depth++
        }
        return null
    }

    private fun nodeTextIn(
        row: AccessibilityNodeInfo,
        selectors: List<Selector>,
    ): String {
        if (selectors.isEmpty()) return ""
        return selectors.firstNotNullOfOrNull { sel ->
            collect(row, maxDepth = 8) { sel.matches(it) }
                .firstOrNull()?.text?.toString()?.trim()?.takeIf { it.isNotEmpty() }
        }.orEmpty()
    }

    private fun convRowOf(nameNode: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        val nameH = r(nameNode).height()
        var cur: AccessibilityNodeInfo? = nameNode
        var fallback: AccessibilityNodeInfo? = null
        var depth = 0
        while (cur != null && depth <= 8) {
            val b = r(cur)
            if (b.width() > 0 && b.height() > nameH * 2) fallback = cur
            if (cur.isClickable && b.width() > 0 && b.height() > 0) return cur
            cur = cur.parent
            depth++
        }
        return fallback
    }

    /**
     * 消息页那个搜聊天记录的框（`#et_input`「搜索联系人、公司、聊天记录」）及其容器。
     *
     * 为什么必须排掉：它也是 EditText，也在页面顶部。把关键词写进去搜的是**聊天记录**，
     * 不是职位 —— 表现是「搜了，结果页还是消息列表」，日志完全看不出原因。
     */
    private fun looksLikeContactSearch(
        node: AccessibilityNodeInfo,
        profile: PlatformProfile,
    ): Boolean {
        val ignore = profile.searchInputIgnore
        if (ignore.isEmpty()) return false
        var cur: AccessibilityNodeInfo? = node
        var depth = 0
        while (cur != null && depth <= 2) {
            val t = listOf(
                cur.text?.toString().orEmpty(),
                cur.hintText?.toString().orEmpty(),
                cur.contentDescription?.toString().orEmpty(),
            ).joinToString(" ")
            if (t.isNotEmpty() && ignore.any { t.contains(it) }) return true
            // 同一个搜索栏里的兄弟/子节点带提示词（消息页那颗 `#iv_search` 自己没文字，
            // 但同一条 `#cl_search` 里的 EditText 写着「搜索联系人、公司、聊天记录」）。
            if (collect(cur, maxDepth = 3) { n ->
                val s = listOf(
                    n.text?.toString().orEmpty(),
                    n.hintText?.toString().orEmpty(),
                    n.contentDescription?.toString().orEmpty(),
                ).joinToString(" ")
                s.isNotEmpty() && ignore.any { s.contains(it) }
            }.isNotEmpty()) return true
            cur = cur.parent
            depth++
        }
        return false
    }

    /**
     * 搜索输入页里的那个 EditText。
     *
     * 配置了 `searchInput` 就用配置；没配（目前 BOSS 搜索输入页还没 dump）走通用判据：
     * 可见、可编辑 / EditText，**不是**聊天输入框（`profile.input`），**不是**消息页搜索框。
     * 搜索框在顶栏，多个候选时取最上面那个。
     */
    fun searchInputNode(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.searchInput.isNotEmpty()) {
            val hit = firstEditable(root, profile.searchInput)
            if (hit != null && hit.isVisibleToUser) return hit
        }
        val edits = collect(root, maxDepth = 32) { n ->
            if (!n.isVisibleToUser) return@collect false
            val cls = n.className?.toString().orEmpty()
            if (!n.isEditable && !cls.endsWith("EditText")) return@collect false
            if (profile.input.any { it.matches(n) }) return@collect false
            // 结果页顶栏那个「当前关键词」框（searchHint）也是 EditText，但它不是输入框：
            // 把它当输入框会在结果页上走「填词→提交」分支（2026-12-16 真机反复点搜索）。
            if (profile.searchHint.any { it.matches(n) }) return@collect false
            !looksLikeContactSearch(n, profile)
        }
        return edits.minByOrNull { r(it).top }
    }

    /** 把关键词写进搜索框：清空 → `ACTION_SET_TEXT` → 回读校验（返回 true 才算写进去）。 */
    fun fillSearchInput(root: AccessibilityNodeInfo, profile: PlatformProfile, text: String): Boolean {
        val input = searchInputNode(root, profile) ?: return false
        val want = text.trim()
        if (want.isEmpty()) return false
        input.performAction(
            AccessibilityNodeInfo.ACTION_SET_TEXT,
            Bundle().apply {
                putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, "")
            },
        )
        val ok = input.performAction(
            AccessibilityNodeInfo.ACTION_SET_TEXT,
            Bundle().apply {
                putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, want)
            },
        )
        if (!ok) return false
        return input.text?.toString()?.trim() == want
    }

    /**
     * 搜索输入页的「搜索」提交按钮。
     *
     * 配置了 `searchSubmit` 用配置；否则按**整句等于「搜索」**、位于屏幕上半部的可见节点找。
     * 不用包含匹配：提示语「搜索职位/公司」和气泡里的话都可能含这两个字。
     */
    fun searchSubmitNode(root: AccessibilityNodeInfo, profile: PlatformProfile): AccessibilityNodeInfo? {
        if (profile.searchSubmit.isNotEmpty()) {
            val hit = collect(root) { n ->
                n.isVisibleToUser && profile.searchSubmit.any { it.matches(n) }
            }.firstOrNull()
            if (hit != null) return clickableAnchor(hit)
        }
        val screen = r(root)
        val topLimit = screen.top + screen.height() / 3
        val hit = collect(root) { n ->
            n.isVisibleToUser && n.text?.toString()?.trim() == "搜索" && r(n).top <= topLimit
        }.minByOrNull { r(it).top } ?: return null
        return clickableAnchor(hit)
    }

    /** 职位结果列表向上滚一屏；列表自己不响应滚动动作时返回 false（调用方改手势滑）。 */
    fun scrollJobList(list: AccessibilityNodeInfo): Boolean {
        if (list.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD)) return true
        val p = list.parent
        return p != null && p.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD)
    }
}
