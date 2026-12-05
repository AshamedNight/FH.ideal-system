package com.mock.chat

/**
 * B 的差异（见 chatA 那份的注释）。
 *
 * B 故意让**发送按钮没有任何 id**、文案是「发送(1)」：
 * 主 App 的 `findSendButton` 在没有 send 选择器时会按文案兜底
 * （长度 ≤ 8、不以「发送中/发送失败/重新发送」开头、以「发送」或 send 开头）。
 * 「发送(1)」正好同时满足"带括号的变体"和"长度上限"，是这条兜底最容易被改坏的地方。
 */
object Skin {

    val titleId = R.id.title_name
    val listId = R.id.msg_list
    val bubbleLeftId = R.id.left_msg_bubble
    val bubbleRightId = R.id.right_msg_bubble
    val textLeftId = R.id.left_msg_text
    val textRightId = R.id.right_msg_text
    val quoteId = R.id.quote_ref
    val inputId = R.id.input_box
    val sendId = R.id.send_btn
    val nextId = R.id.nav_next

    const val SEND_TEXT = "发送(1)"
    const val NEXT_TEXT = "下一个未读 >>"
    const val NEXT_DESC = "下一个未读会话"
    const val INPUT_HINT = "输入消息"

    /** 按 dump 重建界面时读的场景文件（assets/scenes/$name.json，由 tools/mock_from_dump.py 生成）。 */
    const val SCENE_ASSET = "com_mock_chat_b"

    const val LABEL = "B（仿他趣：id 全换名、发送按钮只能靠文案认）"
}
