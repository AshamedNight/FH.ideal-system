package com.autoreply.app.platform

import android.accessibilityservice.GestureDescription
import android.graphics.Path
import android.graphics.Rect
import android.provider.Settings
import com.autoreply.app.R
import com.autoreply.app.capture.CaptureService
import com.autoreply.app.ime.AutoReplyImeService
import kotlin.random.Random

/**
 * 把一句草稿写进目标 App 的输入框。**两条通道，按顺序试**。
 *
 *   1. 无障碍 `ACTION_SET_TEXT` —— 快、不点击，但要求输入框在无障碍树里
 *   2. 输入法 `commitText` —— 慢一点，要切默认输入法，但**绕开无障碍树**
 *
 * 为什么必须有第二条：同城夜聊这类 App 把输入框从无障碍树里摘掉了
 * （`#et_content_container` 下面没有任何 EditText），第一条必然失败。
 * 但它能弹系统键盘 —— 有 `InputConnection` —— 所以第二条能成。
 *
 * 这两条是**不同的通道**，不是"更强的无障碍"。混在一起谈会得出错误结论
 * （"这个 App 不支持自动化"），实际上是"支持，只是要走输入法"。
 */
object TextWriter {

    data class Outcome(
        /** 文本是否已经真的进了输入框。 */
        val written: Boolean,
        /** 是否走了输入法通道。 */
        val viaIme: Boolean,
        /** 给人看的一句话。 */
        val note: String,
        /** 输入法已挂起、等输入框获得焦点才写入。 */
        val pending: Boolean = false,
        /** 因为"默认输入法不是简输入"而写不进去 —— 这是用户可修的一步，不是随机失败。 */
        val needsIme: Boolean = false,
        val draftProtected: Boolean = false,
    )

    /**
     * @param replaceExisting 写入前先清空输入框。断句的第二段必须传 true ——
     *   走输入法时 `commitText` 是插入不是覆盖，不清会变成两段粘一起。
     */
    fun write(
        service: CaptureService,
        profile: PlatformProfile,
        text: String,
        replaceExisting: Boolean = false,
    ): Outcome {
        // 记进回声表：这段文本之后如果原样出现在消息列表里，一定要判成我方，
        // 不能因为气泡变长、左边缘越过阈值就被当成"对方说的"。
        com.autoreply.app.core.guard.EchoGuard.remember(text)

        val sink = AccessibilityReplySink(service, profile)
        // replaceExisting 必须真的传下去。原来只给了输入法那条通道，
        // 无障碍通道一律"框里有内容就不覆盖" —— 于是断句的第二段在可读输入框的平台上
        // 直接退到输入法（commit 乐观返回 true、却没上屏），表现为「第二句永远发不出去」。
        val fill = sink.fill(text, replaceExisting)
        if (fill is FillResult.Ok) {
            return Outcome(true, false, "已写入输入框（未发送）")
        }

        // 已有草稿是明确拒绝，不是通道不可用。不能再借 IME 追加。
        if (fill is FillResult.Unavailable && fill.draftProtected) {
            return Outcome(false, false, fill.reason, draftProtected = true)
        }

        // ---- 第二条通道：输入法 ----
        if (!isOurImeSelected(service)) {
            // 这一句要说清楚"为什么失败"，否则用户只会看到"填不进去"
            val why = when (fill) {
                is FillResult.Unavailable -> "无障碍填不进去（${fill.reason}）"
                is FillResult.Mismatch -> "无障碍写入被 App 覆盖（${fill.actual}）"
                else -> "无障碍填不进去"
            }
            return Outcome(
                false, false,
                "$why；当前默认输入法不是「简输入」—— 回 App 点「切换输入法」选它，这条通道就能用",
                needsIme = true,
            )
        }

        val ime = AutoReplyImeService.instance
            ?: return Outcome(false, true, "输入法服务没在运行：去系统设置里重新勾选一次「${service.getString(R.string.ime_label)}」")

        // expectedPkg：只往"你正在看的那个 App"里写。绑在别处时会被挂起，不会硬写。
        if (ime.commit(text, replaceFirst = replaceExisting, expectedPkg = profile.pkg)) {
            return Outcome(true, true, "已通过输入法写入（未发送）")
        }

        if (!AutoReplyImeService.hasPending()) {
            return Outcome(false, true, "草稿受保护或输入状态无法确认，未自动写入", draftProtected = true)
        }

        // 绑在别的 App 的输入框上：这不是"没点到输入框"，是"焦点压根不在这个 App"。
        // 草稿已经挂起了（commit 里做的），这里只给一句准确的指引 ——
        // 否则用户会看到"已写入"，回聊天页却发现框里还是旧内容，日志和界面对不上。
        val bound = ime.boundPackage()
        if (bound.isNotEmpty() && bound != profile.pkg) {
            val who = profile.label.ifEmpty { "目标 App" }
            return Outcome(
                false, true,
                "输入法正连在别的输入框上 —— 先点一下${who}的输入框，草稿会自动出现",
                pending = true,
            )
        }

        // ---- 第三条：替用户点一下输入框，把焦点建立起来 ----
        //
        // 为什么必须点：输入法只能往「当前有焦点的输入框」写字，
        // 没有焦点就没有 InputConnection，系统不允许输入法凭空上屏。
        // 但这一下**可以由程序来点** —— `dispatchGesture` 是无障碍服务的
        // 合法能力；点的是输入框本身，不改任何状态、不发送、不通知对方。
        //
        // 所以用起来的效果是：你一次都不用点。
        if (tapInputBox(service, profile)) {
            return Outcome(
                false, true,
                "正在替你点一下输入框，草稿随即写入（焦点会闪一下）",
                pending = true,
            )
        }

        return Outcome(
            false, true,
            "已排队，但没点到输入框：手动点一下输入框，草稿会自动出现",
            pending = true,
        )
    }

