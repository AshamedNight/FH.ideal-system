package com.autoreply.app.platform.surface

import android.graphics.Rect
import android.view.accessibility.AccessibilityNodeInfo
import com.autoreply.app.platform.ChatMessage
import com.autoreply.app.platform.PlatformProfile

/**
 * [UiSurface] 的空实现：什么都不读、什么都认不出（方案稿 4.1 验收项）。
 *
 * **为什么需要它**：上层（[com.autoreply.app.platform.ReplyRunner] / `CaptureService`）
 * 原来直接绑死 `NodeQuery`，而 `NodeQuery` 的每个方法都要 `AccessibilityNodeInfo`
 * —— 在 JVM 单测里拿不到（会抛 `Method ... not mocked`）。有了这个空实现，
 * 单测可以构造一个「什么树都没有」的 surface，把上层的判定链/守护链跑起来，
 * 而不需要 Android 运行时，也不需要 mock 整个 node 树。
 *
 * **语义**：不是「假装成功」，而是**明确地什么都不知道**：
 * - `pageKind` → `UNKNOWN`（认不出页面）
 * - `messages` → `value = emptyList()`（读不到消息）、`confidence = 0f`、`source = NONE`
 * - `inputBox` / `sendButton` → `value = null`（找不到）
 * - `profileSignature` → 空串（不存在可校验的配置）
 *
 * 上层拿到它时的行为必须是「读空 → 不生成 / 走降级」，而不是崩溃或误判。
 */
class EmptySurface(private val profile: PlatformProfile? = null) : UiSurface {

    private val signature: String = profile?.pkg.orEmpty()

    override fun pageKind(root: AccessibilityNodeInfo?): PageKind = PageKind.UNKNOWN

    override fun messages(
        root: AccessibilityNodeInfo?,
        scrollToBottom: Boolean,
        keepTail: Boolean,
    ): SurfaceResult<List<ChatMessage>> = SurfaceResult(
        value = emptyList(),
        confidence = 0f,
        source = SurfaceSource.NONE,
        evidence = listOf("empty-surface: 无树可读"),
    )

    override fun inputBox(root: AccessibilityNodeInfo?): SurfaceResult<Rect?> = SurfaceResult(
        value = null,
        confidence = 0f,
        source = SurfaceSource.NONE,
        evidence = listOf("empty-surface: 无输入框"),
    )

    override fun sendButton(root: AccessibilityNodeInfo?): SurfaceResult<Rect?> = SurfaceResult(
        value = null,
        confidence = 0f,
        source = SurfaceSource.NONE,
        evidence = listOf("empty-surface: 无发送键"),
    )

    override fun profileSignature(): String = signature
}
