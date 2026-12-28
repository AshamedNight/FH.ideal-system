package com.autoreply.app

import android.app.Instrumentation
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.accessibility.AccessibilityNodeInfo
import com.autoreply.app.capture.CaptureService
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.Feature
import com.autoreply.app.core.Features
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

            // Real editor, no model: panel resize, accessibility fallback and delayed IME writes.
            onMain { check(editor().commitText("P0test", 1)) }
            await { contents() == "P0test" }
            onMain { check(ime.collapseForRead()) }
            Thread.sleep(500)
            onMain {
                check(contents() == "P0test")
                ime.restoreAfterRead()
                val write = com.autoreply.app.platform.TextWriter.write(service, profile, "fixture")
                check(write.draftProtected && !write.written && !write.pending && !write.viaIme)
                check(com.autoreply.app.platform.TextWriter.write(service, profile, "part2", true).draftProtected)
                check(!ime.commit("fixture", expectedPkg = pkg))
                check(!ime.commit("fixture", replaceFirst = true, expectedPkg = pkg))
                AutoReplyImeService.pendingPkg = pkg
                AutoReplyImeService.pendingAt = System.currentTimeMillis()
                AutoReplyImeService.pendingText = "delayed fixture"
                ime.onStartInputView(ime.currentInputEditorInfo, true)
                check(!AutoReplyImeService.hasPending())
            }
            Thread.sleep(600)
            onMain {
                check(contents() == "P0test")
                check(editor().deleteSurroundingText(6, 0))
            }
            await { contents() == "" }
            results.putString("ime_existing_draft", "PASS")

            panelCases(::shell)

            val normal = onMain { startRead() }.result()
            check(normal.draft.isNotBlank()) { "No mock draft: ${normal.note}" }
            check(onMain { !ime.isCollapsedForRead() })
            results.putString("ime_collapse_restore", "PASS")

            // Simulate a real platform that exposes bubbles but not a peer name.
            // The same window is not sufficient: require a matching non-assistant bubble.
            onMain {
                val current = root()
                val anonymous = profile.copy(peerName = emptyList())
                val initial = NodeQuery.readMessages(current, anonymous, scrollToBottom = false)
                check(initial.size == 1 && !initial.single().fromAssistant)
                val epoch = service.replyReadEpoch
                check(service.resumeReplyRoot(epoch, current.windowId, anonymous, "", initial) != null)
                val changed = initial.map { it.copy(text = "different conversation fixture") }
                check(service.resumeReplyRoot(epoch, current.windowId, anonymous, "", changed) == null)
                val reversed = initial.map { it.copy(fromOther = !it.fromOther) }
                check(service.resumeReplyRoot(epoch, current.windowId, anonymous, "", reversed) == null)
            }
            results.putString("ime_anonymous_anchor", "PASS")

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

    // Exercise the visible handle, not the temporary collapse used by ReplyRunner.
    private fun handle(label: String): android.widget.TextView? {
        val views = ArrayList<android.view.View>()
        ime.window.window?.decorView?.findViewsWithText(views, label, android.view.View.FIND_VIEWS_WITH_TEXT)
        return views.filterIsInstance<android.widget.TextView>().singleOrNull {
            it.isShown && it.isClickable && it.text.toString() == label && it.height > 0
        }
    }

    private fun editor() = checkNotNull(ime.currentInputConnection)
    private fun contents() = editor().getExtractedText(android.view.inputmethod.ExtractedTextRequest(), 0)?.text?.toString()
    private fun inputNode() = root().findAccessibilityNodeInfosByViewId("$pkg:id/et_input").single()

    private fun panelCases(shell: (String) -> String) {
        val typing = config.feature(Feature.TYPING_SIM)
        val draft = "P0test"
        val segments = "segment fixture in progress"
        try {
            for (mode in listOf("idle", "pending", "segmented")) {
                fun verify(stage: String) {
                    onMain {
                        check(peer() == "小鹿" && contents() == draft) { "$mode/$stage: draft changed" }
                        check(inputNode().text?.toString() == draft) { "$mode/$stage: editor mismatch" }
                    }
                }
                onMain {
                    check(ime.isInputViewShown && config.imePanelExpanded && !ime.isCollapsedForRead())
                    check(contents() == "" && !ime.isTyping() && !AutoReplyImeService.hasPending())
                    if (mode == "segmented") {
                        Features.set(context, Feature.TYPING_SIM, true)
                        check(ime.commit(segments, expectedPkg = pkg) && ime.isTyping(pkg))
                    }
                }
                if (mode == "segmented") await { !contents().isNullOrEmpty() }
                onMain {
                    // Replace a real partial commit before the next scheduled chunk can run.
                    if (mode == "segmented") {
                        val prefix = checkNotNull(contents())
                        check(ime.isTyping(pkg) && prefix.isNotEmpty() && segments.startsWith(prefix) && prefix != segments)
                        check(editor().setSelection(0, prefix.length))
                    }
                    check(editor().commitText(draft, 1) && contents() == draft)
                    if (mode == "pending") {
                        AutoReplyImeService.pendingPkg = pkg
                        AutoReplyImeService.pendingAt = System.currentTimeMillis()
                        AutoReplyImeService.pendingText = "delayed fixture"
                    }
                    check(checkNotNull(handle("收起")).performClick())
                }
                await { ime.isInputViewShown && !config.imePanelExpanded && handle("展开") != null && !ime.isTyping() }
                verify("collapsed")
                onMain {
                    check(AutoReplyImeService.hasPending() == (mode == "pending"))
                    ime.requestHideSelf(0)
                }
                await { !ime.isInputViewShown && peer() == "小鹿" }
                verify("hidden")
                val old = onMain {
                    check(AutoReplyImeService.hasPending() == (mode == "pending"))
                    editor()
                }
                // Bring back the same task and EditText. A mere keyboard show can reuse the connection.
                shell("input keyevent KEYCODE_HOME")
                await { ime.currentInputEditorInfo?.packageName != pkg || !ime.currentInputStarted }
                check("Status: ok" in shell("am start -W -f 0x20000000 -n $pkg/com.mock.chat.MainActivity"))
                await { peer() == "小鹿" }
                onMain { check(inputNode().performAction(AccessibilityNodeInfo.ACTION_CLICK)) }
                await { ime.isInputViewShown && ime.boundPackage() == pkg && ime.currentInputConnection !== old && handle("展开") != null }
                verify("rebound")
                onMain {
                    check(!AutoReplyImeService.hasPending() && !ime.isTyping())
                    check(checkNotNull(handle("展开")).performClick())
                }
                await { config.imePanelExpanded && handle("收起") != null }
                // Cover onStartInput's 350 ms retry and any remaining typing callbacks.
                repeat(7) { Thread.sleep(100); verify("expanded") }
                onMain {
                    check(!AutoReplyImeService.hasPending() && !ime.isTyping())
                    check(editor().setSelection(draft.length, draft.length))
                    check(editor().deleteSurroundingText(draft.length, 0))
                }
                await { contents() == "" }
                results.putString("ime_panel_$mode", "PASS")
            }
        } finally {
            onMain { Features.set(context, Feature.TYPING_SIM, typing) }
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
