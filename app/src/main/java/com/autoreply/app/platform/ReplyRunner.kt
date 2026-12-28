package com.autoreply.app.platform

import android.graphics.Rect
import android.os.Handler
import android.os.Looper
import com.autoreply.app.capture.CaptureService
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.Feature
import com.autoreply.app.core.guard.DraftQueue
import com.autoreply.app.core.guard.GreetedStore
import com.autoreply.app.core.guard.ReplyDedup
import com.autoreply.app.core.guard.ReplyFlow
import com.autoreply.app.core.guard.SentenceSplitter
import com.autoreply.app.core.guard.SentTracker
import com.autoreply.app.core.llm.ConversationMemory
import com.autoreply.app.core.llm.Turn
import com.autoreply.app.core.log.ChatLogStore
import com.autoreply.app.core.memory.SessionStore
import com.autoreply.app.notify.NotifyContext
import com.autoreply.app.platform.surface.ProfileFingerprint
import com.autoreply.app.platform.surface.ProfileFingerprintStore
import com.autoreply.app.platform.surface.TreeSurface
import com.autoreply.app.platform.surface.UiSurface

/**
 * 一次完整的「读 → 判定 → 填」。
 *
 * 抽出来是因为它有两个调用方：主界面的按钮、无障碍服务的通知触发。
 * 两边各写一遍的话，判定链、去重、填字降级很容易出现细微差异 ——
 * 那种差异最难查，因为它只在某一条路径上出现。
 *
 * **线程约定写死在这里**：主线程读节点、后台调模型、再回主线程填字。
 * `AccessibilityNodeInfo` 不是线程安全的，网络请求又不能在主线程，
 * 所以只能来回切；调用方不用操心这件事。
 */
