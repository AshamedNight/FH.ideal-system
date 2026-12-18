package com.mock.chat

/**
 * chatSoul：Soul 真机 dump 重建场景专用的 flavor。
 *
 * 手绘界面的 id 复用公共 ids.xml 里的那套（A/B 的名字），只是为了 MainActivity 能编译；
 * 真正给主 App 命中 Soul profile 的是 SceneView 按 dump 重建出来的界面
 * （assets/scenes/cn_soulapp_android.json + ids_gen.xml 里的 #list_conversation /
 * #tv_content / #et_sendmessage / #tv_title）。
 *
 * applicationId 直接用真平台的 `cn.soulapp.android`：主 App 是按包名去 profiles.json
 * 取选择器的，换别的包名就跑的是别的平台配置，等于没验 Soul。
 * 装它会和真 Soul 冲突（同一台机器只能留一个），所以只在本机模拟器上用。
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

    const val SEND_TEXT = "发送"
    const val NEXT_TEXT = "下一个未读"
    const val NEXT_DESC = "下一个未读"
    const val INPUT_HINT = "说点什么…"

    /** 从 dumps/soul聊天页-有消息.txt 生成（tools/mock_from_dump.py --write）。 */
    const val SCENE_ASSET = "cn_soulapp_android"

    const val LABEL = "Soul（真机 dump 重建场景）"
}
