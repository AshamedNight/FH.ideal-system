package com.autoreply.app.platform

import android.graphics.Rect
import android.os.SystemClock
import android.view.accessibility.AccessibilityNodeInfo
import com.autoreply.app.capture.CaptureService

/**
 * 「回列表 / 下一位」：会话列表行读不到文字的平台（Soul）用的半自动切换。
 *
 * 2026-12-19 真机 dump 结论：Soul 消息列表的每一行是 `#content_layout` /
 * `#swipe_msg_header` 这类空壳（只有 click + 坐标），昵称、最后一条、红点全不暴露；
 * 唯一能读到的未读只有底部 tab 的 `desc="聊天 9条消息未读"`（总数）。
 * 所以这里**不读行内容、不自动挑未读**：
 *   - 只由面板按钮（人点）触发一次；
 *   - 「回列表」= 点 App 自己的返回键 `chatBack` 退回消息列表；
 *   - 「下一位」= 回列表后，按当前可见行的顺序盲点下一行（游标循环）；
 *     回复后会话会跳到列表顶部，顺序会变，点到的未必是没聊过的 —— 状态行会说
 *     「已点第 N/M 行，进入会话 / 不是聊天页」，由人看一眼决定要不要继续。
 *
 * 不点发送、不读消息正文、不做任何自动轮转（自动盲点在风控上就是"脚本在换人"）。
 */
object ListHopper {

    /** 下一次「下一位」点第几行（0 基，循环）。 */
    private var cursor = 0

    // 空壳行的特征：可点、整行宽、高约 228px（Soul 1080x2373 dump 的 6 行全是 228~229）。
    private const val ROW_MIN_HEIGHT = 150
    private const val ROW_MAX_HEIGHT = 420

    /** 换平台 / 重新开始一批时清掉游标。 */
    fun reset() {
        cursor = 0
    }

    /**
     * 执行一次「回列表 / 下一位」。
     *
     * 必须在后台线程调用（里面 sleep 等界面切换）；返回给面板状态行的一句话。
     */
    fun hop(service: CaptureService, advance: Boolean): String {
        var root = service.targetRoot() ?: return "目标界面不在前台"
        val pkg = root.packageName?.toString().orEmpty()
        val profile = Profiles.forPackage(pkg) ?: return "「$pkg」没有界面配置"
        if (profile.chatBack.isEmpty() || profile.convList.isEmpty()) {
            return "这个平台没配会话列表切换"
        }

        // 1) 聊天页 → 点 App 自己的返回键回消息列表。不用系统返回：会先把输入法收掉
        //    也可能把别的窗口退掉，而 App 顶栏的返回键在 Soul 三份聊天 dump 里都有。
        val back = findVisible(root, profile.chatBack)
        if (back != null) {
            if (!TextWriter.tapNode(service, back)) return "点返回键失败（手势没派发出去）"
            root = waitForList(service, profile, 2500L)
                ?: return "点了返回，但没回到消息列表"
        } else if (findVisible(root, profile.convList) == null) {
            return "当前既不在聊天页也不在消息列表"
        }

        if (!advance) {
            service.logAuto("列表切换：已回到消息列表")
            return "已回到消息列表"
        }

        // 2) 消息列表 → 盲点下一行
        val list = findVisible(root, profile.convList) ?: return "消息列表没找到"
        val rows = rowsOf(list)
        if (rows.isEmpty()) return "消息列表没读到可点的会话行"
        val idx = cursor % rows.size
        cursor = (idx + 1) % rows.size
        if (!TextWriter.tapNode(service, rows[idx])) {
            return "点第 ${idx + 1} 行失败（手势没派发出去）"
        }
        SystemClock.sleep(650L)
        val after = service.targetRoot()
        val inChat = after != null && findVisible(after, profile.chatBack) != null
        val msg = if (inChat) {
            "已点第 ${idx + 1}/${rows.size} 行，进入会话"
        } else {
            "已点第 ${idx + 1}/${rows.size} 行，不是聊天页（看一眼再决定）"
        }
        service.logAuto("列表切换：$msg")
        return msg
    }

    /** 只认「当前真的显示在屏幕上」的节点：广场页预加载的消息页也在树里，但 hidden。 */
    private fun findVisible(
        root: AccessibilityNodeInfo,
        selectors: List<Selector>,
    ): AccessibilityNodeInfo? =
        NodeQuery.collect(root) { n -> n.isVisibleToUser && selectors.any { it.matches(n) } }
            .firstOrNull()

    private fun waitForList(
        service: CaptureService,
        profile: PlatformProfile,
        timeoutMs: Long,
    ): AccessibilityNodeInfo? {
        val end = SystemClock.uptimeMillis() + timeoutMs
        while (SystemClock.uptimeMillis() < end) {
            SystemClock.sleep(120L)
            val r = service.targetRoot() ?: continue
            if (findVisible(r, profile.convList) != null) return r
        }
        return null
    }

    /**
     * 取 `convList`（`#recycler_view`）的直接子节点里像「会话行」的那些：
     * 可见、可点、整行宽（≥ 容器 70%）、高 150~420px。
     *
     * 不往孙节点递归找：RecurclerView 的子节点就是行；行里面的昵称/红点本来就不可见，
     * 递归只会把帖子/广告里可点的小控件也捞进来。
     */
    private fun rowsOf(list: AccessibilityNodeInfo): List<AccessibilityNodeInfo> {
        val lr = Rect()
        list.getBoundsInScreen(lr)
        if (lr.width() <= 0) return emptyList()
        val minWidth = (lr.width() * 0.7f).toInt()
        val out = ArrayList<AccessibilityNodeInfo>()
        for (i in 0 until list.childCount) {
            val c = list.getChild(i) ?: continue
            if (!c.isVisibleToUser) continue
            if (!c.isClickable) continue
            val r = Rect()
            c.getBoundsInScreen(r)
            if (r.width() < minWidth) continue
            if (r.height() !in ROW_MIN_HEIGHT..ROW_MAX_HEIGHT) continue
            out.add(c)
        }
        return out
    }
}
