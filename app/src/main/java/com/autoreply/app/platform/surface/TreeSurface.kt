package com.autoreply.app.platform.surface

import android.graphics.Rect
import android.view.accessibility.AccessibilityNodeInfo
import com.autoreply.app.platform.ChatMessage
import com.autoreply.app.platform.NodeQuery
import com.autoreply.app.platform.PlatformProfile

/**
 * [UiSurface] 的无障碍树实现（方案稿 4.1）。
 *
 * **这一层不写任何新判据**：每个方法都原样委托给 `NodeQuery`，返回的
 * `SurfaceResult` 只是把「值 + 来源 + 命中了什么」包起来。所以改前改后
 * 行为必须逐字节一致 —— 本步是结构重排，不是行为改动。
 *
 * 为什么把 `NodeQuery` 留在原地、而不是把它搬进来：见 [UiSurface] 的注释
 * （43 个 verify 脚本按 `NodeQuery.xxx` 的源码文本锚定）。这一层只是给
 * 上层一个「不依赖 Android 也能编译/单测」的接口面。
 */
class TreeSurface(private val profile: PlatformProfile) : UiSurface {

    private fun rectOf(node: AccessibilityNodeInfo): Rect =
        Rect().also { node.getBoundsInScreen(it) }

    override fun pageKind(root: AccessibilityNodeInfo?): PageKind {
        if (root == null) return PageKind.UNKNOWN
        // 先认聊天页（能读消息/能填框）；再认列表页；再认搜索页。
        if (NodeQuery.isChatPage(root, profile)) return PageKind.CHAT
        if (profile.listItem.isNotEmpty() && NodeQuery.listUnreadRow(root, profile) != null) {
            return PageKind.LIST
        }
        if (NodeQuery.messageListPage(root, profile)) return PageKind.LIST
        if (profile.searchInput.isNotEmpty() && NodeQuery.searchInputNode(root, profile) != null) {
            return PageKind.SEARCH
        }
        return PageKind.UNKNOWN
    }

    override fun messages(
        root: AccessibilityNodeInfo?,
        scrollToBottom: Boolean,
        keepTail: Boolean,
    ): SurfaceResult<List<ChatMessage>> {
        if (root == null) {
            return SurfaceResult(value = emptyList(), confidence = 0f, source = SurfaceSource.NONE)
        }
        val list = NodeQuery.readMessages(root, profile, scrollToBottom, keepTail)
        val evidence = if (list.isEmpty()) emptyList() else listOf("message: ${list.size} 条")
        return SurfaceResult(
            value = list,
            confidence = if (list.isEmpty()) 0f else 1f,
            source = if (list.isEmpty()) SurfaceSource.NONE else SurfaceSource.TREE,
            evidence = evidence,
        )
    }

    override fun inputBox(root: AccessibilityNodeInfo?): SurfaceResult<Rect?> {
        val node = if (root == null) null else NodeQuery.inputBox(root, profile)
        val rect = node?.let { rectOf(it) }
        return SurfaceResult(
            value = rect,
            confidence = if (rect != null) 1f else 0f,
            source = if (rect != null) SurfaceSource.TREE else SurfaceSource.NONE,
            evidence = if (rect != null) listOf("input: 命中输入框") else emptyList(),
        )
    }

    override fun sendButton(root: AccessibilityNodeInfo?): SurfaceResult<Rect?> {
        // 先看节点级的发送键（有文案/desc 的），再退到「输入框右侧那个方块」。
        val node = if (root == null) null else NodeQuery.findSendButton(root, profile)
        val rect = node?.let { rectOf(it) }
            ?: (if (root == null) null else NodeQuery.sendAnchor(root, profile)?.rect)
                ?.takeIf { it.width() > 0 && it.height() > 0 }
        return SurfaceResult(
            value = rect,
            confidence = if (rect != null) 1f else 0f,
            source = if (rect != null) SurfaceSource.TREE else SurfaceSource.NONE,
            evidence = if (rect != null) listOf("send: 命中发送键") else emptyList(),
        )
    }

    override fun profileSignature(): String = profile.pkg
}