    /**
     * 点一下输入框区域，让它获得焦点。
     *
     * 点的节点是**容器**（`#et_content_container` 这类），不是 EditText ——
     * 因为 EditText 本来就不在无障碍树里。容器有 id、有尺寸，够定位了。
     *
     * 用 `dispatchGesture` 而不是 `performAction(ACTION_CLICK)`：
     * 容器的点击事件未必转给内部的编辑控件，而一次真实的按下-抬起
     * 会走完整的触摸分发，效果和用户手指点一下一样。
     */
    private fun tapInputBox(service: CaptureService, profile: PlatformProfile): Boolean {
        val root = service.targetRoot() ?: return false
        val node = NodeQuery.firstMatch(root, profile.input) ?: return false
        return tapNode(service, node)
    }

    /** 纯坐标点击的默认随机偏移半径（像素）：避开像素级死坐标，同时留在发送键内部。 */
    private const val DEFAULT_TAP_JITTER_PX = 6f

    /** 节点点击时相对中心的最大随机偏移半径（像素），再按节点宽高 22% 封顶。 */
    private const val NODE_TAP_JITTER_MAX_PX = 14f
    private const val NODE_TAP_JITTER_RATIO = 0.22f

    /** 按压时长随机区间（毫秒）：真人轻触一般在 50~135ms，绝不是恒定 60ms。 */
    private const val TAP_HOLD_MIN_MS = 50L
    private const val TAP_HOLD_MAX_MS = 135L

    /** 按下到抬起之间的指尖微漂移上限（像素）。 */
    private const val TAP_DRIFT_MAX_PX = 1.8f

    /** 上滑手势随机时长区间（毫秒），替代恒定 420ms。 */
    private const val SWIPE_MIN_MS = 320L
    private const val SWIPE_MAX_MS = 540L

    private fun jitter(radius: Float): Float =
        if (radius <= 0f) 0f else ((Random.nextFloat() * 2f) - 1f) * radius

