package com.autoreply.app.core.llm

import java.util.Locale

/**
 * 表情短码与英文词还原工具。
 *
 * 解决真机现象（2026-12-01 同城夜聊截图）：
 * 对方发送月亮表情（🌙 或平台短码 `[moon]` / `:moon:`），
 * 模型受「不用表情符号」约束或短码影响，把月亮写成了英文单词 `moon`
 * （如 `moon我可以，moon绿泡泡不行`），而不是发回真正的 `🌙`。
 *
 * 三层处理（单点维护，供读屏与生成两侧共用）：
 *   1. [normalizeShortcodes]：把明确带定界符的英文短码（`:moon:`、`[moon]`、`/:moon`）转成标准 Unicode 表情；
 *   2. [containsEmoji]：判断文本是否包含真实表情（含 `[表情]` 占位符或 Unicode 表情）；
 *   3. [restorePeerEmojiWords]：当对方近期消息里发过某表情（如 `🌙`）且原文没写过对应英文词，
 *      而模型输出在中文语境里冒出了该英文词（如 `moon`）时，直接还原回对方所发的表情符号。
 */
object EmojiTokens {

    private val SHORTCODE_TO_EMOJI: Map<String, String> = mapOf(
        "moon" to "🌙",
        "crescent_moon" to "🌙",
        "full_moon" to "🌕",
        "new_moon" to "🌑",
        "sun" to "☀️",
        "sunny" to "☀️",
        "star" to "⭐",
        "star2" to "🌟",
        "heart" to "❤️",
        "red_heart" to "❤️",
        "broken_heart" to "💔",
        "rose" to "🌹",
        "smile" to "😊",
        "blush" to "😊",
        "grin" to "😁",
        "joy" to "😂",
        "laugh" to "😂",
        "laughing" to "😆",
        "rofl" to "🤣",
        "wink" to "😉",
        "kiss" to "😘",
        "kissing_heart" to "😘",
        "hug" to "🤗",
        "cry" to "😢",
        "sob" to "😭",
        "sweat_smile" to "😅",
        "thinking" to "🤔",
        "angry" to "😠",
        "rage" to "😡",
        "sleepy" to "😪",
        "zzz" to "💤",
        "wave" to "👋",
        "ok" to "👌",
        "ok_hand" to "👌",
        "thumbsup" to "👍",
        "+1" to "👍",
        "clap" to "👏",
        "fire" to "🔥",
        "coffee" to "☕",
        "beer" to "🍺",
        "cake" to "🎂",
        "gift" to "🎁",
        "100" to "💯",
    )

    private data class EmojiWordGroup(
        val emojis: List<String>,
        val words: List<String>,
    )

    /**
     * 仅收录会因表情被模型直译成英文的常见意象词；
     * 刻意排除 `ok` / `hi` / `no` 这类日常中英混用高频词，避免误替换正常口语。
     */
    private val WORD_GROUPS: List<EmojiWordGroup> = listOf(
        EmojiWordGroup(
            listOf("🌙", "🌕", "🌖", "🌗", "🌘", "🌑", "🌒", "🌓", "🌔", "🌛", "🌜", "🌝", "🌚"),
            listOf("moon"),
        ),
        EmojiWordGroup(listOf("☀️", "🌞"), listOf("sun", "sunny")),
        EmojiWordGroup(listOf("⭐", "🌟"), listOf("star")),
        EmojiWordGroup(listOf("❤️", "❤", "💕", "💗", "💖", "💘", "💓"), listOf("heart")),
        EmojiWordGroup(listOf("🌹"), listOf("rose")),
        EmojiWordGroup(listOf("😂", "🤣"), listOf("laugh", "joy")),
        EmojiWordGroup(listOf("😊", "🙂", "😁", "😄"), listOf("smile")),
        EmojiWordGroup(listOf("😭", "😢"), listOf("cry", "sob")),
        EmojiWordGroup(listOf("😘"), listOf("kiss")),
        EmojiWordGroup(listOf("🤗"), listOf("hug")),
        EmojiWordGroup(listOf("👋"), listOf("wave")),
        EmojiWordGroup(listOf("🔥"), listOf("fire")),
        EmojiWordGroup(listOf("👍"), listOf("thumbsup")),
        EmojiWordGroup(listOf("😴", "😪", "💤"), listOf("sleepy", "zzz")),
    )

    private val DELIMITED_SHORTCODE = Regex(
        """(?::([a-zA-Z0-9_+]{2,20}):|\[([a-zA-Z0-9_+]{2,20})\]|/:([a-zA-Z0-9_+]{2,20})(?![a-zA-Z0-9_]))"""
    )
    private val CJK_CHAR = Regex("[\u4E00-\u9FFF]")
    private val EMOJI_CHAR = Regex("[\uD83C-\uDBFF\uDC00-\uDFFF\u2600-\u27BF\u2B50]")

    /** 把 `:moon:`、`[moon]`、`/:moon` 这类明确带定界符的英文表情短码转成真实 Unicode 表情。 */
    fun normalizeShortcodes(text: String): String {
        if (text.isEmpty()) return text
        return DELIMITED_SHORTCODE.replace(text) { m ->
            val rawKey = m.groupValues[1]
                .ifEmpty { m.groupValues[2].ifEmpty { m.groupValues[3] } }
                .lowercase(Locale.ROOT)
                .removePrefix("emoji_")
            SHORTCODE_TO_EMOJI[rawKey] ?: m.value
        }
    }

    /** 文本里是否包含表情（含读屏合成的 `[表情]` 或任意 Unicode 表情符号）。 */
    fun containsEmoji(text: String): Boolean {
        if (text.isEmpty()) return false
        return text.contains("[表情]") || EMOJI_CHAR.containsMatchIn(text)
    }

    /**
     * 生成输出兜底：
     * 1. 先把模型偶发吐出的 `:moon:` / `[moon]` 短码还原为真实表情；
     * 2. 若对方近期消息里发过某表情（如 `🌙`）且对方原文里并未出现其英文词（如 `moon`），
     *    而回复在中文语境里出现了孤立的英文词 `moon`，则还原回对方发的那个表情符号。
     */
    fun restorePeerEmojiWords(reply: String, peerRecentText: String): String {
        var out = normalizeShortcodes(reply)
        if (out.isEmpty() || peerRecentText.isEmpty()) return out
        if (!CJK_CHAR.containsMatchIn(out)) return out

        for (group in WORD_GROUPS) {
            val peerEmoji = group.emojis.firstOrNull { peerRecentText.contains(it) } ?: continue
            for (word in group.words) {
                val pattern = Regex(
                    "(?<![A-Za-z])" + Regex.escape(word) + "(?![A-Za-z])",
                    RegexOption.IGNORE_CASE,
                )
                if (pattern.containsMatchIn(peerRecentText)) continue
                if (pattern.containsMatchIn(out)) {
                    out = pattern.replace(out) { peerEmoji }
                }
            }
        }
        return out
    }
}
