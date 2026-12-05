package com.mock.chat

/**
 * A/B 两个 flavor 的差异**只在这一个文件里**，而且每个 flavor 各一份。
 *
 * 为什么不做成 BuildConfig 开关去 if/else：id 是资源，不同名字就是不同资源，
 * 分支写在公共代码里会让「这个 flavor 到底用哪个 id」变得要靠运行时才能确定，
 * 而拼错 id 在编译期也不会报（`R.id` 是两个都存在的单个值，绑错只是读不到节点）。
 * 分文件之后，改错只能在 CI 上编译失败 —— 那是最早能发现的位置。
 */
object Skin {

    val titleId = R.id.tv_title
    val listId = R.id.ll_messages
    val bubbleLeftId = R.id.left_bubble
    val bubbleRightId = R.id.right_bubble
    val textLeftId = R.id.left_content
    val textRightId = R.id.right_content
    val quoteId = R.id.quote_box
    val inputId = R.id.et_input
    val sendId = R.id.btn_send
    val nextId = R.id.tv_next

    /** 发送按钮文案。A 是干净的两字，B 是「发送(1)」—— 后者压前缀规则。 */
    const val SEND_TEXT = "发送"
    const val NEXT_TEXT = "下一个未读"
    const val NEXT_DESC = "下一个未读"
    const val INPUT_HINT = "说点什么…"

    /** 给人看的 flavor 名，只出现在沙盒自己的控制台标题里。 */
    /** 按 dump 重建界面时读的场景文件（assets/scenes/$name.json，由 tools/mock_from_dump.py 生成）。 */
    const val SCENE_ASSET = "com_mock_chat_a"

    const val LABEL = "A（仿爱聊：左右 id 分明、发送按钮有 id）"
}
