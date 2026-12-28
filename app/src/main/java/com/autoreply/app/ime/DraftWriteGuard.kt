package com.autoreply.app.ime

/** 只接受完整、未选中、光标在末尾的精确快照。空格也是用户输入。 */
internal object DraftWriteGuard {
    fun matches(text: CharSequence?, offset: Int, partialStart: Int, start: Int, end: Int, expected: String) =
        text != null && offset == 0 && partialStart == -1 && start == expected.length &&
            end == start && text.toString() == expected
}
