package com.autoreply.app.platform.surface

import android.graphics.Rect
import android.view.accessibility.AccessibilityNodeInfo
import com.autoreply.app.platform.ChatMessage

/**
 * 读屏适配层（方案稿 4.1）。
 *
 * ## 为什么要有这一层
 *
 * 现在上层（`ReplyRunner` / `CaptureService` / `MainActivity`）直接调 `NodeQuery`
 * 的十几个静态方法：平台相关的选择器、几何阈值、方向判定全散在查询实现里。
 * 结果是「改一个平台就要动查询代码本身」，而且上层和 Android 的
 * `AccessibilityNodeInfo` 绑死，单测跑不起来。
 *
 * 这一层把「读界面」收敛成一个接口：
 * - 上层只认 [UiSurface]（要消息、要输入框、要发送键、问页面类型）；
 * - 具体怎么读由实现体决定（现在是 [TreeSurface]，走无障碍树）；
 * - 以后要挂通知源 / 剪贴板源 / 视觉源，就是新增一个实现体，上层零改动。
 *
 * **本步只做结构重排，不改任何行为**：`TreeSurface` 原样委托给 `NodeQuery`，
 * 判据、日志、返回值与改前逐字节一致。
 *
 * ## 为什么不是「把 NodeQuery 整个搬进接口」
 *
 * `NodeQuery` 有 3500+ 行、几十个公开方法，且 **43 个 `verify_*.py` 按源码文本
 * 锚定它的成员名**（`NodeQuery.hasComposer` 等）。整搬会把这些判据全打红。
 * 所以本步只抽**上层真正用到的那几个**入口；`NodeQuery` 本身一行不动。
 */
interface UiSurface {

    /**
     * 当前页面类型。CHAT=聊天页（能读消息/能填框），LIST=会话列表页，
     * SEARCH=搜索页，UNKNOWN=认不出。
     *
     * `root` 刻意可空：JVM 单测（`testDebugUnitTest`）里 `AccessibilityNodeInfo`
     * 无法构造（`android.jar` 的桩会抛 not mocked），所以空实现与单测都要能传 `null`。
     */
    fun pageKind(root: AccessibilityNodeInfo?): PageKind

    /**
     * 读聊天页上的消息（对方 + 我方）。
     *
     * [scrollToBottom] 与 [keepTail] 透传给 `NodeQuery.readMessages` —— 这两个
     * 是既有调用方就有的语义（滚到底 / 滚完保留尾部招呼），不能在这一层丢掉。
     */
    fun messages(
        root: AccessibilityNodeInfo?,
        scrollToBottom: Boolean = true,
        keepTail: Boolean = false,
    ): SurfaceResult<List<ChatMessage>>

    /** 输入框在屏幕上的矩形；没有输入框时 value=null。 */
    fun inputBox(root: AccessibilityNodeInfo?): SurfaceResult<Rect?>

    /** 发送键在屏幕上的矩形；没有可识别的发送键时 value=null。 */
    fun sendButton(root: AccessibilityNodeInfo?): SurfaceResult<Rect?>

    /** 当前平台配置的版本指纹（用于「配置 ↔ 当前树是否匹配」的校验，见方案稿 4.3）。 */
    fun profileSignature(): String
}

/** 一个判定的结果：值 + 置信度 + 来源 + 命中了哪些判据（给日志与可解释性用）。 */
data class SurfaceResult<T>(
    val value: T?,
    /** 0..1。1=选择器/几何直接命中；0=没读到。 */
    val confidence: Float = if (value != null) 1f else 0f,
    val source: SurfaceSource = SurfaceSource.TREE,
    /** 命中的判据，比如 `["message: #tv_content ×6", "input: #et_sendmessage"]`。 */
    val evidence: List<String> = emptyList(),
)

/** 证据来自哪一路。现在只有 TREE；NOTIFY/CLIPBOARD/VISION 留给后续的源。 */
enum class SurfaceSource { TREE, NOTIFY, CLIPBOARD, VISION, NONE }

/** 页面类型。 */
enum class PageKind { CHAT, LIST, SEARCH, UNKNOWN }
