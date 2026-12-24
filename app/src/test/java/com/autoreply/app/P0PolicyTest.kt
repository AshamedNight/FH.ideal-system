package com.autoreply.app

import com.autoreply.app.core.guard.DraftRisk
import com.autoreply.app.core.llm.LlmClient
import com.autoreply.app.core.llm.ReplyRequest
import com.autoreply.app.platform.ReadDelay
import org.junit.Assert.*
import org.junit.Test

class P0PolicyTest {
    @Test fun readSuspendsAndRefreshesOnlyWhenResumed() {
        val queue = ArrayDeque<() -> Unit>()
        val delay = ReadDelay { ms, resume -> assertEquals(450L, ms); queue.add(resume) }
        val events = mutableListOf<String>()
        var valid = true
        delay.start({ events.add("done:${it.getOrThrow()}") }) {
            events.add("collapse")
            delay.after(450) { if (valid) "old chat" else null }
        }
        assertEquals(listOf("collapse"), events)
        valid = false
        events.add("UI event")
        queue.removeFirst()()
        assertEquals(listOf("collapse", "UI event", "done:null"), events)
    }

    @Test fun retryOnlyOnBudgetExhaustionAndOnlyOnceAcrossRewrites() {
        val b = ReplyRequest.Budget()
        val caps = mutableListOf<Int>()
        val empty = LlmClient.Result.Err("fixture", true, "length", 13, 6)
        assertEquals("answer", (b.request(false) {
            caps.add(it); if (it == 400) empty else LlmClient.Result.Ok("answer", 13, 4)
        } as LlmClient.Result.Ok).text)
        assertEquals(empty, b.request(true) { caps.add(it); empty })
        assertEquals(listOf(400, 800, 600), caps)
        assertEquals(3, b.calls)
        assertEquals(39, b.inputTokens)
        assertEquals(16, b.outputTokens)
        for (reason in listOf("", "stop", "content_filter")) {
            val noRetry = ReplyRequest.Budget()
            val error = empty.copy(finishReason = reason)
            assertEquals(error, noRetry.request(false) { error })
            assertEquals(1, noRetry.calls)
        }
    }

    @Test fun draftPolicyDistinguishesConversationFromTransaction() {
        for (s in listOf("那肯定呀", "这碗面才15块", "这件多少钱呀", "这家价格挺合理", "那份工作月薪8000元", "昨天买的奶茶15块")) {
            assertTrue(s, DraftRisk.classify(s).fillable)
        }
        for (s in listOf("请先转账", "先给我转账", "请交定金200元", "一口价99元", "给你报价200元", "我保证你录用", "承诺赔偿", "包退包换")) {
            assertFalse(s, DraftRisk.classify(s).fillable)
        }
    }
}
