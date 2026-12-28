package com.autoreply.app

import com.autoreply.app.platform.PlatformProfile
import com.autoreply.app.platform.Selector
import com.autoreply.app.platform.surface.ProfileFingerprint
import org.junit.Assert.*
import org.junit.Test

/**
 * 版本指纹 + 安全模式（方案稿 4.3，审稿 P1 #3）的纯逻辑单测。
 *
 * 只测 `ProfileFingerprint`（不碰 Android 的 PackageManager / SharedPreferences）——
 * 那一层由 `ProfileFingerprintStore` 封装，属于真机/沙盒回归的范围。
 */
class ProfileFingerprintTest {

    @Test fun targetsOnlyControlPreselection() {
        assertTrue(ProfileFingerprint.preselect("a", emptySet(), false))
        assertTrue(ProfileFingerprint.preselect("a", setOf("a"), false))
        assertFalse(ProfileFingerprint.preselect("b", setOf("a"), false))
        assertFalse(ProfileFingerprint.preselect("a", setOf("a"), true))
    }

    @Test fun newPlatformsIndependentOfConfirmedOnes() {
        assertFalse(ProfileFingerprint.needsPrompt("1", "1", null))
        assertTrue(ProfileFingerprint.needsPrompt("2", "", null))
        assertFalse(ProfileFingerprint.needsPrompt("", "", null))
    }

    @Test fun skippedAndRevokedStayQuiet() {
        assertFalse(ProfileFingerprint.needsPrompt("1", "", "1"))
        assertFalse(ProfileFingerprint.needsPrompt("2", "", "1"))
        assertFalse(ProfileFingerprint.needsPrompt("2", "", ""))
    }

    @Test fun upgradesPromptOncePerVersion() {
        assertTrue(ProfileFingerprint.needsPrompt("2", "1", null))
        assertFalse(ProfileFingerprint.needsPrompt("2", "1", "2"))
        assertTrue(ProfileFingerprint.needsPrompt("3", "1", "2"))
    }

    @Test fun initialOnlyAcceptsUnchangedNonemptySelection() {
        val selected = mapOf("a" to "1", "b" to "2")
        assertTrue(ProfileFingerprint.matchesSelection(selected, selected + ("new" to "3")))
        assertTrue(ProfileFingerprint.matchesSelection(selected - "a", selected))
        assertFalse(ProfileFingerprint.matchesSelection(emptyMap(), selected))
        assertFalse(ProfileFingerprint.matchesSelection(selected, selected - "a"))
        assertFalse(ProfileFingerprint.matchesSelection(selected, selected + ("b" to "3")))
    }

    private fun profile(
        pkg: String = "com.autoreply.mockchat",
        label: String = "假平台",
        message: List<Selector> = listOf(Selector("viewId", "msg")),
        input: List<Selector> = listOf(Selector("viewId", "et")),
        send: List<Selector> = emptyList(),
        pageHint: List<Selector> = emptyList(),
        exclude: List<String> = emptyList(),
        inputPlaceholder: List<String> = emptyList(),
        sendEdgeTap: Boolean = false,
        clipboardPreferred: Boolean = false,
    ) = PlatformProfile(
        pkg = pkg,
        label = label,
        messageList = emptyList(),
        message = message,
        input = input,
        pageHint = pageHint,
        exclude = exclude,
        send = send,
        inputPlaceholder = inputPlaceholder,
        sendEdgeTap = sendEdgeTap,
        clipboardPreferred = clipboardPreferred,
    )

    @Test fun configFingerprintIsStableAcrossCalls() {
        val p = profile()
        assertEquals(ProfileFingerprint.configFingerprint(p), ProfileFingerprint.configFingerprint(p))
        assertEquals(24, ProfileFingerprint.configFingerprint(p).length) // 6 段 × 8 位十六进制
    }

    @Test fun configFingerprintIgnoresLabel() {
        assertEquals(
            ProfileFingerprint.configFingerprint(profile(label = "甲")),
            ProfileFingerprint.configFingerprint(profile(label = "乙")),
        )
    }

    @Test fun configFingerprintChangesWithSelectors() {
        assertNotEquals(
            ProfileFingerprint.configFingerprint(profile()),
            ProfileFingerprint.configFingerprint(profile(message = listOf(Selector("viewId", "msg2")))),
        )
        assertNotEquals(
            ProfileFingerprint.configFingerprint(profile()),
            ProfileFingerprint.configFingerprint(profile(input = listOf(Selector("className", "android.widget.EditText")))),
        )
    }

