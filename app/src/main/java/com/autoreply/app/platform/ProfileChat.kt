package com.autoreply.app.platform

import android.os.SystemClock
import android.view.accessibility.AccessibilityNodeInfo
import com.autoreply.app.capture.CaptureService

/**
 * 用户主页 → 点「私聊」→ 进聊天页（Soul）。
 *
 * 2026-12-19 用户给的路径：广场点进别人主页后 **只需要点那个「私聊」** 就能进聊天；
 * 新会话是空会话（0 条消息），再由面板「打招呼」填一句开场白（不发送）。
 *
 * 注意广场推荐流本身在无障碍树里没有任何节点（dump 里 `#list_common` 下无可见子节点，
 * 只有顶部「关注/推荐/同城」tab 与底部导航），所以**不盲点广场/不自动挑人**：
 * 人点开某人的主页后，再点本按钮。这里只按一次「私聊」，不点关注、不点发送、不读消息。
 */
object ProfileChat {

    /** 点完「私聊」等聊天页出现的最长时间。 */
    private const val WAIT_MS = 2000L
    private const val POLL_MS = 150L

    /**
     * 在当前页（用户主页）找「私聊」按钮并点它，等聊天页出现。
     *
     * 必须在后台线程调用（里面有 sleep 等界面切换）；返回值直接写面板状态行。
     * 成功时以「已进聊天页」开头，调用方据此接着调「打招呼」。
     */
    fun open(service: CaptureService, profile: PlatformProfile): String {
        if (profile.profileChat.isEmpty()) return "这个平台没配主页私聊入口"
        val root = service.targetRoot() ?: return "目标界面不在前台"
        // 已经在聊天页（正在会话里）：不重复点，直接让上层去打招呼。
        if (isChatPage(root, profile)) return "已进聊天页"
        val btn = findVisible(root, profile.profileChat)
            ?: return "找不到「私聊」按钮（当前不是用户主页，或按钮没有文案）"
        if (!TextWriter.tapNode(service, btn)) return "「私聊」点不动（手势没派发出去）"

        val end = SystemClock.uptimeMillis() + WAIT_MS
        while (SystemClock.uptimeMillis() < end) {
            SystemClock.sleep(POLL_MS)
            val after = service.targetRoot()
            if (after != null && isChatPage(after, profile)) {
                service.logAuto("主页私聊：已点「私聊」进入聊天页")
                return "已进聊天页"
            }
        }
        service.logAuto("主页私聊：已点「私聊」，但没认出聊天页")
        return "已点「私聊」，但没进聊天页（看一眼再决定）"
    }

    /**
     * 当前页（用户主页）上有没有「私聊」按钮 —— 给主页浮签判断该不该出现。
     * 只读树，不点击、不循环。
     */
    fun hasEntry(root: AccessibilityNodeInfo, profile: PlatformProfile): Boolean =
        profile.profileChat.isNotEmpty() && findVisible(root, profile.profileChat) != null

    /** 认聊天页：能看到输入框或消息列表之一（Soul 空会话也有输入框 #et_sendmessage）。 */
    private fun isChatPage(root: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        if (profile.input.isNotEmpty() && findVisible(root, profile.input) != null) return true
        return profile.messageList.isNotEmpty() && findVisible(root, profile.messageList) != null
    }

    private fun findVisible(
        root: AccessibilityNodeInfo,
        selectors: List<Selector>,
    ): AccessibilityNodeInfo? =
        NodeQuery.collect(root) { n -> n.isVisibleToUser && selectors.any { it.matches(n) } }
            .firstOrNull()
}