class ReplyRunner(
    private val service: CaptureService,
    private val config: AppConfig,
) {

    /**
     * @param note 给人看的一句话结论（会被首页/日志引用）
     * @param draft 生成的草稿（没生成时为空）
     */
    data class Result(
        val trace: List<String>,
        val draft: String,
        val note: String,
        val filled: Boolean,
        val copied: Boolean,
        /** 填不进去的原因是"默认输入法不是简输入" —— 连点遇到它会直接停下，不空等。 */
        val needsIme: Boolean = false,
        /**
         * 草稿**已经交给输入法、等着输入框拿到焦点才上屏**。
         *
         * 这不是"没写进去"。同城夜聊这类平台输入框不在无障碍树里，走输入法通道，
         * 而 `commit` 时常因为焦点还没建立而挂起（TextWriter 第三条通道会替用户
         * 点一下输入框，草稿随即写入）。演示如果不认这个状态，就会把"马上要写的
         * 草稿"当成"这条不用回"直接往下走 —— 点下一个未读、切走会话。
         * 真机 2026-12-05 用户看到的就是：**草稿填进去了，但没发，还直接退出了会话**。
         */
        val pending: Boolean = false,
        /**
         * **实际填进输入框**的那一段（分条时是 parts.first()，不是整段原文）。
         *
         * [draft] 是整段（面板/聊天记录要给人看全文），但"输入框里现在有哪几个字"
         * 是另一件事：平台把框清空时回调带的是**这一段**，演示拿整段去比会判成
         * 「不是当前这条」→ 不重放 → 第一段丢掉，只发出后半句（2026-12-07 实测）。
         */
        val filledText: String = "",
    )

    private val mainHandler = Handler(Looper.getMainLooper())

    private val readDelay = ReadDelay { ms, action -> mainHandler.postDelayed({ action() }, ms) }
    private var collapsedIme: com.autoreply.app.ime.AutoReplyImeService? = null
    private var completed = false
    private var readEpoch = 0L

    companion object {
        // Give the IME one window resize before reading the platform list again.
        private const val READ_AFTER_COLLAPSE_MS = 450L
    }

    /**
     * @param notifyText 通知里带的消息内容。**只在节点树读不到消息时才用** ——
     *   他趣那种整棵树被 `importantForAccessibility=no` 摘掉的平台，
     *   树里一个节点都没有，但通知里有「谁说了什么」，够生成一句回复。
     * @param notifyPeer 通知标题，通常是对方昵称。读不到聊天页的平台靠它区分会话 ——
     *   不然十个人都说「你好」，去重会把后面九个全锁死。
     */
    /**
     * @param manual true 表示这是用户主动发起的（点了连点/生成按钮），
     *   此时精力和长冷却都该让路 —— 它们是拟人机制，不是风险护栏。
     *   连点模式必须传 true：用户点一次要处理好几个会话，
     *   按"每会话扣一次精力"算，第三个开始就全被拦了。
     */
    fun runOnce(
        notifyText: String? = null,
        manual: Boolean = false,
        notifyPeer: String? = null,
        /** 破冰：用户显式要求"对方没回也主动说一句"。自动触发永远传 false。 */
        reengage: Boolean = false,
        /** 复制即触发合并后的多条对方原话（按复制顺序）。 */
        clipLines: List<String> = emptyList(),
        /**
         * 多发开场白续发第几条（0 基）。-1 = 正常流程。
         *
         * 只有 [CaptureService] 在"上次那条已发出、对方还没回、离开够久"时才会传非负值，
         * 而且这个判断本身就在 [com.autoreply.app.core.guard.GreetingProgress] 里。
         */
        greetingPart: Int = -1,
        /**
         * 主动打招呼：只生成**一句**开场白填进输入框，发送仍由人点。
         *
         * 给读不到聊天记录的平台（他趣/觅友）用 —— 这条路上不读消息、不等上下文、
         * 不走去重/模型，也不排队多发；唯一的内容来源是开场白库/内置钩子库，
         * 并且先用 [GreetedStore] 判一下这个人最近是不是已经招呼过。
         */
        greetOnly: Boolean = false,
        onDone: ((Result) -> Unit)? = null,
    ) {
        val start = {
            readEpoch = service.replyReadEpoch
            readDelay.start({ result ->
                if (result.isFailure) finish(emptyList(), "", "读取会话失败", false, false, onDone)
            }) { runOnMain(notifyText, manual, notifyPeer, reengage, clipLines, greetingPart, greetOnly, onDone) }
        }
        if (Looper.myLooper() == Looper.getMainLooper()) start() else mainHandler.post { start() }
    }

    private suspend fun runOnMain(
        notifyText: String?, manual: Boolean, notifyPeer: String?, reengage: Boolean,
        clipLines: List<String>, greetingPart: Int, greetOnly: Boolean, onDone: ((Result) -> Unit)?,
    ) {
        if (!service.isReplyReadCurrent(readEpoch)) {
            finish(emptyList(), "", "读取已取消", false, false, onDone)
            return
        }
        // var 且直接做成非空类型：后面会重赋 root（换同包名其他窗口、上滑重读），
        // 若先接可空再 if (root == null) return，重赋后 Kotlin 会丢掉 smart cast 报类型不匹配。
        var root = service.targetRoot() ?: run {
            finish(emptyList(), "", "目标界面不在前台", false, false, onDone)
            return
        }
        val pkg = root.packageName?.toString().orEmpty()
        val profile = Profiles.forPackage(pkg)
        if (profile == null) {
            finish(emptyList(), "", "「$pkg」没有界面配置", false, false, onDone)
            return
        }

        // 读屏入口（方案稿 4.1）：所有「读消息」走这一层，不再直接 call NodeQuery.readMessages。
        // 现在是 TreeSurface（委托 NodeQuery，行为与改前一致）；以后要接通知/视觉源，
        // 就是换一个 UiSurface 实现体，上层零改动。
        val surface: UiSurface = TreeSurface(profile)

        // 方案稿 4.3 / 审稿 P1 #3：版本指纹 + 安全模式。
        // 读消息、生成草稿都照常；只有「写」（填框/点发送/兜底按钮/剪贴板）要过这道闸。
        // 保留起始判定，交付时再次检查版本和授权。
        val modeVerdict: ProfileFingerprint.Verdict =
            ProfileFingerprintStore.verdictFor(service, profile)

        // 读侧降级：全局剪贴板模式、平台标了 readFallback（他趣），或整条走剪贴板。
        // 抓不到页面时，用户复制的对方原话就是上下文。
        //
        // 2026-11-25 把「读」和「写」拆开了：他趣的树被加固摘光，读只能靠通知/复制，
        // 但它的输入框能用输入法 commitText 写 —— 一个开关管两头，会把能自动填的
        // 平台一起退成手动粘贴。
        val readFallback = config.clipboardOnly || profile.readFallback || profile.clipboardPreferred

        // 昵称：能读树的平台只信当前界面的 peerName（爱聊 3.0℃ 顶栏换成双方头像、读不到昵称时
        // 宁可留空，也绝不借用另一会话来通知时的 notifyPeer，避免把 A 的上下文串给 B）；
        // 树被摘（他趣）或读侧降级时，才回退到通知标题。
        var peer = NodeQuery.peerName(root, profile).let { p ->
            if (p.isNotEmpty() || (!readFallback && profile.message.isNotEmpty())) p
            else notifyPeer.orEmpty().trim()
        }

        // 打招呼走单独一条短路：不读消息、不用上下文，只需要平台和昵称。
        // 放在这里而不是塞进主流程的某个分支：主流程从头到尾都在围绕
        // 「读到什么消息、要不要回、去重指纹」转，而这两样在打招呼里都不存在。
        if (greetOnly) {
            runGreetOnly(pkg, profile, peer, onDone, modeVerdict)
            return
        }

        var messages: List<ChatMessage> = surface.messages(root).value ?: emptyList()
        // **只读到一两条时，先把输入法面板收起来再读一次。**
        //
        // 2026-12-13 新问题：生成了一条要换，面板上写着「上下文 1 条」，
        // 换出来的是破冰话，之后「换一句」「生成下一条」「破冰」三个入口
        // 全都一样 —— 看起来像这三个功能一起坏了，其实是**只读到一条**。
        //
        // 原因不在选择器：输入法面板展开态占掉半屏（人设行 + 常用短语 +
        // 草稿预览 + 多排按钮），Android 把聊天页 resize 之后，消息区
        // 常常只剩一两条还能渲染。同城那套平台的消息列表还做过回收，
        // 视口一小，读到的一两条就是"回收后仅剩的"。
        //
        // **只在读到的少得可疑时才收**：正常会话一读就是 8~12 条，
        // 为它白等 450ms 是纯亏；而少于等于一条时，多花这 450ms 换回
        // 一整屏上下文，是这一轮最划算的一笔。
        // 收起来之后**立刻还原**（收口在 [finish]，所有出口都经过它）。
        val treePeer = NodeQuery.peerName(root, profile)
        val readWindow = root.windowId
        val initialMessages = messages
        suspend fun freshAfter(ms: Long) = readDelay.after(ms) {
            service.resumeReplyRoot(readEpoch, readWindow, profile, treePeer, initialMessages)
        }
        fun cancelRead() = finish(emptyList(), "", "会话已切换或任务已停止，本次读取取消", false, false, onDone)
        if (messages.size <= 1) {
            val ime = com.autoreply.app.ime.AutoReplyImeService.instance
            if (ime != null && ime.collapseForRead()) {
                collapsedIme = ime
                root = freshAfter(READ_AFTER_COLLAPSE_MS) ?: return cancelRead()
                // **重新滚到底再读**：面板一收，窗口高度变了，平台的列表
                // 会重新布局 —— 有的会停在原来的锚点上（读到的是中间那几条），
                // 有的会滚到顶。默认的 scrollToBottom=true 把"最新一屏"拿回来，
                // 这正是这段代码要的东西（要的是"最近说了什么"，不是"最早说了什么"）。
                val again = surface.messages(root).value ?: emptyList()
                if (again.size > messages.size) {
                    service.logAuto(
                        "面板展开时只读到 ${messages.size} 条，收起来重读到 ${again.size} 条" +
                            "（对方 ${again.count { it.fromOther }} 条）"
                    )
                } else {
                    service.logAuto("面板收起来还是只读到 ${again.size} 条：这个会话本来就没几条")
                    // 收起来也没变多 → 不是面板压的。把现场写下来：
                    // 是"列表项被回收"、"选择器过时"还是"真的只有一条"，处置完全不同。
                    service.logAuto("读消息现场：${NodeQuery.readScene(root, profile, again)}")
                }
                messages = again
            }
        }
        // 如果 targetRoot 读空，先检查同包名的其他窗口（平台浮层/挂件常把焦点窗口抢走）
        if (messages.isEmpty()) {
            for (cand in service.allTargetRoots()) {
                if (cand.packageName?.toString() != pkg) continue
                val alt = surface.messages(cand, scrollToBottom = false).value ?: emptyList()
                if (alt.isNotEmpty()) {
                    root = cand
                    messages = alt
                    break
                }
            }
        }
        // 读空先补救，别急着下结论。
        //
        // 三种真机高发场景：
        //   ① 底部全被平台系统卡占满（同城夜聊上午聊完，下午平台往底部塞家族卡 + 推荐提示 +
        //      「来自缘分小助手」；爱聊新人会话塞「对方新人给你发消息固定5金币/条…」引导卡）→
        //      自动向上滑 1~2 页把压在上面的真实消息拉回视口，再以 scrollToBottom=false 重读。
        //   ② IME 面板刚弹出来时列表节点瞬时缺失 → 等 400ms 换新根节点重读。
        //   ③ 会话本来就没消息 → 上滑接口返回 false，立即跳出，不额外花时间。
        //
        // **上滑的触发条件只能是"读空"，不能是"命中的节点全被排掉了"**（2026-12-03 爱聊）：
        // 平台那张引导卡根本不是气泡节点（id 对不上任何一个消息选择器），命中数是 0，
        // 老条件一次都不会滑 —— 真实消息就在上面一屏，用户看到的却是「没读到消息」。
        // 只有一张「来自缘分小助手」的招呼卡时也要先上滑看看。
        //
        // 那条现在能读出来（不再算读空），可它**不是这段对话的内容**：
        // 同城夜聊的底部常被家族卡 + 代发招呼占满，真实消息在上面一屏。
        // 只认招呼卡就收工，等于拿一句「你好」去回一段已经聊了半小时的对话。
        //
        // 2026-12-12 去掉了 `&& manual`：**自动回复这条路也必须救**。
        // 原来只有"用户点了生成"才上滑，自动触发时读空就直接报「没读到消息」——
        // 而爱聊新人会话里平台灰框（#system_info）恰恰是在**收到通知那一刻**插进来的，
        // 自动流程每次撞上都是"本来就在上面一屏，程序却说不认识"。
        // 上滑本身没有副作用（只读，不点不填），代价是 2 次 250ms 的等待。
        val onlyAssistantGreeting = messages.isNotEmpty() && messages.all { it.fromAssistant }
        // **要问的问题不是「读到消息没有」，而是「读到可以说的话没有」。**
        //
        // 2026-12-12 复发的那一版是这么走的：视口里我方 2 条气泡 + 灰框 2 条，
        // `messages` 非空、也不全是招呼 → 老条件一次都不翻页 → 往下走到
        // 「对方还没回」→ 自动流程把这个会话当已处理、切下一个。
        // 用户看到的就是「有灰框就读不到上下文，回都不回」。
        //
        // 「没有对方的话」有两种，处置相反，必须分开：
        //   · 对方确实没回 —— 翻了也白翻（一次 250ms，最多 5 页，不是免费）；
        //   · 对方的话被顶出视口 —— 必须翻。证据有两条，任一条成立就算：
        //       a) 顶栏写着还有 N 条未读（爱聊的 `#newMeaasgeCount`）——
        //          平台自己承认"这屏还有东西你没看到"，最硬；
        //       b) 视口里有系统灰框 —— 它占一条消息的高度，正是把话顶出去的那个东西。
        val notices = NodeQuery.noticeCount(root, profile)
        val unreadInChat = NodeQuery.unreadLeft(root, profile)
        val hasPeerWord = messages.any { it.fromOther && !it.fromAssistant }
        val covered = !hasPeerWord && ((unreadInChat ?: 0) > 0 || notices > 0)
        if (messages.isEmpty() || onlyAssistantGreeting || covered) {
            val onlyExcluded = NodeQuery.hasOnlyExcludedMessages(root, profile)
            val before = messages.size
            var refreshedRoot = root
            val found = NodeQuery.searchPeerWord(root, profile, messages) {
                freshAfter(250L)?.also { refreshedRoot = it }
            } ?: return cancelRead()
            // 翻页把屏幕往上挪了，后面填字、发送基线、防串会话校验都要用新的根节点。
            root = refreshedRoot
            messages = found.messages
            if (found.hasPeerWord) {
                val why = when {
                    onlyExcluded -> "底部全是系统提示"
                    onlyAssistantGreeting -> "只看到平台代发招呼"
                    notices > 0 -> "视口里有 $notices 条系统灰框（占 ${NodeQuery.noticeHeight(root, profile)}px）"
                    (unreadInChat ?: 0) > 0 -> "顶栏还写着 $unreadInChat 条未读"
                    else -> "视口里只有平台卡"
                }
                service.logAuto(
                    "$why，已自动上滑 ${found.pages} 页读到 ${messages.size} 条消息" +
                        "（对方 ${messages.count { it.fromOther }} 条）"
                )
            } else {
                if (messages.isNotEmpty() && before != messages.size) {
                    service.logAuto("上滑 ${found.pages} 页后读数变了（$before → ${messages.size} 条），但仍没有对方的话")
                }
                // 一页都没翻成 / 翻完仍没有对方的话 → 把现场写下来。
                // 这一年最难查的就是这一种：面板只剩「读不到上下文」，
                // 而「选择器过时」「被灰框顶走」「对方真没回」的处置完全不同。
                service.logAuto(
                    "读消息现场：${NodeQuery.readScene(root, profile, messages)}" +
                        "｜上滑 ${found.pages} 页${if (found.hitTop) "（滑不动/到顶）" else ""}"
                )
            }
            if (messages.isEmpty()) {
                root = freshAfter(400L) ?: return cancelRead()
                messages = surface.messages(root, scrollToBottom = false).value ?: emptyList()
                if (messages.isNotEmpty()) {
                    service.logAuto("第一次没读到，重读成功（${messages.size} 条）")
                }
            }
        }
        // 同一件事的第二处（判据同一份，见 CaptureService.batchStep 的同段注释）：
        // 「末条是我方」只有到底了才算数。手动点「生成 / 生成下一条」走的是这里，
        // 演示走的是 CaptureService —— 两边少一处，症状就是「点生成能回、演示照样跳」。
        if (messages.isNotEmpty() && !messages.last().fromOther) {
            val tail = NodeQuery.readBottomTail(root, profile) { service.targetRoot() }
            if (tail.any { it.fromOther }) {
                root = service.targetRoot() ?: root
                messages = tail
                service.logAuto(
                    "末条是我方 → 滚到底又看到 ${tail.count { it.fromOther }} 条对方的话" +
                        "（含平台代发招呼）"
                )
            }
        }
        // 上下文来源计数（重读之后再记，否则算的是第一次那份）
        val fromTree = messages.size
        var fromNotify = 0
        var fromClip = 0
        // 通知兜底仅用于「读不到树」的平台（他趣）或全局读侧降级模式。
        // 能读树的平台（心遇 / 爱聊 / 同城夜聊）树读空说明页面还在加载或全是系统卡，
        // 绝不能去拿通知栏里**别的会话**的缓存消息凑上下文（2026-12-01 爱聊跨会话串话）。
        if (messages.isEmpty() && (readFallback || profile.message.isEmpty())) {
            // 通知兜底。他趣这类平台唯一还能看到"对方说了什么"的就是通知栏：
            // 攒的是同一会话最近几条（30 分钟内），有就整段给；
            // 只回最后一条的话，模型看到的是半句话。
            //
            // 注意**不再要求 notifyText 非空**：手动点「生成下一条」时一样该用它 ——
            // 通知是系统投的，不依赖这次点击是怎么触发的。
            val ctxPeer = notifyPeer.orEmpty().ifEmpty { peer }
                .ifEmpty { NotifyContext.lastPeer(pkg, System.currentTimeMillis()) }
            // 回写：界面读不到昵称时，通知标题就是"这一屏是谁"。
            // 不回写的话，下面记忆/去重/会话键都在用空串 —— A 说过的话会接给 B。
            if (peer.isBlank() && ctxPeer.isNotBlank()) peer = ctxPeer
            val lines = NotifyContext.recent(pkg, ctxPeer, System.currentTimeMillis())
                .ifEmpty {
                    if (notifyText.isNullOrBlank()) emptyList() else listOf(notifyText.trim())
                }
                .map { NodeQuery.normalizeMessageText(it) }
                .filter { line ->
                    NodeQuery.isRealMessage(line) && profile.exclude.none { line.contains(it) }
                }
            if (lines.isNotEmpty()) {
                messages = lines.map { ChatMessage(it, fromOther = true, rect = Rect()) }
                fromNotify = lines.size
                if (lines.size > 1) {
                    service.logAuto("上下文来自通知攒的 ${lines.size} 条")
                }
            }
        }
        // 第三层兜底：节点树和通知都没有时，用「用户事先复制到剪贴板的对方原话」。
        // 这是剪贴板模式真正的价值 —— 连页面完全抓不到的平台也能用：
        // 长按对方消息复制 → 点生成 → 回复填进输入框或进剪贴板 → 自己点发送。
        val pendingClips = if (readFallback) service.drainPendingClipBurst(pkg) else emptyList()
        val explicitNewPeer = clipLines.isNotEmpty() || pendingClips.isNotEmpty() || !notifyText.isNullOrBlank()
        if (readFallback) {
            val batchClips = (clipLines + pendingClips)
                .map { NodeQuery.normalizeMessageText(it) }
                .filter { it.isNotBlank() }
                .distinct()
            if (batchClips.isNotEmpty()) {
                for (clip in batchClips) {
                    if (messages.none { it.text == clip }) {
                        messages = messages + ChatMessage(clip, fromOther = true, rect = Rect())
                        fromClip++
                    }
                }
                if (fromClip > 0) {
                    service.logAuto("上下文补了剪贴板 ${fromClip} 条：${batchClips.last().take(16)}")
                }
            } else {
                ClipboardPeerText.read(service, config)?.let { rawClip ->
                    val clip = NodeQuery.normalizeMessageText(rawClip)
                    // 用户复制的一般是"对方刚说的那句"，放在最末当最新一条；
                    // 和树/通知里的重复就不重复加
                    if (clip.isNotBlank() && messages.none { it.text == clip }) {
                        messages = messages + ChatMessage(clip, fromOther = true, rect = Rect())
                        fromClip = 1
                        service.logAuto("上下文补了剪贴板：${clip.take(16)}")
                    }
                }
            }
        }
        // 读降级平台（他趣/觅友）破冰兜底：如果剪贴板已被清空但内存里还记着刚聊过的双边记录，
        // 允许直接拿记忆里的上下文破冰，不必再逼用户重新复制。
        val useFallbackMemory = readFallback && fromTree == 0
        val fallbackKey = if (useFallbackMemory) ConversationMemory.fallbackKeyOf(pkg, peer) else ""
        if (messages.isEmpty() && useFallbackMemory && reengage) {
            val cachedFallback = ConversationMemory.appendFallback(
                fallbackKey,
                emptyList(),
                now = System.currentTimeMillis(),
                reengage = true,
                unnamed = peer.isBlank(),
            )
            if (cachedFallback.isNotEmpty()) {
                messages = cachedFallback.map {
                    ChatMessage(it.text, fromOther = it.fromOther, rect = Rect(), fromAssistant = it.fromAssistant)
                }
                service.logAuto("破冰复用读降级记忆 ${messages.size} 条")
            }
        }
        // 读不到树的平台上，"模型到底看到了几句话"是用户唯一能判断草稿靠不靠谱的依据。
        // 正常平台读树就够了，不打印这行（避免日志噪音）。
        if (messages.isNotEmpty() && (fromNotify > 0 || fromClip > 0)) {
            service.logAuto("上下文：树 $fromTree 条 / 通知 $fromNotify 条 / 剪贴板 $fromClip 条")
        }
        if (messages.isEmpty()) {
            if (readFallback) {
                // 剪贴板模式下三种上下文都没拿到，给一条明确的行动指令，
                // 而不是让人对着"没读到消息"猜哪里坏了。
                finish(
                    emptyList(), "",
                    "没拿到对方的话：先在聊天页长按对方消息复制，再点生成",
                    false, false, onDone,
                )
                return
            }
            if (profile.message.isEmpty()) {
                // 他趣这类：App 把整棵树摘掉了，读消息在设计上就不可能。
                // 说清楚"这不是坏了"，比留一句"没读到"有用得多 ——
                // 否则用户看着屏幕上明明有「你好」，只会以为程序瞎了。
                finish(
                    emptyList(), "",
                    "这个平台读不到聊天记录 —— 只能等对方发消息时由通知触发",
                    false, false, onDone,
                )
                return
            }
            // 界面明明有消息、程序说没有：这是最难自己查的失败。
            // **诊断一定要先写进日志**（含命中/排除/坐标各几条），
            // 否则只剩一句"还在加载"，下次又只能靠猜。
            val diag = NodeQuery.emptyDiagnosis(root, profile)
            service.logAuto("读不到消息 · $diag")
            val loading = NodeQuery.loadingHint(root)
            if (loading != null) {
                // 还在加载 → 这次不算"读不到消息"，1.5 秒后让界面事件再触发一轮。
                service.postponeAuto(1_500)
                finish(emptyList(), "", "$loading，稍等再试", false, false, onDone)
                return
            }
            // 上滑两页都没救回来，说明平台卡是盖在列表**上面**（不是列表里的一项），
            // 滑不动。这时唯一有效的是人手滑一下 —— 所以要把"为什么读不到"说人话，
            // 而不是让用户对着「没读到消息」猜自己哪里点错了。
            val cover = NodeQuery.noticeCoverHint(root, profile)
            if (cover != null) {
                finish(
                    emptyList(), "",
                    "视口被平台提示卡挡住了（$cover），手动往上滑一屏再点一次",
                    false, false, onDone,
                )
                return
            }
            finish(emptyList(), "", "没读到消息 —— 首页日志里有诊断", false, false, onDone)
            return
        }

        // 保留当前屏幕上真正可见的这批消息，供异步写回防串会话校验与发送基线使用；
        // 若破冰上滑补回历史，屏幕停在上滑后的位置，visibleMessages 会同步更新。
        var visibleMessages = messages
        var lastOther = messages.lastOrNull { it.fromOther }
        if (lastOther == null && reengage && !readFallback && profile.message.isNotEmpty()) {
            // 跨天沉默常见场景：视口内只剩我方前两天发出的气泡（和平台提示卡），
            // 第一天对方发的消息已滚出视口上方。先尝试上滑 1 页拉回对方上下文；
            // 拉不到也不阻断，后面仍允许纯靠我方历史 + SessionStore 记忆破冰。
            if (NodeQuery.scrollUpOnce(root, profile)) {
                root = freshAfter(250L) ?: return cancelRead()
                val scrolled = surface.messages(root, scrollToBottom = false).value ?: emptyList()
                if (scrolled.isNotEmpty()) {
                    visibleMessages = scrolled
                    messages = mergeOverlapping(scrolled, messages)
                    lastOther = messages.lastOrNull { it.fromOther }
                    val recovered = scrolled.count { it.fromOther }
                    if (recovered > 0) {
                        service.logAuto("破冰时视口全是我方消息，已自动上滑 1 页拉回 $recovered 条对方消息")
                    }
                }
            }
        }
        if (lastOther == null && !reengage) {
            // 走到这里说明「读到了消息，但没有对方的话」。两种含义，处置相反：
            //   · 真没回 —— 想主动说话只能让用户自己点「破冰」；
            //   · 被平台占位顶走了 —— 顶栏还写着 N 条未读 / 视口里有灰框，
            //     说明这屏确实有没看到的东西，往上滑一屏就有。
            // 原来一律说「对方还没回」：用户看着屏幕上对方的未读，
            // 只能认为程序瞎了（2026-12-12 爱聊灰框那台）。
            val stillUnread = NodeQuery.unreadLeft(root, profile) ?: 0
            val cover = NodeQuery.noticeCoverHint(root, profile)
            val note = when {
                stillUnread > 0 ->
                    "顶栏还写着 $stillUnread 条未读，但这一屏读不到对方的话" +
                        "（灰框/平台卡把消息顶上去了）—— 往上滑一屏再点一次"
                cover != null -> "这一屏被平台提示卡挡着（$cover），往上滑一屏再点一次"
                else -> "对方还没回，想主动换话题请点「破冰」"
            }
            finish(emptyList(), "", note, false, false, onDone)
            return
        }

        // 聊天记录（默认关）：记「读到的对话」，位置在去重之前 ——
        // 这条消息就算 30 分钟内处理过、不再生成，它确实是对方说过的话。
        if (config.chatLogEnabled) {
            ChatLogStore.record(
                service,
                platformLabel(profile),
                peer,
                messages.map { ChatLogStore.Entry(it.text, it.fromOther) },
            )
        }

        val now = System.currentTimeMillis()
        val dedup = ReplyDedup(service)
        // 指纹带昵称：交友平台大量新会话第一句都是「你好」，
        // 只按文本去重会把第二个会话直接锁死。
        // peer 在上面就取好了（界面 → 通知标题），这里不再重复读树。

        // **去重只拦自动触发，手动点击一律放行。**
        //
        // 去重存在的理由是"填草稿会改变界面，而界面变化又会触发一次自动回复"——
        // 不拦就是自己喂自己，一条消息能刷出四五份草稿。
        // 但人明确点了一下（输入法面板的「生成下一条 / 换一句」、App 里的按钮），
        // 那一下的语义就是"我现在就要它再出一句"，跟"界面恰好变了"是两件事。
        //
        // 踩过的坑：这里原来不分手动自动，于是**卡住时唯一能自救的按钮也是死的**——
        // 面板上直接显示「这条已经处理过（30 分钟内不重复）」，
        // 而这个会话你其实什么都没发出去。手动重来会多花一次 token，
        // 那是用户自己选的，比"点了没反应"便宜得多。
        // 我最近说过的那一条：去重指纹要带上它（见 ReplyDedup 的注释）。
        // 破冰且视口全是我方消息时没有对方锚点，回退用我方最后一条文本。
        val anchorText = lastOther?.text ?: messages.lastOrNull()?.text.orEmpty()
        val lastSelfText = messages.lastOrNull { !it.fromOther }?.text.orEmpty()
        val repeated = dedup.isDuplicate(peer, anchorText, now, selfText = lastSelfText)
        // 刚发过（30 秒内）又对同一条旧消息下手 —— 这就是"点得快"那一下：
        // 我方气泡可能还没渲染出来，读到的"最后一条"仍是对方那句旧的，
        // 再生成就是在回复自己刚说完的话。
        // 手动例外只给"真的卡住了想重来"的场合，不给"刚发完又点了一下"。
        // 同会话才算"刚发过"：否则刚给 A 发完，30 秒内切到 B 手动生成会被误拦。
        val sentTracker = SentTracker(service)
        val samePeer = sentTracker.lastConfirmedPeer.isEmpty() ||
            peer.isEmpty() ||
            sentTracker.lastConfirmedPeer == peer
        val justSent = samePeer && sentTracker.lastConfirmedAt.let { it > 0 && now - it < 30_000L }
        // 破冰不走 30 分钟去重（本来就是要对同一条沉默再开口），
        // 但**保留** justSent：刚发完 30 秒内点破冰仍然拦，避免手滑连发两条。
        val blockedByJustSent = justSent && (repeated || reengage)
        // 续发开场白必须绕过去重：它的锚点天然就是"对方那句旧招呼 + 我刚发的那条"，
        // 30 分钟窗口会把它判成"已经处理过"。而它根本不经模型、也不会自己连发
        // （间隔由 GreetingProgress.MIN_GAP_MS 卡着）。
        val blockedByDedup = repeated && !manual && !reengage && greetingPart < 0
        if (blockedByJustSent || blockedByDedup) {
            val who = peer.ifEmpty { "这个会话" }
            val why = if (blockedByJustSent) "刚发过一条，等对方回了再生成" else
                "「$who」这条已经处理过（30 分钟内不重复）"
            finish(emptyList(), "", why, false, false, onDone)
            return
        }

        // 屏幕只能看到"当前可见"的那几条，滚上去的就没了 ——
        // 用会话记忆把之前真正读到过的接回来，否则会出现"刚聊过又重问一遍"。
        //
        // 读降级平台（他趣/觅友，树全空）走专用的 [ConversationMemory.appendFallback]：
        // 把通知/复制的对方话和本 App 写入的我方草稿拼成连续双边对话，不再因为树空而每轮失忆。
        // 正常读树平台保持原逻辑：名字为空时不碰记忆（避免串人）。
        val named = peer.isNotBlank()
        val turns = when {
            useFallbackMemory -> {
                val merged = ConversationMemory.appendFallback(
                    fallbackKey,
                    messages.map { Turn(it.text, it.fromOther, it.fromAssistant) },
                    now = now,
                    reengage = reengage,
                    unnamed = !named,
                    explicitNewPeer = explicitNewPeer,
                )
                val selfTurns = merged.count { !it.fromOther }
                if (selfTurns > 0) {
                    service.logAuto("读降级自记账：共 ${merged.size} 轮（含我方 $selfTurns 句）")
                }
                merged
            }
            named -> {
                ConversationMemory.merge(
                    ConversationMemory.keyOf(pkg, peer),
                    messages.map { Turn(it.text, it.fromOther, it.fromAssistant) },
                )
            }
            else -> {
                service.logAuto("读不到昵称：这一轮不用会话记忆（避免串会话）")
                messages.map { Turn(it.text, it.fromOther, it.fromAssistant) }
            }
        }
        // 记忆判定"接不上、换人了"→ 上一个人还没发完的第 2、3 段要一起丢掉，
        // 否则用户一点发送，下一段就填进了新会话里。
        if (!useFallbackMemory && named && ConversationMemory.lastReset) {
            DraftQueue.clear()
            service.logAuto("会话已经换了：清掉上一个人剩下的分段")
        }
        // 面板和日志都要知道"这次模型看到了几句"。草稿不对时这是第一判据：
        // 3 条说明读少了（通知/剪贴板没攒到），11~12 条说明读到了，问题在别处。
        CaptureService.lastContextTurns = turns.size
        // 「我上一句是多久之前说的」只认**确认发出**的时间。
        // 之前用的是"上次生成草稿"的时间，后果是：连着试几次生成（一条都没真发出去），
        // 判定链就以为你刚跟对方说完话，每条都扣 0.25 分、一路掉进「先等等」。
        val lastSent = SentTracker(service).lastConfirmedAt
        val selfAgo = if (lastSent <= 0L) {
            Int.MAX_VALUE
        } else {
            ((now - lastSent) / 1000L).toInt().coerceAtLeast(0)
        }

        // 生成开始前的会话锚点：后台调模型需要 2~6 秒，如果期间用户切到了别的会话
        //（或点了「下一个未读」），回到主线程 deliver 时必须拦截，绝不把 A 的草稿填进 B 的输入框。
        val expectedLastText = visibleMessages.lastOrNull()?.text.orEmpty()
        val expectedLastFromOther = visibleMessages.lastOrNull()?.fromOther ?: true

        Thread {
            // 整段包 try：这里抛任何异常都会让 onDone 永远不回调，
            // 而连点的推进就靠 onDone —— 一次网络抖动就能把整条连点卡死，
            // 界面上还显示"连点剩 5 个"，用户完全不知道卡在哪。
            try {
                // 会话记忆放在这个线程里做：SQLite 读写不该落在主线程上
                // （自动触发那条路是从无障碍回调进来的，本身就在主线程）。
                // 人设身份用来挡一类必然误抽：方向判错时，我方说的
                // 「我在淄博做美容」会被抽成"对方在淄博做美容"。
                val identity = runCatching {
                    com.autoreply.app.core.persona.PersonaLoader.resolve(service, config)
                        .persona.identity
                }.getOrDefault("")
                // 「你们不是第一次聊」必须在 observe 之前读：observe 会把 sessions.last_active
                // 刷新成 now，放在后面读会让 daysLast 恒为 0、永远返回空串。
                val recap = SessionStore.recapLine(service, pkg, peer)
                // 先 observe 再 digest：本轮刚抽到的事实要能马上进提示词和统计，
                // 反过来读的是上一轮的状态，新信息会晚一轮才生效。
                SessionStore.observe(service, pkg, peer, turns, selfIdentity = identity)
                val relationStage = SessionStore.relationStage(service, pkg, peer, turns.size, now)
                val facts = SessionStore.digest(service, pkg, peer)
                service.logAuto(
                    if (facts.isEmpty()) "记忆：这个名字还没有事实"
                    else "记忆：带上 ${facts.size} 条关于对方"
                )
                // 该回访的事（她说"明天面试"这种）。有就强制问一句，不看概率。
                // 插件闸门在**取之前**，不是取之后丢弃：跟进是"下次一定会问"的承诺，
                // 取了不用会让它一直排在队里，反而每次都在日志里占一行。
                val dueFollowup = if (config.feature(Feature.FOLLOWUP)) {
                    SessionStore.dueFollowup(service, pkg, peer)
                } else null
                val goodReplies = SessionStore.goodReplies(service, pkg)
                // 细节回访：30% 概率挑一条（她 6 小时前说的），挑了就一定用
                val detail = if (java.util.Random().nextInt(100) < 30) {
                    SessionStore.takeDetail(service, pkg, peer)
                } else null
                if (dueFollowup != null) {
                    service.logAuto("跟进：${dueFollowup.text.take(18)}")
                }
                // 构造要读 assets/persona.json，属于 IO；每次新建还能让改完人设立即生效
                val flow = ReplyFlow(service, config)
                val outcome = flow.decide(
                    turns,
                    selfSaidAgoSeconds = selfAgo,
                    now = now,
                    // 手动/连点/演练模式 → 拟人机制让路；自动触发 → 照常约束。
                    // 演练模式必须在这里也让路：精力判断在判定链里，不在 PacerGuard，
                    // 只放开护栏是不够的 —— 连发到第 16 条还是会卡在"精力低"。
                    respectEnergy = !(manual || config.drillMode),
                    respectCooldown = !(manual || config.drillMode),
                    // 每小时上限只约束全自动演示与后台自动触发；
                    // 手动点「生成下一条 / 换一句 / 破冰」或半自动连点（!service.demoActive）不拦，
                    // 仍由人决定发不发；平台真报警后的整段熔断在 PacerGuard 里始终生效。
                    respectHourlyCap = (!manual || service.demoActive) && !config.drillMode,
                    // 连点 / 演练也算"人要求现在就做"：第②层的"先等几分钟"同样要让路。
                    // 不让路的话连点一圈全是「想回但先等」，界面上看起来就是卡死。
                    manual = manual || config.drillMode,
                    // 昵称只给开场白的 {昵称} 槽位用。读不到就空着 ——
                    // 带该槽位的那几条会被跳过，不会把花括号发出去
                    peer = peer,
                    // 库里记着的"她是谁"。读不到昵称时是空 —— 不猜、不串。
                    facts = facts,
                    followup = dueFollowup?.text.orEmpty(),
                    goodReplies = goodReplies,
                    reengage = reengage,
                    detail = detail?.text.orEmpty(),
                    recap = recap,
                    greetingPart = greetingPart,
                    relationStage = relationStage,
                    // BOSS 那几项（固定回复库）只在一个平台上成立。
                    // 这里传**真实**的 profile.pkg，不传空 —— 传空会让它们整条让路，
                    // 表现是"在 BOSS 里开着也不生效"。
                    pkg = profile.pkg,
                )
                // 真的生成了才把它标成"问过"：生成失败（被闸门拦、网络错）时
                // 不能白白消耗掉一次回访机会。
                if (outcome is ReplyFlow.Outcome.Fill && dueFollowup != null) {
                    SessionStore.markFollowupAsked(service, dueFollowup.id)
                }
                // 细节回访只在真生成后标记，避免被闸门拦一次就永久消耗
                if (outcome is ReplyFlow.Outcome.Fill && detail != null) {
                    SessionStore.markDetailUsed(service, detail.id)
                }
                val trace = flow.lastTrace
                // 提问判定也进日志：面板上查不到"为什么这句没带问句"时，来这里找原因。
                service.logAuto("提问：${flow.lastAskNote}")
                mainHandler.post {
                    deliver(
                        outcome, trace, profile, peer, anchorText, lastSelfText, now, dedup,
                        // **必须把「我方上一句」传下去。**
                        //
                        // mark 原来传的是 anchorText（对方那句），而判重传的是
                        // lastSelfText（我方最后一条）—— 同一轮的两边算出两个不同的
                        // 指纹，`isDuplicate` 永远不命中。表现就是：草稿被平台清空、
                        // 没发出去，界面一变就**重新生成一条新的**（2026-12-07 真机
                        // 「最后重复生成了一次」）。发送侧的去重就此形同虚设。
                        selfCount = visibleMessages.count { !it.fromOther },
                        // 和 detectNewSent 的 key 同一套算法
                        sessionKey = peer.ifEmpty {
                            visibleMessages.firstOrNull()?.text?.take(12).orEmpty()
                        },
                        expectedLastText = expectedLastText,
                        expectedLastFromOther = expectedLastFromOther,
                        fallbackKey = fallbackKey,
                        onDone = onDone,
                        // 这一条本来在去重窗口里，是用户手动要求再来一次
                        replay = repeated,
                        surface = surface,
                        initialVerdict = modeVerdict,
                    )
                }
            } catch (e: Throwable) {
                mainHandler.post {
                    finish(
                        emptyList(), "",
                        "判定过程出错：${e.message?.take(60) ?: e.javaClass.simpleName}",
                        false, false, onDone,
                    )
                }
            }
        }.start()
    }

    /**
     * 主动打招呼（「打招呼」按钮）：一句开场白 → 填进输入框 → 发送仍由人点。
     *
     * 这条短路刻意比正常回复薄得多：
     *   - 不读消息、不查记忆、不调模型（开场白只来自用户库 / 内置钩子库）；
     *   - 只出一条：不走多发、不排 [DraftQueue] —— 多条连发在风控眼里最像脚本；
     *   - 先用 [GreetedStore] 查「这个人最近是不是已经打过招呼」：
     *     读得到昵称按人记 3 天；读不到（他趣/觅友的常态）只拦 6 秒防手滑；
     *   - 平台风险闸门（[ReplyFlow] 里的 PacerGuard）照常生效：
     *     熔断、本小时上限都会拦，和「生成下一条」同一套。
     */
    private fun runGreetOnly(
        pkg: String,
        profile: PlatformProfile,
        peer: String,
        onDone: ((Result) -> Unit)?,
        verdict: ProfileFingerprint.Verdict,
    ) {
        val now = System.currentTimeMillis()
        // 面板状态行会拼「 · 上下文 N 条」；打招呼没有上下文，别把上一轮的旧值带上去
        CaptureService.lastContextTurns = 0

        GreetedStore.check(service, pkg, peer, now)?.let { hit ->
            val short: String
            val detail: String
            if (hit.knownPeer) {
                val hm = java.text.SimpleDateFormat("MM-dd HH:mm", java.util.Locale.US)
                    .format(java.util.Date(hit.at))
                val hours = GreetedStore.KNOWN_TTL_MS / 3_600_000L
                short = "「$peer」${hours} 小时内已打过招呼"
                detail = "打招呼：跳过 —— 「$peer」$hm 已填过「${hit.text.take(14)}」" +
                    "（同一人 ${hours} 小时内不重复；要再打招呼请等对方先回）"
            } else {
                val secs = ((hit.leftMs + 999L) / 1000L).coerceAtLeast(1L)
                short = "刚打过招呼：${secs} 秒后再点"
                detail = "打招呼：跳过 —— 读不到对方昵称，最近一次打招呼草稿刚填过" +
                    "（${GreetedStore.UNKNOWN_COOLDOWN_MS / 1000} 秒防重复点击；换人稍等几秒即可）"
            }
            service.logAuto(detail)
            finish(emptyList(), "", short, false, false, onDone)
            return
        }

        Thread {
            val flow = ReplyFlow(service, config)
            val outcome = try {
                flow.decide(
                    emptyList(),
                    now = now,
                    respectEnergy = false,
                    respectCooldown = false,
                    respectHourlyCap = false,
                    manual = true,
                    peer = peer,
                    greetOnly = true,
                    pkg = profile.pkg,
                )
            } catch (e: Throwable) {
                val msg = e.message?.take(40) ?: e.javaClass.simpleName
                mainHandler.post {
                    finish(emptyList(), "", "打招呼生成出错：$msg", false, false, onDone)
                }
                return@Thread
            }
            val trace = flow.lastTrace
            mainHandler.post {
                val userDone = onDone
                val fallbackKey = if (profile.readFallback) {
                    ConversationMemory.fallbackKeyOf(pkg, peer)
                } else {
                    ""
                }
                val wrapped: (Result) -> Unit = { r ->
                    val delivered = r.filled || r.pending || r.copied
                    if (delivered) {
                        val text = r.filledText.ifEmpty { r.draft }
                        GreetedStore.record(service, pkg, peer, text, now)
                        val state = when {
                            r.filled -> "已填入输入框（未发送）"
                            r.pending -> "已排队（点一下输入框出现）"
                            else -> "已复制到剪贴板（未发送）"
                        }
                        service.logAuto("打招呼：$state · ${text.take(20)}")
                    }
                    userDone?.invoke(r)
                }
                deliver(
                    outcome = outcome,
                    trace = trace,
                    profile = profile,
                    peer = peer,
                    messageText = "",
                    lastSelfText = "",
                    now = now,
                    dedup = ReplyDedup(service),
                    selfCount = 0,
                    sessionKey = fallbackKey.ifEmpty { pkg },
                    expectedLastText = "",
                    expectedLastFromOther = true,
                    fallbackKey = fallbackKey,
                    onDone = wrapped,
                    replay = false,
                    surface = TreeSurface(profile),
                    initialVerdict = verdict,
                )
            }
        }.start()
    }

    /** 回到主线程之后：该填的填、该复制的复制。 */
    private fun deliver(
        outcome: ReplyFlow.Outcome,
        trace: List<String>,
        profile: PlatformProfile,
        peer: String,
        messageText: String,
        /** 生成前读到的「我方最后一条」。去重指纹必须和判重用同一个定义，见调用处。 */
        lastSelfText: String,
        now: Long,
        dedup: ReplyDedup,
        selfCount: Int,
        /** 会话标识，和 detectNewSent 里算的 key 保持一致（昵称读不到时用会话首条消息） */
        sessionKey: String,
        expectedLastText: String,
        expectedLastFromOther: Boolean,
        fallbackKey: String = "",
        onDone: ((Result) -> Unit)?,
        /** 这条本来在去重窗口里，是用户手动要求重来。状态行前面标一下，别让人以为是新消息。 */
        replay: Boolean = false,
        /** 读屏入口（方案稿 4.1）：默认走无障碍树；调用方传进来的由 [runOnMain] 构造。 */
        surface: UiSurface = TreeSurface(profile),
        /**
         * 版本指纹 + 安全模式（方案稿 4.3 / 审稿 P1 #3）的判定。
         * 必须同时满足开始与交付时均可写。
         */
        initialVerdict: ProfileFingerprint.Verdict,
    ) {
        if (!service.isReplyReadCurrent(readEpoch)) {
            finish(trace, "", "任务已停止，本次草稿已丢弃", false, false, onDone)
            return
        }
        val sink = AccessibilityReplySink(service, profile)
        // 输入法面板的状态行只有 28 个字，所以标记要短 ——
        // 放前面是为了让人一眼看出"这次是重来"，而不是"又来了一条新消息"
        val tag = if (replay) "手动重来 · " else ""
        // 写侧降级：只对**真的写不进输入框**的平台退成剪贴板。
        // 读侧降级（readFallback）不影响这里 —— 他趣读不到树，但输入法通道能填。
        val writeToClipboard = config.clipboardOnly || profile.clipboardPreferred

        val verdict = ProfileFingerprint.forDelivery(
            initialVerdict, ProfileFingerprintStore.verdictFor(service, profile),
        )
        // ---- 安全模式闸（方案稿 4.3 / 审稿 P1 #3）：非 WRITE 时只读不写 ----
        //
        // 读消息、生成草稿都可以；**写**（填框、点发送键、点边缘兜底、写剪贴板）一律拦。
        // 读错了顶多是内容跑偏、还能看；写错了是往界面上点/填，可能点到别的按钮或
        // 把话填进非输入框的 EditText —— 对外有后果，宁可不写。
        //
        // 依旧去重 + 防抖，否则界面每变一次就重新判一次，日志会刷屏。
        // 只有 Fill 才涉及"交付"；Wait/Silent/Error 本来就不写，照常走下面的分支。
        if (!verdict.mode.canWrite() && outcome is ReplyFlow.Outcome.Fill) {
            dedup.mark(peer, messageText, now, selfText = lastSelfText)
            service.noteFill()
            config.recordUsage(outcome.inputTokens, outcome.outputTokens)
            service.logAuto(
                "安全模式（${verdict.mode}）：${verdict.hint} · " +
                    "本次只生成草稿、不填入（配置指纹 ${verdict.config}）",
            )
            finish(
                trace, outcome.text,
                tag + "只读模式：草稿已生成，未填入 —— ${verdict.hint}",
                false, false, onDone,
            )
            if (config.chatLogEnabled) {
                ChatLogStore.draft(
                    service, platformLabel(profile), peer, outcome.text,
                    "只读模式：未交付（${verdict.hint}）",
                )
            }
            return
        }

        // ---- 剪贴板交付：抓不到输入框的平台走这一条 ----
        //
        // 刻意**不断句**：断句队列靠"检测到你点发送 → 自动填下一段"推进，
        // 而剪贴板模式下没有输入框可自动填，队列只会卡住或粘错。
        // 整段一次给全，由人自己决定粘多少、分几次发。
        if (writeToClipboard && outcome is ReplyFlow.Outcome.Fill) {
            DraftQueue.clear()
            val copied = sink.copyToClipboard(outcome.text)
            config.lastClipboardDraft = if (copied) outcome.text else ""
            if (copied && fallbackKey.isNotEmpty()) {
                ConversationMemory.recordFallbackSelf(fallbackKey, outcome.text, now)
            }
            // 去重/防抖照旧：写剪贴板不改界面，但窗口事件仍会来。
            // 不 mark 的话界面每变一次就重生成一遍，剪贴板被覆盖成最后一句，
            // 用户粘到的就不是刚看过的那条（这个坑在自动填入路径上踩过）。
            dedup.mark(peer, messageText, now, selfText = lastSelfText)
            service.noteFill()
            config.recordUsage(outcome.inputTokens, outcome.outputTokens)
            val note = if (copied) {
                // 多发开场白在剪贴板模式下是整段复制的（没有输入框可自动填），
                // 得说清楚"这几行是分开发的"，否则用户会一次全粘成一条。
                val howMany = if (outcome.parts.size > 1) {
                    "（共 ${outcome.parts.size} 条，按行分开发）"
                } else {
                    ""
                }
                "已复制$howMany · 回聊天页长按粘贴，自己点发送"
            } else {
                "剪贴板写不进去（被别的 App 占用？）"
            }
            finish(trace, outcome.text, tag + note, false, copied, onDone)
            if (config.chatLogEnabled) {
                ChatLogStore.draft(
                    service, platformLabel(profile), peer, outcome.text,
                    if (copied) "已复制到剪贴板" else "未交付",
                )
            }
            return
        }

        // 异步防串会话校验：后台调模型期间如果用户切走了 App / 换了聊天对象 / 聊了新消息，
        // 立刻放弃写回输入框，绝不能把上一个会话的草稿填进当前会话。
        if (!writeToClipboard && outcome is ReplyFlow.Outcome.Fill && profile.message.isNotEmpty()) {
            val curRoot = service.targetRoot()
            val curPkg = curRoot?.packageName?.toString().orEmpty()
            if (curRoot == null || curPkg != profile.pkg) {
                finish(trace, outcome.text, "已离开当前聊天页，取消填入草稿", false, false, onDone)
                return
            }
            val curPeer = NodeQuery.peerName(curRoot, profile)
            if (peer.isNotEmpty() && curPeer.isNotEmpty() && curPeer != peer) {
                finish(trace, outcome.text, "已切换到「$curPeer」，取消填入「$peer」的旧草稿", false, false, onDone)
                return
            }
            if (expectedLastText.isNotEmpty()) {
                val curMsgs = surface.messages(curRoot, scrollToBottom = false).value ?: emptyList()
                if (curMsgs.isNotEmpty()) {
                    val curLast = curMsgs.last()
                    val stillSame = curLast.text == expectedLastText &&
                        curLast.fromOther == expectedLastFromOther
                    if (!stillSame) {
                        finish(trace, outcome.text, "聊天内容已变化或已切会话，取消填入旧草稿", false, false, onDone)
                        return
                    }
                }
            }
        }

        when (outcome) {
            is ReplyFlow.Outcome.Fill -> {
                // 断句：一句话拆成 2~3 条发，模仿真人"想到一句发一句"。
                // 只填第一段，剩下的排队 —— 每段都要你单独点一次发送。
                //
                // 三种来源，优先级从高到低：
                //   ① outcome.parts —— 多发开场白：用户自己写的几条整句，绝不能拆
                //   ② single=true   —— 库里的一行也是一整句（拆开会丢问句）
                //   ③ 其余          —— 交给 SentenceSplitter 按标点拆
                val rawParts = when {
                    outcome.parts.isNotEmpty() -> outcome.parts
                    outcome.single -> listOf(outcome.text)
                    else -> SentenceSplitter.split(outcome.text)
                }
                // 分段推进靠「读到我方消息条数变了」确认上一段真的发出去了。
                // 树被摘的平台（他趣）永远读不到 —— 排队只会停在第二段，
                // 用户看到的就是"只回了一句"。
                // 所以这类平台把多段**合成一条**填出去，发的时候人自己决定分不分。
                val canAdvance = profile.message.isNotEmpty()
                val parts = if (!canAdvance && rawParts.size > 1) {
                    // 读不到树的平台（他趣/觅友）没法靠"我方消息条数"推进多段：
                    // 模型回复被断句器切出的几段（outcome.parts 为空）直接无分隔拼回整句，
                    // 不再用 \n —— 那会在输入框里留下一条换行（用户看到的就是"换行了而已"），
                    // 既不是分段输入也不是一句话。输入阶段再交给输入法分段打字（Feature.TYPING_SIM）。
                    // 用户自写的多条开场白（outcome.parts 非空）仍保留换行，方便自己删改后分开送。
                    val sep = if (outcome.parts.isNotEmpty()) "\n" else ""
                    listOf(rawParts.joinToString(sep))
                } else {
                    rawParts
                }
                // 两条通道按顺序试：无障碍 → 输入法 → 复制到剪贴板
                val write = TextWriter.write(service, profile, parts.first())
                if (write.draftProtected) {
                    DraftQueue.clear()
                    finish(trace, "", tag + write.note, false, false, onDone)
                    return
                }
                // 队列记住"这批是开场白的第几条起" —— 自动填下一段时游标要跟着推进，
                // 否则退出 App 再进来会把已经填过的那条再填一遍。
                DraftQueue.reset(
                    parts.drop(1),
                    greetStart = if (outcome.greetingTotal > 0) outcome.greetingIndex + 1 else -1,
                    greetTotal = outcome.greetingTotal,
                )

                // 多发开场白：把「这一套发到第几条」落盘。
                //
                // 不记这一步的话，第 2、3 条只活在 DraftQueue 里 —— 那是内存态，
                // 你退出 App 就没了；而下次进会话时读屏能看到"我已经说过话"，
                // 开场白那条分支根本不会再进。表现就是"设了三条只发一条"。
                //
                // 这里记的是**第 0 条**（首条已填、后面还有 greetingTotal-1 条）。
                // 判据和续发都在 GreetingProgress 里，这里只负责记下起点。
                if (outcome.greetingTotal > 0) {
                    com.autoreply.app.core.guard.GreetingProgress(service)
                        .mark(
                            sessionKey,
                            outcome.greetingTotal,
                            outcome.greetingIndex,
                            parts.first(),
                            now,
                        )
                }

                // 只要没真写进去，就把草稿放剪贴板兜底 ——
                // 包括"排队中"的情况：排队可能因为超时被丢弃，
                // 那时用户手里至少还有一份可以粘。
                // 剪贴板也只放**第一段**。整段塞进去的话，用户粘一次就发完了，
                // 后面几段就再也没机会分开说 —— 而"分两条发"正是要的效果。
                val copied = if (write.written) {
                    false
                } else {
                    sink.copyToClipboard(parts.first())
                }
                // 写剪贴板兜底时必须更新 lastClipboardDraft，否则「复制即触发」会把自家草稿当成对方新消息重触发。
                if (copied) config.lastClipboardDraft = parts.first()
                // 读降级平台（他趣/觅友）我方自记账：只要草稿已交付（写入输入框/挂起待写/已复制），
                // 就记入本会话记忆桶，下一轮模型就能看到自己刚发过什么。
                if (fallbackKey.isNotEmpty() && (write.written || write.pending || copied)) {
                    ConversationMemory.recordFallbackSelf(fallbackKey, outcome.text, now)
                }
                // 只有真进了输入框才算"处理过"：排队和复制都还要用户再动一下手
                //
                // **但「这条草稿等着你发」这件事，三条通道是一样的。**
                // 基线（markBaseline / markPending）原来只在 written 分支写，
                // 走输入法排队或剪贴板时就不写 —— 后果是那条消息发出去之后
                // detectNewSent 没有基线可比：首次会走"初始化"分支直接返回 false，
                // 于是配额不涨、连点不推进、下一段不填。
                // 面板上看起来就是「我发了，它没反应」。
                val tracker = SentTracker(service)
                tracker.markPending(peer, parts.first(), now)
                tracker.markBaseline(sessionKey, selfCount)

                if (write.written) {
                    dedup.mark(peer, messageText, now, selfText = lastSelfText)
                    // 填入会让界面变化，那个变化又会触发一次自动回复 ——
                    // 记一下时刻，让自动触发在这 5 秒内跳过
                    service.noteFill()
                    // 手动模式下也给"下一段"排个兜底（连点有自己的看门狗）
                    service.scheduleNextSegment()
                } else {
                    // **没写进输入框也要算"处理过"**。
                    //
                    // 之前只在 written 时 mark，剪贴板这条路径就完全不设防：
                    // 界面每变一次 → 自动触发 → 重新生成 → 覆盖剪贴板。
                    // 实测同一会话连着生成了 4 次（剪贴板里四条不同草稿，
                    // 19:38:00 一秒内三条日志），用户根本不知道该粘哪一条。
                    //
                    // 交付方式不同（输入框 / 剪贴板 / 排队），
                    // 但"这条消息已经被处理"这件事是一样的。
                    dedup.mark(peer, messageText, now, selfText = lastSelfText)
                    // 同理，5 秒防抖也要生效，否则界面变化还会继续触发
                    service.noteFill()
                    // 剪贴板/排队一样要等用户去发 —— 兜底不能只在 written 分支排。
                    // 不排的话，没切输入法时第二段之后就再也没有任何保底。
                    service.scheduleNextSegment()
                }
                config.recordUsage(outcome.inputTokens, outcome.outputTokens)

                val segHint = if (parts.size > 1) {
                    "（拆成 ${parts.size} 段，发完这段自动填下一段）"
                } else {
                    ""
                }
                // 多段被合成一条（读不到树的平台）：说清楚，否则用户以为只回了一半
                val mergedHint = if (rawParts.size > 1 && parts.size == 1) {
                    "（${rawParts.size} 段合成一句写入，按段打字上屏）"
                } else {
                    ""
                }
                // write.note 里已经带了"已复制到剪贴板"这句（TextWriter 写的），
                // 这里再拼一遍就变成「已复制到剪贴板（已复制到剪贴板）」
                val note = when {
                    copied && parts.size > 1 ->
                        "${write.note}；第 1 段在上面，剩下 ${parts.size - 1} 段发完自动复制"
                    // 输入法已挂起、等焦点：剪贴板里也有一份，两条路都能走
                    copied && write.pending -> "点一下输入框草稿会出现；也已复制" + mergedHint
                    copied -> write.note + mergedHint
                    else -> write.note + segHint + mergedHint
                }
                finish(
                    trace, outcome.text, tag + note, write.written, copied, onDone,
                    needsIme = write.needsIme,
                    // 挂起（输入法已排队/刚替用户点了输入框）要单独传下去：
                    // 演示得等它真的上屏再点发送，不能当成"没写进去"往下走。
                    pending = write.pending,
                    // 填进去的是**第一段**，不是整段（见 Result.filledText）
                    filledText = parts.first(),
                )
                if (config.chatLogEnabled) {
                    ChatLogStore.draft(
                        service, platformLabel(profile), peer, outcome.text,
                        when {
                            write.written -> "已填入输入框"
                            write.pending -> "已挂起：点一下输入框即填入"
                            copied -> "已复制到剪贴板"
                            else -> "未交付"
                        },
                    )
                }
            }

            is ReplyFlow.Outcome.Hold -> {
                // 风险太高：不替你填，但把草稿放到剪贴板，你要用自己粘贴。
                // 只读模式连剪贴板也不碰（写侧一律不写，见上面的安全模式闸）。
                val readOnly = !verdict.mode.canWrite()
                val copied = if (readOnly) false else sink.copyToClipboard(outcome.text)
                if (copied) config.lastClipboardDraft = outcome.text
                config.recordUsage(outcome.inputTokens, outcome.outputTokens)
                val holdNote = if (readOnly) {
                    outcome.reason + "（只读模式：未复制到剪贴板）"
                } else {
                    outcome.reason
                }
                finish(trace, outcome.text, tag + holdNote, false, copied, onDone)
                if (config.chatLogEnabled) {
                    ChatLogStore.draft(
                        service, platformLabel(profile), peer, outcome.text,
                        if (readOnly) "只读模式：未交付" else "仅草稿，不建议发送",
                    )
                }
            }

            is ReplyFlow.Outcome.Wait -> {
                // 记下"到点之前别再判了"。不这么做的话，界面每变一次就重新判一次，
                // 又得一次"精力低，稍等"，日志里连刷四五条看起来像卡死。
                service.postponeAuto(outcome.afterMs)
                val minutes = (outcome.afterMs / 60_000L).coerceAtLeast(1L)
                finish(trace, "", tag + "等 ${minutes} 分钟再回：${outcome.reason}", false, false, onDone)
            }

            is ReplyFlow.Outcome.Silent -> {
                // 「对方还没回」是整套判据里最容易误导人的一句：屏幕上明明多了一条气泡
                // （最典型就是**引用回复** —— 正文挂在另一套 id 上），读屏没认出来，
                // 于是程序说"最后一句是你发的"，用户看到的却是「检测不到对方的话」。
                // 这里顺手把消息区里没被选择器命中的文字写进首页日志，
                // 引用气泡的真实 id 会在里面露出来 —— 看一眼就能加进 profiles.json。
                if (outcome.reason.contains("对方还没回")) {
                    // 这里没有 root：deliver 只拿到 profile，重新取一次窗口就是了
                    val r = service.targetRoot()
                    val un = if (r == null) "" else NodeQuery.unmatchedMessageTexts(r, profile)
                    if (un.isNotEmpty()) {
                        service.logAuto("疑似漏读 · 没被选中的文字：" + un.replace("\n", " / "))
                    }
                    // 上一条只能看出"有文字没被选中"；引用气泡更常见的是**正文被选中了、
                    // 但选中的是引用框里那一段**（老写法取第一个子节点），于是消息变成
                    // 「你」或者我方原话，看起来像"对方没回"。把最后两条的结构摊平，
                    // 才看得出正文到底在哪一层。
                    val dump = if (r == null) "" else NodeQuery.lastBubblesDump(r, profile)
                    if (dump.isNotEmpty()) {
                        service.logAuto("最后两条消息的结构 · " + dump.replace("\n", " ⏎ "))
                    }
                }
                finish(trace, "", tag + "这条不参与：${outcome.reason}", false, false, onDone)
            }

            is ReplyFlow.Outcome.Error -> {
                finish(trace, "", tag + "生成失败：${outcome.reason}", false, false, onDone)
            }
        }
    }

    // 读取剪贴板对方原话的过滤规则已抽到 [ClipboardPeerText] ——
    // 首页「生成并填入」按钮也要用它，两处共用一份，避免规则漂移。

    /**
     * 把上滑补读到的更早一页与原本底部那页按重叠后缀合并，避免重复且保留底部我方未回消息在末尾。
     */
    private fun mergeOverlapping(
        older: List<ChatMessage>,
        newer: List<ChatMessage>,
    ): List<ChatMessage> {
        if (older.isEmpty()) return newer
        if (newer.isEmpty()) return older
        val maxOverlap = minOf(older.size, newer.size)
        for (k in maxOverlap downTo 1) {
            var matched = true
            for (i in 0 until k) {
                val a = older[older.size - k + i]
                val b = newer[i]
                if (a.text != b.text || a.fromOther != b.fromOther) {
                    matched = false
                    break
                }
            }
            if (matched) return older + newer.drop(k)
        }
        return older + newer
    }

    /** 日志/记录里显示的名字：优先中文名，没有就用包名。 */
    private fun platformLabel(profile: PlatformProfile): String =
        profile.label.ifEmpty { profile.pkg }

    private fun finish(
        trace: List<String>,
        draft: String,
        note: String,
        filled: Boolean,
        copied: Boolean,
        onDone: ((Result) -> Unit)?,
        needsIme: Boolean = false,
        pending: Boolean = false,
        filledText: String = "",
    ) {
        // **读上下文时收起来的面板，在这里还原。**
        //
        // 这是所有出口的唯一收口（读不到 / 去重 / 没消息 / 生成成功 / 各种失败），
        // 少一处就会让面板一直缩成一行：用户看不到草稿行，会以为输入法坏了。
        // 没折叠过就是一个空调用。
        if (completed) return
        completed = true
        collapsedIme?.takeIf { it === com.autoreply.app.ime.AutoReplyImeService.instance }?.restoreAfterRead()
        collapsedIme = null
        onDone?.invoke(Result(trace, draft, note, filled, copied, needsIme, pending, filledText))
    }
}