    @Test fun configFingerprintChangesWithWriteSwitches() {
        assertNotEquals(
            ProfileFingerprint.configFingerprint(profile()),
            ProfileFingerprint.configFingerprint(profile(sendEdgeTap = true)),
        )
        assertNotEquals(
            ProfileFingerprint.configFingerprint(profile()),
            ProfileFingerprint.configFingerprint(profile(exclude = listOf("为保障用户沟通安全"))),
        )
        assertNotEquals(
            ProfileFingerprint.configFingerprint(profile()),
            ProfileFingerprint.configFingerprint(profile(inputPlaceholder = listOf("和Ta聊一聊~"))),
        )
        // 只改了平台之间的「读侧降级」开关：不影响写，但也是配置事实 → 指纹变
        assertNotEquals(
            ProfileFingerprint.configFingerprint(profile()),
            ProfileFingerprint.configFingerprint(profile(clipboardPreferred = true)),
        )
    }

    @Test fun runtimeFingerprintJoinsNameAndCode() {
        assertEquals("1.2.3|45", ProfileFingerprint.runtimeFingerprint("1.2.3", 45L))
        assertEquals("", ProfileFingerprint.runtimeFingerprint(null, null))
        assertEquals("", ProfileFingerprint.runtimeFingerprint("", null))
        assertEquals("?|45", ProfileFingerprint.runtimeFingerprint(null, 45L))
        assertEquals("1.2.3|?", ProfileFingerprint.runtimeFingerprint("1.2.3", null))
    }

    @Test fun verdictUnknownWhenNoRuntime() {
        val v = ProfileFingerprint.verdict(profile(), "", "1.0|1")
        assertEquals(ProfileFingerprint.Mode.UNKNOWN, v.mode)
        assertTrue(v.hint.contains("只读"))
        assertFalse(v.mode.canWrite())
    }

    @Test fun verdictUnknownWhenNoBaseline() {
        val v = ProfileFingerprint.verdict(profile(), "1.2.3|45", "")
        assertEquals(ProfileFingerprint.Mode.UNKNOWN, v.mode)
        assertEquals("1.2.3|45", v.runtime)
        assertEquals("", v.baseline)
        assertFalse(v.mode.canWrite())
    }

    @Test fun verdictWriteWhenRuntimeMatchesBaseline() {
        val v = ProfileFingerprint.verdict(profile(), "1.2.3|45", "1.2.3|45")
        assertEquals(ProfileFingerprint.Mode.WRITE, v.mode)
        assertEquals("", v.hint)
        assertTrue(v.mode.canWrite())
    }

    @Test fun verdictReadOnlyWhenVersionChanged() {
        val v = ProfileFingerprint.verdict(profile(), "1.3.0|46", "1.2.3|45")
        assertEquals(ProfileFingerprint.Mode.READ_ONLY, v.mode)
        assertTrue(v.hint.contains("版本变了"))
        assertTrue(v.hint.contains("只读不写"))
        assertFalse(v.mode.canWrite())
        assertEquals("1.2.3|45", v.baseline)
        assertEquals("1.3.0|46", v.runtime)
    }

    @Test fun confirmationRequiresSameConfiguredPackageAndVersion() {
        val p = profile()
        assertTrue(ProfileFingerprint.canConfirm(p.pkg, "a", p, "a"))
        assertFalse(ProfileFingerprint.canConfirm(p.pkg, "a", p, "b"))
        assertFalse(ProfileFingerprint.canConfirm(p.pkg, "", p, ""))
        assertFalse(ProfileFingerprint.canConfirm(p.pkg, "a", null, "a"))
        assertFalse(ProfileFingerprint.canConfirm("other", "a", p, "a"))
    }

    @Test fun deliveryRejectsLateApprovalRevocationAndUpgrade() {
        val p = profile()
        val off = ProfileFingerprint.verdict(p, "a", "")
        val on = ProfileFingerprint.verdict(p, "a", "a")
        assertFalse(ProfileFingerprint.forDelivery(off, on).mode.canWrite())
        assertFalse(ProfileFingerprint.forDelivery(on, off).mode.canWrite())
        assertFalse(ProfileFingerprint.forDelivery(on, ProfileFingerprint.verdict(p, "b", "a")).mode.canWrite())
        assertFalse(ProfileFingerprint.forDelivery(on, ProfileFingerprint.verdict(p, "b", "b")).mode.canWrite())
        assertTrue(ProfileFingerprint.forDelivery(on, on).mode.canWrite())
    }

    @Test fun canWriteOnlyForWriteMode() {
        assertTrue(ProfileFingerprint.Mode.WRITE.canWrite())
        assertFalse(ProfileFingerprint.Mode.READ_ONLY.canWrite())
        assertFalse(ProfileFingerprint.Mode.UNKNOWN.canWrite())
    }
}
