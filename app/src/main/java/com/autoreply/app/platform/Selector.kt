package com.autoreply.app.platform

import android.content.Context
import android.graphics.Rect
import android.view.accessibility.AccessibilityNodeInfo
import org.json.JSONObject

/**
 * 一个查找条件。按 by 分四种策略，配 [pick] 决定同类节点有多个时取第几个。
 *
 * 稳定性排序（从高到低）：
 *   viewId     语义化 id，最稳，但很多 App 做了资源混淆，变成 1-3 个字符的短名
 *   className  结构锚点，App 改版通常不动
 *   contentDesc 无障碍描述，视障适配好的 App 才有
 *   text       最脆，但也是最容易一眼认出来的
 */
data class Selector(
    val by: String,
    val value: String,
    val pick: String = "first",
) {
    fun matches(node: AccessibilityNodeInfo): Boolean = when (by) {
        // 抖音这类 App 的 viewIdResourceName 形如 com.ss.android.ugc.aweme:id/jbj，
        // 配置里只写短名，比较时取最后一段 —— 写全名的话换渠道包就失效。
        "viewId" -> node.viewIdResourceName?.substringAfterLast('/') == value
        "viewIdEnds" -> node.viewIdResourceName?.endsWith(value) == true
        // 一条选择器匹配多个 id（逗号分隔）。
        //
        // 为什么需要：左右气泡常常是**不同的 id**（爱聊：对方 #left_iv_text /
        // #left_tv，自己 #right_tv）。而 readMessages 命中第一种选择器就停，
        // 拆成三条也只能拿到其中一侧 —— 拿不到"我发的"，
        // 发送确认（SentTracker 数我方条数）就永远为 0，配额不涨、断句不推进。
        // 合在一条里，一次遍历左右都收，方向仍由水平位置判断。
        "viewIdIn" -> {
            val name = node.viewIdResourceName?.substringAfterLast('/') ?: ""
            value.split(',').any { name == it.trim() }
        }
        "className" -> node.className?.toString() == value
        "text" -> node.text?.toString()?.trim() == value
        "textContains" -> node.text?.toString()?.contains(value) == true
        "contentDesc" -> node.contentDescription?.toString() == value
        // 图标按钮的唯一线索常常只有 contentDescription（无障碍描述），
        // 比如那个悬浮的「下一个未读 >>」——图上是个纯图标，text 是空的。
        // 用 contains 而不是全等：各家写法不统一（"下一个未读"/"下一个未读会话"）。
        "contentDescContains" -> node.contentDescription?.toString()?.contains(value) == true
        else -> false
    }
}

/**
 * 一条消息。
 *
 * [fromOther] 决定"要不要回"：只有对方说的才触发回复。
 * 判定依据是节点在屏幕上的水平位置 —— 对方靠左、自己靠右。
 * 这是各聊天 App 最通用的信号，比找"头像在左还是右"稳得多。
 */
data class ChatMessage(
    val text: String,
    val fromOther: Boolean,
    val rect: Rect,
    /**
     * 这条对方消息是否带有平台代发/小助手来源标签（如「来自缘分小助手」「自动打招呼」）。
     * 标签本身仍按系统提示过滤不进入正文，但把来源信号挂到对应气泡上，
     * 方便下游把「已聊过 + 缘分小助手再次代发招呼」准确识别为二次招呼。
     */
    val fromAssistant: Boolean = false,
)

/**
 * 发送键相对输入框的位置（单位：输入框高度的倍数）。
 *
 * 只在**演示模式**用，而且只在 `findSendButton` 找不到任何可识别按钮时兜底。
 * 见 [PlatformProfile.sendTapOffset] 的说明：值是 dump 里量出来的，不是拍脑袋定的。
 */
data class TapOffset(val dx: Float, val dy: Float)

/**
 * 一个平台的界面描述。**全部来自真机 dump，没有一个值是猜的。**
 *
 * 新接一个平台 = 往 profiles.json 里加一段，不改 Kotlin。
 * 每个字段都是候选列表，按顺序试，任一命中即停 ——
 * 因为同一个 App 的不同版本、不同机型，锚点经常会变一到两个。
 */