    /**
     * 用坐标手势点一个节点（带安全区随机偏移与随机按压时长）。
     *
     * 为什么需要它：`performAction(ACTION_CLICK)` 只对「声明了可点击、而且真的
     * 处理了点击事件」的 View 有效。很多 App 的自定义控件（输入框容器、
     * 列表里的"下一个未读"按钮）用自己的触摸逻辑，`ACTION_CLICK` 会**返回 true
     * 但界面上什么都没发生** —— 表现就是"点了没反应"，而且日志里看不出问题。
     * 一次真实的按下-抬起走完整触摸分发，这类控件才认。
     *
     * 防风控（2026-12-19）：不再每次精确点 `exactCenterX/Y`，在节点内部安全区
     * （宽/高的 ±22%，封顶 14px，距边缘至少留 2px）内随机落点。
     */
    fun tapNode(
        service: CaptureService,
        node: android.view.accessibility.AccessibilityNodeInfo,
    ): Boolean {
        val r = Rect()
        node.getBoundsInScreen(r)
        if (r.width() <= 0 || r.height() <= 0) return false
        val dx = (r.width() * NODE_TAP_JITTER_RATIO).coerceAtMost(NODE_TAP_JITTER_MAX_PX)
        val dy = (r.height() * NODE_TAP_JITTER_RATIO).coerceAtMost(NODE_TAP_JITTER_MAX_PX)
        val x = if (r.width() > 4) {
            (r.exactCenterX() + jitter(dx)).coerceIn(r.left + 2f, r.right - 2f)
        } else {
            r.exactCenterX()
        }
        val y = if (r.height() > 4) {
            (r.exactCenterY() + jitter(dy)).coerceIn(r.top + 2f, r.bottom - 2f)
        } else {
            r.exactCenterY()
        }
        // 已在节点内部完成安全区抖动，传 jitterPx=0f 防止窄按钮二次偏移越界
        return tapAt(service, x, y, jitterPx = 0f)
    }

    /**
     * 在屏幕坐标上点一下（带微小落点随机偏移、指尖微移与随机按压时长）。
     *
     * 主要用于演示模式点那个**没有任何 id / 文案的自绘发送键**
     * （同城夜聊 / 欢友，见 `PlatformProfile.sendEdgeTap`）。
     * 默认在 ±[DEFAULT_TAP_JITTER_PX] 像素内随机落点，按压时长在
     * [TAP_HOLD_MIN_MS]~[TAP_HOLD_MAX_MS] 毫秒间随机，避免连续点击命中同一像素且恒定 60ms。
     */
    fun tapAt(
        service: CaptureService,
        x: Float,
        y: Float,
        jitterPx: Float = DEFAULT_TAP_JITTER_PX,
    ): Boolean {
        val tx = (x + jitter(jitterPx)).coerceAtLeast(1f)
        val ty = (y + jitter(jitterPx)).coerceAtLeast(1f)
        val endX = (tx + jitter(TAP_DRIFT_MAX_PX)).coerceAtLeast(1f)
        val endY = (ty + jitter(TAP_DRIFT_MAX_PX)).coerceAtLeast(1f)
        val holdMs = Random.nextLong(TAP_HOLD_MIN_MS, TAP_HOLD_MAX_MS + 1)
        val path = Path().apply {
            moveTo(tx, ty)
            lineTo(endX, endY)
        }
        val gesture = GestureDescription.Builder()
            .addStroke(GestureDescription.StrokeDescription(path, 0, holdMs))
            .build()
        return try {
            service.dispatchGesture(gesture, null, null)
        } catch (_: Exception) {
            false
        }
    }

