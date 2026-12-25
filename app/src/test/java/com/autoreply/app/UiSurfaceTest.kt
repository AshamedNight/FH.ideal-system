package com.autoreply.app

import com.autoreply.app.platform.ChatMessage
import com.autoreply.app.platform.PlatformProfile
import com.autoreply.app.platform.surface.EmptySurface
import com.autoreply.app.platform.surface.PageKind
import com.autoreply.app.platform.surface.SurfaceResult
import com.autoreply.app.platform.surface.SurfaceSource
import com.autoreply.app.platform.surface.UiSurface
import org.junit.Assert.*
import org.junit.Test

/**
 * UiSurface 抽象（方案稿 4.1）的最小单测：**脱离 Android 运行时**跑通
 * 「空实现的 UiSurface」这条验收线。
 *
 * 这里故意只碰「接口 + 空实现」，不碰 TreeSurface —— 后者委托 NodeQuery，
 * 需要真实的 AccessibilityNodeInfo，属于沙盒回归的范围（`verify_mock_platform`）。
 */
class UiSurfaceTest {

    @Test fun emptySurfaceReadsNothingAndNeverCrashes() {
        val surface: UiSurface = EmptySurface()
        assertEquals(PageKind.UNKNOWN, surface.pageKind(null))

        val msgs = surface.messages(null)
        assertEquals(emptyList<ChatMessage>(), msgs.value)
        assertNotNull(msgs.value) // 空实现返回的是「空列表」，不是 null
        assertEquals(0f, msgs.confidence, 0f)
        assertEquals(SurfaceSource.NONE, msgs.source)

        assertNull(surface.inputBox(null).value)
        assertNull(surface.sendButton(null).value)
        assertEquals("", surface.profileSignature())
    }

    @Test fun emptySurfaceWithProfileKeepsSignatureButStillReadsNothing() {
        val profile = PlatformProfile(
            pkg = "com.autoreply.mockchat",
            label = "假平台",
            messageList = emptyList(),
            message = emptyList(),
            input = emptyList(),
            pageHint = emptyList(),
        )
        val surface = EmptySurface(profile)
        assertEquals("com.autoreply.mockchat", surface.profileSignature())
        assertEquals(PageKind.UNKNOWN, surface.pageKind(null))
        assertEquals(emptyList<ChatMessage>(), surface.messages(null).value)
        assertNull(surface.sendButton(null).value)
    }

    @Test fun surfaceResultDefaultsFollowValue() {
        val ok = SurfaceResult(value = listOf(1))
        assertEquals(1f, ok.confidence, 0f)
        val miss = SurfaceResult<Int>(value = null)
        assertEquals(0f, miss.confidence, 0f)
        assertNull(miss.value)
    }
}