data class PlatformProfile(
    val pkg: String,
    /**
     * 给人看的名字（「心遇」「同城夜聊」），只出现在日志和提示里。
     *
     * 日志里写包名没人看得懂，而"到底是哪个 App 出了问题"恰恰是排查的第一句。
     */
    val label: String = "",
    /** 消息列表容器。拿不到时退化为在整个窗口里找消息。 */
    val messageList: List<Selector>,
    /** 单条消息。在 messageList 的作用域内查找，避免抓到顶栏标题。 */
    val message: List<Selector>,
    /** 输入框。 */
    val input: List<Selector>,

    /**
     * 输入框空着时**读到的那句占位文案**（BOSS 直聘的「和Ta聊一聊~」）。
     *
     * [com.autoreply.app.platform.NodeQuery.inputText] 会把它当成"空"。
     *
     * 为什么 `hintText` 那道挡不住：BOSS 的占位是**真的 setText 进去的**，
     * 而 `hintText` 是空的 —— 于是空框读回来是一句正常文案，上层判定
     * "框里已经有草稿了"，接着去点发送（其实一个字都没填），或者干脆不再填入。
     * 2026-12-10 三份 dump 实测：空框 `text="和Ta聊一聊~"`、有字 `text="测试"`。
     *
     * 只放**整句相等**的文案，不做包含匹配 —— 用户真的打了这几个字也算他赢。
     */
    val inputPlaceholder: List<String> = emptyList(),
    /** 只有命中这些才算"在聊天页"，用来挡掉"在首页也瞎读"的情况。 */
    val pageHint: List<Selector>,
    /**
     * 系统提示文案，出现即丢弃。
     *
     * 抖音私信列表里混着「为保障用户沟通安全，未互相关注的陌生人违规消息可能会被处理…」
     * 这类系统提示，它和真实气泡在同一个 RecyclerView 里。不排除的话会被当成
     * "对方说的话"喂给模型，回复内容直接跑偏。
     */
    val exclude: List<String> = emptyList(),

    /**
     * 平台插在消息流里的**系统灰框**（爱聊的 `#system_info`）。
     *
     * 它本身不是消息（没有气泡 id，不匹配 message 选择器），但它**占一条消息的高度**：
     * 连着来两三条就把真实消息顶出视口，读消息直接读空 —— 而日志只会写
     * 「选择器一个都没命中」，看起来像配置坏了，其实配置一点问题没有。
     *
     * 有了这个选择器，读空时就能说出「这一屏有 2 条平台提示，把消息顶上去了」，
     * 上滑救援也才知道该不该滑。留空 = 这个平台没有这种节点（不影响老平台）。
     */
    val notice: List<Selector> = emptyList(),

    /**
     * 「下一个未读」按钮。
     *
     * 这是平台自己给用户做的入口（`#tv_next`），真人天天点，所以点它的行为模式本身
     * 不异常 —— 但它是全项目**唯一**会主动点击的东西，所以单独一个字段，
     * 配置里留空就等于这个平台没有这个能力。
     */
    val nextUnread: List<Selector> = emptyList(),

    /**
     * 会话列表里**一行**的锚点（列表页那一屏，不是聊天页）。
     *
     * 为什么需要：不是所有平台都有「下一个未读」按钮。同城夜聊、心遇这些
     * 是"回列表 → 点带红点的那一行"。演示原来只会点「下一个未读」，
     * 在列表页上找不到按钮就判「没有未读了」—— 用户看到的是
     * 「还有 4 个红点，它说没未读了」（2026-12-05 真机）。
     */
    val listItem: List<Selector> = emptyList(),

    /**
     * 列表行里的「未读标记」（红点/角标）。
     *
     * 留空时用通用线索：contentDescription 或 text 里含「未读」。
     * **刻意不认"纯数字小方块"** —— 那会命中年龄、时间、金币数，
     * 点错一行就是"当着人跳进一个不相干的会话"。宁可不动，也不要乱点。
     */
    val listUnread: List<Selector> = emptyList(),

    /**
     * 列表行上的昵称（同城的 `#tv_nickname`）。**只用于日志**。
     *
     * 点开一行之后要能说清"点的是谁" —— 日志里只有「点开一个未读会话」，
     * 出问题时没法判断是点错了行还是进了同一个会话。它不参与任何判据，
     * 所以读不到也不算失败（留空就是没配）。
     */
    val listName: List<Selector> = emptyList(),

    /**
     * 聊天页顶栏那个「还剩几条未读」的数字（同城的 `#tv_unread_count`）。
     *
     * 为什么单独一个字段：它和「下一个未读」按钮是**两件事**，而且经常不一致 ——
     * 2026-12-05 真机就是这样：`#tv_next` 没渲染出来（它是悬浮球，只在平台
     * 认为"该给你快捷回复"时才挂上去），可顶栏明明写着「还剩 2 条未读」。
     * 程序只认按钮，于是报「暂时没有未读会话」，用户看着 4 个红点不知所措。
     *
     * 有了它，日志就能说实话：「还剩 N 条未读，但没找到入口」。
     * 留空 = 这个平台不显示这个数字（老平台完全不受影响）。
     */
    val unreadCount: List<Selector> = emptyList(),

    /**
     * 发送按钮。
     *
     * **只有演示模式会用它**，别的地方一律不点发送 —— 这是全项目唯一一处
     * "有对外后果"的点击，所以它和 [nextUnread] 分开一个字段，配置里留空
     * 就等于这个平台不能被演示模式自动发送（程序会停下来说清楚，而不是乱点）。
     *
     * 留空时还有一层语义兜底（见 `NodeQuery.findSendButton`）：按钮文案/描述
     * 含「发送」或「Send」。纯图标按钮没有这层兜底，只能靠这里填 id ——
     * 看不到 id 时程序会把输入框旁边所有可点的节点打出来，照抄即可。
     */
    val send: List<Selector> = emptyList(),

    /**
     * 发送键的**位置规则**：相对输入框右下角的偏移，单位是「输入框高度的倍数」。
     *
     * 为什么需要它：同城夜聊的输入框右侧那个发送键是自绘 `FrameLayout`
     * `[924,1992,1044,2106]`，**没有 id、没有文案、没有 contentDescription**，
     * 子树还全是 0×0 的 hidden View。文案兜底（`findSendButton`）永远找不到它，
     * 演示就会停在第一步。
     *
     * 这不是"按位置猜"：值是 dump 里量出来的，而且是**相对输入框**的比值 ——
     * 换分辨率、换导航栏高度都跟着输入框走，不是屏幕绝对值。
     * 点完仍然要过「输入框清空 / 我方消息 +1」两道确认，点偏了就停，不会乱发。
     *
     * 同城：[924,1992,1044,2106]，输入框 [135,1989,915,2094]（高 105）
     *   dx = (984 - 915) / 105 = 0.66（按钮中心相对输入框**右边缘**）
     *   dy = (2049 - 2041.5) / 105 = 0.07（相对输入框垂直中心）
     */
    val sendTapOffset: TapOffset? = null,

    /**
     * 「发送键就在屏幕右缘、输入框那一行」—— 只有量过布局的平台才打开。
     *
     * 为什么需要它（2026-12-06 真机，同城）：
     * 输入框**空着**时 `ll_edit_input` 里是「输入框 | 发送键」两个子节点，
     * 发送键 `FrameLayout [924,1928,1044,2042]` 还老老实实挂在树里；
     * 一旦框里**有字**，输入行变成「输入框 | 表情 | 发送」，发送键在树里
     * 退化成一个 0×0 的 `View`（dump 里只剩 `View [0,0,0,0] hidden`）——
     * 于是 `sendAnchor` 找不到任何"贴右缘的方块"，`sendTapOffset` 那条比例
     * 又因为输入框右缘从 915 缩到 756 而算到 (825,1985) = **表情键的中心**。
     * 点下去弹表情面板：手势派发成功、日志全绿、框里那句还在。
     *
     * 打开后 `NodeQuery.sendEdgePoint` 只认两条，且都不依赖节点树：
     *   · y = 输入框那一行的垂直中心（输入框容器读得到）
     *   · x = 屏幕右缘往左 10%（发送键永远是这一排的最后一个）
     * 1080 宽算出来是 (972, 1985)：两次 dump 里发送键中心分别是 984 / 约 965，
     * 都在按钮里面；而表情键 [765..885] 在旁边，够不着。
     *
     * **这是全项目唯一按屏幕比例猜的落点**，猜错就是当着人点到别处，
     * 所以默认关闭、只给量过布局的平台打开（同城）。
     */
    val sendEdgeTap: Boolean = false,

    /**
     * 对方昵称（聊天页顶栏的标题）。
     *
     * **只用于区分会话，不用于内容判断。** 为什么必须有它：
     * 交友平台大量新会话的第一句都是「你好」—— 如果去重只看消息文本，
     * 第二个会话的「你好」会被当成"已经处理过"直接锁掉，那条招呼就永远不回。
     * 加上昵称后指纹变成「谁 + 说了什么」，跨会话才不会互相干扰。
     *
     * 读不到时退回纯文本指纹（有误判风险，但比完全不能用强）。
     */
    val peerName: List<Selector> = emptyList(),

    /**
     * 这个平台**默认**走剪贴板交付。
     *
     * 用在「输入框对无障碍/输入法都不可见」或「整棵树被摘掉」的平台：
     * 爱聊、他趣这类。生成结果只进剪贴板，用户长按粘贴、自己点发送。
     * 它比全局开关更准 —— 只对确实写不进去的平台降级，同城/心遇照旧自动填入。
     */
    val clipboardPreferred: Boolean = false,

    /**
     * 读侧降级：节点树读空时，允许用「通知攒的几条」和「用户长按复制的原话」当上下文。
     *
     * **和 [clipboardPreferred] 分开的原因**（2026-11-25 拆的）：
     * 他趣整棵树被加固摘掉（dump 只有 1 个节点、noimp hidden），读只能靠通知/复制，
     * 但写走输入法 `commitText` **不依赖无障碍树** —— 一个开关管两头，
     * 会把本来能自动填的平台也一起退成手动粘贴。
     */
    val readFallback: Boolean = false,

    /**
     * 主动打招呼：面板第一页把「用开场白」换成「打招呼」（走 [ReplyRunner.runOnce] 的 greetOnly）。
     *
     * 和 [readFallback] 的区别：读降级平台（他趣/觅友）读不到任何消息，所以每次只能打招呼；
     * Soul 读得到聊天页，但从别人主页点「私聊」/新匹配进来是**空会话**（0 条消息，
     * `#list_conversation` 里只有匹配卡），普通「生成下一条」会报「没有对话消息」。
     * 「打招呼」不读上下文、只出一句开场白、记 GreetedStore（Soul 顶栏 `#tv_title`
     * 读得到昵称 → 同一人 3 天内不重复），发送仍由人点。
     */
    val proactiveGreet: Boolean = false,

    /**
     * 会话列表页（消息 tab）的行容器（RecyclerView）—— **不是**聊天页的 [messageList]。
     *
     * Soul（2026-12-19 dump）：消息列表的 `#recycler_view` 的直接子节点就是会话行
     * （每行可点击、约 228px 高），但行内昵称 / 最后一条 / 红点全对无障碍不可见。
     * 为了能在会话间切换，配了它 + [chatBack] 才会在面板出现「回列表 / 下一位」
     * 两个半自动按钮（只由人点，按行顺序盲点，不自动轮转）。
     */
    val convList: List<Selector> = emptyList(),

    /**
     * 聊天页的返回按钮（退回会话列表）。
     *
     * 只给「回列表 / 下一位」用：点 App 自己的返回键，不按系统返回 ——
     * 系统返回在 AutoReply 前台时会把用户自己的界面退回桌面（见 CaptureService
     * bringTargetToFront 的注释，踩过）。留空 = 这个平台没有半自动切换。
     */
    val chatBack: List<Selector> = emptyList(),

    /**
     * 用户主页（资料页）上进入私聊的按钮 —— Soul 的「私聊」。
     *
     * 2026-12-19 用户确认：从广场点进别人主页后，**只需要点那个「私聊」** 就能进聊天页；
     * 进来的新会话是空会话（0 条消息），接着由面板的「打招呼」（[proactiveGreet]）填草稿。
     * 广场推荐流本身在 dump 里没有可读节点（只有顶部 tab 与底部导航），所以从广场挑人
     * 这一步仍由人点；配了它平台才会在面板出现「私聊打招呼」按钮（人点一次，不自动轮转）。
     * 留空 = 这个平台没有主页私聊入口。
     */
    val profileChat: List<Selector> = emptyList(),

    /**
     * 聊天内容区的上下边界（可选）。
     *
     * 心遇改版后消息 `TextView` 完全没有 id，只能按类型找；而按类型找会把
     * 顶栏昵称、底部快捷语、资料卡片一起捞进来。用「顶栏容器」和「输入区容器」
     * 这两个**有 id 的锚点**夹出中间那段，范围就干净了：
     * 只认整体落在 [areaTop.bottom, areaBottom.top] 之间的节点。
     *
     * 两个都留空 = 不做区域过滤（老平台完全不受影响）。
     */
    val areaTop: List<Selector> = emptyList(),
    val areaBottom: List<Selector> = emptyList(),

    /**
     * 「我方气泡的左边缘」从屏幕宽度的哪个比例开始算（0~1；0 = 用默认的 1/3）。
     *
     * 为什么需要：位置判定原来固定用 `left < 宽/3 → 对方`。心遇改版后实测（1080 宽）：
     * 对方气泡文字 left≈240（0.22），**我方 left≈312（0.29）** —— 两个都小于 360，
     * 于是**我方说的话被全部判成对方说的**。后果很具体：模型看到自己刚问的
     * 「周末不忙一般几点睡啊？」成了"对方的话"，再生成时就去回答它，
     * 看起来像胡言乱语（真机 2026-11-29）。
     *
     * 心遇配 0.26 正好把两者分开（对方 0.22 < 0.26 ≤ 我方 0.29）。
     * 不配 = 老平台行为完全不变。
     */
    val mineMinLeftRatio: Float = 0f,

    /**
     * 聊天页顶部那一排里的「换微信」入口（BOSS：`#mTextView "换微信"`）。
     *
     * **只有演示会点它**，而且点之前还要过三道：插件项
     * `Feature.EXCHANGE_ASK` 开着、弹窗标题对得上 [exchangeConfirmHint]、
     * 弹窗里同时有「取消」和「确认」两个可点节点。
     *
     * 为什么必须有这道：点错一下 = 把微信号交给一个不相干的人，
     * 而且**没有撤销**（平台只让你在管理页里换号，不会撤回已经发出的请求）。
     * 留空 = 这个平台没有这个能力，演示压根不会去找。
     */
    val exchangeAsk: List<Selector> = emptyList(),

    /**
     * 点了 [exchangeAsk] 之后弹出来的那个「确认」按钮（BOSS：裸 `TextView "确认"`，
     * **没有 id** —— 所以只能按文案找，靠 [exchangeConfirmHint] 和「取消」双保险）。
     */
    val exchangeConfirm: List<Selector> = emptyList(),

    /**
     * 弹窗标题里必须出现的字（BOSS：「确定与对方交换微信吗？」）。
     *
     * **这不是装饰。** 「确认」两个字在 BOSS 里到处都有（改简历、投递、付款确认），
     * 只按文案找会点到别处去。标题对不上就一个都不点 —— 宁可这次不换，
     * 也不要在一个不认识的弹窗上替用户按下"确认"。
     */
    val exchangeConfirmHint: List<String> = emptyList(),

    /**
     * 对方发来的「交换微信」卡片里的「同意」（BOSS：`#tv_dialog_btn_right "同意"`）。
     *
     * 同卡片里还有「拒绝」，两者长得一样、只差一个 id 和文案，
     * 所以这一项**只按 id 找**，不用 text 选择器碰运气 —— 点错就是替人拒绝。
     */
    val exchangeAccept: List<Selector> = emptyList(),

    /**
     * 那张卡片上必须出现的字（BOSS：「我想要和您交换微信，您是否同意」）。
     *
     * 判据是"从同意按钮往上找到的那个卡片容器里含这几个字"。
     * 少了它，「同意」这种通用文案会命中别处的按钮。
     */
    val exchangeAcceptHint: List<String> = emptyList(),

    /**
     * 招聘平台「搜索并投递/打招呼」用的选择器（BOSS 与 58 同城共用同一套字段）：
     *
     * - [searchEntry]：结果页/职位页顶部那个可点的搜索条（点开才进输入页）
     * - [searchHint]：搜索条上显示的当前关键词（`#tv_search_hint`）
     * - [searchTab]：底部导航的「职位」tab（从消息页切回职位页）
     * - [searchInput]：搜索输入页的 EditText（**未抓到该页 dump，留空走通用判据**）
     * - [searchInputIgnore]：通用判据要避开的提示词（消息页那个「搜索联系人」的框不能当成职位搜索）
     * - [searchSubmit]：搜索页的「搜索」按钮（留空走「文案整句等于搜索」/ 键盘搜索兜底）
     * - [jobList]：职位结果列表容器
     * - [jobCard]：一张职位卡片的内层锚点（点的时候往上找可点祖先）
     * - [jobTitle] / [jobCompany]：卡片上的职位名与公司名（去重指纹用）
     * - [jobChatButton]：详情页底部那一颗「立即沟通 / 继续沟通」
     * - [jobDetail]：详情页独有的节点（如 JD 正文）—— 用于详情页按钮还没加载出来时
     *   仍能认出"这是详情页"，**不能把详情页里的 `#rv_list` 当成结果列表去滑 JD**
     *
     * 留空 = 这个平台没有这个能力（演示走原有回复流程，不会去找搜索框）。
     */
    val searchEntry: List<Selector> = emptyList(),
    val searchHint: List<Selector> = emptyList(),
    val searchTab: List<Selector> = emptyList(),
    val searchInput: List<Selector> = emptyList(),
    val searchInputIgnore: List<String> = emptyList(),
    val searchSubmit: List<Selector> = emptyList(),
    val jobList: List<Selector> = emptyList(),
    /**
     * 搜索结果页的**页面标记**（只在结果页才会出现的节点，如 58 的 `#sys_actb_back_nav` /
     * `#sys_actb_search_bar` / `#recy_job_filter`）。
     *
     * 为什么不能只看 [jobList]：结果页刚提交、还在加载或没有命中职位时，列表容器
     * `#recycler_list` 可能还不在无障碍树里，而结果页顶栏搜索条里的关键词框也是
     * EditText —— 只认列表会把结果页当成搜索输入页，反复点搜索提交，页面永远停在
     * 加载中（2026-12-16 真机：白屏只剩顶栏、日志一直刷「点了搜索提交法务」）。
     * 命中这里任何一个标记就按结果页处理：**不点返回、不点搜索，只等卡片出来点开**。
     * 留空 = 这个平台不做结果页标记判定（不影响老平台）。
     */
    val jobResults: List<Selector> = emptyList(),
    /**
     * 结果页上的**标签栏容器**（58 同城的 `#tab_layout`：全部/找工作/法律咨询）。
     * 只用来限定 [jobTab] 的查找范围 —— 页面上别处出现「找工作」文案不会被当成 tab。
     */
    val jobTabBar: List<Selector> = emptyList(),
    /**
     * 搜索结果页里切到「职位结果页」的那个标签（58 同城「找工作」）。
     *
     * 58 搜索后默认落在「全部」标签页（带标签栏），只有切到「找工作」页才有真正的
     * 职位详情和「申请职位」按钮。配置了它：结果页上若这个 tab 还没选中，先点它切过去；
     * 切过去之前不点卡片、不点搜索、不点返回。留空 = 这个平台的结果页没有这种标签栏。
     */
    val jobTab: List<Selector> = emptyList(),
    val jobCard: List<Selector> = emptyList(),
    val jobTitle: List<Selector> = emptyList(),
    val jobCompany: List<Selector> = emptyList(),
    val jobChatButton: List<Selector> = emptyList(),
    val jobBack: List<Selector> = emptyList(),
    /** 职位详情页的 JD 正文节点（`#tv_description` / `#ll_textmodule`）。 */
    val jobDetail: List<Selector> = emptyList(),
    /**
     * 投递成功提示页（58 同城 `#tvRecommendTitle "投递成功"` / `#tvRecommendSubtitle`）。
     *
     * 58 和 BOSS 不一样：点「申请职位」**不进入会话页**，而是弹这一页「投递成功」+ 推荐岗位。
     * 搜索主循环靠它确认真的投出去了，再点 [applySuccessClose] 关掉。
     * 留空 = 这个平台没有「投递成功」这一页（BOSS 用不到）。
     */
    val applySuccess: List<Selector> = emptyList(),
    /** 投递成功页右上角的关闭键（58 同城 `#ivClose`）—— 用它关掉，不按系统返回键。 */
    val applySuccessClose: List<Selector> = emptyList(),
    /**
     * 消息页底部「消息」tab（BOSS `#cl_tab_3`）—— 每打 30 个招呼后切过去看回复。
     * 底部导航和「职位」tab 一样常驻在主界面。
     */
    val messageTab: List<Selector> = emptyList(),
    /**
     * 消息列表页顶部的分类标签栏（BOSS `#contact_tab_view`：全部 / 新招呼 / 仅沟通 / 有交换）。
     *
     * 只用来限定 [convTabAll] 的查找范围 —— 页面别处也可能出现「全部」两个字。
     * 留空 = 这个平台的消息页没有分类标签。
     */
    val convTabBar: List<Selector> = emptyList(),
    /**
     * 消息列表页的「全部」分类标签（BOSS `#tv_title "全部"`）。
     *
     * 查回复前先切到它：BOSS 会记住用户上次停在哪个分类（2026-12-18 真机 dump 停在
     * 「新招呼」，那一页全是对方主动打招呼的会话）。只看当前分类会漏掉「全部」里
     * 已经打过招呼的岗位会话，还可能把「新招呼」里别人的会话当成本场目标。
     * 留空 = 这个平台的消息页没有分类标签（只看当前列表）。
     */
    val convTabAll: List<Selector> = emptyList(),
    /** 消息列表会话行里的「公司 | 职位」、最后一条消息、状态角标（`[送达]/[新招呼]`）。 */
    val convPosition: List<Selector> = emptyList(),
    val convLast: List<Selector> = emptyList(),
    val convStatus: List<Selector> = emptyList(),
) {
    val isConfigured: Boolean
        get() = input.isNotEmpty() || message.isNotEmpty() || clipboardPreferred || readFallback
}