    /**
     * 在某个节点上**按住** [holdMs] 毫秒再松开。
     *
     * 只有一个用途：聊天的「按住 说话」。那个按钮必须"按住"才能录音，
     * 松手即发送 —— 而 Android 无障碍**没有**"按下不放"的 API，
     * 只能用 `dispatchGesture` 画一个"停在原地 N 毫秒"的手势，
     * 系统会把它当成一次真实的按压。这样用户的声音就是**平台自己录的**，
     * 而不是我们塞进去的音频（那件事根本做不到，见 README 记录）。
     */
    fun holdNode(
        service: CaptureService,
        node: android.view.accessibility.AccessibilityNodeInfo,
        holdMs: Int,
    ): Boolean {
        val r = Rect()
        node.getBoundsInScreen(r)
        if (r.width() <= 0 || r.height() <= 0) return false

        val dx = (r.width() * 0.12f).coerceAtMost(10f)
        val dy = (r.height() * 0.12f).coerceAtMost(10f)
        val tx = (r.exactCenterX() + jitter(dx)).coerceAtLeast(1f)
        val ty = (r.exactCenterY() + jitter(dy)).coerceAtLeast(1f)
        val path = Path().apply { moveTo(tx, ty) }
        val gesture = GestureDescription.Builder()
            // 单点不动 + 时长 = 按住。时长就是用户能说话的时间窗。
            .addStroke(GestureDescription.StrokeDescription(path, 0, holdMs.toLong()))
            .build()
        return try {
            service.dispatchGesture(gesture, null, null)
        } catch (_: Exception) {
            false
        }
    }

    /**
     * 在某个容器里**向上滑一屏**（职位结果列表翻页用，带微弯二次贝塞尔轨迹与随机时长）。
     *
     * 用 `dispatchGesture` 而不是 `ACTION_SCROLL_FORWARD`：RecyclerView 的滚动节点
     * 在不同版本里位置不一样，而「手指从下往上划」永远有效。坐标按**该容器**
     * 的 bounds 算，分屏时不会划到别的 App 上（JobPilot 真机踩过 +857 偏移）。
     */
    fun swipeUpIn(service: CaptureService, node: android.view.accessibility.AccessibilityNodeInfo): Boolean {
        val r = Rect()
        node.getBoundsInScreen(r)
        if (r.width() <= 0 || r.height() <= 0) return false
        val xSpan = (r.width() * 0.08f).coerceAtMost(36f)
        val bowSpan = (r.width() * 0.06f).coerceAtMost(28f)
        val startX = (r.exactCenterX() + jitter(xSpan)).coerceIn(r.left + 8f, r.right - 8f)
        val endX = (startX + jitter(xSpan * 0.7f)).coerceIn(r.left + 8f, r.right - 8f)
        val startRatio = 0.73f + Random.nextFloat() * 0.09f
        val endRatio = 0.24f + Random.nextFloat() * 0.09f
        val startY = r.top + r.height() * startRatio
        val endY = r.top + r.height() * endRatio
        val ctrlX = ((startX + endX) * 0.5f + jitter(bowSpan)).coerceIn(r.left + 4f, r.right - 4f)
        val ctrlY = (startY + endY) * 0.5f + jitter(r.height() * 0.04f)
        val durationMs = Random.nextLong(SWIPE_MIN_MS, SWIPE_MAX_MS + 1)
        val path = Path().apply {
            moveTo(startX, startY)
            quadTo(ctrlX, ctrlY, endX, endY)
        }
        val gesture = GestureDescription.Builder()
            .addStroke(GestureDescription.StrokeDescription(path, 0L, durationMs))
            .build()
        return try {
            service.dispatchGesture(gesture, null, null)
        } catch (_: Exception) {
            false
        }
    }

    /** 当前默认输入法是不是我们。读这个值不需要额外权限。 */
    fun isOurImeSelected(context: android.content.Context): Boolean {
        val current = try {
            Settings.Secure.getString(
                context.contentResolver,
                Settings.Secure.DEFAULT_INPUT_METHOD,
            )
        } catch (_: Exception) {
            null
        }.orEmpty()
        return current.startsWith(context.packageName)
    }
}
