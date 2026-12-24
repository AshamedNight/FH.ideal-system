package com.autoreply.app

import android.app.Instrumentation
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.accessibility.AccessibilityNodeInfo
import com.autoreply.app.capture.CaptureService
import com.autoreply.app.core.AppConfig
import com.autoreply.app.ime.AutoReplyImeService
import com.autoreply.app.platform.NodeQuery
import com.autoreply.app.platform.Profiles
import com.autoreply.app.platform.ReadDelay
import com.autoreply.app.platform.ReplyRunner
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/** Actual IME, accessibility service and mock chat windows. No production package or model. */
internal class ImeScenario(private val test: Instrumentation, private val results: Bundle) {
    private val context = test.targetContext
    private val config = AppConfig(context)
    private val pkg = "com.mock.chat.a"
    private val service get() = checkNotNull(CaptureService.instance)
    private val ime get() = checkNotNull(AutoReplyImeService.instance)
    private val profile get() = checkNotNull(Profiles.forPackage(pkg))
    private val main = Handler(Looper.getMainLooper())

    fun run() {
        check(context.packageName == "com.autoreply.app.p0test")
        config.level = AppConfig.LEVEL_FILL_ONLY
        config.llmBaseUrl = "mock"
        config.targetPackages = listOf(pkg)
        config.clipboardOnly = false
        config.imePanelExpanded = true
        val automation = test.getUiAutomation(android.app.UiAutomation.FLAG_DONT_SUPPRESS_ACCESSIBILITY_SERVICES)
        check(android.os.Build.FINGERPRINT.contains("generic") || android.os.Build.MODEL.contains("sdk", ignoreCase = true))
        check(config.llmBaseUrl == "mock")
        fun shell(command: String) = android.os.ParcelFileDescriptor.AutoCloseInputStream(
            automation.executeShellCommand(command)
        ).bufferedReader().use { it.readText().trim() }
        val keys = listOf("enabled_accessibility_services", "accessibility_enabled", "enabled_input_methods",
            "default_input_method", "show_ime_with_hard_keyboard")
        val previous = keys.associateWith { shell("settings get secure $it") }
        check(previous["enabled_accessibility_services"] in listOf("null", "")) { "Use a clean emulator" }
        val keyboard = "${context.packageName}/com.autoreply.app.ime.AutoReplyImeService"
        try {
            shell("settings put secure enabled_accessibility_services ${context.packageName}/com.autoreply.app.capture.CaptureService")
            shell("settings put secure accessibility_enabled 1")
            shell("settings put secure show_ime_with_hard_keyboard 1")
            shell("ime enable $keyboard")
            shell("ime set $keyboard")
            await { CaptureService.instance != null }
            check("Status: ok" in shell("am start -W -S -n $pkg/com.mock.chat.MainActivity --ez p0Ime true"))
            await { peer() == "小鹿" }
            val box = onMain {
                android.graphics.Rect().also {
                    root().findAccessibilityNodeInfosByViewId("$pkg:id/et_input").single().getBoundsInScreen(it)
                }
            }
            shell("input tap ${box.centerX()} ${box.centerY()}")
            await { AutoReplyImeService.instance?.isInputViewShown == true && peer() == "小鹿" }
            val count = onMain { NodeQuery.readMessages(root(), profile, scrollToBottom = false).size }
            check(count == 1) { "Expected one visible message, got $count" }

            val normal = onMain { startRead() }.result()
            check(normal.draft.isNotBlank()) { "No mock draft: ${normal.note}" }
            check(onMain { !ime.isCollapsedForRead() })
            results.putString("ime_collapse_restore", "PASS")

            val stale = onMain { startRead().also { nextChat() } }.result()
            check(stale.note.contains("取消") && stale.draft.isEmpty() && !stale.filled) { stale.note }
            check(onMain { peer() == "小林" && !ime.isCollapsedForRead() })
            results.putString("ime_chat_switch", "PASS")

            val (stopped, restarted) = onMain {
                val old = startRead()
                service.stopBatch("P0 IME test stop")
                old to startRead(expectCollapse = false)
            }
            val old = stopped.result()
            check(old.note.contains("取消") && old.draft.isEmpty() && !old.filled) { old.note }
            val new = restarted.result()
            check(new.draft.isNotBlank()) { "Restart did not produce a mock draft: ${new.note}" }
            check(onMain { !ime.isCollapsedForRead() })
            results.putString("ime_stop_restart", "PASS")

            onMain { nextChat() }
            await { peer() == "小雨" }
            val scroll = Pending<Result<NodeQuery.PeerSearch?>>()
            onMain {
                check(ime.collapseForRead())
                val delay = ReadDelay { ms, task -> main.postDelayed({ task() }, ms) }
                delay.start<NodeQuery.PeerSearch?>(scroll::complete) {
                    try {
                        val r = checkNotNull(delay.after(450) { root() })
                        android.util.Log.i("P0Ime", "scroll: read initial window")
                        val initial = NodeQuery.readMessages(r, profile, scrollToBottom = false)
                        check(initial.isNotEmpty() && initial.none { it.fromOther }) { "Bad scroll fixture: ${initial.size} rows" }
                        val epoch = service.replyReadEpoch
                        android.util.Log.i("P0Ime", "scroll: start ${initial.size} rows")
                        NodeQuery.searchPeerWord(r, profile, initial) {
                            android.util.Log.i("P0Ime", "scroll: wait for fresh window")
                            delay.after(250) { service.resumeReplyRoot(epoch, r.windowId, profile, "小雨", initial) }
                        }
                    } finally { ime.restoreAfterRead() }
                }
            }
            val found = checkNotNull(scroll.result().getOrThrow()) { "Lost chat while scrolling" }
            check(found.pages > 0 && found.hasPeerWord && found.messages.any { it.text == "上页的消息" }) { "pages=${found.pages}, top=${found.hitTop}, peer=${found.hasPeerWord}" }
            check(onMain { !ime.isCollapsedForRead() })
            results.putString("ime_scroll_reread", "PASS (${found.pages} pages)")
        } finally {
            shell("am force-stop $pkg")
            previous.forEach { (key, value) ->
                if (value == "null") shell("settings delete secure $key")
                else shell("settings put secure $key $value")
            }
        }
    }