/** 读取 assets/profiles.json。解析失败不抛异常，只是没有可用配置。 */
object Profiles {

    // LinkedHashMap：自动检测列表按 profiles.json 的顺序展示，不随哈希抖动
    private val cache = LinkedHashMap<String, PlatformProfile>()
    private var loaded = false

    @Volatile
    var lastError: String = ""
        private set

    fun load(context: Context) {
        if (loaded) return
        try {
            val json = context.assets.open("profiles.json")
                .bufferedReader().use { it.readText() }
            parse(json)
            loaded = true
        } catch (e: Exception) {
            lastError = "profiles.json 读取失败：${e.message}"
        }
    }

    fun parse(json: String) {
        cache.clear()
        try {
            val root = JSONObject(json)
            val keys = root.keys()
            while (keys.hasNext()) {
                val pkg = keys.next()
                if (pkg.startsWith("_")) continue
                val o = root.optJSONObject(pkg) ?: continue
                cache[pkg] = PlatformProfile(
                    pkg = pkg,
                    label = o.optString("label", ""),
                    messageList = o.selectors("messageList"),
                    message = o.selectors("message"),
                    input = o.selectors("input"),
                    inputPlaceholder = o.strings("inputPlaceholder"),
                    pageHint = o.selectors("pageHint"),
                    exclude = o.strings("exclude"),
                    notice = o.selectors("notice"),
                    nextUnread = o.selectors("nextUnread"),
                    listItem = o.selectors("listItem"),
                    listUnread = o.selectors("listUnread"),
                    listName = o.selectors("listName"),
                    unreadCount = o.selectors("unreadCount"),
                    send = o.selectors("send"),
                    sendTapOffset = o.optJSONObject("sendTapOffset")?.let {
                        TapOffset(
                            dx = it.optDouble("dx", 0.0).toFloat(),
                            dy = it.optDouble("dy", 0.0).toFloat(),
                        )
                    },
                    peerName = o.selectors("peerName"),
                    sendEdgeTap = o.optBoolean("sendEdgeTap", false),
                    clipboardPreferred = o.optBoolean("clipboardPreferred", false),
                    readFallback = o.optBoolean("readFallback", false),
                    proactiveGreet = o.optBoolean("proactiveGreet", false),
                    convList = o.selectors("convList"),
                    chatBack = o.selectors("chatBack"),
                    profileChat = o.selectors("profileChat"),
                    areaTop = o.selectors("areaTop"),
                    areaBottom = o.selectors("areaBottom"),
                    mineMinLeftRatio = o.optDouble("mineMinLeftRatio", 0.0)
                        .toFloat().coerceIn(0f, 0.9f),
                    exchangeAsk = o.selectors("exchangeAsk"),
                    exchangeConfirm = o.selectors("exchangeConfirm"),
                    exchangeConfirmHint = o.strings("exchangeConfirmHint"),
                    exchangeAccept = o.selectors("exchangeAccept"),
                    exchangeAcceptHint = o.strings("exchangeAcceptHint"),
                    searchEntry = o.selectors("searchEntry"),
                    searchHint = o.selectors("searchHint"),
                    searchTab = o.selectors("searchTab"),
                    searchInput = o.selectors("searchInput"),
                    searchInputIgnore = o.strings("searchInputIgnore"),
                    searchSubmit = o.selectors("searchSubmit"),
                    jobList = o.selectors("jobList"),
                    jobResults = o.selectors("jobResults"),
                    jobTabBar = o.selectors("jobTabBar"),
                    jobTab = o.selectors("jobTab"),
                    jobCard = o.selectors("jobCard"),
                    jobTitle = o.selectors("jobTitle"),
                    jobCompany = o.selectors("jobCompany"),
                    jobChatButton = o.selectors("jobChatButton"),
                    jobBack = o.selectors("jobBack"),
                    jobDetail = o.selectors("jobDetail"),
                    applySuccess = o.selectors("applySuccess"),
                    applySuccessClose = o.selectors("applySuccessClose"),
                    messageTab = o.selectors("messageTab"),
                    convTabBar = o.selectors("convTabBar"),
                    convTabAll = o.selectors("convTabAll"),
                    convPosition = o.selectors("convPosition"),
                    convLast = o.selectors("convLast"),
                    convStatus = o.selectors("convStatus"),
                )
            }
        } catch (e: Exception) {
            lastError = "profiles.json 解析失败：${e.message}"
        }
    }

    fun forPackage(pkg: String?): PlatformProfile? = pkg?.let { cache[it] }

    fun supported(): Set<String> = cache.keys

    private fun JSONObject.selectors(key: String): List<Selector> {
        val arr = optJSONArray(key) ?: return emptyList()
        return (0 until arr.length()).mapNotNull { i ->
            val o = arr.optJSONObject(i) ?: return@mapNotNull null
            val by = o.optString("by", "")
            val value = o.optString("value", "")
            if (by.isEmpty() || value.isEmpty()) null
            else Selector(by, value, o.optString("pick", "first"))
        }
    }

    /** 纯字符串数组，用于 exclude 这类"文案列表"。 */
    private fun JSONObject.strings(key: String): List<String> {
        val arr = optJSONArray(key) ?: return emptyList()
        return (0 until arr.length()).mapNotNull { i ->
            arr.optString(i).takeIf { it.isNotEmpty() }
        }
    }
}
