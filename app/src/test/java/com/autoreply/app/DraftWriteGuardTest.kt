package com.autoreply.app

import com.autoreply.app.ime.DraftWriteGuard
import org.junit.Assert.*
import org.junit.Test

class DraftWriteGuardTest {
    private fun accepts(text: String?, expected: String = "", start: Int = expected.length,
                        end: Int = start, offset: Int = 0, partial: Int = -1) =
        DraftWriteGuard.matches(text, offset, partial, start, end, expected)

    @Test fun emptyOnlyForNewOrDelayedWrite() {
        assertTrue(accepts(""))
        assertFalse(accepts("P0test", start = 6))
        assertFalse(accepts("P0test"))
        assertFalse(accepts(" "))
        assertFalse(accepts(null))
    }

    @Test fun exactChunkOnly() {
        assertTrue(accepts("abc", "abc"))
        assertFalse(accepts("P0testabc", "abc", 9))
        assertFalse(accepts("abc!", "abc"))
        assertFalse(accepts("abc", "abc", 1))
        assertFalse(accepts("abc", "abc", 3, 0))
    }

    @Test fun noPartialSnapshots() {
        assertFalse(accepts("", offset = 1))
        assertFalse(accepts("", partial = 0))
        assertFalse(accepts("abc", "abc", offset = 4))
    }
}