    private fun root() = checkNotNull(service.targetRoot()) { "Mock chat window unavailable" }
    private fun peer(): String = CaptureService.instance?.targetRoot()?.let { NodeQuery.peerName(it, profile) }.orEmpty()
    private fun nextChat() {
        val next = root().findAccessibilityNodeInfosByViewId("$pkg:id/tv_next").single { it.isVisibleToUser }
        check(next.performAction(AccessibilityNodeInfo.ACTION_CLICK))
    }

    private fun startRead(expectCollapse: Boolean = true): Pending<ReplyRunner.Result> {
        val pending = Pending<ReplyRunner.Result>()
        ReplyRunner(service, config).runOnce(manual = true, onDone = pending::complete)
        if (expectCollapse) check(ime.isCollapsedForRead()) { "IME never collapsed" }
        return pending
    }

    private fun await(ready: () -> Boolean) {
        repeat(100) { if (onMain(ready)) return; Thread.sleep(100) }
        error(onMain { "Timed out: service=${CaptureService.instance != null}, IME=${AutoReplyImeService.instance?.isInputViewShown}, peer=${peer()}" })
    }

    private fun <T> onMain(action: () -> T): T {
        var result: Result<T>? = null
        test.runOnMainSync { result = runCatching(action) }
        return checkNotNull(result).getOrThrow()
    }

    private class Pending<T> {
        private val done = CountDownLatch(1)
        private var value: T? = null
        fun complete(result: T) { value = result; done.countDown() }
        @Suppress("UNCHECKED_CAST")
        fun result(): T { check(done.await(60, TimeUnit.SECONDS)) { "Read did not complete" }; return value as T }
    }
}
