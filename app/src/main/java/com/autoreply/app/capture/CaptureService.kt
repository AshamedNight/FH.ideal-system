package com.autoreply.app.capture

import android.accessibilityservice.AccessibilityService
import android.app.KeyguardManager
import android.content.Intent
import android.graphics.Rect
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import com.autoreply.app.R
import com.autoreply.app.BuildConfig
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.Feature
import com.autoreply.app.core.diag.Diag
import com.autoreply.app.core.diag.RunLog
import org.json.JSONArray
import org.json.JSONObject
import com.autoreply.app.core.guard.BossDemoStore
import com.autoreply.app.core.guard.BossSearchStore
import com.autoreply.app.core.guard.ChatRiskGuard
import com.autoreply.app.core.guard.GreetQuota
import com.autoreply.app.core.guard.PacerGuard
import com.autoreply.app.core.guard.WubaApplyStore
import com.autoreply.app.core.guard.SentTracker
import com.autoreply.app.core.update.UpdateChecker
import com.autoreply.app.notify.MessageNotificationListener
import com.autoreply.app.notify.NotifyContext
import com.autoreply.app.platform.ChatMessage
import com.autoreply.app.platform.NodeQuery
import com.autoreply.app.platform.PlatformProfile
import com.autoreply.app.platform.Profiles
import com.autoreply.app.platform.ReadDelay
import com.autoreply.app.platform.ReplyRunner
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 读屏服务。
 *
 * 它只做两件事：把当前界面缓存下来，以及把目标 App 的根节点交出去。
 * 不做任何点击 —— 点击是 platform 层的事，这样"读"和"动"在代码里是两处，
 * 出问题能立刻定位是哪一侧。
 *
 * 支持**多个目标平台**：包名是一组，不是单个。没配置任何包名时，
 * 任何不是自己的前台界面都算目标 —— 这样第一次出包就能直接抓任意界面摸结构。
 *
 * 缓存的必要性：用户切回本 App 时，前台窗口已经是我们自己，
 * rootInActiveWindow 返回的是自己的界面。所以抓取必须发生在目标 App 在前台的那一刻，
 * 由无障碍事件驱动、节流后存内存，主界面只是把缓存拿出来看。
 */
class CaptureService : AccessibilityService() {

    companion object {
        /** 只认含中文的剪贴板内容：订单号、地址、链接都不该触发一次模型调用。 */
        private val CHINESE = Regex("[\\u4e00-\\u9fa5]")

        /** 装包界面轮询：第一次 400ms 后试，之后每 400ms 一次，共 20 轮（约 8 秒）。 */
        private const val INSTALL_TAP_FIRST_MS = 400L
        private const val INSTALL_TAP_GAP_MS = 400L
        private const val INSTALL_TAP_TRIES = 20

        /** 一次遍历最多看多少个节点（安装界面通常几十个，400 已经是很宽的上限）。 */
        private const val INSTALL_TAP_MAX_NODES = 400

        @Volatile
        var instance: CaptureService? = null

        /**
         * 最近一次生成实际用到的上下文条数（记忆合并之后）。
         *
         * 给输入法面板显示用：草稿"对不上"时，用户第一件事该问的是
         * "模型这次看到了几句" —— 3 条和 12 条，处理方式完全不同。
         * 0 表示这次没生成（或在读之前就返回了）。
         */
        @Volatile
        var lastContextTurns: Int = 0

        /** 事件风暴很密（列表滚动一次几十个事件），1.2 秒一次足够。 */
        private const val MIN_DUMP_INTERVAL_MS = 1200L

        /**
         * 日志缓冲留多少条。
         *
         * 界面只画 4 条（位置不够），但问答助手要能往回看 ——
         * 「上次为什么停」通常发生在七八步之前，只给 4 条它只能背通用话术。
         * 30 条 × 每条约 40 字 ≈ 1.2 KB，对 prompt 来说可以忽略。
         */
        private const val LOG_RING = 30

        /** 顶栏「运行问题」多久算过期（毫秒）：过了就不挂在顶栏上，免得把旧问题当现在的。 */
        private const val RUN_PROBLEM_FRESH_MS = 10 * 60_000L

        /** 运行日志里算「问题」的开头（停下原因 / 被环境打断）：见 [runProblemNote]。 */
        private val PROBLEM_PREFIXES = listOf(
            "演示停下", "演示结束", "演示没有开始", "连点停止", "连点结束",
            "这个平台读不到会话列表", "切到目标应用失败", "看不到目标界面", "请手动切到目标应用",
        )

        /**
         * 窗口轨迹留几条。
         *
         * 24 条够覆盖「目标 App → 桌面 → 被拉起 → 又掉回去」这种来回，
         * 也够看清夹在中间的那一个（输入法 / 系统弹窗）是谁。
         * 每条约 45 字，纯内存，不值钱。
         */
        private const val WIN_TRACE_MAX = 24

        /** 自动触发的检查间隔。比 dump 更密一点，但仍然远低于事件频率。 */
        private const val AUTO_CHECK_INTERVAL_MS = 900L

        /**
         * 连点时等用户点发送的时限。
         *
         * 20 秒而不是 45：实测"发完第一段、第二段迟迟不出现"是用户最难受的状态，
         * 而这一条超时后会先检查断句队列（见 [armBatchWatchdog]），
         * 所以缩短等于让"检测漏了"的情况更快自愈。
         */
        private const val BATCH_SEND_TIMEOUT_MS = 20_000L

        /**
         * 分条兜底最多盯多久。
         *
         * 兜底现在是「每 N 秒看一次输入框」（N = config.burstGapSeconds）。
         * 一直盯着没有意义：超过这个时长还没等到你发上一段，说明这轮对话早就过去了，
         * 再补第二段只会突兀 —— 那时该重新生成，而不是把旧队列里的话捡起来发。
         * 队列本身不清，只是不再自动填。
         */
        private const val NEXT_SEGMENT_MAX_WAIT_MS = 5 * 60_000L

        /**
         * 输入框内容连续读不到多久之后，放弃"盯着输入框"，直接按时间填下一段。
         *
         * 留 12 秒 = 改动前那个写死的兜底时长。也就是说：**能读出输入框的平台上，
         * 分段会明显变快（默认 8 秒，可调到 2~3 秒）；读不出来的平台上，
         * 行为与改动前完全一致，不会更慢也不会永远卡在第二段。**
         */
        private const val BLIND_FILL_AFTER_MS = 12_000L

        /**
         * 一次生成最多等多久。超了就强制复位、继续下一步。
         *
         * 20 秒而不是 40：模型卡住时（网络抖动、中转排队），
         * 40 秒里用户只能干看着，体感就是"不动了"。
         */
        private const val AUTO_STUCK_TIMEOUT_MS = 20_000L

        /**
         * 主循环在"等上一步"时的重排间隔。
         *
         * 0.7 秒不是随手写的：这个等待的两个来源（L1 生成、演示自己的上一步）
         * 结束后都不一定会来叫 batchStep，所以只能自己轮询；再短就是空转，
         * 再长用户会觉得"点了开始，半秒后才有动静"。
         */
        private const val STEP_RETRY_MS = 700L

        /** 等超过这么久才写一行"在等什么"，否则每一步都要刷屏。 */
        private const val WAIT_NOTE_AFTER_MS = 5_000L

        /** 同一桩等待最多这么久写一行（20 秒卡死复位之前别写四遍）。 */
        private const val WAIT_NOTE_EVERY_MS = 15_000L

        /** 演示心跳的检查间隔。 */
        private const val DEMO_HEARTBEAT_MS = 15_000L

        /**
         * 前台轮询的间隔（[armFgWatch]）。
         *
         * 1.5 秒是"人眼还能对上"和"不白烧 IPC"的折中：窗口切换本身要几百毫秒，
         * 再密也只是重复读同一个包名；再疏就会漏掉「闪一下又回去」。
         */
        private const val FG_TICK_MS = 1_500L

        /** 这条 tick 迟到超过这么久，就不是调度抖动，是主线程真的被占住了。 */
        private const val FG_TICK_LATE_MS = 3_000L

        /** 连续几次 tick 一条无障碍事件都没有 → 判「事件断流」。 */
        private const val FG_QUIET_TICKS = 3

        /** 同一桩「事件断流」最多 15 秒喊一次（断流可能持续很久）。 */
        private const val FG_QUIET_NOTE_MS = 15_000L

        /** 发完 startActivity 多久回看一眼「到底切过去没有」。 */
        private const val SWITCH_VERIFY_MS = 800L

        /**
         * 一条草稿最多重放几次。
         *
         * 平台把刚写进去的字清空时（同城真机：250ms 内清掉），原来的处置是
         * 「等 5~6 秒 → 跳过这个会话 → batchStep 重新生成一条」——
         * 于是同一条消息被生成两次，用户看到「最后重复生成了一次」。
         *
         * 实测第二次写入通常能留住（用户就是这样最终发出去的），所以正确动作是
         * **把同一句再写一遍**，不是再让模型说一句新的。只给 2 次：
         * 第三次还留不住，就说明这个平台不吃自动填入，停下来让人手动粘。
         */
        private const val DEMO_REPLAY_MAX = 2

        /**
         * 演示的「冷却待命」：暂时没有「下一个未读」时不结束，隔一会儿再看一眼。
         *
         * 用户 2026-12-07 的原话：「在没有下一个会话的时候，已经用完了三次点击下一个会话，
         * 那么在重新出现下一个会话的时候，就不会自动再点击下一个会话」。
         * 那三次重试合计只覆盖约 4 秒（发送后列表重排的窗口），
         * 而真机上「对面刚回、箭头重新挂出来」经常是几分钟之后 ——
         * 演示收工时正好什么都没有，等它真的有了，程序已经结束了。
         *
         * 退避 4s → 8s → 16s → 20s 封顶：刚冷却时箭头常常一两秒就回来，
         * 等久了就没必要每 4 秒遍历一次整棵树（主线程 + 无障碍节点，都是真机的电）。
         */
        private const val DEMO_COOL_FIRST_MS = 4_000L
        private const val DEMO_COOL_MAX_MS = 20_000L

        /**
         * 冷却最多等多久。
         *
         * 15 分钟：比连点待命（5 分钟）长，因为演示期间用户是"放着不管"的；
         * 又不能无限等 —— 久了没人知道它到底还在不在跑。
         * **冷却不消耗时长上限**（见 leaveDemoCool）：等不是干活。
         */
        private const val DEMO_COOL_LIMIT_MS = 15 * 60_000L

        /**
         * 静默多久之后允许心跳「自己看一眼框里有没有字，有就发」。
         *
         * 2026-12-07 真机：平台连着清空两次之后，界面上输入框里明明躺着一整句
         * （发送键也已经变成可点的样子），程序却谁都不动 —— 它卡在了某个
         * **没有排下一次动作**的出口上（重放预算烧完、等待链又在别处退出）。
         * 用户的原话：「无论输入框有没有内容，都会一直卡在这里，不点发送」。
         *
         * 8 秒：正常路径上「上屏 → 点发送」最多 800~1500ms，等待链每 1.2 秒一跳，
         * 排着下一条时 demoRestTask 非空（心跳会跳过）。真的静了 8 秒还留着草稿，
         * 只可能是没人接 —— 那就由心跳把它接上。
         */
        private const val DEMO_RESCUE_AFTER_MS = 8_000L

        /**
         * 草稿写进输入框又被清掉（重放两次也没留住）之后，**停在这一页等你手动粘**多久。
         *
         * 2026-12-08 真机：平台连着清空两次，我们把草稿放进了剪贴板；用户长按输入框
         * 手动粘进去了，程序却**再也不点发送**（那时它已经把这一条"跳过"了，
         * 而心跳的"已救过一次"标记又被提前烧掉）。用户的原话：
         * 「即便手动粘贴进了剪切板还是会停止自动发送」。
         *
         * 所以"留不住"之后不许马上走人，也不许直接跳过 —— 先停在这一页等一会儿，
         * 一看到框里有这句就点发送，等不到才跳过。90 秒：真机上从"发现框空了"
         * 到"想起来去粘"通常就是这个量级。
         */
        private const val DEMO_PASTE_WAIT_MS = 90_000L

        /** 等手动粘贴时多久看一眼框里（不说话，只是看）。 */
        private const val DEMO_PASTE_POLL_MS = 3_000L

        /**
         * 发完一条 → 切下一个会话的防风控随机间隔区间（35~90 秒）。
         *
         * 2026-12-19 欢友封号复盘后收紧：原来 4~10 秒在聊赚/交友平台等同高频群发，
         * 服务端行为模型极易直接判封。现在默认 35~90 秒随机，并尊重设置里更大的
         * `minGapSeconds`，同时叠加长尾发呆停顿（[DEMO_LONG_PAUSE_CHANCE]）。
         * 演练模式（`drillMode`）仍走 0.5~1.2 秒短间隔，方便沙盒回归。
         */
        private const val DEMO_GAP_MAX_MS = 90_000L

        /** 跨会话间隔下限（35 秒），避免任何平台出现连珠炮式跨人回复。 */
        private const val DEMO_GAP_MIN_MS = 35_000L

        /** 长尾拟人发呆概率（15%）：模拟看会儿手机/喝口水，打破均匀分布特征。 */
        private const val DEMO_LONG_PAUSE_CHANCE = 15
        private const val DEMO_LONG_PAUSE_MIN_MS = 30_000L
        private const val DEMO_LONG_PAUSE_MAX_MS = 120_000L

        /**
         * 演示还在跑、却「没有任何排着的定时任务、也没有草稿在等」这么久 → 自己接上。
         *
         * 这是最后一道网：任何一个出口忘了排下一步，都会落到这里。
         *
         * **20 秒，不是 45。** 2026-12-13 新设备实测：卡住时面板每 30 秒刷一行同一句，
         * 人眼看着就是「它不干活了」。而"什么都没排、什么都没在算"这件事**没有**
         * 任何合法长于 20 秒的形态 —— 合法的"等"全都先被排除了（见 [armDemoHeartbeat]
         * 里的 planned / 冷却 / 等粘贴 / 生成中 / 主循环刚排过下一拍）。
         * 45 秒只剩一个后果：每一处漏排都要白等 45 秒。
         */
        private const val DEMO_STALL_RECOVER_MS = 20_000L

        /**
         * 演示替人点的那条**刚被确认发出**之后，隔多久填下一段（分条的开场白）。
         *
         * 8 秒（`burstGapSeconds` 默认值）在那个设置里的含义是「隔几秒看一眼输入框」——
         * 因为连点/手动时我们**不知道**上一句发了没有，只能看框空不空。
         * 但演示这条路不一样：走到「确认发出」的唯一判据就是**框已经空了**。
         * 拿一个已知事实再去等一整个轮询间隔，等于每条分句白付 8 秒：
         * 三条开场白因此要 30 秒，而不是 12 秒（2026-12-13 用户：「打招呼还能再快吗」）。
         *
         * 1.4 秒是"手点完发送、气泡还在上屏"的那一下停顿 —— 再短会看着像连发，
         * 而"一条一条填、上一条确认发出才填下一条"这个保证不受影响。
         */
        private const val DEMO_SEGMENT_AFTER_SEND_MS = 1_400L

        /** 主循环自己排下一拍的时限：这段时间内不许判「没人排下一步」。 */
        private const val STEP_FRESH_MS = 5_000L

        /**
         * 演示：刚切进一个会话、消息区读到 0 条时，重读几次再判「这条不用回」。
         *
         * 2026-12-10 真机（同城夜聊）：点「全自动」之后会话被一个接一个点过去，
         * 草稿一条都没有。形状是「点箭头 → 800ms 后读消息 → 读到 0 条 →
         * 判这个会话不用回 → 又点箭头」，每个会话只花一两秒。
         *
         * **读空 ≠ 没有消息**：刚换会话时消息区还在渲染，隔一秒再读就有了。
         * 两次足够（实测同城首屏 1~2 秒），再多会让"真的没话说"的会话白等。
         */
        private const val DEMO_EMPTY_RETRY_MAX = 2

        /**
         * BOSS「搜索并打招呼」两个岗位之间的间隔：**60~150 秒随机**。
         *
         * 照搬上层 JobPilot BossRunner 真机节奏（原来演示的 4~10 秒是给「回复未读」用的）。
         * 连续点「立即沟通」是招聘平台最容易识别的特征，比回一条消息危险得多 ——
         * 所以这一条不能用 [demoGapMs] 那个快节奏。
         */
        private const val BOSS_SEARCH_GAP_MIN_MS = 60_000L
        private const val BOSS_SEARCH_GAP_MAX_MS = 150_000L

        /** 当前关键词连续翻 4 屏都没有新岗位 → 换下一个关键词（和上层 BossRunner 一致）。 */
        private const val BOSS_SEARCH_SWIPE_MAX = 4

        /** 认不出当前 BOSS 页面的连续重试上限（每拍 1.5 秒）。 */
        private const val BOSS_SEARCH_UNKNOWN_MAX = 8

        /** 点搜索入口 / 职位 tab 的连续次数上限：点了没任何进展就停下，别原地空点。 */
        private const val BOSS_SEARCH_ENTRY_MAX = 4

        /** 连续按返回键回不到结果列表的上限。 */
        private const val BOSS_SEARCH_BACK_MAX = 6

        /** 搜索提交后等结果刷新的上限：这期间同一个词不重复点提交。 */
        private const val BOSS_SEARCH_SUBMIT_WAIT_MS = 8_000L

        /** 认出了详情页（JD 可见）但底部按钮还没加载/没认出来时的等待次数。 */
        private const val BOSS_SEARCH_DETAIL_WAIT_MAX = 4

        /** 每打满 30 个招呼就退出搜索页，到消息页查 BOSS 回复、发固定一句、点换微信。 */
        private const val BOSS_SEARCH_REPLY_EVERY = 30

        /**
         * 重开演示接续上一场时，第一条招呼前额外等这么久（已经在打过的招呼里回查了若干秒，
         * 再接着打也要给平台留出间隔）。
         */
        private const val BOSS_RESUME_NEXT_GREET_MS = 30_000L

        /** 续跑接续时等用户切到 BOSS「消息」页的窗口（到点还不在就想别的办法，别死等）。 */
        private const val BOSS_RESUME_WAIT_MS = 20_000L

        /** 退出搜索页 / 消息列表 ↔ 会话来回的连续步数上限（认不出页面时别原地空转）。 */
        private const val BOSS_SEARCH_REPLY_NAV_MAX = 10

        /** 点了固定回复的发送后，确认发出的轮询次数。 */
        private const val BOSS_SEARCH_REPLY_SEND_MAX = 3

        /**
         * 切到消息页后，会话行还没加载出来时的等待拍数（每拍 1.2 秒）。
         *
         * 2026-12-16：刚切进消息页时 `#tv_name` 行可能还没渲染；以前直接按
         * 「没有会话可点」切回职位页，看起来像「从没回消息页看过」。
         */
        private const val BOSS_SEARCH_REPLY_LIST_WAIT_MAX = 4

        /**
         * 查回复时消息列表最多往下翻几屏（每屏 1.2 秒）。
         *
         * 30 个招呼占满 4 屏左右，只扫当前一屏会漏掉排在下面的回复；
         * 翻到底（相邻两屏行集合相同）就提前停，不会白翻。
         */
        private const val BOSS_SEARCH_REPLY_SCROLL_MAX = 6

        /**
         * 58 同城「搜索并投递」的节奏常量。
         *
         * 两个岗位之间的间隔沿用 BOSS 那套 60~150 秒随机：投简历同样是对外动作
         * （招聘方会收到），连续点「申请职位」比回消息更像刷量。
         * 搜索/翻页/返回等其它动作尽量复用上面同名的 BOSS 常量值，但单独命名，
         * 以后调 58 的节奏不会顺手改到 BOSS。
         */
        private const val WUBA_SEARCH_GAP_MIN_MS = 60_000L
        private const val WUBA_SEARCH_GAP_MAX_MS = 150_000L

        /** 当前关键词连续翻 4 屏都没有新岗位 → 换下一个关键词。 */
        private const val WUBA_SEARCH_SWIPE_MAX = 4

        /** 认不出当前 58 同城 页面的连续重试上限（每拍 1.5 秒）。 */
        private const val WUBA_SEARCH_UNKNOWN_MAX = 8

        /** 点搜索入口的连续次数上限：点了没任何进展就停下，别原地空点。 */
        private const val WUBA_SEARCH_ENTRY_MAX = 4

        /** 连续点返回键回不到结果列表的上限。 */
        private const val WUBA_SEARCH_BACK_MAX = 6

        /** 搜索提交后等结果刷新的上限：这期间同一个词不重复提交。 */
        private const val WUBA_SEARCH_SUBMIT_WAIT_MS = 8_000L

        /** 搜索页没有「搜索」按钮，靠键盘搜索键提交；连续提交不上就停，别无限重试。 */
        private const val WUBA_SEARCH_SUBMIT_MAX = 3

        /**
         * 结果页已认出来、岗位卡片还没渲染时的等待拍数（每拍 1.5 秒 → 12 秒）。
         *
         * 2026-12-16 真机：结果页刚提交时只剩顶栏（列表在加载），原来 4 拍（6 秒）不够，
         * 而且那时会被误判成输入页反复重搜。现在只等不重搜，给足加载时间；
         * 等满仍没有卡片才按「这个词没结果」换下一个关键词。
         */
        private const val WUBA_SEARCH_EMPTY_WAIT_MAX = 8

        /** 认出详情页（JD 可见）但底部「申请职位」按钮还没加载出来时的等待次数。 */
        private const val WUBA_SEARCH_DETAIL_WAIT_MAX = 4

        /**
         * 搜索结果页上点「找工作」标签的次数上限。
         *
         * 58 搜索后默认落在「全部」标签页（#tab_layout：全部/找工作/法律咨询），那页不能投递；
         * 必须点「找工作」切到职位结果页（#215 跑通的那页）。点满上限还没切过去就停下说清，
         * 绝不在「全部」页点卡片。
         */
        private const val WUBA_SEARCH_TAB_MAX = 3

        /** 点了「申请职位」后等「投递成功」提示页出现的轮询次数（每拍 1.2 秒）。 */
        private const val WUBA_APPLY_WAIT_MAX = 5

        /** 查回复流程的四个阶段（0 = 不在查回复，正常搜索打招呼）。 */
        private const val BOSS_REPLY_PHASE_OFF = 0
        private const val BOSS_REPLY_PHASE_LEAVE_SEARCH = 1
        private const val BOSS_REPLY_PHASE_LIST = 2
        private const val BOSS_REPLY_PHASE_CHAT = 3
        private const val BOSS_REPLY_PHASE_BACK = 4

        /**
         * 心跳间隔。
         *
         * 60 秒是权衡出来的：再密（15 秒）面板更"实时"，但一条几十字节 × 上百台
         * 就是浪费，而且断网时重试会更频繁；再疏（5 分钟）「它卡住了」会晚十几分钟
         * 才显示，那时人可能已经坐在旁边看屏幕了。**判断"卡住"靠的不是间隔，
         * 是 [Diag.Snap.idleSec]** —— 心跳再密，只要 idleSec 骗不了人。
         */
        private const val DIAG_BEAT_MS = 60_000L

        /**
         * 第一条心跳早一点发。
         *
         * 60 秒后才发第一条，人装完打开面板会以为"没上报"（然后就去关开关）。
         * 8 秒是等系统把服务、配置、无障碍都绑好之后再报，不至于报出个空白状态。
         */
        private const val DIAG_BEAT_FIRST_MS = 8_000L
    }

    private var config: AppConfig? = null

    /**
     * 接线（通知 / 剪贴板 / 心跳）是否已经挂过。
     *
     * **不能用 `instance === this` 代替**：`onServiceConnected` 为了"任何异常都不许
     * 让服务显示成未连接"，会先把 instance 赋值再接线 —— 拿 instance 当标记会让
     * 接线被守卫提前截断（服务显示已连接，却收不到通知、不报心跳）。
     */
    @Volatile
    private var attached: Boolean = false

    @Volatile
    private var cachedDump: String = ""

    @Volatile
    private var cachedAtWall: Long = 0L

    @Volatile
    private var cachedPkg: String = ""

    private var lastDumpElapsed: Long = 0L

    private val mainHandler = Handler(Looper.getMainLooper())

    /**
     * 写库专用线程。
     *
     * 无障碍回调跑在**主线程**上，而 SQLite 是磁盘 IO —— 一次 insert 几毫秒，
     * 但连着几次就会在滑动/输入时掉帧。单线程池还顺带保证了写入顺序
     * （rememberSent 与 markReplied 有先后关系）。
     */
    private val dbExecutor = java.util.concurrent.Executors.newSingleThreadExecutor()

    private fun dbAsync(block: () -> Unit) {
        runCatching { dbExecutor.execute { runCatching(block) } }
    }

    /**
     * 收到了通知，但当时目标 App 不在聊天页 —— 先挂着，等用户点进会话再处理。
     *
     * 这是 L1 档唯一的"待办"。不做自动点开会话：那是一次主动点击，
     * 而"人自己点开、程序准备草稿"这个形态里根本不需要它。
     */
    private var pendingHit: MessageNotificationListener.Hit? = null

    /** 一次只跑一个判定，避免通知连发时并发调模型。 */
    private var autoRunning = false
    private var batchReadEpoch: Long? = null
    internal var replyReadEpoch = 0L
        private set
    private val replyReadDelay = ReadDelay { ms, action -> mainHandler.postDelayed({ action() }, ms) }

    internal fun isReplyReadCurrent(epoch: Long): Boolean = instance === this && replyReadEpoch == epoch

    internal fun resumeReplyRoot(
        epoch: Long, windowId: Int, profile: PlatformProfile, peer: String, initial: List<ChatMessage>,
    ): AccessibilityNodeInfo? {
        if (!isReplyReadCurrent(epoch)) return null
        // The old chat can still be visible under a different active app. Do not reuse it.
        val foreground = windows?.firstOrNull { isAppWindow(it) && it.isActive }
        if (foreground != null && foreground.id != windowId) return null
        val root = targetRoot() ?: return null
        if (root.windowId != windowId || root.packageName?.toString() != profile.pkg) return null
        if (!NodeQuery.isChatPage(root, profile) || NodeQuery.peerName(root, profile) != peer) return null
        // For an anonymous chat, require a shared bubble if we had an anchor. If the
        // scroll moved it entirely out of view, cancel rather than guess the recipient.
        if (peer.isBlank() && initial.isNotEmpty()) {
            val latest = NodeQuery.readMessages(root, profile, scrollToBottom = false)
            if (initial.none { old -> !old.fromAssistant && latest.any {
                !it.fromAssistant && it.text == old.text && it.fromOther == old.fromOther
            } }) return null
        }
        return root
    }

    private fun invalidateReplyReads() {
        replyReadEpoch++
        batchReadEpoch = null
        autoRunning = false
    }

    /**
     * [autoRunning] 的开始时刻。
     *
     * 兜底用：判定链的回调万一丢了（异常、线程被系统冻结），
     * autoRunning 会永远停在 true，而连点就靠它来防重入 ——
     * 结果就是界面上一直显示"连点剩 N 个"却再也不动。
     */
    private var autoStartedAt = 0L

    /**
     * 上一次"在等什么"的日志时刻与内容（限频用）。
     *
     * 静默等待是这套东西**最坏的失败形态**：界面上一个字都不多，
     * 用户没法区分「在等模型」和「根本没在跑」。真机 2026-12-05 就是这样 ——
     * 演示从第一秒起就停在一个不说话的 return 上，看起来像开关没生效。
     */
    private var stepWaitNoteAt = 0L
    private var stepWaitNoteWhat = ""

    /**
     * 「替用户点系统安装界面上的『安装』」那张待跑的表。
     *
     * 为什么要有轮询，而不是只靠一次事件：安装器窗口**先出来、按钮后出来**
     * （尤其是扫完包名、算完权限之后才画那两行）。第一次窗口事件时树里
     * 往往只有一个加载圈，找按钮必然落空 —— 只在事件里试一次，等于永远点不到，
     * 而症状和"开关没开"完全一样。
     */
    private var installTapTask: Runnable? = null

    /** 本次安装已经试了几轮（别无限期地翻别人的界面）。 */
    private var installTapTries = 0

    /**
     * 主循环最近一次**自己**排下一拍（或自己跑起来）的时刻（elapsedRealtime）。
     *
     * 为什么需要它：「没人排下一步」和「主循环正拿 800ms 的节奏重试」在心跳眼里
     * 长得一模一样 —— 三个定时器字段全是 null。2026-12-13 之前，判据只看那些字段，
     * 于是「等目标界面」（最多 25 次 × 800ms）这段合法等待会被兜底抢走，
     * 变成两条 batchStep 同时跑。记一个时刻，这种"活着但在自己重试"就不再算卡住。
     */
    private var stepAt = 0L

    /**
     * 兜底要交给主循环的那一拍（见 [demoHandBack]）。
     *
     * 只留一个：队列被清掉的两处（对方插话 / 换会话）和分条轮询的出口都会来叫，
     * 各排一个的话，同一秒里会有两三个 batchStep 抢着跑。
     */
    private var demoHandBackTask: Runnable? = null

    /** 同一条通知可能被系统更新多次（已读回执、时间刷新），用它去重。 */
    private var lastHitKey: String = ""

    /**
     * 上一次处理过的「最后一条对方消息」的指纹。
     *
     * 这是**不依赖通知**的触发依据：交友类 App 大多不发系统通知
     * （未读只在 App 内显示红点），所以通知驱动对它们不成立。
     * 但界面会变 —— 消息一到，RecyclerView 就多一条，无障碍事件必然触发。
     * 用「条数 + 文本」当指纹，条数变化能覆盖"切了会话但最后一句碰巧一样"。
     */
    private var lastSeenFingerprint: String = ""

    /** 自动检查的节流。读消息要遍历树，不必每个事件都读。 */
    private var lastAutoCheckElapsed: Long = 0L

    /** 最近一次自动处理的结果，首页会显示。 */
    @Volatile
    var lastAutoNote: String = ""
        private set

    /**
     * 最近几条自动处理的记录（新的在前）。
     *
     * 只留一条时，用户反复说"卡住了"，但界面上只有最后那句话 ——
     * 而"卡住"恰恰是一个过程：读了、判了、填了、然后就没了。
     * 留 4 条就能看出它停在哪一步。
     *
     * 缓冲里实际存 [LOG_RING] 条：界面上只画 4 条（多了挤掉面板），
     * 但问答助手要能往回看 30 条 —— 它回答"为什么没发出去"靠的就是这些。
     */
    private val autoLog = ArrayDeque<String>(LOG_RING)

    /** 每写一行 +1，界面拿来判"要不要重画"。只在 [logAuto] 里改。 */
    @Volatile
    private var notesSeq = 0

    /** 最近一次写日志的时刻（elapsedRealtime）。演示心跳用它判"多久没动静"。 */
    @Volatile
    private var lastLogAt = 0L

    /**
     * 上一次心跳的时刻（elapsedRealtime）。
     *
     * 和上次心跳的时刻是两个不同的数：
     *   · `now - demoQuietSince` = 多久没推进（业务静默，见 [demoQuietSince]）；
     *   · `now - lastBeatAt` = 心跳自己有没有按时跳（进程有没有被限速）。
     * 前者大、后者正常 → 逻辑卡住，改代码；两者一起大 → 进程被系统冻住，
     * 改代码一点用都没有（2026-12-12 真机那 44 秒就是这么分开的）。
     */
    @Volatile
    private var lastBeatAt = 0L

    /**
     * 这一场「从哪一刻起什么都没在等」（elapsedRealtime），0 = 此刻不算静默。
     *
     * **为什么不能用 `now - lastLogAt` 判静默：`logAuto` 自己会把它打到 now**
     *（见 [logAuto]）。于是告警写一次、静默计时就归零一次 —— 告警阈值 30 秒、
     * 兜底阈值 45 秒，计时**永远到不了 45 秒**，那道「谁都没排下一步就自己接上」
     * 的兜底从加进来的那天起一次都没跑过。
     *
     * 2026-12-12 真机（新设备）就是这个形状：面板每 30 秒一条
     * 「已经 30 秒没有任何动作」，读数在 30 / 35 / 30 / 37 秒之间来回晃，
     * 一条「重新接上」都没有 —— 告警在假装报告静默，其实自己在结束静默。
     *
     * 现在单独记一个起点，只有「真的有事在等」（排程 / 冷却 / 等粘贴）才归零。
     */
    @Volatile
    private var demoQuietSince = 0L

    /**
     * 这一场自动接上过几次。
     *
     * 第一次是正常兜底（某个出口漏了排下一步），只写一行说明；
     * 从第二次起把「当前状态」一起写出来 —— 反复静默说明接上也白接，
     * 那时需要的是状态而不是又一句"已接上"。
     */
    @Volatile
    private var demoStallRecoveries = 0

    /** 界面上的那 4 条。 */
    fun recentNotes(): List<String> = synchronized(this) { autoLog.take(4) }

    /**
     * 日志版本号。首页靠它决定"要不要重画"。
     *
     * 为什么需要：面板只在 onResume 和点按钮那一刻重画，而演示是**后台**在跑 ——
     * 用户盯着面板等结果时看到的是静止的旧列表，于是"开了全自动什么都没发生"。
     * 真机 2026-12-05：日志里其实有，界面上一条都不多。
     */
    fun notesVersion(): Int = notesSeq

    /**
     * 首页的「流动倒计时」：距下一个动作（下一条招呼 / 下一步）还剩多久。
     *
     * 为什么要有：BOSS 搜索两个招呼之间要隔 60~150 秒，页面上只有一句静态的
     * 「下一个岗位约 87 秒后」，用户盯几秒就分不清是卡死了还是还在等。
     * 界面每秒调它一次，把剩余时间实时往下走；不在跑或没有等待时返回空串。
     */
    fun autoCountdownText(): String {
        if (!demoActive && !batchActive) return ""
        val now = SystemClock.elapsedRealtime()
        val greetLeft = if (demoActive && bossSearchNextGreetAt > now) {
            bossSearchNextGreetAt - now
        } else {
            0L
        }
        val busyLeft = if (bossSearchBusyUntil > now) bossSearchBusyUntil - now else 0L
        // 58 同城「搜索并投递」也有一分钟级的岗位间隔：同样要让人看出来是在等、不是卡住。
        val wubaApplyLeft = if (demoActive && wubaNextApplyAt > now) {
            wubaNextApplyAt - now
        } else {
            0L
        }
        val wubaBusyLeft = if (wubaBusyUntil > now) wubaBusyUntil - now else 0L
        val demoRestLeft = if (demoActive && demoNextRoundAt > now) {
            demoNextRoundAt - now
        } else {
            0L
        }
        val (label, left) = when {
            bossReplyPhase != BOSS_REPLY_PHASE_OFF && busyLeft > 0L -> "查回复的下一步" to busyLeft
            greetLeft > 1_500L -> "下一条招呼" to greetLeft
            wubaApplyLeft > 1_500L -> "下一条投递" to wubaApplyLeft
            demoRestLeft > 1_500L -> "下一条回复（防风控）" to demoRestLeft
            busyLeft > 0L -> "下一步" to busyLeft
            wubaBusyLeft > 0L -> "下一步" to wubaBusyLeft
            else -> return ""
        }
        val sec = (left + 999L) / 1000L
        val clock = String.format(Locale.US, "%02d:%02d", sec / 60L, sec % 60L)
        val tail = when {
            demoActive && (bossSearchGreeted > 0 || bossSearchNextGreetAt > 0L) -> {
                val leftToCheck = bossReplyCheckLeft(bossSearchGreeted, demoLimit)
                " · 已打招呼 $bossSearchGreeted/$demoLimit 个 · " +
                    if (leftToCheck > 0) "还差 $leftToCheck 个查回复" else "马上回消息页查回复"
            }
            demoActive && (wubaApplied > 0 || wubaNextApplyAt > 0L) ->
                " · 已投递 $wubaApplied/$demoLimit 个"
            else -> ""
        }
        return "⏳ 距$label $clock$tail"
    }

    /**
     * 问答助手用的完整近况（不给界面用）。
     *
     * 界面只画 4 条是因为位置不够；模型没有这个限制，而"上次为什么停"
     * 往往发生在七八步之前 —— 只给它 4 条，它只能背通用排查顺序。
     */
    fun noteHistory(limit: Int = LOG_RING): List<String> =
        synchronized(this) { autoLog.take(limit) }

    /**
     * 给输入法顶栏的「运行问题」一行（2026-12-22 用户需求：卡住后不用回 App 看日志）。
     *
     * 判据是**这一场最近的一条问题**，从新往旧找：
     *  - 停下原因：以「演示停下」「演示结束」「演示没有开始」「连点停止」「连点结束」
     *    「这个平台读不到会话列表」开头（实际行是 `[HH:mm:ss] xxx`，去掉时间戳后比）；
     *  - 卡住告警 / 兜底：「已经 N 秒没有任何动作」「上一步超时」「看不到目标界面」「请手动切到目标应用」；
     *  - 被环境打断的提示：「切到目标应用失败」「系统把目标 App 顶下去了」。
     * 只在**这一场还在跑或刚停**时才返回（[autoLog] 时间戳不超过 [RUN_PROBLEM_FRESH_MS]），
     * 否则会把昨天的旧问题一直挂在顶栏上。
     *
     * 返回的是一行短文案（前缀「⚠ 」），说不下就截断；没有 = 空串。
     * **不读盘**（只用内存环），不会被 IO 卡住；输入法每 1.5 秒调一次，成本可忽略。
     */
    fun runProblemNote(nowMs: Long = System.currentTimeMillis()): String {
        val ring = synchronized(this) { autoLog.toList() }
        for (line in ring) {
            if (!isProblemLine(line)) continue
            val ts = lineStampMs(line) ?: continue
            if (nowMs - ts > RUN_PROBLEM_FRESH_MS) return ""
            val body = line.substringAfter("] ", line).replace("\n", " ").trim()
            return "⚠ " + body.take(60)
        }
        return ""
    }

    /** 这一行是不是「运行问题」（停下原因 / 卡住告警 / 被环境打断）。 */
    private fun isProblemLine(line: String): Boolean {
        val body = line.substringAfter("] ", line)
        if (PROBLEM_PREFIXES.any { body.startsWith(it) }) return true
        if (body.startsWith("已经 ") && body.contains("没有任何动作")) return true
        return body.contains("上一步超时")
    }

    /** 日志行开头的 `[HH:mm:ss]` → 今天的毫秒时刻；没有/解析不了 → null。 */
    private fun lineStampMs(line: String): Long? {
        val m = Regex("^\\[(\\d{2}):(\\d{2}):(\\d{2})]").find(line) ?: return null
        val c = java.util.Calendar.getInstance()
        c.set(java.util.Calendar.HOUR_OF_DAY, m.groupValues[1].toInt())
        c.set(java.util.Calendar.MINUTE, m.groupValues[2].toInt())
        c.set(java.util.Calendar.SECOND, m.groupValues[3].toInt())
        c.set(java.util.Calendar.MILLISECOND, 0)
        return c.timeInMillis
    }

    /**
     * 记一次窗口切换（**不论是不是目标平台**）。
     *
     * 只在 `TYPE_WINDOW_STATE_CHANGED` 上记：`TYPE_WINDOWS_CHANGED` 太密
     * （滚动、弹菜单、状态栏刷新都会发），几个呼吸就能把 [WIN_TRACE_MAX] 刷穿，
     * 反而把「谁把 App 顶到桌面」那一条挤出去。
     *
     * 同一窗口 3 秒内不重复记 —— 输入法自绘、列表重排会连着发同一条。
     */
    @Synchronized
    private fun traceWindow(pkg: String?, cls: String?) {
        val key = pkg.orEmpty() + "·" + cls.orEmpty()
        val now = SystemClock.elapsedRealtime()
        if (key == winTraceKey && now - winTraceAt < 3_000L) return
        winTraceKey = key
        winTraceAt = now
        val short = cls?.substringAfterLast('.')?.takeIf { it.isNotEmpty() } ?: "-"
        winTrace.addFirst("[${hhmmNow()}] ${pkgLabel(pkg)} $pkg · $short")
        while (winTrace.size > WIN_TRACE_MAX) winTrace.removeLast()
    }

    /**
     * 包名 → 人话（目标 / 自己 / 桌面 / 别的）。
     *
     * **只此一份。** 事件驱动的那条轨迹和轮询发现的那条（[tracePoll]）说的是同一件事，
     * 各写一份必然有一天只改了一处 —— 用户会在同一条轨迹里看到「桌面」和「launcher」
     * 两种叫法，然后开始怀疑日志是两套程序写的。
     */
    private fun pkgLabel(pkg: String?): String = when {
        pkg == null -> "窗口=?"
        pkg == packageName -> "自己"
        isTarget(pkg) -> "目标"
        pkg == "com.miui.home" || pkg.endsWith(".launcher") || pkg == "com.android.launcher3" ->
            "桌面"
        else -> "别的"
    }

    /** 统一时间戳（轨迹 / 体检 / 轮询共用一种写法）。 */
    private fun hhmmNow(): String =
        SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(Date())

    /**
     * 记一次「程序自己发的切换动作」。
     *
     * 只有结果、没有动作，是最难读的一种轨迹：720 那台上用户看到的是
     * 「正在切到目标应用…」后面紧跟「前台是 com.miui.home」，而这中间
     * **到底有没有真的 startActivity**、发了之后前台动没动，一个字都没有。
     * 动作进了轨迹，这三件事就能按时间排成一句人话。
     */
    @Synchronized
    private fun traceAction(what: String) {
        winTrace.addFirst("[${hhmmNow()}] 动作·$what")
        while (winTrace.size > WIN_TRACE_MAX) winTrace.removeLast()
    }

    /**
     * 记一次「前台变了」，但**是轮询看到的、不是事件告诉我的**。
     *
     * 这一条专治 2026-12-11 那个假象：轨迹最新一条停在 `21:05:21`，
     * 30 秒后前台已经是桌面，中间**一条窗口事件都没有** —— 于是"掉到桌面"
     * 这件事在轨迹里彻底缺席，只剩一句结论。事件可以断，前台不会凭空变：
     * 自己看一眼前台是谁，比等事件可靠。
     */
    @Synchronized
    private fun tracePoll(cur: String?, ev: Long) {
        winTrace.addFirst(
            "[${hhmmNow()}] 轮询·${pkgLabel(cur)} $cur" + if (ev == 0L) " · 无事件" else "",
        )
        while (winTrace.size > WIN_TRACE_MAX) winTrace.removeLast()
    }

    /** 最近的窗口轨迹（新 → 旧）。给「看不到目标界面」和停止文案用。 */
    fun windowTrace(limit: Int = 10): List<String> = synchronized(this) { winTrace.take(limit) }

    /**
     * 心跳体检：**每 30 秒往盘上写一行状态，不进界面日志**。
     *
     * 为什么只落盘：界面上只有 4 格，这一行写进去立刻被业务日志挤掉；
     * 而它要回答的那个问题——「113 秒没有任何动作」的这 113 秒里，
     * 心跳到底跑没跑、`planned` 是不是恒为 true、主循环还在不在——
     * 对排查是唯一的关键，对用户全是噪声。
     *
     * 2026-12-11 720 那台就是卡在这里：45 秒那道「谁都没排下一步」的网
     * 本该先触发，实际却打到 113 秒才触发 —— 说明那 113 秒里**心跳自己被延后了**
     * （息屏 / doze / 主线程被占），或者 `planned` 一直被某个没执行的定时器占着。
     * 两者处置完全相反，而当时的日志一个字都没留。
     */
    private fun traceBeat(idleMs: Long, quietMs: Long, planned: Boolean) {
        val now = SystemClock.elapsedRealtime()
        if (now - beatTraceAt < 30_000L) return
        beatTraceAt = now
        val hhmm = hhmmNow()
        val pm = getSystemService(PowerManager::class.java)
        RunLog.append(
            this,
            "[$hhmm] 心跳 idle=${idleMs / 1000}s quiet=${quietMs / 1000}s planned=$planned batch=$batchActive " +
                "cool=${demoCoolStart > 0} draft=${demoDraftText.length} " +
                "skip=${demoSkippedDraft.length} pend=$demoPendingSend " +
                "paste=${demoPasteUntil > 0} fg=${rootInActiveWindow?.packageName ?: "null"} " +
                "screen=${if (pm?.isInteractive == true) "on" else "off"} ev=$evRecv",
        )
    }

    /**
     * 前台轮询：**不问事件，自己每 1.5 秒看一眼前台是谁**。
     *
     * 为什么必须另起一路：2026-12-11 720 那台的截图里，轨迹最新一条停在
     * `21:05:21`，而结论写在 `21:05:51`，前台已经是 `com.miui.home` ——
     * 中间 30 秒**一条 `TYPE_WINDOW_STATE_CHANGED` 都没有**。事件层对
     * "什么也没发生的那 30 秒"是瞎的，而问题恰恰全在那 30 秒里。
     *
     * 一路仪器同时回答三个问题，缺一条就还得靠猜：
     *   1. **前台什么时候变成谁的** —— 不看事件，看现在（`tracePoll` 补进轨迹）；
     *   2. **事件流还活着吗** —— 连续 4.5 秒零事件就是断流（服务被冻结 / 降权）；
     *   3. **主线程还转吗** —— 这条 tick 自己迟到了多久（迟到 ≠ 空转，是排队）。
     *
     * 只在演示 / 连点 / 单条自动时才轮询：平时每 1.5 秒一次跨进程读窗口是白烧电。
     */
    private fun armFgWatch() {
        stopFgWatch()
        fgTickAt = 0L
        fgPollPkg = null
        evRecvAtTick = evRecv
        fgQuietTicks = 0
        val task = object : Runnable {
            override fun run() {
                // 已经被 stopFgWatch 换掉（队列里还留着这一条）→ 不再接力
                if (fgTickTask !== this) return
                mainHandler.postDelayed(this, FG_TICK_MS)
                val now = SystemClock.elapsedRealtime()
                val gap = if (fgTickAt == 0L) 0L else now - fgTickAt
                fgTickAt = now
                val busy = demoActive || batchActive || autoRunning
                if (!busy) {
                    evRecvAtTick = evRecv
                    fgQuietTicks = 0
                    fgPollPkg = null
                    return
                }
                val pm = getSystemService(PowerManager::class.java)
                val screenOn = pm?.isInteractive == true
                // **迟到 ≠ 空转**：doze 和「主线程被某个动作占住」都会让 tick 迟到，
                // 两种处置相反，所以 screen 必须和它一起写。
                if (gap > FG_TICK_LATE_MS) {
                    RunLog.append(
                        this@CaptureService,
                        "[${hhmmNow()}] 前台轮询迟到 ${gap / 1000} 秒（screen=" +
                            (if (screenOn) "on" else "off") + " 演示=$demoActive 连点=$batchActive）" +
                            " —— 主线程被占，或者机器在 doze / 息屏",
                    )
                }
                val ev = evRecv - evRecvAtTick
                evRecvAtTick = evRecv
                // **读窗口要能失败**：这是主线程上的 Runnable，抛出去就是整机崩溃 ——
                // 换个 ROM 读不到窗口是常事，取证工具绝不能变成新的故障源。
                val cur = runCatching { rootInActiveWindow?.packageName?.toString() }.getOrNull()
                // `null` 也是一种前台（读不到窗口：服务没绑上 / 没拿到窗口内容权限），
                // 但不能从"一开始就是 null"那一刻开始刷 —— 那是常态，不是变化。
                if (cur != fgPollPkg && (cur != null || fgPollPkg != null)) {
                    // 只有「这段时间零事件」才补记：有事件的时候事件层自己记过了，
                    // 这里再记一条会让每个切面在轨迹里出现两行，反而更难读。
                    if (ev == 0L || fgPollPkg == null || cur == null) tracePoll(cur, ev)
                    fgPollPkg = cur
                    fgQuietTicks = 0
                    return
                }
                if (ev == 0L) {
                    fgQuietTicks++
                    if (fgQuietTicks >= FG_QUIET_TICKS && now - fgQuietNoteAt > FG_QUIET_NOTE_MS) {
                        fgQuietNoteAt = now
                        RunLog.append(
                            this@CaptureService,
                            "[${hhmmNow()}] 连续 ${FG_TICK_MS * FG_QUIET_TICKS / 1000} 秒" +
                                "没收到任何无障碍事件（前台=$cur screen=" +
                                (if (screenOn) "on" else "off") + "）" +
                                " —— 事件流断了，轨迹里这一段必然是空白",
                        )
                    }
                } else {
                    fgQuietTicks = 0
                }
            }
        }
        fgTickTask = task
        mainHandler.postDelayed(task, FG_TICK_MS)
    }

    private fun stopFgWatch() {
        fgTickTask?.let { mainHandler.removeCallbacks(it) }
        fgTickTask = null
    }

    @Synchronized
    /** 写进首页日志（界面显示最近 4 条，缓冲里留 [LOG_RING] 条）。 */
    fun logAuto(note: String) {
        val hhmm = SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(Date())
        autoLog.addFirst("[$hhmm] $note")
        while (autoLog.size > LOG_RING) autoLog.removeLast()
        lastAutoNote = autoLog.first()
        lastLogAt = SystemClock.elapsedRealtime()
        notesSeq++
        // **同一行同时落盘**（2026-12-11）。
        //
        // 内存里只有 [LOG_RING] 条、界面只画 4 条，而"出事之前"那几行恰恰是答案：
        // 720 那台发完一条就不动了，用户截到的四格全被"看不到目标界面"刷满，
        // 前因一条不剩 —— 取证只能靠盘上那份。异步、可丢、不阻塞（见 [RunLog]）。
        RunLog.append(this, autoLog.first())
        // 本地/模拟器联调：界面上的 4 条在无人值守跑的时候读不到，
        // 但 adb logcat 里能一条条看，才知道它停在哪一步。
        // 只在 debug 打进系统日志 —— 正式包里这些行含对方原话，不该外泄。
        if (BuildConfig.DEBUG) android.util.Log.i("AutoReply", note)
    }

    /**
     * 一行"现在处于什么状态"，给问答助手当现场。
     *
     * 模型最容易答歪的地方就是"不知道现在什么样"：它会让你去检查一个
     * 本来就开着的开关。这几项都是服务自己知道的，现读最准。
     */
    fun liveSnapshot(): String {
        val pkg = lastTargetPkg
        val label = labelOf(pkg).ifEmpty { pkg ?: "（没在目标应用里）" }
        val sinceFill = if (lastFillAt <= 0L) {
            "还没填过"
        } else {
            val sec = (SystemClock.elapsedRealtime() - lastFillAt) / 1000
            "上次填入 ${sec} 秒前"
        }
        val work = when {
            demoActive -> "全自动演示在跑（已发 $demoSent/$demoLimit 条）"
            batchActive -> "连点/演示的心跳在跑（连点剩 $batchLeft 个）"
            else -> "没有在跑的任务"
        }
        val ime = if (com.autoreply.app.platform.TextWriter.isOurImeSelected(this)) {
            "输入法：简输入（能写被隐藏的输入框）"
        } else {
            "输入法：不是简输入（输入框不可见的平台填不进去）"
        }
        return "前台：$label ｜ $work ｜ $sinceFill ｜ $ime"
    }

    /**
     * 监听器要留引用：`removeListener { }` 传的是个新 lambda，
     * 起不到解除作用，会在服务重建后叠加多份回调。
     */
    private val hitListener: (MessageNotificationListener.Hit) -> Unit = { hit ->
        onNotification(hit)
    }

    /** 复制即触发的剪贴板监听（只在读降级平台上用）。 */
    private val clipListener = android.content.ClipboardManager.OnPrimaryClipChangedListener {
        handleClipboardChange(null)
    }
    private var clipListenerOn = false
    private var lastSeenClipRaw = ""
    private var lastSeenClipAt = 0L
    private var lastClipTriggerAt = 0L
    private var lastClipTriggerText = ""
    private val clipBurst = ArrayList<String>()
    private var clipBurstPkg = ""
    private var clipBurstRunnable: Runnable? = null

    /**
     * 摘树平台（他趣/觅友）最近无障碍事件文本采样，供抓取排查「事件本身有没有吐出消息」。
     * 只在 message.isEmpty() || readFallback 平台记录，正常平台零开销。
     */
    private val recentEventLines = ArrayDeque<String>()

    /**
     * 剪贴板变动统一入口：可由无障碍服务自身或简输入（AutoReplyImeService）回调触发。
     *
     * 为什么两条路汇到这里：
     * - Android 10+（尤其小米 MIUI/HyperOS）常拦住后台无障碍服务的剪贴板读取，
     *   而当前激活的简输入拥有合法的前台级读取权，先读出原文再交到这里；
     * - 两条回调可能在同一毫秒同时触发，这里统一去重、2.2 秒防抖合并连发复制（最多 5 条）。
     * - 仍只对 **读降级平台**（他趣/觅友）生效，在其他 App（微信/浏览器等）里复制绝不介入。
     */
    fun handleClipboardChange(prefetchedRaw: String? = null) {
        val cfg = config ?: return
        if (!cfg.clipboardAuto) return
        val now = System.currentTimeMillis()
        val raw = prefetchedRaw?.trim().orEmpty().ifEmpty {
            com.autoreply.app.platform.ClipboardPeerText.readRaw(this)
        }.ifEmpty {
            com.autoreply.app.ime.AutoReplyImeService.instance?.let {
                com.autoreply.app.platform.ClipboardPeerText.readRaw(it)
            }.orEmpty()
        }
        if (raw.isEmpty()) return
        if (raw == lastSeenClipRaw && now - lastSeenClipAt < 1_500L) return
        lastSeenClipRaw = raw
        lastSeenClipAt = now

        val text = com.autoreply.app.platform.ClipboardPeerText.sanitize(raw, cfg) ?: return
        if (text.length > 120) return

        // 优先看当前活动窗口；若是本 App 面板/空窗口，再兜底看 targetRoot 或简输入绑定包名。
        // 若用户在微信/浏览器等无关 App 前台，activePkg 非空且非本 App → 直接退出，绝不误触发。
        val activePkg = rootInActiveWindow?.packageName?.toString().orEmpty()
        val pkg = when {
            Profiles.forPackage(activePkg)?.readFallback == true -> activePkg
            activePkg.isNotEmpty() && activePkg != packageName -> ""
            else -> targetRoot()?.packageName?.toString()
                ?.takeIf { Profiles.forPackage(it)?.readFallback == true }
                ?: com.autoreply.app.ime.AutoReplyImeService.instance?.boundPackage()
                    ?.takeIf { Profiles.forPackage(it)?.readFallback == true }
                    .orEmpty()
        }
        if (pkg.isEmpty()) return

        // 同一句 15 秒内不重复触发（防止"复制→粘贴→再复制"来回打转）
        if (clipBurst.isEmpty() && text == lastClipTriggerText && now - lastClipTriggerAt < 15_000L) {
            return
        }

        if (clipBurstPkg != pkg) {
            clipBurst.clear()
            clipBurstPkg = pkg
        }
        if (text in clipBurst) return
        if (clipBurst.size < 5) clipBurst.add(text)

        clipBurstRunnable?.let { mainHandler.removeCallbacks(it) }
        val count = clipBurst.size
        if (count == 1) {
            logAuto("复制即触发（2 秒内可再复制拼多条）：${text.take(14)}")
        } else {
            logAuto("合并第 $count 条复制：${text.take(14)}")
        }
        val task = Runnable {
            val batch = drainPendingClipBurst(pkg)
            if (batch.isEmpty()) return@Runnable
            lastClipTriggerAt = System.currentTimeMillis()
            lastClipTriggerText = batch.last()
            ReplyRunner(this, cfg).runOnce(manual = true, clipLines = batch)
        }
        clipBurstRunnable = task
        mainHandler.postDelayed(task, 2_200L)
    }

    /** 取出并清空等待防抖合并的复制消息，避免手动点「生成下一条」与定时任务重复跑两遍。 */
    fun drainPendingClipBurst(pkg: String): List<String> {
        if (clipBurst.isEmpty()) return emptyList()
        if (pkg.isNotEmpty() && clipBurstPkg.isNotEmpty() && clipBurstPkg != pkg) {
            return emptyList()
        }
        clipBurstRunnable?.let { mainHandler.removeCallbacks(it) }
        clipBurstRunnable = null
        val out = clipBurst.toList()
        clipBurst.clear()
        clipBurstPkg = ""
        return out
    }

    @Synchronized
    private fun recordDiagnosticEvent(pkg: String, event: AccessibilityEvent) {
        val profile = Profiles.forPackage(pkg)
        val needDiag = profile == null || profile.message.isEmpty() || profile.readFallback
        if (!needDiag) return
        val evText = event.text
            ?.mapNotNull { it?.toString()?.trim()?.takeIf { s -> s.isNotEmpty() } }
            ?.joinToString(" | ")
            .orEmpty()
        val evDesc = event.contentDescription?.toString()?.trim().orEmpty()
        val srcText = runCatching { event.source?.text?.toString()?.trim().orEmpty() }.getOrDefault("")
        val srcDesc = runCatching { event.source?.contentDescription?.toString()?.trim().orEmpty() }.getOrDefault("")
        if (evText.isEmpty() && evDesc.isEmpty() && srcText.isEmpty() && srcDesc.isEmpty()) return

        val hhmm = SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(Date())
        val line = buildString {
            append("# [").append(hhmm).append("] ").append(pkg)
            append(" t=").append(event.eventType)
            if (evText.isNotEmpty()) append(" ev=\"").append(evText.replace('\n', ' ').take(40)).append('"')
            if (evDesc.isNotEmpty()) append(" desc=\"").append(evDesc.replace('\n', ' ').take(40)).append('"')
            if (srcText.isNotEmpty()) append(" src=\"").append(srcText.replace('\n', ' ').take(40)).append('"')
            if (srcDesc.isNotEmpty()) append(" srcDesc=\"").append(srcDesc.replace('\n', ' ').take(40)).append('"')
        }
        if (recentEventLines.lastOrNull() == line) return
        recentEventLines.addLast(line)
        while (recentEventLines.size > 10) recentEventLines.removeFirst()
    }

    @Synchronized
    private fun recentEventsFor(pkg: String): List<String> =
        if (pkg.isEmpty()) recentEventLines.toList()
        else recentEventLines.filter { it.contains(" $pkg ") }

    private fun registerClipListener() {
        if (clipListenerOn) return
        val cm = runCatching {
            getSystemService(android.content.ClipboardManager::class.java)
        }.getOrNull() ?: return
        runCatching {
            cm.addPrimaryClipChangedListener(clipListener)
            clipListenerOn = true
        }
    }

    private fun unregisterClipListener() {
        if (!clipListenerOn) return
        val cm = runCatching {
            getSystemService(android.content.ClipboardManager::class.java)
        }.getOrNull()
        runCatching { cm?.removePrimaryClipChangedListener(clipListener) }
        clipListenerOn = false
    }

    override fun onServiceConnected() {
        super.onServiceConnected()
        // **instance 先落地，再做别的**。理由：这个函数后面任何一步抛异常
        // （配置读不出来、SharedPreferences 建不了、assets 坏了），服务本身其实
        // 还能读界面，但 `instance == null` 会让首页显示「已授权，未连接」——
        // 用户分不清是"开关没生效"还是"某一步配坏了"，只能重装。
        // 实测（2026-12-10 模拟器）：覆盖安装后确实会有一段 stale，系统几十秒后
        // 自己 bind 回来；那种是"等一下就好"。放任 exception 挡住赋值的，是永久。
        instance = this
        // 配置读不到不该让服务变成"未连接"：先记下错误，界面上能看到原因。
        config = runCatching { AppConfig(this) }
            .onFailure { logAuto("配置读取失败：${it.message}") }
            .getOrNull()
        // 界面配置在服务连上时读一次即可：改了 profiles.json 需要重装包，
        // 而改动配置本来就是发版行为，不做热加载。
        Profiles.load(this)
        attachAsConnected()
    }

    /**
     * 真正连上之后的接线（[onServiceConnected] 与 [onRebind] 共用）。
     *
     * 拆出来只为一件事：**系统 unbind 之后重新连上，只会走 `onRebind`，不会
     * 再走 `onServiceConnected`**。两处各写一份的话，迟早在某一条路上漏接线 ——
     * 症状全是"能生成但不会自动"：通知不进来、心跳停了、剪贴板认不出粘贴。
     */
    private fun attachAsConnected() {
        // 前台轮询要在 `attached` 这道闸**之前**挂：系统 unbind 之后重新连上走的是
        // onRebind，那时 attached 已经是 true、这里会提前 return —— 挂在后面
        // 等于"重新连上之后再出事，取证就没了"，而那恰恰是最容易出事的时候。
        // armFgWatch 自己会先撤旧的，重复调用无害。
        armFgWatch()
        // 应用内更新：只查、不下载、不安装（真下载/安装由用户在设置页点）。
        // 放在 [attached] 这道闸**之前**：系统 unbind 之后重连走的是 onRebind，
        // 那时 attached 已经是 true，挂在后面等于"重连那次永远不查"——
        // 而这恰恰是最容易错过时机的一次（手机重启后服务就是重连回来的）。
        // 6 小时那道闸在 shouldAutoCheck 里，重复调用不会真的多查一次。
        maybeCheckUpdate()
        // 已经接过一次就只补心跳，别的都不再挂。
        // `listeners` 是 CopyOnWriteArrayList，重复 add 同一个 hitListener 会让
        // 一条通知被处理两遍（去重能挡住重复回复，但白烧一次模型）；有的 ROM
        // 确实会把 onServiceConnected 连调两次。
        if (attached) {
            startDiagBeat()
            return
        }
        attached = true
        instance = this

        // 通知 → 自动处理的接线。listener 只负责"听到"，判断和动作都在这里。
        MessageNotificationListener.addListener(hitListener)
        // "看到了却没用上"的通知，也写进首页日志。
        // 没有这条，用户只能看到"没反应"，分不清是没收到、还是收到了被忽略。
        MessageNotificationListener.diag = { note -> logAuto(note) }
        // 现场包里的日志尾：首页只画 4 行（位置不够），上报要 60 行 ——
        // 「点的时候到底发生了什么」多半在七八步之前。
        Diag.logProvider = { noteHistory(60) }
        registerClipListener()

        // 心跳：进程活着就一直报。挂服务自己的 handler，不挂面板的刷新定时器
        // （那个在 onStop 里会被撤掉，锁屏后正好全变灰）。
        startDiagBeat()
    }

    /**
     * 起自动心跳。已经起着就先撤再排，不会叠出两条链。
     *
     * 关掉开关后**这条循环仍然在跑**，只是 `Diag.beat` 自己会提前 return。
     * 这样做是为了"用户中途打开开关立刻生效" —— 排下一次的地方如果也跟着
     * 开关走，打开开关后要等下次重连服务才会开始报，看起来就是"开关没用"。
     */
    private fun startDiagBeat() {
        stopDiagBeat()
        val task = object : Runnable {
            override fun run() {
                // 已经被换掉/撤掉（stopDiagBeat 之后队列里还留着这一条）→ 不再接力
                if (diagBeatTask !== this) return
                val cfg = config
                if (cfg != null) {
                    // 先把上一轮积压的现场包补出去，再报心跳 ——
                    // 顺序反了的话，面板上「积压 N」会先涨后落，看起来像刚又出错。
                    Diag.flushPending(this@CaptureService, cfg)
                    // 「多久没动」= 距最后一次**确认发出**多久。两个来源，优先级有别：
                    // 本进程发过就用单调时钟（不受用户改系统时间影响，最准）；
                    // 本进程还没发过才回落到落盘的墙上时间（重启后仍然算得对）。
                    // 两个都没有 → null。**不许兜 0**：0 会被面板读成"刚刚动过"。
                    val idle = if (lastSendOkAt > 0L) {
                        (SystemClock.elapsedRealtime() - lastSendOkAt) / 1000
                    } else {
                        lastSentAgoSec(cfg.reportLastSentAt)
                    }
                    // 回调是空的：**上报失败绝不写进 autoLog**。断网时它每分钟
                    // 失败一次，写进去就把用户唯一能看的四行日志刷没了。
                    Diag.beat(
                        this@CaptureService,
                        cfg,
                        Diag.Snap(
                            pkg = lastTargetPkg.orEmpty(),
                            demo = demoActive,
                            sent = diagSent,
                            fail = diagFail,
                            idleSec = idle,
                        ),
                    )
                }
                mainHandler.postDelayed(this, DIAG_BEAT_MS)
            }
        }
        diagBeatTask = task
        mainHandler.postDelayed(task, DIAG_BEAT_FIRST_MS)
    }

    private fun stopDiagBeat() {
        diagBeatTask?.let { mainHandler.removeCallbacks(it) }
        diagBeatTask = null
    }

    /**
     * 盯着安装界面找「安装」，找到就点一下。
     *
     * 三层闸，缺一层都会伤到人：
     *   ① `updateAutoInstall`：用户自己开的（默认关）—— 去点别人的界面这件事必须知情
     *   ② [UpdateChecker.shouldTapInstaller]：**刚发起过安装**的 3 分钟窗口 ——
     *      否则系统任何一次弹框都会被当成安装界面
     *   ③ 包名是安装器 + 按钮文字在白名单里（白名单**没有「取消」**）——
     *      点错地方的代价是把用户刚点的那次安装作废
     *
     * 轮询而不是只试一次：安装器窗口先出来、按钮后出来（要算完权限才画）。
     * 只靠一次窗口事件，必然在加载圈那一帧落空。
     */
    private fun armInstallTap() {
        val cfg = config ?: return
        if (!cfg.updateAutoInstall) return
        if (installTapTask != null) return
        installTapTries = 0
        val task = object : Runnable {
            override fun run() {
                if (installTapTask !== this) return
                if (tryTapInstallerOnce()) {
                    installTapTask = null
                    return
                }
                installTapTries++
                if (installTapTries >= INSTALL_TAP_TRIES) {
                    installTapTask = null
                    logAuto(
                        "安装界面：找了 ${INSTALL_TAP_TRIES} 次没看到「安装」—— 留给你自己点" +
                            "（有些 ROM 要先同意权限清单才出这个按钮）"
                    )
                    return
                }
                mainHandler.postDelayed(this, INSTALL_TAP_GAP_MS)
            }
        }
        installTapTask = task
        mainHandler.postDelayed(task, INSTALL_TAP_FIRST_MS)
    }

    /** 试一次：找到了就点，点到返回 true。 */
    private fun tryTapInstallerOnce(): Boolean {
        if (!UpdateChecker.shouldTapInstaller(SystemClock.elapsedRealtime())) return false
        val root = rootInActiveWindow ?: return false
        if (!UpdateChecker.isInstallerPackage(root.packageName?.toString().orEmpty())) return false
        val btn = findInstallerButton(root) ?: return false
        val label = btn.text?.toString()?.trim().orEmpty()
        // 先走节点点击（不经过屏幕，不怕被别的窗口挡住）；
        // 不认点击回调的 ROM 再退回坐标 —— 顺序不能反，坐标在别人的
        // 界面上更容易点偏。
        var ok = runCatching {
            btn.performAction(AccessibilityNodeInfo.ACTION_CLICK)
        }.getOrDefault(false)
        if (!ok) {
            val rect = Rect()
            btn.getBoundsInScreen(rect)
            if (!rect.isEmpty) {
                ok = com.autoreply.app.platform.TextWriter.tapAt(
                    this, rect.exactCenterX(), rect.exactCenterY()
                )
            }
        }
        if (ok) {
            UpdateChecker.markInstallerTapped()
            logAuto("安装界面：自动点了「$label」")
        }
        return ok
    }

    /** BFS 找那个按钮。文本要**精确等于**白名单里的某一个，不许 startsWith。 */
    private fun findInstallerButton(root: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        val queue = ArrayDeque<AccessibilityNodeInfo>()
        queue.add(root)
        var visited = 0
        while (queue.isNotEmpty() && visited++ < INSTALL_TAP_MAX_NODES) {
            val n = queue.removeFirst()
            val text = n.text?.toString()?.trim().orEmpty()
            if (text.isNotEmpty() && n.isEnabled &&
                UpdateChecker.INSTALL_BUTTON_TEXTS.any { text == it }
            ) {
                return n
            }
            for (i in 0 until n.childCount) n.getChild(i)?.let { queue.add(it) }
        }
        return null
    }

    /**
     * 自动检查更新（**只查，不下不装**）。
     *
     * 为什么不顺手把下载也做掉：下载会和演示抢网、抢 CPU，而演示跑到一半被
     * 拖慢一分钟，用户看到的是"又卡了"——那种卡我们刚花好几轮才修干净。
     * 查到就写一行日志，安装由用户在设置页点。
     *
     * 为什么把「上次检查时间」写在**发请求之前**：检查失败时也要计入，
     * 否则断网时每次重连都试一遍，日志会被"检查失败"刷屏。
     */
    private fun maybeCheckUpdate() {
        val cfg = config ?: return
        if (!UpdateChecker.shouldAutoCheck(cfg)) return
        if (cfg.updateUrl.isBlank()) return
        cfg.updateLastCheckAt = System.currentTimeMillis()
        Thread {
            val latest = UpdateChecker.check(cfg).getOrNull() ?: return@Thread
            if (!latest.isNewerThan(UpdateChecker.installedCode)) return@Thread
            // 同一个版本只说一次：用户可能故意不装（正在跑演示、或者想先观察一轮）
            if (cfg.updateNotifiedCode == latest.code) return@Thread
            cfg.updateNotifiedCode = latest.code
            logAuto(
                "有新版本 ${latest.name}（本机 #${UpdateChecker.installedCode}）" +
                    "—— 设置 → 版本更新 → 检查并下载"
            )
        }.apply { name = "update-check"; isDaemon = true }.start()
    }

    /**
     * 记一次「确认发出」（心跳报的 sent / idleSec）。
     *
     * **有两条链会走到这里，所以必须去重**：
     *  - 演示：`demoConfirmSent` —— 按界面形状判"刚才那句上屏了没有"
     *  - 通知 / 自动回复：界面变化回调里的 `sentConfirmed` —— 按"右侧多了我说的那句"判
     *
     * 实测（2026-12-10 模拟器）：只接后者的话，演示发了 2 条，心跳报的 sent 还是 0 ——
     * 演示根本走不到那一段（它确认得更早，而且 mock 平台那句话读不回来）。
     * 两条链对同一条消息的确认相隔最多一两秒，所以 1 秒内只记一次。
     *
     * 代价：**沙盒的 drill 模式（0.5~1.2 秒一条）可能少记一条**。真机演示间隔
     * 4~10 秒、自动回复更疏，不会撞上。沙盒自测看日志条数即可，别拿这个数对账。
     */
    private fun noteSentOk() {
        val now = SystemClock.elapsedRealtime()
        if (now - lastSentNoteAt < 1_000L) return
        lastSentNoteAt = now
        diagSent++
        lastSendOkAt = now
        // 落盘的那份用墙上时间：它要跨重启活下来，单调时钟做不到（开机归零）。
        config?.reportLastSentAt = System.currentTimeMillis()
        // 「点了发送没上屏」这一类问题，**唯一能证明它好了的证据就是真的发出去了**。
        // 不在这里清的话，那台会永远红着 —— 而人很快就学会"它一直红，别看了"。
        // 注意只在真发出时清：读空、找不到按钮这些"没点成"不算"修好了"。
        Diag.clearCurInc()
    }

    /**
     * 向 [PacerGuard] 记一次已发出（2 秒内去重，避免演示确认链与界面回调链对同一条消息记两遍）。
     */
    private fun recordPacerSent(cfg: AppConfig, nowWall: Long) {
        val nowMono = SystemClock.elapsedRealtime()
        if (nowMono - lastPacerRecordAt < 2_000L) return
        lastPacerRecordAt = nowMono
        PacerGuard(this, cfg).recordSent(nowWall)
    }

    /**
     * 跨重启的「多久没动」：由落盘的墙上时间算，单位秒；算不出来就 null。
     *
     * 三种情况必须给 null，而不是给个数：
     *  - 从没发出过（0）
     *  - 系统时间被往回拨（差值为负）
     *  - 差值大到不可能（超过 30 天，说明那份值是别的机器 / 别的时代留下的）
     * 宁可显示「还没发过」，也不要显示一个假数 —— 面板上唯一能看见的就是这些数。
     */
    private fun lastSentAgoSec(atMs: Long): Long? {
        if (atMs <= 0L) return null
        val diff = System.currentTimeMillis() - atMs
        if (diff < 0 || diff > 30L * 24 * 3600 * 1000) return null
        return diff / 1000
    }

    override fun onDestroy() {
        invalidateReplyReads()
        if (instance === this) instance = null
        clipBurstRunnable?.let { mainHandler.removeCallbacks(it) }
        clipBurstRunnable = null
        clipBurst.clear()
        unregisterClipListener()
        MessageNotificationListener.removeListener(hitListener)
        MessageNotificationListener.diag = null
        Diag.logProvider = null
        // 服务被系统回收时 WakeLock 必须放掉 —— 否则屏幕会一直被这个进程占着
        // （用户会看到"没开演示，屏幕却永远不灭"，而且找不到原因）
        releaseDemoWakeLock()
        demoBeat?.let { mainHandler.removeCallbacks(it) }
        demoBeat = null
        stopFgWatch()
        stopDiagBeat()
        com.autoreply.app.platform.ProfileGreetBubble.hide(this)
        super.onDestroy()
    }

    private fun onNotification(hit: MessageNotificationListener.Hit) {
        // L0 档不自动：那个档位的定义就是"人自己停在页面里，程序只负责填"
        if ((config?.level ?: AppConfig.LEVEL_FILL_ONLY) < AppConfig.LEVEL_NOTIFY) return

        val key = "${hit.postedAt}|${hit.text.orEmpty()}"
        if (key == lastHitKey) return
        lastHitKey = key

        // 读不到聊天记录的平台（他趣：整棵树被 noimp 摘掉）只能靠通知。
        // 这里按会话攒最近几条，生成时一起当上下文 —— 只留最后一条的话，
        // 模型看到的永远是半句话，回出来也只能是半句。
        NotifyContext.record(
            hit.packageName,
            hit.title.orEmpty(),
            hit.text.orEmpty(),
            System.currentTimeMillis(),
        )

        pendingHit = hit
        mainHandler.post { tryAutoReply() }
    }

    /**
     * 尝试把挂起的通知处理掉。
     *
     * **只在"目标 App 就在前台、而且停在聊天页"时动手。** 否则什么也不做，
     * 等用户自己点进去 —— 那样的话这一次处理就完全发生在后台，
     * 用户看到的只是"草稿已经在了"。
     */
    private fun tryAutoReply() {
        if (batchActive) return
        if (autoRunning) return
        val hit = pendingHit ?: return

        val root = targetRoot() ?: return
        if (root.packageName?.toString() != hit.packageName) return
        val profile = Profiles.forPackage(hit.packageName) ?: return
        if (!NodeQuery.isChatPage(root, profile)) {
            // 不丢弃：pendingHit 还留着，等你点进那个会话时
            // onAccessibilityEvent 会再试一次。这里只写一句，
            // 免得用户以为"通知收到了但程序没反应"是坏了。
            logAuto("收到「${hit.title ?: hit.packageName}」的消息，但当前不在聊天页，等你点进去")
            return
        }
        // 能读树的平台：如果当前停在 B 的聊天页、来的却是 A 的通知，先留着 pendingHit，
        // 等真正切进 A 的聊天页再触发，绝不把 A 的通知塞进 B 的上下文。
        if (!profile.readFallback && profile.message.isNotEmpty()) {
            val curPeer = NodeQuery.peerName(root, profile)
            val hitPeer = hit.title.orEmpty().trim()
            if (curPeer.isNotEmpty() && hitPeer.isNotEmpty() && curPeer != hitPeer) {
                return
            }
        }

        pendingHit = null
        // 昵称随通知一起带下去：他趣没有 peerName 选择器，
        // 拿不到昵称就只能按"消息文本"去重 —— 十个人说「你好」会被当成同一条，
        // 后面九个全被 30 分钟窗口挡掉。
        runAuto(hit.text, notifyPeer = hit.title)
    }

    /**
     * @param manual true 表示用户主动发起（连点 / 点了按钮），此时精力和长冷却让路。
     * @param notifyPeer 通知里的会话标题（通常是对方昵称）。只给"读不到聊天页"的平台用。
     */
    @Synchronized
    private fun runAuto(
        notifyText: String?,
        manual: Boolean = false,
        notifyPeer: String? = null,
        /** 多发开场白续发第几条；-1 = 正常。只有 [tryResumeGreeting] 会传非负值。 */
        greetingPart: Int = -1,
        onDone: ((ReplyRunner.Result) -> Unit)? = null,
    ) {
        // 必须在这里再拦一次，不能只靠调用方检查。
        // "连点"和"界面变化的自动触发"是两条独立入口，都能走到这里；
        // 只在各自调用前检查的话，中间仍有窗口期 —— 真机表现就是
        // 输入框里被写了两遍同一句话（「你好啊你好啊」）。
        if (autoRunning) {
            if (SystemClock.elapsedRealtime() - autoStartedAt > AUTO_STUCK_TIMEOUT_MS) {
                autoRunning = false
                logAuto("上一步卡住了，已强制复位")
            } else {
                // **不许静默 return。**
                //
                // 这条出口原来一行日志都不写：上一轮生成还没回来，这一轮就被
                // 悄悄退掉。在面板上它和「某个出口忘了排下一步」长得一模一样 ——
                // 都是 30 秒一行字都没有（2026-12-12 那台设备的四条告警就是这么来的）。
                // 走现成的 [noteStepWait]（自带「超过 5 秒才说」和限频），
                // 不另写一份 —— 两份判据迟早会在某条路径上给出相反结论。
                noteStepWait("等上一步的生成回来", SystemClock.elapsedRealtime() - autoStartedAt)
                return
            }
        }

        val cfg = config ?: run {
            // **静默 return 是最难查的一种。** 演示正在跑、配置却读不到时，
            // 面板上和「没人排下一步」一模一样（都是 30 秒一个字都没有）。
            // 这里没有别的动作可做，至少把方向写出来。
            if (demoActive) {
                logAuto("演示停在「生成」这一步：配置读不到（App 可能刚被系统重建，重开一次「开始演示」）")
            }
            return
        }
        autoRunning = true
        autoStartedAt = SystemClock.elapsedRealtime()
        val epoch = replyReadEpoch
        val startedAt = autoStartedAt
        ReplyRunner(this, cfg).runOnce(notifyText, manual, notifyPeer, greetingPart = greetingPart) { result ->
            if (!isReplyReadCurrent(epoch) || autoStartedAt != startedAt) return@runOnce
            autoRunning = false
            logAuto(result.note)
            onDone?.invoke(result)
        }
    }

    // ---- 连点：切下一个未读 → 填草稿 → 你点发送 → 再切下一个 ----
    //
    // 刻意**不用定时器**。每一步都由"你点了发送"驱动，间隔来自你的手速，
    // 天然不规则。固定间隔的循环是这套东西里最容易被识别的行为：
    // 一个人在半小时里以 20 秒的等距节奏给 40 个人发消息，没有第二种解释。

    @Volatile
    var batchActive: Boolean = false
        private set

    @Volatile
    var batchLeft: Int = 0
        private set

    // ---- 演示：全自动（代发 + 切会话 + 切平台） ----
    //
    // 和连点的关系：**同一套心跳（batchStep），多了三个动作** ——
    //   1. 填完自己点发送；
    //   2. 刚回过的会话如果对方又发来新话，先留下来再回一句；没有新话才「一个会话只回一条」切走
    //      （连点会一直跟同一个人聊）；
    //   3. 「下一个未读」箭头不在（= 这个平台没未读了）就收工，不回列表。
    //
    // 为什么复用而不是另写一套循环：切会话、等渲染、验证"真的换过去了"、
    // 前台丢失重试 —— 这些坑连点已经踩完了，另写一份只会多一份不一致。
    // 演示唯一新增的风险是"代发"，所以护栏也集中在代发那一步（见 armDemoSend）。

    @Volatile
    var demoActive: Boolean = false
        private set

    /** 演示已经**真正发出去**几条（按平台确认，不按填草稿）。 */
    @Volatile
    var demoSent: Int = 0
        private set

    private var demoLimit = 0

    /** 演示的时长闸门（elapsedRealtime）。到点就停 —— 卡住时条数永远不涨，只有它能收场。 */
    private var demoDeadline = 0L

    /**
     * 当前会话是否已经替它回过一条（**对方没有新消息**时）。
     *
     * 原来演示一律"一个会话一条"，对方秒回一次也直接切走；
     * 2026-12-16 改成：当前会话最后一条是对方发的新消息时留下来再回一句，
     * 只有没有新话时才靠它跳过切下一个会话。
     */
    private var demoServedPeer = ""

    /**
     * 上一次替某个会话回过一条的时刻（elapsedRealtime）。
     *
     * 只在**读不到昵称**的平台上有用（profiles.json 没配 peerName）：
     * 那时没有会话指纹可判，退回"5 分钟内不再回"。
     * 宁可少回一条，也不要对着同一个人连发两句 —— 后者是演示里最难解释的现象。
     */
    private var demoServedAt = 0L

    /**
     * 连点（只填草稿、不代发）这一轮已经填过草稿的会话昵称。
     *
     * 和 [demoServedPeer] 对称，但演示有 `demoSkip` 管着，连点原来**一个都没有**：
     * 填完草稿等用户发送（20 秒看门狗）→ 到点没等到 → `batchLeft--` + `batchStep()` →
     * 又回到同一个会话 → 框里还留着上一句 → 「输入框已有内容，不覆盖」→
     * 12 秒卡死看门狗再踢一次，永远停在这一个会话上（2026-12-26 模拟器实测）。
     * 有了它，同会话第二次进来就走「点下一个未读」，不再重复生成。
     * 开始/停止连点时清零（见 [startBatch] / [stopBatch]）。
     */
    private var batchServedPeer = ""

    /** 读不到昵称时，同一个平台 5 分钟内只回一条。 */
    private val DEMO_SAME_PEER_GUARD_MS = 5 * 60_000L

    /** 这一轮已经看过、确实没有未读的平台。全部看过就休息，避免前台疯狂来回切。 */
    private val demoTriedPkgs = HashSet<String>()

    /**
     * 本场演示里「已经跑完」的平台（打到每日 50 / 本场上限 / 关键词全处理完）。
     * 自动切到另一个（BOSS ↔ 58）后不再切回它 —— 否则两边都到上限时会来回弹。
     */
    private val demoFinishedPkgs = HashSet<String>()

    /** 已经点了发送、还没确认。防两条判据（输入框清空 / 列表出现新气泡）重复计数。 */
    private var demoPendingSend = false

    /**
     * 这一轮发送是否已经为了「别被自己的键盘挡住」收过面板。
     *
     * 已经试过还挡着就不能再试：收起 → 重排 → 又判被挡 → 再收起，会变成死循环，
     * 用户看到的是"演示一直在转、什么也没发生"。所以只收一次。
     */
    private var demoHidImeForSend = false

    /**
     * 这个昵称的会话已经换过微信了（同意过、或发起过）。
     *
     * 为什么要记账：`dispatchGesture` 派发成功但界面没反应这种事在这个项目里出现过两次，
     * 而"再点一次"在这里的代价是**再发一份交换申请** —— 平台侧没有撤销入口。
     * 所以一个会话只动一次，宁可漏掉一次也不重复点。
     *
     * 按昵称（读不到昵称时不记账）—— 演示一个会话只回一条，正常情况下不会绕过它。
     */
    private var exchangeDonePeer = ""

    /**
     * 刚填进输入框的那句话 —— 确认"发出去没有"的唯一硬证据。
     *
     * 原来用的是"我方消息条数变多了"。2026-12-06 真机：点到了表情键（不是发送键），
     * 表情面板弹起把消息区顶得重排，`readMessages` 多读出一条 —— 条数+1，
     * 于是日志写「已发出 1/30 条」，输入框里那句**还在**，对方一条都没收到。
     *
     * 条数是"读到的内容有几个"，文本是"读到的内容是不是我写的那句"。
     * 只有后者能挡住这种假绿。
     */
    private var demoDraftText = ""

    /** 演示跨会话防风控等待的目标时刻（elapsedRealtime，用于首页实时倒计时），0 = 当前无等待。 */
    @Volatile
    private var demoNextRoundAt = 0L

    /** 上次向 PacerGuard 记账的单调时刻，防止演示确认链与界面回调链 2 秒内重复计数。 */
    private var lastPacerRecordAt = 0L

    /**
     * 刚切进一个会话后，消息区读到 0 条时已经重读了几次（见 [DEMO_EMPTY_RETRY_MAX]）。
     *
     * 每进一个会话都要清零 —— 不清的话第一次空读就把额度用光，
     * 之后每个新会话又是"读空即跳过"，症状会在第一个会话之后原样复发。
     */
    private var demoEmptyRetry = 0

    /**
     * 这一条草稿还剩几次「原样重放」的机会（见 [demoReplayDraft]）。
     *
     * 只有**本轮真的交付过**（filled / pending）才会充上值 —— 不充的话，
     * 重放会把上一条遗留的 [demoDraftText] 再写一遍，等于把旧话发给下一个人。
     * 确认发出、换会话、演示结束都必须清零。
     */
    private var demoReplayLeft = 0

    /** 这条草稿是写给谁的。重放前核对，绝不把 A 的句子写进 B 的对话框。 */
    private var demoDraftPeer = ""

    /**
     * 上一条被跳过的那句（[demoSkipDraft] 里存下来）。
     *
     * 为什么跳过之后还要留着它：真机上平台会把**我们写进去的那句**恢复回来
     *（清掉草稿之后又从自己的草稿库/剪贴板里贴回输入框）。这时框里有字、
     * 发送键亮着，而演示已经把这条"放弃"了 —— 用户看到的就是截图里的样子：
     * 一整句躺在输入框里，程序一动不动。
     *
     * 留着它，[demoSendWhatIsThere] 才能在"框里的字 == 我们写的那句"时把它发出去。
     * **只有读得到框里内容时才敢用**（见那里的 `usingSkipped`）：
     * 读不到内容的平台没法确认那就是这句，宁可不动。
     */
    private var demoSkippedDraft = ""

    /**
     * 正在等用户手动粘贴：等到这个时刻（elapsedRealtime）为止，0 = 没在等。
     *
     * 只在一个地方被置上：草稿重放两次都没留住、框里确实是空的（[demoAwaitPaste]）。
     * 它同时是心跳的"别乱动"信号 —— 这段时间界面本来就不该有动作，
     * 不是卡住（否则每 45 秒会被自愈逻辑拉去 batchStep，把这一页丢下）。
     */
    private var demoPasteUntil = 0L

    /**
     * 等粘贴的轮询编号：每开一轮 +1，作废时也 +1（[cancelPasteWait]）。
     * 排着的旧轮询发现编号对不上就自己退出 —— 不然它会跑在下一个会话上点发送。
     */
    private var demoPasteSeq = 0L

    /**
     * 这条草稿已经被心跳「救」过一次了。
     *
     * 心跳的兜底（见 [armDemoHeartbeat]）只看"静了多久 + 框里有没有字"，
     * 而这个组合会一直成立到这条发出去为止。不设标记的话每 30 秒救一次，
     * 表现为同一个会话被反复点发送 —— 那可能真的把同一句发两遍。
     * 换草稿（新的填入 / 下一段）、确认发出、演示结束都必须清掉。
     */
    private var demoRescued = false

    /** 最近一次「输入法回读发现字被清空」的时刻（elapsedRealtime），用来去重同一句的重复回调。 */
    private var imeClearedAt = 0L

    /**
     * 这一次发送确认已经看过几眼了。
     *
     * 点完发送不能只看一眼就换招：有的平台点下去先显示「发送中…」，
     * 输入框要 3~5 秒后才清空。一眼没清空就再点一次 = 对方收到两条一模一样的话
     * （2026-12-06 之前 attempt 既是"看第几眼"又是"换第几种点法"，就是这个问题）。
     * 现在两者分开：先多看几眼，确认真的没反应才换招（见 [demoAfterTap]）。
     */
    private var demoPolls = 0

    private var demoSendTask: Runnable? = null
    private var demoRestTask: Runnable? = null

    // ---- BOSS「搜索并打招呼」状态（只在演示里跑；每个 tick 重新看屏幕是什么） ----
    /** 当前搜到第几个关键词（`config.bossSearchKeywords` 下标）。 */
    private var bossSearchIdx = 0
    /** 已经确认结果页显示的就是这个词（空 = 还没搜成）。 */
    private var bossSearchActiveKeyword = ""
    /** 刚提交的词 / 时刻：等结果刷新时避免重复提交同一个词。 */
    private var bossSearchSubmittedKeyword = ""
    private var bossSearchSubmittedAt = 0L
    /** 已点开、正在等详情页/会话页反应的那张卡片。 */
    private var bossSearchPendingKey = ""
    private var bossSearchPendingTitle = ""
    /** 已经点了「立即沟通」、还没回到结果列表（进会话页/详情页按钮变「继续」都算）。 */
    private var bossSearchAwaitingGreet = false
    /** 这一场已经打过招呼的岗位数（上限复用 demoLimit；不碰 demoSent 的唯一计数点）。 */
    private var bossSearchGreeted = 0
    /** 这一场打过招呼的岗位名：查回复时按消息列表行的「公司 | 职位」认回对应会话。 */
    private val bossReplyGreetedTitles = HashSet<String>()
    /** 查回复流程当前阶段（[BOSS_REPLY_PHASE_*]）。 */
    private var bossReplyPhase = 0
    /** 会话页内的子步骤：0 判断有没有回复 / 1 已写固定句待点发送 / 2 等确认发出 / 3 换微信 / 4 等确认弹窗 / 5 收尾返回。 */
    private var bossReplyWaitStep = 0
    /** 这一轮查回复里已经点开过的会话 key（避免同一行反复进）。 */
    private val bossReplyDoneKeys = HashSet<String>()
    /** 当前正在处理的会话 key / 写入的固定回复句。 */
    private var bossReplyPeer = ""
    private var bossReplyLine = ""
    /** 查回复流程里的重试计数（切阶段清零）。 */
    private var bossReplyTries = 0
    /** 上一次查回复结束时已经打过的招呼数（收工前判断还有没有没查过的新招呼）。 */
    private var bossReplyCheckedGreeted = 0
    /**
     * 这一轮查回复有没有已经点过消息页的「全部」分类标签。
     *
     * 只点一次：BOSS 会记住上次停在哪个分类（2026-12-18 真机停在「新招呼」），
     * 不切的话扫的全是别人主动打招呼的会话。点过之后无论成败都置 true，避免每拍都点。
     */
    private var bossReplyAllTabTapped = false
    /** 本轮查回复往下翻了几屏会话列表。 */
    private var bossReplyScrolls = 0
    /** 上滑前那一屏的行集合指纹（下一拍还是同一屏 = 已经到底）。 */
    private var bossReplyLastScrollSig = ""
    /** 会话列表已经翻到底 / 翻不动了，别再翻。 */
    private var bossReplyAtBottom = false
    /** 刚点开会话没进去时，已经补点过那一次（不无限重点）。 */
    private var bossReplyReclicked = false
    /** 当前关键词连续翻了几屏都没有新岗位。 */
    private var bossSearchSwipeStreak = 0
    /** 认不出当前页面的连续次数。 */
    private var bossSearchUnknownTries = 0
    /** 点搜索入口 / 职位 tab 的次数（到了结果页或输入页就清零）。 */
    private var bossSearchEntryTries = 0
    /** 连续按返回键的次数。 */
    private var bossSearchBackTries = 0
    /** 下一个岗位允许点「立即沟通」的最早时刻（elapsedRealtime）。 */
    private var bossSearchNextGreetAt = 0L
    /** 上一个动作的冷却截止：到点前任何路径再叫 batchStep 都不许重复点同一张卡片。 */
    private var bossSearchBusyUntil = 0L
    /** 详情节（JD）已经显示、按钮还没认出来时等了几拍。 */
    private var bossSearchDetailTries = 0
    /** 本场按钮文案不认识/详情页没按钮的岗位：只在本次演示跳过，不写进永久去重账本。 */
    private val bossSearchSkipKeys = HashSet<String>()
    private var bossSearchStoreRef: BossSearchStore? = null
    /** 场次续跑账本（[BossDemoStore]）：上次打到哪、哪些招呼没回查，重开演示接着跑。 */
    private var bossDemoStoreRef: BossDemoStore? = null
    /** 本场演示标识（落盘账本用；每次 startDemo 换一个）。 */
    private var demoSessionId = ""
    private var demoSessionSeq = 0
    /** 续跑接续时：是不是在等用户手动切到 BOSS「消息」页（窗口到点前不硬点）。 */
    private var bossResumePending = false
    private var bossResumeWindowUntil = 0L
    /** 这次接续已经喊过几遍「请切到消息页」（只喊一次，别刷屏）。 */
    private var bossResumeToldCount = 0
    /**
     * 本场已经回查过几次「打过招呼的消息」（含**中途卡住后重开**的接续）。
     *
     * 和 [bossSearchGreeted] 一起做收工判断：中途卡住时已打 17 个、一个都没查过，
     * 重开演示会先把这 17 个的回复回查一遍再收工，不会被「已打 17 个」卡在
     * 「已到本场上限」那条路上 —— 那条路只在真的打到上限、且都查过回复时才停。
     */
    private var bossResumeChecked = 0

    // ---- 58 同城「搜索并投递」状态（只在演示里跑；每个 tick 重新看屏幕是什么） ----
    //
    // 和 BOSS 那套**分开一套字段**：58 点「申请职位」不进入会话页，而是弹「投递成功」
    // 提示页；没有「每 30 个查回复」这一段。共用字段会让两边的计数/阶段互相污染
    // （演示中途切平台或同机跑两个平台时最难查）。
    /** 当前搜到第几个关键词（和 BOSS 共用 `config.bossSearchKeywords` 下标）。 */
    private var wubaSearchIdx = 0
    /** 已经确认结果页显示的就是这个词（空 = 还没搜成）。 */
    private var wubaActiveKeyword = ""
    /** 刚提交的词 / 时刻：等结果刷新时避免重复提交同一个词。 */
    private var wubaSubmittedKeyword = ""
    private var wubaSubmittedAt = 0L
    /** 已点开、正在等详情页/投递成功页反应的那个岗位。 */
    private var wubaPendingKey = ""
    private var wubaPendingTitle = ""
    /** 已经点了「申请职位」，正在等「投递成功」提示页出现确认。 */
    private var wubaAwaitingSuccess = false
    /** 已经确认投递成功、还没离开详情页/成功页（下一拍看到详情页就直接返回）。 */
    private var wubaAppliedDone = false
    /** 这一场已经确认投递成功的岗位数（上限复用 demoLimit）。 */
    private var wubaApplied = 0
    /** 当前关键词连续翻了几屏都没有新岗位。 */
    private var wubaSwipeStreak = 0
    /** 认不出当前页面的连续次数。 */
    private var wubaUnknownTries = 0
    /** 点搜索入口的次数（到了结果页或输入页就清零）。 */
    private var wubaEntryTries = 0
    /** 连续点返回的次数。 */
    private var wubaBackTries = 0
    /** 详情页（JD）已经显示、按钮还没认出来时等了几拍。 */
    private var wubaDetailTries = 0
    /** 点了「申请职位」后等成功页的拍数。 */
    private var wubaApplyWaitTries = 0
    /** 搜索页里提交了几次还没进结果页（键盘搜索键无效时别无限按）。 */
    private var wubaSubmitTries = 0
    /** 结果页刚打开、卡片还没刷出来的等待拍数。 */
    private var wubaEmptyWaitTries = 0
    /** 在搜索结果页点「找工作」标签的次数（换关键词 / 确认不在「全部」页后清零）。 */
    private var wubaTabTries = 0
    /** 下一个岗位允许点开/投递的最早时刻（elapsedRealtime）。 */
    private var wubaNextApplyAt = 0L
    /** 上一个动作的冷却截止：到点前任何路径再叫 batchStep 都不许重复点同一张卡片。 */
    private var wubaBusyUntil = 0L
    /** 本场按钮文案不认识/详情页没按钮/点了申请没见成功页的岗位：只在本次跳过，不写永久账本。 */
    private val wubaSkipKeys = HashSet<String>()
    private var wubaStoreRef: WubaApplyStore? = null

    /**
     * 最近几次**窗口切换**，不论是不是目标平台。
     *
     * 为什么必须有：**把它顶到桌面的那个窗口，永远不是目标平台**
     * （launcher / 输入法 / 系统弹窗）。而 [onAccessibilityEvent] 历来在
     * `isTarget(pkg)` 那行就 return 了 —— 于是"为什么掉到桌面"这件事
     * 在设备上一点痕迹都没有，只剩"看不到目标界面"这句结果。
     *
     * 2026-12-11 真机（720 那台）就是这个局面：用户截图只证明"现在在桌面"，
     * 谁顶的、顶之前最后在干什么，全被四格日志挤掉了。
     */
    private val winTrace = ArrayDeque<String>(WIN_TRACE_MAX)

    /** 上一条轨迹的 key（包名·类名），用来压掉同窗口的重复事件。 */
    private var winTraceKey = ""

    private var winTraceAt = 0L

    /** 上一次写「心跳体检」的时刻（每 30 秒一次，只落盘）。 */
    private var beatTraceAt = 0L

    /**
     * 列表页兜底：连点进去过几次、上一次点的是谁。
     *
     * 有些设备的未读红点**不进无障碍树**（720x1600 那台实测：列表行 `cl_content`
     * 一行行都命中，`tv_unread_count` 一个都读不到），于是停在列表页时
     * [NodeQuery.listUnreadRow] 恒为 null —— 程序只能报「列表页上没有可识别的
     * 未读角标」然后停下。用户看到的是「发出一条就停了」，而且中间只有
     * 「下一条约 N 秒后」一行日志（那 4~10 秒是主间隔），完全看不出发生了什么。
     *
     * 兜底走「最上面那一行」。但它可能是**已读**的：进去 → 不用回 → 又回列表
     * → 又点同一行，会原地空转。所以两道上限：
     *   · [LIST_FALLBACK_MAX] 次；
     *   · 连续两次点到**同一个**会话就停（[listFallbackPeer]）。
     * 真正发出去一条之后才清零（[demoConfirmSent]）—— 那说明这条路确实
     * 找到了待回的会话，不该因为之前多试了两次就少干活。
     */
    private var listFallbackTry = 0
    private var listFallbackPeer = ""

    /**
     * 演示心跳（保险丝）。
     *
     * 主循环每推进一步都写一行日志，正常情况下 15 秒内必有一行。
     * 如果 30 秒一行都没有，就只可能是**停在某个不说话的出口上** ——
     * 这时候必须自己喊一声，并把主循环重新拉起来，而不是让用户
     * 对着定格的界面猜「是不是没生效」。
     *
     * 2026-12-05 真机那次就是这么栽的：batchStep 撞上 autoRunning 静默 return，
     * 之后没有任何人再叫它，界面永远停在「演示开始」那一行，
     * 输入框里躺着一句草稿等用户自己点发送。
     */
    private var demoBeat: Runnable? = null

    /**
     * 自动心跳的循环。
     *
     * **必须挂在服务自己的 [mainHandler] 上，不能挂面板的刷新定时器**
     * （[notesTick] 那一路在 `onStop` 里 `removeCallbacks`）—— 挂上去的效果是
     * "用户在前台时面板绿着，一锁屏全部变灰"，而那正是最需要知道状态的时段。
     */
    private var diagBeatTask: Runnable? = null

    /** 前台轮询的循环（见 [armFgWatch]）。常驻，但只在演示 / 连点时才真的去读。 */
    private var fgTickTask: Runnable? = null

    /** 上一次轮询看到的前台包名（不是从事件里抄来的，是自己读的）。 */
    private var fgPollPkg: String? = null

    private var fgTickAt = 0L

    /** 收到过多少条无障碍事件（只做计数，用来判「事件流断了没有」）。 */
    private var evRecv = 0L

    private var evRecvAtTick = 0L

    /** 连续几次轮询零事件。 */
    private var fgQuietTicks = 0

    private var fgQuietNoteAt = 0L

    /** 本次运行以来**确认发出**的条数（心跳报的 sent）。只统计真的到对方手里。 */
    private var diagSent = 0

    /** 本次运行以来「点了发送但没生效」的次数（心跳报的 fail）。 */
    private var diagFail = 0

    /**
     * 最后一次确认发出的时刻（elapsedRealtime）。
     *
     * 心跳报的 `idleSec` 就是它算的。**不能用「最后一次日志」**当代理：
     * 卡住的时候日志也在滚（"等第 N 次才能进到聊天页"），会把"20 分钟没动"
     * 报成"30 秒前刚动过"，面板全绿 —— 那就白设这个字段了。
     */
    private var lastSendOkAt = 0L

    /**
     * 上次记 [noteSentOk] 的时刻。两条确认链（演示 / 界面回调）可能对同一条消息
     * 各报一次，1 秒内只认第一次。
     */
    private var lastSentNoteAt = 0L

    /**
     * 最近一次真写进输入框的时刻。
     *
     * 填入会让输入框变化，那个变化本身又会触发一次 content_changed ——
     * 不拦的话，"填了"会被当成"有新消息"，又生成一遍同样的草稿。
     * `maybeAutoReplyOnChange` 用它跳过填入后的 5 秒。
     */
    @Volatile
    var lastFillAt: Long = 0L
        private set

    /** 草稿真的写进输入框时调用。 */
    fun noteFill() {
        lastFillAt = SystemClock.elapsedRealtime()
    }

    /**
     * 输入法回读发现「刚写进去的字被 App 清空了」。
     *
     * 由 [com.autoreply.app.ime.AutoReplyImeService.verifyWritten] 在 250ms 回读
     * 发现输入框变空时调用（可能来自输入法线程，所以先切回主线程）。
     *
     * 为什么需要这条回传：`commitText` 是乐观返回 —— 调用成功不等于字留住了。
     * 平台在焦点建立的那一帧清空输入框，我们却以为写好了：演示照样去点发送
     * （点的是空框），等 5~6 秒发现没上屏，再跳过会话、**重新生成一条新话术**。
     * 用户看到的就是「卡住，最后重复生成了一次」。
     *
     * 收到这条事件之后：撤回已经排好的点发送，把同一句原样重写（[demoReplayDraft]），
     * 绝不重新调模型。
     */
    fun onImeDraftCleared(text: String) {
        mainHandler.post {
            val now = SystemClock.elapsedRealtime()
            // 同一次写入可能触发两次回读（flushPending + 替用户点输入框那一路），
            // 3 秒内同一句只处理一次，否则会连着重放两遍。
            if (now - imeClearedAt < 3_000L) return@post
            imeClearedAt = now
            if (!demoActive) {
                logAuto("平台把刚写进去的那句清空了（草稿已放剪贴板）—— 这条只能手动粘贴发送")
                return@post
            }
            // 已经点过发送了：交给 demoAfterTap 判（它比这里多一条"消息区有没有那句"，
            // 有的平台"清空即发送"，在这里贸然重放会变成两条一样的话）。
            if (demoPendingSend) {
                logAuto("平台清空了输入框，但发送已经点过 —— 交给发送确认那一侧判断")
                return@post
            }
            // **迟到的回调必须丢掉。**
            //
            // 输入法那次回读挂在主线程队列上（250ms 之后），主线程正忙时会被推到很久以后。
            // 等它挤出来的时候，我们往往已经在别处把同一句重放好了 —— 框里有字。
            // 这时候再重放一次就是：日志两行「草稿已上屏，点发送」、重放预算直接烧到 2/2，
            // 而输入框里的字可能被插成两遍（2026-12-07 本机实测）。
            // 判据就是"现在框里有没有字" —— 有字就说明它报的那次清空已经不是当前状态。
            val rootNow = targetRoot()
            val profNow = rootNow?.let { Profiles.forPackage(it.packageName?.toString() ?: "") }
            if (rootNow != null && profNow != null) {
                if (demoBoxHasText(rootNow, profNow)) {
                    logAuto("收到一条迟到的「被清空」回调，但框里已经有字了（重放已成功），忽略")
                    return@post
                }
            }
            // 撤回已经排好的「点发送」：它现在会点在空框上。
            demoSendTask?.let {
                mainHandler.removeCallbacks(it)
                demoSendTask = null
            }
            // 只认我们现在这条草稿。别的（上一条的残留回调）不能触发重放。
            if (text.trim() != demoDraftText.trim()) {
                logAuto("平台清空的是「${text.take(12)}」，不是当前这条草稿，不重放")
                return@post
            }
            logAuto("平台把刚写进去的那句清空了（250ms 内）—— 不点空框，把同一句重写")
            if (!demoReplayDraft("平台清空了输入框")) {
                // 重放和"发框里剩下的字"都不成（框里确实是空的）—— 停在这一页
                // **等用户手动粘**，别直接跳过（2026-12-08：用户粘了，程序却不发）。
                demoAwaitPaste("平台把自动填入的内容清掉了，这一条没留住")
            }
        }
    }

    /**
     * 判定链说"先等等"时，把自动触发推迟到这个时刻之后。
     *
     * 不加这个的话，界面每变一次就重新判一次、又得一次"精力低，稍等"，
     * 日志里连刷好几条「等 N 分钟再回」—— 看起来像卡死，其实是同一件事判了四次。
     */
    @Volatile
    private var autoPostponedUntil = 0L

    fun postponeAuto(ms: Long) {
        autoPostponedUntil = SystemClock.elapsedRealtime() + ms.coerceAtLeast(0L)
    }

    private var batchWatchdog: Runnable? = null

    /** 连续几次发现"本应用在前台"。用来避免切不回去时无限重试。 */
    private var frontFailCount = 0

    /**
     * 连续几次发现"当前会话还有没接的话"。
     *
     * 用来避免一直等着不换台 —— 有些会话（比如只有一条系统招呼）
     * 永远轮不到"我最后说"这个状态。
     */
    private var platformWait = 0

    /**
     * 连续几次没找到「下一个未读」按钮。
     *
     * 用来把「按钮还没渲染出来」和「真的没有未读了」分开。
     * 原来这两种是同一个结果：一次找不到就判"所有平台都没未读"、直接收工 ——
     * 而刚发完消息那一下，列表正在重排，按钮经常还不在树上。
     */
    private var nextMiss = 0

    /** 找不到「下一个未读」时最多重试几次（每次间隔递增，合计约 7 秒）。 */
    private val nextMissLimit = 3

    /**
     * 停在列表页、又读不到未读红点时，最多按「最上面一行」进几次。
     *
     * 3 是"够用且不会绕圈"的数：一台机器一屏列表里，最上面那行不是待回会话
     * 通常只会连着遇到一两次；再往上就是真没活了，停掉比空转好。
     */
    private val LIST_FALLBACK_MAX = 3

    /**
     * 演示「冷却待命」的起点（0 = 不在冷却）。
     *
     * **找不到「下一个未读」不等于这一轮做完了** —— 大多数时候只是对面还没回。
     * 冷却期间每 4~20 秒看一眼，并且无障碍事件里一看到箭头就立刻接上
     *（见 [wakeDemoCool]），这样"新会话出现"到"继续发"最多只差一个界面事件。
     *
     * 只有演示用它。连点有自己的待命 + 收工观察期（[batchWaitStart] /
     * [batchResumeUntil]），两套各自只服务一个主人，别混着读。
     */
    private var demoCoolStart = 0L
    private var demoCoolPollMs = DEMO_COOL_FIRST_MS
    private var demoCoolNoteAt = 0L
    private var demoCoolTask: Runnable? = null
    private var demoCoolWakeAt = 0L

    /**
     * 从会话列表点进会话后，最多看几眼才判"没进去"（每眼 700ms，约 2.8 秒）。
     *
     * 一次判死太短：同城从列表进会话要加载历史消息，首屏常超过 0.9 秒。
     */
    private val DEMO_ENTER_CHAT_TRIES = 4

    /**
     * 连点「待命」的起点：一轮处理完、暂时没有新未读时记下时刻。
     *
     * 0 表示不在待命。存在的理由是真机上的一段时间差：
     * 一轮连点结束 → 几分钟后对方才回 → 那时连点早就停了，新会话永远等不到自动切换。
     * 现在改成边等边看，超过 [BATCH_WAIT_LIMIT_MS] 才真正结束。
     */
    private var batchWaitStart = 0L

    /** 待命最长等 5 分钟：再久就该由人决定要不要继续。 */
    private val BATCH_WAIT_LIMIT_MS = 5 * 60_000L

    /** 待命期间每 10 秒看一次「下一个未读」有没有出现。 */
    private val BATCH_WAIT_POLL_MS = 10_000L

    /**
     * 连点收工后的观察期截止时刻（0 = 不在观察期）。
     *
     * 待命只覆盖"连点还活着"的情况。真机上还有另一种：连点因为别的原因收工了
     * （名额用完、看门狗跳过、点了没换会话），紧接着对方才回 —— 那时谁也不会再去点。
     * 所以收工后留 10 分钟窗口：这期间界面上只要冒出「下一个未读」，就自动接着干。
     *
     * 用户点「停止」时窗口会被清掉（见 stopBatch 的 watch 参数），
     * 不能让"停止"变成"过一会儿自己又动"。
     */
    private var batchResumeUntil = 0L
    private val BATCH_RESUME_WINDOW_MS = 10 * 60_000L

    /** 观察期里别每个界面事件都去遍历树，3 秒看一次够用。 */
    private var lastResumeCheckElapsed = 0L

    /**
     * 观察期检查：有「下一个未读」就重新开一轮连点。
     *
     * 名额按设置里的批量数重新给 —— 这一轮的语义是"又来了新的，继续"，
     * 而不是延续上一轮那个已经用完的计数。
     */
    private fun maybeResumeBatch(pkg: String) {
        if (batchActive) return
        if (batchResumeUntil == 0L) return
        val now = SystemClock.elapsedRealtime()
        if (now > batchResumeUntil) {
            batchResumeUntil = 0L
            return
        }
        if (now - lastResumeCheckElapsed < 3_000L) return
        lastResumeCheckElapsed = now

        val cfg = config ?: return
        val profile = Profiles.forPackage(pkg) ?: return
        if (profile.message.isEmpty() || profile.nextUnread.isEmpty()) return
        val roots = allTargetRoots().filter { it.packageName?.toString() == profile.pkg }
        if (roots.isEmpty()) return
        if (roots.none { NodeQuery.hasNextUnread(it, profile) }) return

        batchResumeUntil = 0L
        batchActive = true
        batchLeft = cfg.batchSize.coerceAtLeast(1)
        batchWaitStart = 0L
        logAuto("又出现了未读会话，接着连点（剩 $batchLeft 个额度）")
        batchStep()
    }

    /**
     * 最近一次成功读到的目标包名。
     *
     * 兜底用：用户很可能在设置里填了应用名（「同城夜聊」）而不是包名
     * （`com.huwei.fox`），那时 `getLaunchIntentForPackage` 直接返回 null，
     * 回退到"上一个能读到的目标"往往就是对的。
     */
    @Volatile
    private var lastTargetPkg: String? = null

    // ---- 演示模式的入口与刹车 ----

    /**
     * 演示期间的屏幕常亮锁。
     *
     * 真机上演示跑起来，用户不会盯着屏幕，系统到点就息屏 —— 用户以为它还在跑，
     * 实际后面每一下手势都落在锁屏上，表现是"演示一直不动，最后被时长闸收掉"。
     * 所以开启演示时拿一把 SCREEN_BRIGHT_WAKE_LOCK（带 ACQUIRE_CAUSES_WAKEUP，
     * 屏幕本来就灭着也能点亮），停止时立刻释放。
     *
     * 超时时间 = 时长上限 + 1 分钟：即使代码里有路径漏了 release，
     * 系统也会到点自动收回，不会让屏幕永久不灭。
     */
    private var demoWakeLock: PowerManager.WakeLock? = null

    private fun acquireDemoWakeLock(minutes: Int) {
        releaseDemoWakeLock()
        val pm = getSystemService(PowerManager::class.java) ?: return
        demoWakeLock = pm.newWakeLock(
            PowerManager.SCREEN_BRIGHT_WAKE_LOCK or PowerManager.ACQUIRE_CAUSES_WAKEUP,
            "AutoReply:demo",
        ).also {
            it.setReferenceCounted(false)
            it.acquire((minutes + 1) * 60_000L)
        }
    }

    private fun releaseDemoWakeLock() {
        val lock = demoWakeLock ?: return
        demoWakeLock = null
        try {
            if (lock.isHeld) lock.release()
        } catch (_: Exception) {
            // 已经超时被系统收回 / 进程状态不一致 —— 都当"已经放掉了"
        }
    }

    /**
     * 屏幕现在能不能让手势生效。能 → null；不能 → 一句给人看的原因。
     *
     * 两个判据缺一不可：
     *   - `isInteractive` 抓的是**息屏**（黑屏，手势直接丢弃）
     *   - `isKeyguardLocked` 抓的是**锁屏但屏幕还亮**（有密码界面挡着，
     *     手势落在锁屏界面上 —— 这一种 isInteractive 是 true，只查它会漏）
     */
    private fun screenBlockedReason(): String? {
        val pm = getSystemService(PowerManager::class.java)
        if (pm != null && !pm.isInteractive) return "屏幕已熄灭"
        val km = getSystemService(KeyguardManager::class.java)
        if (km != null && km.isKeyguardLocked) return "屏幕已锁定"
        return null
    }

    /**
     * 填完到点发送之间该等多久 —— 按字数算，模拟"看一眼再发"。
     *
     * 演示的意义就是让人看到它能像个人一样跑；固定 1.2 秒、每条都一样的节奏，
     * 一眼就是脚本。真机上这几十秒也不算浪费：它同时降低了连发的机械特征。
     *
     * 上限 6.5 秒封顶：再长用户会以为卡死了（这段时间界面是静止的）。
     * 演练模式（沙盒）压到几百毫秒，跑回归不用等。
     */
    private fun typingDelayMs(draft: String?): Long {
        if (config?.drillMode == true) return 300L + kotlin.random.Random.nextLong(400L)
        val n = draft?.trim()?.length ?: 8
        val perChar = 120L + kotlin.random.Random.nextLong(140L)
        return (n * perChar).coerceIn(2_400L, 12_000L)
    }

    /**
     * 两条消息之间该等多久（跨会话时的防风控主间隔）。
     *
     * 默认在 [DEMO_GAP_MIN_MS, DEMO_GAP_MAX_MS]（35~90 秒）内随机，若设置页填了
     * 更大的 `minGapSeconds` 则从设置值起算；另有 [DEMO_LONG_PAUSE_CHANCE]% 概率
     * 追加一段 30~120 秒的「真人发呆/喝口水」长尾停顿，打破均匀定时器分布。
     */
    private fun demoGapMs(): Long {
        val cfg = config ?: return DEMO_GAP_MAX_MS
        if (cfg.drillMode) return 500L + kotlin.random.Random.nextLong(700L)
        val minMs = maxOf(DEMO_GAP_MIN_MS, cfg.minGapSeconds * 1000L)
        val maxMs = maxOf(DEMO_GAP_MAX_MS, minMs + 30_000L)
        var gap = minMs + kotlin.random.Random.nextLong(maxMs - minMs + 1)
        if (kotlin.random.Random.nextInt(100) < DEMO_LONG_PAUSE_CHANCE) {
            gap += DEMO_LONG_PAUSE_MIN_MS +
                kotlin.random.Random.nextLong(DEMO_LONG_PAUSE_MAX_MS - DEMO_LONG_PAUSE_MIN_MS + 1)
        }
        return gap
    }

    /**
     * 演示启动前的自检。返回空 = 可以跑；非空 = 每一句都是一个"跑不起来"的原因。
     *
     * 为什么要在启动前做完：演示最长 90 分钟，而它一旦开跑，用户就去干别的了。
     * 缺无障碍、缺包名、屏幕锁着、发送键根本定位不了 —— 这些在 5 秒后就会卡住，
     * 但用户可能要过半小时才回来看。**先说清楚，不要让它跑起来再死。**
     *
     * 发送键那条只在**所有可用平台都定位不了**时才拦：有的平台能靠文案兜底
     *（`findSendButton`），同城这种按钮不在树里的靠 `sendEdgeTap`（屏幕右缘那一行），
     * 老平台还能靠 `sendTapOffset`；三样都没有，演示必然停在第一步，不如直接说。
     */
    private fun demoPreflight(cfg: AppConfig): List<String> {
        val problems = ArrayList<String>()

        val pkgs = cfg.targetPackages.filter { it.isNotBlank() }
        if (pkgs.isEmpty()) {
            problems.add("设置里没填目标应用（要填包名，不是应用名）")
            return problems
        }

        val pm = packageManager
        val installed = pkgs.filter {
            try {
                pm.getPackageInfo(it, 0)
                true
            } catch (_: Exception) {
                false
            }
        }
        if (installed.isEmpty()) {
            problems.add("填的 ${pkgs.size} 个包名一个都没装：${pkgs.joinToString("、")}")
            return problems
        }

        screenBlockedReason()?.let { problems.add("$it —— 请先解锁并让屏幕亮着再点开始") }

        // 夜间静默窗口（00:30–07:30）：沙盒/演练豁免，真平台防风控禁止凌晨连跑。
        val allMock = installed.all { ChatRiskGuard.isExemptPkg(it) }
        if (!cfg.drillMode && !allMock) {
            ChatRiskGuard.quietBlockReason()?.let { problems.add(it) }
        }

        // 已经熔断还开演示，等于"知道平台在报警还接着点"。
        // ReplyFlow 会在生成那一步拦住，但演示在此之前已经点了「下一个未读」、
        // 切了平台 —— 那些也是对外行为，所以入口直接拒。
        val pacer = PacerGuard(this, cfg)
        val haltedUntil = pacer.status().haltedUntil
        if (haltedUntil > System.currentTimeMillis()) {
            val left = ((haltedUntil - System.currentTimeMillis()) / 60_000L).coerceAtLeast(1L)
            problems.add(
                "已熔断：还剩约 $left 分钟" +
                    (pacer.haltReason().takeIf { it.isNotEmpty() }?.let { "（$it）" } ?: "") +
                    " —— 确认平台恢复正常后去 设置 → 节奏护栏 解除"
            )
        }
        val pacerSt = pacer.status()
        if (!cfg.drillMode && !allMock && pacerSt.usedThisHour >= pacerSt.hourlyCap) {
            problems.add(
                "本小时已达上限 ${pacerSt.hourlyCap} 条（全自动防风控限流，下小时再跑；手动点「生成下一条 / 换一句」仍可继续）"
            )
        }

        val profiles = installed.mapNotNull { Profiles.forPackage(it) }
        val usable = profiles.filter {
            // 搜索模式的平台（BOSS / 58 同城）不进聊天框、不读旧会话，只走搜索主循环，
            // 所以 `message` 没配（58 目前只配了搜索/详情/投递成功）也算"能跑演示"。
            (it.message.isNotEmpty() || bossSearchPlannedFor(cfg, it.pkg) ||
                wubaSearchPlannedFor(cfg, it.pkg)) &&
                !it.clipboardPreferred && !it.readFallback &&
                // 每日 50 硬上限：今天已打满的 BOSS / 58 不再算可用平台（另一个没满仍可跑）。
                // 例外：BOSS 今天打满但还有招呼没回查 → 重开演示只回消息页看回复，放它进来。
                (!GreetQuota.exhausted(this, it.pkg) ||
                    (it.pkg == GreetQuota.BOSS_PKG && bossPendingResume(cfg))) &&
                // 交友/聊赚平台单日硬上限（欢友/同城 40，其余交友 60；演练豁免）。
                (cfg.drillMode || !ChatRiskGuard.exhausted(this, it.pkg))
        }
        // 每个跑不了的目标平台都给出真正缺的那一步（去哪点哪个开关）。
        // 2026-12-17 真机：点完插件页「全开」后 BOSS 报「发送键定位不了」、58 报
        // 「没有一个平台能自动读会话（缺 message 选择器）」—— 都是搜索模式的平台，
        // 这两句通用话完全指不到真因（「全开」故意不打开 BOSS / 58 整套开关）。
        val blockedReasons = profiles.filter { p -> usable.none { it.pkg == p.pkg } }
            .mapNotNull { demoBlockReason(cfg, it) }
            .distinct()
        if (usable.isEmpty()) {
            if (blockedReasons.isNotEmpty()) {
                blockedReasons.forEach { problems.add(it) }
            } else {
                problems.add("没有一个平台能自动读会话（缺 message 选择器，或只支持剪贴板交付）")
            }
        } else {
            // sendEdgeTap 也算"知道发送键在哪儿" —— 同城的按钮不在树里，
            // 但它量过布局（屏幕右缘那一行）。漏掉这个字段会把同城报成"演示必停"。
            val cannotSend = usable.filter {
                // BOSS / 58 搜索模式不在聊天框里点发送：只点详情页的「立即沟通」/「申请职位」，
                // 所以即使没配 send 也不算「演示必然停在第一步」。
                it.send.isEmpty() && it.sendTapOffset == null && !it.sendEdgeTap &&
                    !bossSearchPlannedFor(cfg, it.pkg) && !wubaSearchPlannedFor(cfg, it.pkg)
            }
            if (cannotSend.size == usable.size) {
                val sendReasons = cannotSend.mapNotNull { demoBlockReason(cfg, it) }.distinct()
                if (sendReasons.isNotEmpty() || blockedReasons.isNotEmpty()) {
                    sendReasons.forEach { problems.add(it) }
                    blockedReasons.filter { it !in sendReasons }.forEach { problems.add(it) }
                } else {
                    problems.add(
                        "发送键定位不了：${cannotSend.joinToString("、") { it.label.ifEmpty { it.pkg } }}" +
                            " 既没配 send，也没配 sendEdgeTap / sendTapOffset —— 演示会在第一步停下"
                    )
                }
            }
        }
        return problems
    }

    /**
     * 某个目标平台为什么跑不了演示 —— 说成"去哪点哪个开关"，别只给通用结论。
     *
     * 2026-12-17 真机：用户点了插件页的「全开」仍然提示 58「没有一个平台能自动读会话
     * （缺 message 选择器）」、BOSS「发送键定位不了：BOSS直聘 既没配 send…」。
     * 真因是「全开」预设**故意不打开**会替你出手的项（BOSS 直聘 / 58 同城 两组整套开关），
     * 而那两组不点开时，设置页里连「BOSS / 58 搜索关键词」输入框都不显示。
     * 通用提示对走搜索主循环的平台（58 压根不读会话、BOSS 的 message 是配好的）
     * 完全指不到问题，所以逐个平台返回真正缺的那一步。
     *
     * 返回 null = 没在这个平台身上查出配置问题（走原来的通用判据）。
     */
    private fun demoBlockReason(cfg: AppConfig, profile: PlatformProfile): String? {
        val pkg = profile.pkg
        val name = profile.label.ifEmpty { pkg }
        // 每日 50 硬上限：BOSS / 58 今天已打满 → 直接说清什么时候刷新、今天不能再跑什么。
        // 例外：BOSS 今天打满 50 个但还有招呼没回查（上次卡住/手动停的）—— 重开演示
        // 只是回消息页看回复，不再点「立即沟通」，不耗额度也确实有用，放它进来。
        val bossPendingReplies = pkg == GreetQuota.BOSS_PKG && bossPendingResume(cfg)
        if (GreetQuota.isQuotaPkg(pkg) && GreetQuota.exhausted(this, pkg) && !bossPendingReplies) {
            return "$name：今天已打招呼 ${GreetQuota.used(this, pkg)}/${GreetQuota.DAILY_LIMIT} 个" +
                "（${GreetQuota.resetHint()}刷新）—— 今天禁止再运行全自动/半自动"
        }
        // 交友 / 聊赚平台每日硬上限（欢友/同城 40，其余交友 60）。
        if (!cfg.drillMode && ChatRiskGuard.exhausted(this, pkg)) {
            return "$name：今天全自动演示已达上限 ${ChatRiskGuard.used(this, pkg)}/${ChatRiskGuard.limitOf(pkg)} 条" +
                "（${ChatRiskGuard.resetHint()}刷新）—— 防风控保护，今天不再继续全自动（仍可手动点「生成下一条 / 换一句」辅助聊天）"
        }
        val feat = when (pkg) {
            "com.wuba" -> Feature.WUBA_SEARCH
            "com.hpbr.bosszhipin" -> Feature.BOSS_SEARCH
            else -> null
        }
        if (feat != null) {
            val planned = if (feat == Feature.WUBA_SEARCH) wubaSearchPlannedFor(cfg, pkg)
            else bossSearchPlannedFor(cfg, pkg)
            if (!planned) {
                return when {
                    !cfg.feature(feat) ->
                        "$name：演示走搜索模式，但插件页「$name（整套开关）」还没点开 —— " +
                            "去 插件页 → $name 点一下整套开关（「全开」预设故意不打开它：它会替你对外出手）"
                    cfg.bossSearchKeywords.isEmpty() ->
                        "$name：「${feat.title}」开着，但 设置 →「BOSS / 58 搜索关键词」是空的 —— 先填至少一个关键词"
                    else -> null
                }
            }
        }
        if (profile.clipboardPreferred || profile.readFallback) {
            return "$name 只支持剪贴板交付，演示不会替它读会话"
        }
        if (profile.message.isEmpty() && feat == null) {
            return "$name 没配 message 选择器（profiles.json）"
        }
        return null
    }

    /**
     * 开始全自动演示。
     *
     * 它会**代替人点发送**，所以三道闸一个都不能少：
     *   - 条数上限（[AppConfig.demoMaxSends]）
     *   - 时长上限（[AppConfig.demoMaxMinutes]）
     *   - 面板上的「停止」（[stopDemo]）
     *
     * 界面上还要求二次确认（MainActivity），这里只负责把话说清楚。
     *
     * @return null = 真的开跑了；非 null = 没开始的原因（界面直接显示，别让用户以为在跑）
     */
    fun startDemo(limit: Int = config?.demoMaxSends ?: 30): String? {
        if (demoActive) return "演示已经在跑"
        val cfg = config ?: return "配置还没加载好，稍等一下再点"
        // 自检必须在动任何状态之前：下面一旦把 batchActive 打开，
        // 心跳就开始跑了，此时再发现"包名没装"只能靠超时收场。
        val problems = demoPreflight(cfg)
        if (problems.isNotEmpty()) {
            logAuto("演示没有开始，先处理这几项：\n" + problems.joinToString("\n") { " · $it" })
            // 返回给界面：确认框点了「开始」之后，首页不能还写着"演示开始"。
            // 那种"文案说在跑、实际没动"是最难自查的一类故障。
            return "演示没有开始：\n" + problems.joinToString("\n") { " · $it" }
        }
        // 两个循环共用 batchActive，同时开就是两个 batchStep 抢同一棵节点树 ——
        // 表现是同一句话被填两遍、发送点两次。先停连点。
        if (batchActive) stopBatch("切到演示模式，先停掉连点")

        demoActive = true
        // 本场标识：落盘账本用它区分「上一场的进度」和「这一场新打的」
        demoSessionId = System.currentTimeMillis().toString(36) + "-" + (++demoSessionSeq)
        demoSent = 0
        demoLimit = limit.coerceIn(1, 200)
        demoDeadline = SystemClock.elapsedRealtime() + cfg.demoMaxMinutes * 60_000L
        // 屏幕常亮：真机上没人盯着屏幕，不拿锁就是"跑到一半被息屏打断"
        acquireDemoWakeLock(cfg.demoMaxMinutes)
        demoServedPeer = ""
        demoServedAt = 0L
        demoTriedPkgs.clear()
        demoFinishedPkgs.clear()
        demoPendingSend = false
        demoEmptyRetry = 0
        demoDraftText = ""
        demoNextRoundAt = 0L
        // 上一场的「谁换过微信」必须清：不清的话，第二场遇到同一个人会整段跳过。
        exchangeDonePeer = ""
        cancelPasteWait()
        demoPolls = 0
        demoSendTask?.let { mainHandler.removeCallbacks(it) }
        demoRestTask?.let { mainHandler.removeCallbacks(it) }
        demoSendTask = null
        demoRestTask = null
        demoCoolTask?.let { mainHandler.removeCallbacks(it) }
        demoCoolTask = null
        demoCoolStart = 0L
        demoCoolPollMs = DEMO_COOL_FIRST_MS
        bossSearchReset()
        wubaSearchReset()
        // 上一场打到一半卡住/停下：重开演示**先把没回查的招呼查完**
        // （用户 2026-12-22：不能重新来一轮 30 个招呼）。恢复点在 bossSearchGreeted
        // 和 bossReplyPhase 上，bossSearchStep 第一拍就会走查回复。
        val resumeNote = bossResumeFromStore(cfg)
        if (resumeNote.isNotEmpty()) logAuto(resumeNote)

        // 复用连点的心跳：batchActive 一开，batchStep 就是唯一的主循环。
        batchActive = true
        batchLeft = demoLimit
        batchWaitStart = 0L
        batchResumeUntil = 0L
        logAuto(
            "演示开始：最多 $demoLimit 条 / ${cfg.demoMaxMinutes} 分钟。" +
                "会替你点发送、自己在会话页里切下一个。右下角「下一个未读」箭头不在就冷却等着" +
                "（每 4~20 秒看一眼，最多 ${DEMO_COOL_LIMIT_MS / 60_000} 分钟，一出现就接着发）。点「停止」立刻结束"
        )
        // BOSS 搜索模式要在启动日志里点明：否则用户看到第一行不是「已发出」而是
        // 「点开岗位」，会以为演示走错了流程。
        if (bossSearchPlanned(cfg)) {
            val kw = cfg.bossSearchKeywords
            logAuto(
                "演示：BOSS 搜索已开启 —— ${kw.size} 个关键词（${kw.joinToString("、")}）；" +
                    "先搜索再逐个岗位打招呼（点完立即沟通不等回复直接返回），每个岗位间隔 " +
                    "${BOSS_SEARCH_GAP_MIN_MS / 1000}~${BOSS_SEARCH_GAP_MAX_MS / 1000} 秒；" +
                    "每打满 $BOSS_SEARCH_REPLY_EVERY 个招呼去消息页查一次 BOSS 回复，" +
                    "有回复就发固定回复库第一句并点「换微信」"
            )
        }
        // 58 同城「搜索并投递」也要在启动日志里点明：58 不进会话、没有查回复这一段。
        if (wubaSearchPlanned(cfg)) {
            val kw = cfg.bossSearchKeywords
            logAuto(
                "演示：58 同城 搜索已开启 —— ${kw.size} 个关键词（${kw.joinToString("、")}）；" +
                    "先搜索再逐个岗位点开详情页、点「申请职位」，看到「投递成功」提示页才算成功，" +
                    "点 X 关掉后返回结果列表；每个岗位间隔 " +
                    "${WUBA_SEARCH_GAP_MIN_MS / 1000}~${WUBA_SEARCH_GAP_MAX_MS / 1000} 秒" +
                    "（58 不进入和招聘者的对话框，所以没有回消息/查回复那一段）"
            )
        }
        // 上一句还在生成（往往是通知刚来）时说清现状：接下来主循环会在
        // "等上一步"上转一两圈。不写这一句，用户只会看到界面静止。
        if (bothQuotaPkgsConfigured(cfg)) {
            logAuto(
                "演示：BOSS直聘 / 58同城 都填了目标应用 —— 任一个打满每日 " +
                    "${GreetQuota.DAILY_LIMIT} 个或跑完后自动切到另一个接着跑；" +
                    "两边都满就停，${GreetQuota.resetHint()}刷新"
            )
        }
        if (autoRunning) {
            val waited = SystemClock.elapsedRealtime() - autoStartedAt
            logAuto("演示：上一句还在生成（已 ${waited / 1000} 秒），等它完成后接着跑")
        }
        // 保险丝：主循环万一停在某个不说话的出口上，心跳会喊出来并把它拉起来
        armDemoHeartbeat()

        val err = bringTargetToFront()
        if (err != null) logAuto("切到目标应用失败：$err")
        mainHandler.postDelayed({ batchStep() }, 1200L)
        return null
    }

    /**
     * 停止演示。传进来的一句话会显示在首页的状态里（说明"为什么停"）。
     *
     * 没在演示时也要能用：界面只认一个「停止」按钮，用户分不清自己开的是
     * 哪个模式，点下去必须有效（那时它就是停连点）。
     */
    fun stopDemo(reason: String) {
        if (!demoActive) {
            if (batchActive) stopBatch(reason)
            return
        }
        // 先把自己标成不活跃，再去停连点：反过来的话，stopBatch 之后、
        // demoActive 还没清的那一瞬间，一个恰好到点的 Runnable 会看到
        // "演示还在"，又把自己排回去 —— 表现是点了停止，它过几秒又动起来。
        clearDemoState()
        // stopBatch 会关掉心跳、清掉没发完的分段、记一行日志
        stopBatch(reason, watch = false)
    }

    /**
     * 把演示相关的定时任务与标记全部清掉。
     *
     * 单独抽出来是因为有两个入口：演示自己的 [stopDemo]，
     * 以及面板上的「停止」直接走 [stopBatch]（演示期间它是同一个心跳）。
     * 后者如果不经这里，demoActive 会留着 true，下一次 batchStep
     * 就以"演示还开着"的身份继续跑 —— 点了停止却停不住。
     */
    private fun clearDemoState() {
        demoActive = false
        releaseDemoWakeLock()
        demoPendingSend = false
        demoDraftText = ""
        demoNextRoundAt = 0L
        // 换微信记账按**场**算：留着的话下一场对这个人的交换会被整段跳过。
        exchangeDonePeer = ""
        // 重放预算 / 收件人 / 已救标记都是**这条草稿**的状态。演示结束不清的话，
        // 下一次开始演示的第一条草稿会带着上一场的预算和收件人 ——
        // 那会让"重放"越过换会话检查（demoDraftPeer 还是上一个人的名字）。
        demoReplayLeft = 0
        demoDraftPeer = ""
        demoRescued = false
        demoSkippedDraft = ""
        cancelPasteWait()
        demoPolls = 0
        demoServedPeer = ""
        demoServedAt = 0L
        demoTriedPkgs.clear()
        demoFinishedPkgs.clear()
        demoSendTask?.let { mainHandler.removeCallbacks(it) }
        demoRestTask?.let { mainHandler.removeCallbacks(it) }
        demoBeat?.let { mainHandler.removeCallbacks(it) }
        // 心跳间隔按**场**算：不清的话，上一场结束到这一场开始之间的十几分钟
        // 会被算成"心跳晚了 600 秒"，一开演示就先弹一行假的限速告警。
        lastBeatAt = 0L
        // 静默计时同样按**场**算，而且理由更硬：留着上一场那个起点，
        // 新一场第一次心跳就会算出"已经静默十几分钟"，立刻触发一次假告警、
        // 紧接着一次假"自动接上"—— 那两行会把真正的第一次推进挤出四格。
        demoQuietSince = 0L
        demoStallRecoveries = 0
        // 「回主循环」那一拍也按场算：留着的话，上一场拖着的那一拍会在
        // 新一场开始 0.7 秒后插进来，跟新一场自己的第一步撞在一起。
        demoHandBackTask?.let { mainHandler.removeCallbacks(it) }
        demoHandBackTask = null
        stepAt = 0L
        // 冷却的定时器也要撤：留着它会在一场演示结束后还去跑 batchStep，
        // 而那时 demoActive 已经是 false，等于把连点偷偷打开。
        demoCoolTask?.let { mainHandler.removeCallbacks(it) }
        demoCoolTask = null
        demoCoolStart = 0L
        demoCoolPollMs = DEMO_COOL_FIRST_MS
        demoSendTask = null
        demoRestTask = null
        demoBeat = null
        // 「按最上面一行进去」的额度按**场**算，不带进下一场：
        // 留着的话，上一场用掉的两次会让下一场从第一次就进不去列表里的会话。
        listFallbackTry = 0
        listFallbackPeer = ""
        // BOSS / 58 搜索也得按场清：不清的话下一场会从上一场停在的那个关键词/那张卡片接着走，
        // 连「已打够上限」的计数都带进来。
        bossSearchReset()
        wubaSearchReset()
    }

    /** 停当前正在跑的那个（演示优先）。分不清的时候用它，避免各处写两遍 if。 */
    private fun stopWork(reason: String) {
        if (demoActive) stopDemo(reason) else stopBatch(reason)
    }

    /**
     * 演示：暂时没有「下一个未读」→ **冷却待命，而不是结束**。
     *
     * 只在真的没事可做时调用（找不到箭头，且输入框里没有留着的字 ——
     * 后者是"上一条还没发出去"，那是故障，见 batchStep 里那道闸）。
     *
     * 一旦看到箭头（定时看一眼，或界面事件里立刻看一眼）就接着跑，
     * **不重新开始演示**：条数、时长、已发计数全部沿用 ——
     * 用户看到的是同一场演示"歇了一会儿又动了"，不是"结束后又自己重启"。
     */
    private fun enterDemoCool(why: String) {
        if (!demoActive) return
        val now = SystemClock.elapsedRealtime()
        if (demoCoolStart == 0L) {
            demoCoolStart = now
            demoCoolPollMs = DEMO_COOL_FIRST_MS
            demoCoolNoteAt = now
            // 顶栏未读数是唯一能把「真没有未读了」和「入口没找到」分开的证据，
            // 冷却日志里带上它，用户才知道该不该继续等。
            val root = targetRoot()
            val profile = root?.let { Profiles.forPackage(it.packageName?.toString() ?: "") }
            val left = if (root != null && profile != null) {
                NodeQuery.unreadLeft(root, profile)
            } else {
                null
            }
            logAuto(
                "演示冷却：$why。先不结束 —— 每 ${DEMO_COOL_FIRST_MS / 1000}~${DEMO_COOL_MAX_MS / 1000} 秒看一眼，" +
                    "「下一个未读」一出现就接着发（最多等 ${DEMO_COOL_LIMIT_MS / 60_000} 分钟，点「停止」可结束）" +
                    (if (left != null) " · 顶栏还剩 $left 条未读" else "")
            )
        } else {
            demoCoolPollMs = (demoCoolPollMs * 2).coerceAtMost(DEMO_COOL_MAX_MS)
            // 一分钟一行，别把退避轮询刷成满屏
            if (now - demoCoolNoteAt >= 60_000L) {
                demoCoolNoteAt = now
                logAuto(
                    "演示冷却中：已等 ${(now - demoCoolStart) / 1000} 秒，还是没有「下一个未读」" +
                        " —— 它一出现就接着发"
                )
            }
        }
        if (now - demoCoolStart >= DEMO_COOL_LIMIT_MS) {
            val minutes = DEMO_COOL_LIMIT_MS / 60_000
            demoCoolTask?.let { mainHandler.removeCallbacks(it) }
            demoCoolTask = null
            demoCoolStart = 0L
            stopDemo(
                "演示结束：已发 $demoSent/$demoLimit 条。冷却等了 $minutes 分钟，「下一个未读」一直没出现，" +
                    "先停在这里。如果右下角那颗球一直都在，那就是它不进无障碍树（这样等多久都接不上，" +
                    "抓一份 dump 发我）；球不在说明这一轮真做完了。再点「开始演示」会接着干"
            )
            return
        }
        // **只排一条。** wakeDemoCool 会先把这条撤掉再叫醒 ——
        // 两条链同时跑，就会在同一棵树上各点一次箭头（连切两个会话）。
        demoCoolTask?.let { mainHandler.removeCallbacks(it) }
        val task = Runnable {
            demoCoolTask = null
            if (demoActive && batchActive) batchStep()
        }
        demoCoolTask = task
        mainHandler.postDelayed(task, demoCoolPollMs)
    }

    /**
     * 冷却结束（看到箭头 / 这个会话又有新话了）。
     *
     * **等不是干活**：把冷却的这段时间补回时长预算，否则「跑 10 分钟 + 冷却 15 分钟」
     * 回来第一眼就被"到时长上限"收掉 —— 用户会觉得明明还没发几条就结束了。
     */
    private fun leaveDemoCool(note: String) {
        if (demoCoolStart == 0L) return
        val waited = SystemClock.elapsedRealtime() - demoCoolStart
        if (demoDeadline > 0L) demoDeadline += waited
        demoCoolStart = 0L
        demoCoolPollMs = DEMO_COOL_FIRST_MS
        demoCoolTask?.let { mainHandler.removeCallbacks(it) }
        demoCoolTask = null
        logAuto("$note（冷却了 ${waited / 1000} 秒），接着跑")
    }

    /**
     * 界面一变就看一眼：冷却中如果「下一个未读」已经出现，**立刻接上**，不等下一个轮询点。
     *
     * 这就是用户说的"检测到新会话时重新激活"：不靠定时器猜，靠真实事件。
     * 节流 2 秒 —— 列表重排一次能发几十个 content-changed 事件。
     */
    private fun wakeDemoCool(pkg: String) {
        if (!demoActive || !batchActive || demoCoolStart == 0L) return
        val now = SystemClock.elapsedRealtime()
        if (now - demoCoolWakeAt < 2_000L) return
        val profile = Profiles.forPackage(pkg) ?: return
        if (profile.nextUnread.isEmpty()) return
        val roots = allTargetRoots().filter { it.packageName?.toString() == profile.pkg }
        if (roots.isEmpty()) return
        if (roots.none { NodeQuery.hasNextUnread(it, profile) }) return
        demoCoolWakeAt = now
        demoCoolTask?.let { mainHandler.removeCallbacks(it) }
        demoCoolTask = null
        // 不在这里写日志：batchStep 一进来就会写「演示：已发 x/y」，再说一遍只是吵。
        mainHandler.post { if (demoActive && batchActive) batchStep() }
    }

    /**
     * 页面上出现平台的风险提示（「操作频繁」「发送失败」「请完成验证」…）→ 整段熔断。
     *
     * 返回 true = 已经熔断并停下了，调用方直接 return。
     *
     * **熔断和停止是两件事，都要做**：
     *   - 停止是"这一次不跑了"；
     *   - `PacerGuard.trip` 落盘是"接下来 30 分钟都不许发"，重启 App 也绕不过。
     * 只停不熔断的话，用户看它停了，随手再点一次，它又接着给已经报警的平台发 ——
     * 那是最糟的一种"帮忙"。
     */
    private fun haltIfRiskBanner(root: AccessibilityNodeInfo, cfg: AppConfig): Boolean {
        val banner = NodeQuery.riskBanner(root) ?: return false
        PacerGuard(this, cfg).trip("页面提示「$banner」", minutes = 30)
        stopWork(
            "演示停下：页面出现「$banner」。已熔断 30 分钟，期间不会再发任何消息" +
                "（首页状态行能看到剩余时间；确认平台没问题后去设置里解除）"
        )
        return true
    }

    /**
     * 演示的两道闸门。返回 false 表示已经停了，调用方直接 return。
     *
     * 每一步开头都查一次，而不是只在发送后查：卡在"找不到按钮"的那次
     * 永远不会走到发送后，只有时长能把它收掉。
     */
    private fun demoGuardOk(): Boolean {
        if (!demoActive) return false
        val cfg = config ?: run { stopDemo("演示停下：配置读不到"); return false }
        if (demoSent >= demoLimit) {
            stopDemo("演示结束：已发出 $demoSent 条（上限 $demoLimit）")
            return false
        }
        // 冷却期间不判时长：等待不是干活（等多久由 DEMO_COOL_LIMIT_MS 单独管），
        // 否则「跑 10 分钟 + 等 15 分钟」会被算成 25 分钟，一回来就报"到上限了"。
        if (demoCoolStart == 0L && SystemClock.elapsedRealtime() > demoDeadline) {
            stopDemo("演示结束：到了 ${cfg.demoMaxMinutes} 分钟上限（已发 $demoSent 条）")
            return false
        }
        // 屏幕这一条放在两道闸**之后**：已经发够了就报"结束"，
        // 不要因为此刻正好锁屏就报成"被锁屏打断"。
        screenBlockedReason()?.let {
            stopDemo("演示停下：$it。手势只会落在锁屏上 —— 演示期间要保持亮屏（已申请常亮，手动锁屏仍会打断）")
            return false
        }
        // 夜间静默窗口（00:30–07:30）：跑到跨过 00:30 也要立刻收手（沙盒与演练豁免）。
        val fgPkg = targetRoot()?.packageName?.toString()
        val allMock = cfg.targetPackages.isNotEmpty() &&
            cfg.targetPackages.all { ChatRiskGuard.isExemptPkg(it) }
        if (!cfg.drillMode && !allMock && (fgPkg == null || !ChatRiskGuard.isExemptPkg(fgPkg))) {
            ChatRiskGuard.quietBlockReason()?.let {
                stopDemo("演示停下：$it")
                return false
            }
        }
        // 熔断之后每一步都该停：即使演示是"刚刚才被 trip 的"，
        // 也不能再点「下一个未读」或切平台 —— 那些同样是这个账号在动。
        val pacer = PacerGuard(this, cfg)
        val haltedUntil = pacer.status().haltedUntil
        if (haltedUntil > System.currentTimeMillis()) {
            val left = ((haltedUntil - System.currentTimeMillis()) / 60_000L).coerceAtLeast(1L)
            stopDemo(
                "演示停下：已熔断，还剩约 $left 分钟" +
                    (pacer.haltReason().takeIf { it.isNotEmpty() }?.let { "（$it）" } ?: "")
            )
            return false
        }
        return true
    }

    /**
     * 「现在卡在哪」——等超过 [WAIT_NOTE_AFTER_MS] 才写一行，同一桩等待限频。
     *
     * 只在演示里写：连点是人在按，用户自己知道刚点了什么；
     * 演示是后台在跑，不写就只剩一个静止的界面。
     */
    private fun noteStepWait(what: String, waitedMs: Long) {
        if (!demoActive || waitedMs < WAIT_NOTE_AFTER_MS) return
        val now = SystemClock.elapsedRealtime()
        if (what == stepWaitNoteWhat && now - stepWaitNoteAt < WAIT_NOTE_EVERY_MS) return
        stepWaitNoteAt = now
        stepWaitNoteWhat = what
        logAuto("演示：正在${what}（已 ${waitedMs / 1000} 秒），不会跳过，等它回来")
    }

    /**
     * 演示心跳：每 [DEMO_HEARTBEAT_MS] 看一眼"还在动吗"。
     *
     * 两个职责，缺一不可：
     *   1. **说话** —— 30 秒一行日志都没有，就写一行说明"这次没有任何推进"；
     *      用户至少能看出是卡住，而不是以为开关没生效。
     *   2. **自救** —— demoActive 还开着、主循环却已经不在转（batchActive=false），
     *      直接拉起来。这类"半死"状态没人管的话，只能等用户点停止重开。
     */
    private fun armDemoHeartbeat() {
        demoBeat?.let { mainHandler.removeCallbacks(it) }
        val task = object : Runnable {
            override fun run() {
                if (!demoActive) return
                mainHandler.postDelayed(this, DEMO_HEARTBEAT_MS)
                val now = SystemClock.elapsedRealtime()
                // **心跳自己的间隔**（2026-12-12 加）。
                //
                // 面板上只剩一句「44 秒没有任何动作」时，它有两种完全不同的成因，
                // 处理方式还相反：
                //   · 逻辑卡住（某个出口忘了排下一步）→ 改代码；
                //   · **这个进程被系统限速/冻结**（没小窗、全屏切走、省电没放开）
                //     → 改代码没用，要去开自启动/后台弹界面/无限制省电，或者让两个
                //       App 同时可见。
                // 区分它们只需要一个数：心跳固定 15 秒跳一次，真机这次跳了 44 秒 ——
                // `postDelayed` 被拖住了，所以"没人排下一步"根本不是解释。
                val beatGap = if (lastBeatAt > 0L) now - lastBeatAt else 0L
                lastBeatAt = now
                // 计划内的间隔（两条之间歇一会儿 / 刚排上点发送）不是"卡住" ——
                // 但**不许拿它挡"框里有字没人发"**：那时"等"本身就是错的。
                // **分条的那个轮询也算「排着」**（2026-12-13）。
                //
                // 它原来不在这个判据里：`scheduleNextSegment` 每 `burstGapSeconds`
                // 看一次输入框，最长盯 5 分钟，这期间上面三个字段全是 null ——
                // 于是「合法的等」被当成「没人排下一步」，兜底每 45 秒把
                // 上一句还没发出的分段丢掉、拉回 batchStep 重新生成。
                val planned = demoRestTask != null || demoSendTask != null ||
                    nextSegmentTask != null
                // 「多久没动静」= 有多久**什么都没在等**，不是有多久没写日志。
                //
                // 原来一直拿 `now - lastLogAt` 当这个数 —— 可下面那句告警自己也走
                // logAuto，而 logAuto 会把 lastLogAt 打到 now。于是每喊一次
                // 「已经 30 秒没动作」，静默计时就归零一次：告警阈值 30 秒、
                // 兜底阈值 45 秒，**计时永远到不了 45 秒**，那道「谁都没排下一步
                // 就自己接上」的兜底从加进来的那天起一次都没跑过。
                //
                // 2026-12-12 真机（新设备）：面板四条告警，读数 30 / 35 / 30 / 37 秒
                // 来回晃，一条「重新接上」都没有 —— 告警在报告静默，其实自己在结束静默。
                // 判静默不能拿"我说话了没有"当尺子，改记一个独立的起点（[demoQuietSince]）。
                val waiting = planned || demoPasteUntil != 0L || demoCoolStart != 0L
                if (waiting) {
                    demoQuietSince = 0L
                } else if (demoQuietSince == 0L) {
                    demoQuietSince = now
                }
                val idle = if (demoQuietSince == 0L) 0L else now - demoQuietSince
                // **心跳自己也要留痕**（只落盘）：见 [traceBeat]。
                traceBeat(now - lastLogAt, idle, planned)
                // **框里有字、却没人去点发送 —— 这是唯一不能忍的状态。**
                //
                // 2026-12-07 真机：平台连着清空两次之后，输入框里躺着一整句、
                // 发送键也亮着，程序却谁都不动（用户：「无论输入框有没有内容，
                // 都会一直卡在这里，不点发送」）。这类"某个出口忘了接下一步"的状态
                // 光靠日志喊没用，得有人把它接上 —— 心跳是唯一一定会到的东西。
                //
                // **「救过一次」只在真的接手之后才记。** 2026-12-08 真机就是这么栽的：
                // 心跳在框还空着的那一刻先置了 demoRescued，用户几十秒后才把草稿粘进去，
                // 而这里从此被 `!demoRescued` 挡在外面 —— 手动粘贴再也不会有任何反应
                // （用户的原话：「即便手动粘贴进了剪切板还是会停止自动发送」）。
                //
                // **冷却中也要救**：冷却是在等「下一个未读」，可框里正躺着一条
                // 没发出去的回复 —— 这时候"等"就是错。判据在 demoSendWhatIsThere 里
                //（框里的字必须对得上我们写的那句），救错了也发不出去。
                if (!demoPendingSend && !demoRescued &&
                    (demoDraftText.isNotEmpty() || demoSkippedDraft.isNotEmpty()) &&
                    now - lastLogAt > DEMO_RESCUE_AFTER_MS
                ) {
                    if (demoSendWhatIsThere(
                            "演示空了 ${(now - lastLogAt) / 1000} 秒，框里那句一直没人点发送",
                            quiet = true,
                        )
                    ) {
                        demoRescued = true
                        return
                    }
                }
                // 心跳被拖长 = 这个进程被限速/冻结（不是逻辑卡住）。单独写一行，
                // 因为「排着下一条」时下面的兜底会被跳过，而那时同样可能被冻住。
                if (beatGap > DEMO_HEARTBEAT_MS * 2) {
                    logAuto(
                        "演示：心跳晚了 ${beatGap / 1000} 秒（应 ${DEMO_HEARTBEAT_MS / 1000} 秒）—— " +
                            "这个进程被系统限速/冻结了，不是代码卡住。开「自启动」" +
                            "「后台弹出界面」「电池-无限制」，或让目标 App 与「${getString(R.string.app_name)}」同时可见" +
                            "（小窗/浮窗）"
                    )
                }
                // **最后一道网：谁都没排下一步 —— 而且这一刻就自己接上。**
                //
                // 演示还在跑（demoActive），可三个定时器全空、也没有草稿在等发送、
                // 也没有一代在算 —— 说明某个出口忘了接下一步（2026-12-12 之前那次：
                // 日志停在「再写一遍（第 2/2 次）」之后再无一行）。没有任何东西会再来
                // 叫它，所以这里必须自己接上。
                //
                // **告警和接上合成一件事**（2026-12-13）。原来它们是两道闸：
                // 30 秒喊一行「没有任何动作」、45 秒才接上。真机上用户看到的是
                // 同一句话每隔 30 秒刷一遍、一次都不动 —— 那句"45 秒还这样会自动接上"
                // 反而像在敷衍。现在只有一道闸：喊出来的那一次，动作已经做完了。
                //
                // 三种「别动」必须先排除，否则会把合法的等当成卡住：
                //   · 这一代还在算（[AUTO_STUCK_TIMEOUT_MS] 以内，模型慢是常态）；
                //   · 主循环刚排过自己下一拍（[stepAt]，800ms/3s 的重试循环都在里面）；
                //   · 冷却 / 等手动粘贴 / 排着下一条（下面[planned]与两个时间戳）。
                //
                // 接不回来还有两种形态，都得先销账，否则"接上"等于白接：
                //   · 卡在「上一步没回来」—— `autoRunning` 还是 true，batchStep
                //     一进 runAuto 就被 `if (autoRunning) ... return` 静默退回；
                //   · 卡在「点了发送等确认」—— demoAfterTap 那条链最长
                //     1.2 + 2 + 2 = 5.2 秒，20 秒还没回音就是它自己断了。
                //     清掉不等于"这条算发出去了"：判断权交回主循环，框里还有字的话
                //     走的是「切会话之前框里不能留着字」那道闸。
                val generating = autoRunning && now - autoStartedAt <= AUTO_STUCK_TIMEOUT_MS
                val stepFresh = stepAt > 0L && now - stepAt < STEP_FRESH_MS
                if (demoPasteUntil == 0L && demoCoolStart == 0L && demoCoolTask == null &&
                    !planned && !generating && !stepFresh && idle > DEMO_STALL_RECOVER_MS
                ) {
                    demoStallRecoveries++
                    demoQuietSince = now
                    val stuckAuto = autoRunning &&
                        now - autoStartedAt > AUTO_STUCK_TIMEOUT_MS
                    val wasPending = demoPendingSend
                    if (stuckAuto) autoRunning = false
                    if (wasPending) demoPendingSend = false
                    val state = "排程=$planned 待确认=$wasPending 生成中=$autoRunning（刚复位=$stuckAuto）" +
                        " 草稿=${demoDraftText.length}字 前台=${rootInActiveWindow?.packageName ?: "null"}"
                    logAuto(
                        "演示：${idle / 1000} 秒没有任何动作（心跳自己 ${beatGap / 1000} 秒才跳一次，" +
                            "应 ${DEMO_HEARTBEAT_MS / 1000} 秒）｜$state｜" +
                            if (demoStallRecoveries == 1) {
                                "已经自动接上（回主循环）"
                            } else {
                                "本场第 $demoStallRecoveries 次自动接上（上一次接上没管用）"
                            }
                    )
                    batchActive = true
                    mainHandler.postDelayed({ if (demoActive) batchStep() }, 400L)
                    return
                }
                if (!batchActive) {
                    logAuto("演示：主循环不知何时停了，已经重新拉起")
                    batchActive = true
                    mainHandler.postDelayed({ if (demoActive) batchStep() }, 900L)
                }
            }
        }
        demoBeat = task
        mainHandler.postDelayed(task, DEMO_HEARTBEAT_MS)
    }

    /**
     * 演示：填完之后替人点发送。
     *
     * **这是整个项目里唯一会点「发送」的地方。** 三步必须全过：
     *
     *   1. 等 1.2~2 秒 —— 输入框刚被写入，发送按钮常常这时才从禁用变可点，
     *      立刻点会点在灰按钮上（返回 true，什么也没发生）。
     *   2. 确认输入框里**确实有字**。没字就点，有的平台弹"不能发送空白内容"，
     *      有的平台真的发一个空气泡 —— 后者撤不回来。
     *   3. 找得到发送按钮。找不到就停 —— **绝不按位置猜**，
     *      输入框右边那个可能是表情、加号、语音、图片。
     *
     * @param attempt 0 = 第一次；1 = 点了没反应之后的第二次（只重试一次）
     */
    private fun armDemoSend(attempt: Int = 0, delayOverride: Long? = null) {
        demoSendTask?.let { mainHandler.removeCallbacks(it) }
        // 新的一条消息从 attempt=0 起：上一条为躲键盘收过面板，不能带到这一条来，
        // 否则同理被盖住的这一条会直接判"试过了"，白丢一次机会。
        if (attempt == 0) demoHidImeForSend = false
        // 第一次按字数等（"看一眼再发"），重试用短的固定值 —— 重试时界面已经
        // 稳定了，再等几秒只会让用户以为卡住。
        val delay = delayOverride ?: if (attempt == 0) {
            // 欢友/同城输入框不在无障碍树里，NodeQuery.inputText 恒返回 null；
            // 用 demoDraftText 兜底算真实字数，防止按字数等待永远退化成默认 8 字下限。
            val draft = targetRoot()?.let { r ->
                Profiles.forPackage(r.packageName?.toString() ?: "")?.let { NodeQuery.inputText(r, it) }
            }?.takeIf { it.isNotBlank() } ?: demoDraftText.takeIf { it.isNotBlank() }
            typingDelayMs(draft)
        } else {
            1_500L
        }
        val task = Runnable { demoDoSend(attempt) }
        demoSendTask = task
        mainHandler.postDelayed(task, delay)
    }

    /**
     * 点会话列表里的一行。
     *
     * **点右侧**（62% 宽度处）而不是正中：正中常常落在头像上，
     * 那一下会进个人主页，不是进聊天 —— 用户看到的就是"点了没反应，还跳了个页面"。
     */
    /**
     * 停在列表页、又读不到任何未读红点时，退一步按「最上面一行」进去。
     *
     * 只服务「红点不进无障碍树」的设备（2026-12-11 那台 720x1600 实测：列表行
     * `cl_content` 一行行都命中，`tv_unread_count` 在树里一个都没有）。这类机器上
     * 一旦页面退到列表，[NodeQuery.listUnreadRow] 恒 null，程序只能报
     * 「列表页上没有可识别的未读角标」然后停下 —— 用户看到的就是
     * 「发完一条就停了」，而且日志里只有前面那行「下一条约 N 秒后」。
     *
     * 「点开 → 不用回 → 又回列表 → 再点同一行」是这条路唯一的坏结局，所以两道上限：
     *   · 连续两次点到**同一个**会话 → 不再点（列表最上面那行确实没活）；
     *   · 累计到 [LIST_FALLBACK_MAX] 次 → 不再点（[demoConfirmSent] 真的发出去一条才清零）。
     * 两条都只拦"继续点"，不拦第一次 —— 这台设备读不到红点，这是唯一入口。
     *
     * @return 该点的那一行；null = 不该再兜底（调用方按「真的没有未读」处理）。
     */
    private fun listFallbackRow(
        listRoots: List<AccessibilityNodeInfo>,
        profile: PlatformProfile,
    ): AccessibilityNodeInfo? {
        if (!demoActive) return null
        if (profile.listItem.isEmpty()) return null
        if (listFallbackTry >= LIST_FALLBACK_MAX) return null
        val first = listRoots.firstNotNullOfOrNull { NodeQuery.listFirstRow(it, profile) }
            ?: return null
        val name = NodeQuery.listRowName(first, profile)
        // 连着点同一个会话第二次 = 上一轮进去过、没活、又回来了。再点就是空转。
        if (name.isNotEmpty() && name == listFallbackPeer) return null
        listFallbackTry++
        listFallbackPeer = name
        logAuto(
            "列表页读不到未读角标（这台的红点不进无障碍树），按最上面一行进去" +
                (if (name.isEmpty()) "" else "「$name」") +
                "（第 $listFallbackTry/$LIST_FALLBACK_MAX 次）"
        )
        return first
    }

    private fun clickListRow(row: AccessibilityNodeInfo): Boolean {
        val r = Rect()
        row.getBoundsInScreen(r)
        if (r.width() <= 0 || r.height() <= 0) return false
        // 点**行右侧 62%**、行的垂直中心。
        //
        // 62% 是躲两个东西：最左边是头像（点进去是个人主页，不是会话），
        // 最右边是时间/温度列（同城 `#tv_time` 在 874~1032，正好落在 80% 之后）。
        // 中间那段是行容器自己的空白区 —— 点它等价于点整行（`#ll_root_view` 是 clickable）。
        val x = r.left + (r.width() * 0.62f).toInt()
        val y = r.centerY()
        return com.autoreply.app.platform.TextWriter.tapAt(this, x.toFloat(), y.toFloat())
    }

    /**
     * 从列表点进会话后，等它真的渲染出来。
     *
     * 原来是"900ms 后看一眼，没到就停" —— 真机上同城从列表进会话要加载历史消息，
     * 首屏经常超过 0.9 秒（尤其对方消息多 / 网络慢）。一次判死会让演示
     * 停在"从列表点了一下，但没进到聊天页"，用户只能再点一次开始。
     * 改成最多 4 次、每次 700ms，总共约 2.8 秒；期间任一次看到输入区就继续。
     */
    private fun enterChatFromList(attempt: Int) {
        mainHandler.postDelayed({
            if (!demoActive) return@postDelayed
            val fresh = targetRoot()
            val pf = fresh?.let { Profiles.forPackage(it.packageName?.toString() ?: "") }
            val inChat = fresh != null && pf != null && NodeQuery.hasComposer(fresh, pf)
            if (inChat) {
                if (attempt > 1) logAuto("等第 $attempt 次才进到聊天页（平台渲染慢，不是点错）")
                // 从列表点进来 = 换了一个会话，读空重读的额度要重新给。
                demoEmptyRetry = 0
                batchStep()
                return@postDelayed
            }
            if (attempt < DEMO_ENTER_CHAT_TRIES) {
                enterChatFromList(attempt + 1)
                return@postDelayed
            }
            stopDemo(
                "演示停下：从列表点了一下，${(DEMO_ENTER_CHAT_TRIES * 700) / 1000} 秒内没进到聊天页 —— " +
                    "那一行可能不是会话，或者这个界面的输入区 id 改了（「抓取界面」确认一下）"
            )
        }, 700L)
    }

    private fun demoDoSend(attempt: Int) {
        demoSendTask = null
        if (!demoGuardOk()) return
        // 分段打字还没写完：框里此刻只有前半句，点发送 = 发半句。
        // 350ms 后再来看一次，attempt 保持不变（这不是点失败的重试）。
        if (com.autoreply.app.ime.AutoReplyImeService.instance?.isTyping() == true) {
            val wait = Runnable { demoDoSend(attempt) }
            demoSendTask = wait
            mainHandler.postDelayed(wait, 350L)
            return
        }
        val root = targetRoot()
        val profile = root?.let { Profiles.forPackage(it.packageName?.toString() ?: "") }
        if (root == null || profile == null) {
            if (attempt < 2) {
                armDemoSend(attempt + 1)
            } else {
                stopDemo("演示停下：看不到目标界面，没法点发送")
            }
            return
        }

        // 输入框是空的：要么没填进去，要么已经发出去了。
        // 分条的情况先补下一段（fillNextSegment 会再排一次发送）；否则不敢点。
        val draft = NodeQuery.inputText(root, profile)
        // **先确认这个界面上有输入区。**
        //
        // 同城真机 2026-12-05：演示停在会话列表页时，列表每行的最后一条消息
        // 被当成会话内容读到了、草稿也交付了（输入法挂起），接着按"输入框右侧"
        // 算出来的坐标去点发送 —— 那个坐标落在列表某一行上，点下去**直接跳进/跳出会话**。
        // 用户看到的就是「能填入、不会发送、还自己退出了会话」。
        // 没有输入框就没有"发送"可言，一步都不能点。
        if (!NodeQuery.hasComposer(root, profile)) {
            stopDemo(
                "演示停下：这个界面找不到输入框 —— 多半停在会话列表页，" +
                    "不在聊天里。先把某个会话点开，再点「开始演示」"
            )
            return
        }
        if (draft != null && draft.isEmpty()) {
            // **先把「刚写进去的那句」救回来，再考虑下一段。**
            //
            // 顺序反过来（先 fillNextSegment）就是 2026-12-07 本机实测那个 bug：
            // 第一段刚写入就被平台清空 → 框是空的 → 被当成"上一句已发" →
            // 立刻填第二段，并且把 demoDraftText 换成第二段 →
            // 250ms 后输入法那条"被清空"的回调带着**第一段**的原文进来，
            // 比对不上，判成「不是当前这条草稿」→ 第一段彻底丢掉。
            // 表现：对方只收到后半句，而日志里每一行看起来都很正常。
            if (demoReplayDraft("点到发送时输入框已经空了")) return
            if (fillNextSegment(root, profile)) return
            // 什么都不成：**停在这一页等用户手动粘**（框里是空的，切会话不会把上一句带过去）。
            demoAwaitPaste("点到发送时输入框已经空了，重写也没成")
            return
        }
        // draft == null：这个平台把输入框摘掉了，读不到内容。
        //
        // **读不到内容 ≠ 框里有字。** 2026-12-06 第三轮真机，用户把这件事说穿了：
        // 同城的「发送」和「表情」是同一格 —— 框里没字时那一格是表情键，
        // 框里一有字它才变成发送键。原来这里"读不到就照点"，于是
        // 空框也点、而且重试三次，每一下弹的都是表情面板：日志全绿、对方一条没收到。
        // 判据改看**这一排的形状**（NodeQuery.inputRowTail），不看输入框内容。
        if (draft == null) {
            val tail = NodeQuery.inputRowTail(root, profile)
            if (tail == NodeQuery.InputRowTail.NO_SEND) {
                logAuto("框里还没有字 —— 右端那一格现在是表情键（这个平台上它和发送键同一格），不点")
                demoAwaitRowText(0)
                return
            }
            logAuto("输入框读不到内容（这个平台的输入框不在无障碍树里），按已填入处理")
            if (demoDraftText.isEmpty()) {
                stopDemo("演示停下：读不到输入框，也不知道刚才写了什么，没法确认发出没有")
                return
            }
        }

        // 量过布局的平台（`sendEdgeTap`，同城/欢友）**默认跳过文案兜底**。
        //
        // 它的发送键本来就不在树里：框里一有字，输入行是「输入框 | 表情 | 发送」，
        // 发送键退化成一个 0×0 的 View，表情键倒好好地挂着。这种界面上
        // 「按文案找发送」只能命中别的东西 —— 2026-12-06 真机，
        // 日志写着"命中了「发送」按钮"，点下去**会话直接被点走了**。
        //
        // 但**有的版本它就是个写着「发送」的 TextView** —— 2026-12-12 那台
        // 1080x2280（OPPO R15）上，粉色键上明明白白两个字，几何公式点在它边上，
        // 日志一路绿、框里那句一动不动。所以先问一句
        // 「树里有没有写着『发送』、又在输入框右边同一行的节点」：
        // `sendTextButton` 自带"必须有可读输入框"的闸，不会像 `findSendButton`
        // 那样在摘掉输入框的平台上退回右下角、把「下一个未读」当成发送键。
        val btn = if (profile.sendEdgeTap) {
            NodeQuery.sendTextButton(root, profile)
        } else {
            NodeQuery.findSendButton(root, profile)
        }
        var how = ""
        if (btn != null) {
            if (!com.autoreply.app.platform.TextWriter.tapNode(this, btn)) {
                if (attempt < 2) {
                    logAuto("点发送没派发出去，重试一次")
                    armDemoSend(attempt + 1)
                } else {
                    stopDemo("演示停下：点了发送，但手势没派发出去（检查无障碍的手势权限）")
                }
                return
            }
            how = "命中了「发送」按钮（文案 / id）：${NodeQuery.describeNode(btn)}"
        } else if (attempt <= 2) {
            // 语义判据一个都没命中 —— 这类平台的发送键是自绘 View
            // （同城：`FrameLayout`，无 id / 文案 / desc）。改从**节点树里**
            // 把"输入框右边那个方块"找出来点它的中心：
            // 比例是某一张 dump 量出来的，兄弟关系是每次现读的（见 NodeQuery.sendAnchor）。
            // 树里连方块都没有（同城框里有字时就是这样）才退回"屏幕右缘那一行"。
            //
            // **第一次用公式，第二次用「发送格」中点。**
            // 公式假设"发送键和左边那个键同宽、同一个右边距" —— 1080 那台成立，
            // 720 那台不成立：它的输入行右边留了一整格 160px（表情键 `[504,560]`，
            // 屏宽 720），公式算出 670，离按钮右缘只剩 8px。两个点都在按钮里面，
            // 所以两发都空才换输入法那一招。
            val target = if (attempt == 1) {
                NodeQuery.sendTarget(root, profile)
            } else {
                NodeQuery.sendSlotPoint(root, profile) ?: NodeQuery.sendTarget(root, profile)
            }
            if (target == null) {
                // 把候选打出来：用户照抄一个 id 进 profiles.json 的 send，下次就不会再停在这
                logAuto("发送按钮没找到。输入框附近可点的节点：" + NodeQuery.sendCandidatesDump(root, profile))
                stopDemo(
                    "演示停下：找不到「发送」按钮。上面那行是候选 —— " +
                        "把其中一个 id 填进 profiles.json 的 send；" +
                        "或者量一下按钮在哪、给这个平台打开 sendEdgeTap"
                )
                return
            }
            // 落点 + **那个位置压着什么**一起写。
            //
            // 只写坐标不够：2026-12-06 两次真机日志都只有「已点发送」，
            // 事后谁也说不清那一下点在了表情键、广告位还是空处。
            //
            // 2026-12-13 再加一条「输入法面板顶 y」：输入法自己也是窗口，
            // 落点落在键盘上时触摸先到输入法、App 收不到，而 dispatchGesture
            // 照样返回成功 —— 这就是"手势派发成功、日志全绿、平台没反应"。
            val imeSvc = com.autoreply.app.ime.AutoReplyImeService.instance
            val imeTop = imeSvc?.panelTopY() ?: -1
            logAuto(
                "点发送：${target.label}" +
                    "｜那个位置上是 ${NodeQuery.describeAt(root, target.x, target.y)}" +
                    "｜输入法面板顶 y=$imeTop"
            )
            // **这一下会不会打在自己身上。**
            //
            // 只有纯坐标落点才可能被键盘挡住：树里那个方块（`target.node != null`）
            // 走 ACTION_CLICK，根本不经过屏幕，挡不挡都一样。
            val covered = target.node == null && imeTop > 0 && target.y >= imeTop
            if (covered) {
                logAuto("点发送现场：${NodeQuery.sendScene(root, profile)}")
                logAuto(
                    "这个落点会被自己的键盘吃掉（y=${target.y.toInt()} ≥ 面板顶 y=$imeTop），不点它 —— " +
                        "点了也是空点，只会让日志看起来像成功"
                )
                if (imeSvc != null && imeSvc.canSendViaEditorAction() && imeSvc.performSendAction()) {
                    how = "改用输入法的「发送」动作（落点在我们自己的键盘上）"
                    logAuto("第三次点发送：$how")
                } else if (imeSvc != null && !demoHidImeForSend && imeSvc.hidePanel()) {
                    // 平台输入行贴在屏幕下半时，唯一挡路的就是**我们自己的面板**。
                    // 收起来，那一格重新露出来，再按原坐标点一次 —— 这样不用为
                    // 每台设备的高度补一份配置。收起不会让已填的字消失（焦点没变）。
                    demoHidImeForSend = true
                    logAuto("这一格被我们自己的键盘盖着 —— 先收起面板，再点一次（填好的字不会丢）")
                    armDemoSend(attempt, 500L)
                    return
                } else {
                    demoPendingSend = false
                    stopDemo(
                        "演示停下：这个平台的发送键在屏幕下半，被键盘盖住了 —— " +
                            "收起键盘再点也还是点不着。这台机器的布局我还不认识，发送你自己点一下。"
                    )
                    return
                }
            } else {
                // 第一轮：坐标手势（走完整触摸分发，自绘控件认）；
                // 第二轮：ACTION_CLICK（只认点击回调、不认触摸的那种控件认）。
                // 两种都试比原地重复一次有用 —— 而且这个按钮**没有语义**，
                // 除了"换一种注入方式"没有别的信息可以改进。
                val dispatched = if (attempt == 1 && target.node != null) {
                    target.node.performAction(AccessibilityNodeInfo.ACTION_CLICK) ||
                        com.autoreply.app.platform.TextWriter.tapAt(this, target.x, target.y)
                } else {
                    com.autoreply.app.platform.TextWriter.tapAt(this, target.x, target.y)
                }
                if (!dispatched) {
                    if (attempt < 3) {
                        logAuto("点发送没派发出去，重试一次")
                        armDemoSend(attempt + 1)
                    } else {
                        stopDemo("演示停下：点了发送，但手势没派发出去（检查无障碍的手势权限）")
                    }
                    return
                }
                how = "按坐标点（${target.x.toInt()},${target.y.toInt()}）"
            }
        } else {
            // 最后一轮：让输入法替我们按"键盘上的发送键"。
            //
            // 这一步只在输入框自己声明了 `imeOptions=actionSend` 时才做：
            // 那种输入框的"发送"是编辑器动作，不经过屏幕坐标，也不经过按钮的触摸逻辑 ——
            // 前面两个落点都点不动的时候，这是唯一还没试过的通道。
            // 反过来，没声明 actionSend 的输入框调它等于插入换行（多行编辑框），
            // 所以宁可不做 —— 判据在 AutoReplyImeService.canSendViaEditorAction()。
            val ime = com.autoreply.app.ime.AutoReplyImeService.instance
            if (ime == null || !ime.canSendViaEditorAction() || !ime.performSendAction()) {
                demoPendingSend = false
                logAuto("点发送现场：${NodeQuery.sendScene(root, profile)}")
                logAuto(
                    "输入法面板顶 y=" + (ime?.panelTopY() ?: -1) +
                        "；这个框的发送动作=" +
                        (if (ime?.canSendViaEditorAction() == true) "可用" else "没有（SEND/GO/DONE 都不是，或是多行框）")
                )
                stopDemo(
                    "演示停下：这个平台的发送键点不动（坐标手势、节点点击都试了，" +
                        "输入框也没声明能用的发送动作）—— 把上面几行发我，我按坐标补配置"
                )
                return
            }
            how = "改用输入法的「发送」动作"
            logAuto("第三次点发送：$how")
        }

        demoPendingSend = true
        demoPolls = 0
        // 已经点出去了：等粘贴的轮询到此为止。
        // 不关的话它 3 秒后再看一眼，那时无障碍树还没刷新、框里看着还有字，
        // 于是又排一次点发送 —— 本机实测多出一行「点到发送时输入框已经空了」的重试。
        cancelPasteWait()
        logAuto("已点发送（第 ${demoSent + 1}/$demoLimit 条，$how），等平台确认…")
        // 1.2 秒后看输入框：空了就是发出去了。
        //
        // 原来是 2.5 秒 —— 那 2.5 秒是**每发一条都固定要付**的成本，用户在真机上看到的
        // 「发送很慢」有三分之一是它（2026-12-12：日志 12:41:31 点发送 → 12:41:34 才确认）。
        // 平台清空输入框是同步的（点下去那一帧就空），1.2 秒足够看清；
        // 万一还没清，[demoAfterTap] 会再等两拍（`demoPolls`）才换招，
        // 所以这里提前看**不会**变成"没发出去却又点一次"。
        mainHandler.postDelayed({ demoAfterTap(attempt) }, 1_200L)
    }

    /**
     * 点了发送之后，确认到底发出去没有。
     *
     * 判据是**输入框从有字变成空** —— 比"消息列表里出现新气泡"更快，
     * 也不受列表滚动影响。平台把输入框摘掉的（读不到）才退回 SentTracker，
     * 那种情况下多给几秒，再确认不了就停（宁可停，也不要以为发了其实没发）。
     */
    private fun demoAfterTap(attempt: Int) {
        if (!demoActive || !demoPendingSend) return
        val root = targetRoot()
        val profile = root?.let { Profiles.forPackage(it.packageName?.toString() ?: "") }
        if (root == null || profile == null) {
            if (attempt < 3) {
                mainHandler.postDelayed({ demoAfterTap(attempt + 1) }, 2_000L)
            } else {
                demoPendingSend = false
                stopDemo("演示停下：点完发送以后看不到目标界面，没法确认")
            }
            return
        }
        // 点完发送最容易冒出告警横幅（「发送失败」「操作频繁」）——
        // 这一下就是平台明确说"别再发了"，比后面任何判据都硬。
        val cfg = config
        if (cfg != null && haltIfRiskBanner(root, cfg)) return

        // **先看还在不在聊天页。**
        //
        // 点歪了最典型的后果就是这个：那一下落在返回键 / 广告位 / 列表某一行上，
        // 界面直接离开会话。这时候再往下数消息、比文本，全是拿别的页面的内容
        // 当证据 —— 2026-12-06 真机就是"点完回到会话列表"，日志还在说已发出。
        // 一旦离开就立刻停，并且说清楚"这一条不算发出"。
        if (!NodeQuery.hasComposer(root, profile)) {
            demoPendingSend = false
            stopDemo(
                "演示停下：点完发送以后界面上没有输入框了 —— 那一下把会话点走了" +
                    "（上面的日志里写着点的是哪个坐标、那个位置压着什么），" +
                    "这一条没发出去。把上一行发我，我按落点改配置"
            )
            return
        }

        val draft = NodeQuery.inputText(root, profile)
        when {
            draft == null -> {
                // 读不到输入框：这个平台把输入框摘掉了，但**容器还在**（同城），
                // 所以「在不在聊天页」只能靠上面那道 hasComposer 判 ——
                // 走到这里说明还在聊天页。
                //
                // 退回「消息区里出现了我刚写的那句」这条判据。
                // batchStep 也会走同一套，但演示不能等界面事件来叫醒自己 ——
                // 有些平台发完消息不产生无障碍事件，干等下去就是永远。
                // **只认「消息区里出现了我刚写的那句」。**
                //
                // 不再数「我方消息 +1」：2026-12-06 真机，那一下点到了**表情键**
                // （不是发送键），表情面板弹起把消息区顶得重排，readMessages
                // 多读出一条 —— 条数 +1，日志写「已发出 1/30 条」，
                // 输入框里那句还在，对方一条都没收到。条数是"读到了几条"，
                // 文本才是"读到的是不是我写的那句"。
                val seen = demoSeenOwnDraft(root, profile)
                when {
                    seen -> demoConfirmSent("消息区出现了刚写的那句")
                    // 先多看几眼再换招：有的平台点完要三四秒才上屏，
                    // 一眼没看到就当失败，换招那一下会变成第二条一样的消息。
                    demoPolls < 2 -> {
                        demoPolls++
                        mainHandler.postDelayed({ demoAfterTap(attempt) }, 2_000L)
                    }
                    attempt < 3 -> {
                        logAuto("没看到刚写的那句上屏，换一种方式点发送")
                        demoDoSend(attempt + 1)
                    }
                    else -> {
                        demoPendingSend = false
                        // 这是「点了发送但没生效」唯一的收口 —— 三档都试过、都没上屏。
                        // 心跳报的 fail 就从这里 +1：面板上「失败 3 次」才有意义
                        // （其它出口都是"没点成"或"卡住"，不是"点了没用"）。
                        diagFail++
                        // 这里抓现场：**这是「点了发送但没生效」唯一的收口**，
                        // 也是这一年最常坏的那一种。树会被下一次渲染改掉，
                        // 事后再上传日志就只剩"我没看到"，所以必须当场腌起来。
                        // 正文一个字都不传：只报草稿长度和点了几次。
                        config?.let { cfgNow ->
                            Diag.fail(
                                this@CaptureService,
                                cfgNow,
                                "SEND_NO_EFFECT",
                                "点了三次发送，消息区始终没出现刚写的那句",
                                JSONObject()
                                    .put("attempt", attempt)
                                    .put("draftLen", demoDraftText.length)
                                    .put("pkg", lastTargetPkg.orEmpty())
                                    .put("platform", profile?.label.orEmpty())
                                    .put("demo", demoActive)
                                    // 几何（尺寸/矩形/候选类名）——不带一个字的正文。
                                    // 有它才能把"量错了落点"和"点对了没生效"分开。
                                    .put("scene", NodeQuery.sendScene(root, profile)),
                            )
                        }
                        // 停之前先把现场写进面板日志：这一行是这类故障唯一可复现的证据
                        logAuto("点发送现场：${NodeQuery.sendScene(root, profile)}")
                        stopDemo(
                            "演示停下：点了三次发送，消息区始终没出现「${demoDraftText.take(12)}…」—— " +
                                "上面几行写着每次点的是哪儿，把它发我"
                        )
                    }
                }
            }
            draft.isEmpty() -> demoConfirmSent("输入框已清空")
            else -> {
                // 还有字：要么点在灰按钮上，要么点在按钮外面了，要么平台在"发送中…"。
                // 先多等两拍（这时候再点一次就是两条一样的话），
                // 真的还是那样才换一种注入方式（见 demoDoSend 的 attempt）。
                if (demoPolls < 2) {
                    demoPolls++
                    logAuto("点完输入框里还有字，再看一眼（第 ${demoPolls + 1} 次确认）")
                    mainHandler.postDelayed({ demoAfterTap(attempt) }, 1_800L)
                } else if (attempt < 3) {
                    logAuto("还是没清空，换一种方式点发送")
                    demoDoSend(attempt + 1)
                } else {
                    demoPendingSend = false
                    // 四种方式都没让它清空：先把现场留住（尺寸/矩形/候选），
                    // 否则事后只剩"四种方式都没用"这句，谁也说不清是量错了还是点对了没生效。
                    logAuto("点发送现场：${NodeQuery.sendScene(root, profile)}")
                    stopDemo(
                        "演示停下：四种方式都没让这一条发出去（两个落点、节点点击、输入法发送）—— " +
                            "把上面「点发送」那几行发我"
                    )
                }
            }
        }
    }

    /**
     * 确认一条发出去了：计数、查闸门、推进。
     *
     * 两条判据（输入框清空 / 列表出现新气泡）都会走到这里，
     * 靠 [demoPendingSend] 保证只算一次。
     */
    private fun demoConfirmSent(why: String) {
        if (!demoActive || !demoPendingSend) return
        demoPendingSend = false
        // 真的发出去一条 = 「按最上面一行进去」这条路确实找到了待回会话，
        // 兜底计数清零。不清的话：这台设备前两次兜底用掉之后，后面即使
        // 列表里全是未读，也再不会自己进去（只会停）。
        listFallbackTry = 0
        listFallbackPeer = ""
        // 这条已经确认发出，重放预算作废 —— 留着的话，下一个会话的某个空框
        // 会把上一句再写一遍（跨会话发错人是最坏的一种错）。
        demoReplayLeft = 0
        // 发过的草稿不许再被心跳"救"一次（否则会去点发送把同一句再发一遍）。
        demoRescued = true
        demoSkippedDraft = ""
        // **账也要销。**（2026-12-11）
        //
        // 这句原来只在 [demoSkipDraft] 里清，确认发出这条路没清 —— 于是"刚发出去的那句"
        // 一直挂在账上，而它此刻就躺在消息区里：下一轮 [demoSendWhatIsThere] 会
        // 用 [demoSeenOwnDraft] 把历史里的这句重新认成"框里那句"，判"消息区已有，
        // 算它发过" → [demoSkipDraft] → 本轮 return，**永远走不到"点下一个未读"**。
        // 1080 那台因为空框判 NO_SEND，这一轮压根不会进那个分支，所以从没暴露；
        // 720x1600 那台（[demoBoxHasText] 里那张表）每轮都进，症状就是"发完不往下走"。
        demoDraftText = ""
        // 已经发出去了：等粘贴结束，排着的轮询作废（它只该在「框还是空的」时跑）。
        cancelPasteWait()
        demoSent++
        noteSentOk()
        val cfgNow = config
        val curPkg = targetRoot()?.packageName?.toString()
        if (cfgNow != null && !cfgNow.drillMode) {
            val nowWall = System.currentTimeMillis()
            recordPacerSent(cfgNow, nowWall)
            ChatRiskGuard.record(this, curPkg, nowWall)
        }
        batchLeft = (demoLimit - demoSent).coerceAtLeast(0)
        logAuto("演示：已发出 $demoSent/$demoLimit 条（$why）")
        if (!demoGuardOk()) return
        // 分条：这条只是第 1/3 段，队列里还有。先把下一段填进去再考虑切会话 ——
        // 直接走 batchStep 的话，这一步会去点「下一个未读」，而切会话会把
        // DraftQueue 清空，剩下的分段就永远发不出去了（回复只剩半句）。
        //
        // **第一拍走 [DEMO_SEGMENT_AFTER_SEND_MS]，不等满一个轮询间隔。**
        // 走到这里的唯一判据就是「框已经空了」—— 上一句确实发出去了，
        // 再花 8 秒去轮询一个已知事实，就是三条开场白要 30 秒的原因。
        if (com.autoreply.app.core.guard.DraftQueue.size() > 0) {
            scheduleNextSegment(DEMO_SEGMENT_AFTER_SEND_MS)
            return
        }
        // 交换微信：只在这条**真的发出去之后**看一眼（对方请求优先，其次才是我们主动发起）。
        // 两项出厂全关、都只在演示里跑；它点完会自己排下一轮，所以这里必须 return ——
        // 否则同一拍里还会再排一个 batchStep，两个循环抢同一棵节点树。
        if (demoExchangeStep()) return
        scheduleNextDemoRound()
    }

    /**
     * 排下一轮演示。
     *
     * 从 [demoConfirmSent] 里抽出来的，因为"发完这条还有一件事要做"（[demoExchangeStep]、[demoExchangeConfirm]）
     * 也要能走到同一条尾巴上 —— 抄一遍就会有两份间隔逻辑，
     * 迟早出现"一条路径 4 秒、另一条 40 秒"这种没人解释得清的现象。
     */
    private fun scheduleNextDemoRound() {
        if (!demoActive) return
        val cfg = config
        val curPkg = targetRoot()?.packageName?.toString()
        if (cfg != null && !cfg.drillMode) {
            if (curPkg != null && ChatRiskGuard.exhausted(this, curPkg)) {
                val label = ChatRiskGuard.labelOf(curPkg)
                val msg = "$label 今天全自动演示已达上限 ${ChatRiskGuard.used(this, curPkg)}/${ChatRiskGuard.limitOf(curPkg)} 条" +
                    "（${ChatRiskGuard.resetHint()}刷新）"
                stopOrRotateChatQuota(curPkg, msg)
                return
            }
            val nowWall = System.currentTimeMillis()
            val st = PacerGuard(this, cfg).status(nowWall)
            if (st.usedThisHour >= st.hourlyCap) {
                stopDemo("演示停下：本小时已达上限 ${st.hourlyCap} 条（防风控限流，下小时再跑；手动点「生成下一条 / 换一句」仍可继续）")
                return
            }
            if (st.coolingUntil > nowWall) {
                val waitMs = (st.coolingUntil - nowWall).coerceAtLeast(DEMO_GAP_MIN_MS)
                val waitMin = ((waitMs + 59_999L) / 60_000L).coerceAtLeast(1L)
                logAuto("防风控长冷却：连发已达 ${st.burstLimit} 条，休息约 $waitMin 分钟后继续")
                demoNextRoundAt = SystemClock.elapsedRealtime() + waitMs
                val rest = Runnable {
                    demoRestTask = null
                    demoNextRoundAt = 0L
                    batchStep()
                }
                demoRestTask = rest
                mainHandler.postDelayed(rest, waitMs)
                return
            }
        }
        // 跨会话的防风控随机间隔：35~90 秒起步（[demoGapMs]），含 15% 长尾发呆停顿。
        val gap = demoGapMs()
        if (cfg?.drillMode != true) {
            logAuto(
                "下一条约 ${(gap / 1000).coerceAtLeast(1)} 秒后" +
                    "（防风控随机 ${DEMO_GAP_MIN_MS / 1000}~${DEMO_GAP_MAX_MS / 1000} 秒起）",
            )
            demoNextRoundAt = SystemClock.elapsedRealtime() + gap
        }
        val rest = Runnable {
            demoRestTask = null
            demoNextRoundAt = 0L
            batchStep()
        }
        demoRestTask = rest
        mainHandler.postDelayed(rest, gap)
    }

    /**
     * 发完一条之后，替用户把"换微信"这一步走完。
     *
     * 返回 true = 这一拍已经有动作，调用方别再排下一轮（[scheduleNextDemoRound] 由它自己排）。
     *
     * ## 顺序为什么是"先同意、后发起"
     *
     * 对方已经把请求发过来了，再点「换微信」等于重复申请（平台会拒、也可能算骚扰）。
     * 所以只要屏幕上有对方的请求卡片，就只走「同意」那条路。
     *
     * ## 两道过不去的坎，都选择"什么都不做"
     *
     * 1. **认不出就停手**：`exchangeConfirmHint`（「确定与对方交换微信吗？」）对不上，
     *    说明这不是我们认识的那个弹窗 —— 那一下「确认」按下去可能是改简历、投递、付款。
     * 2. **同一个会话只动一次**：按昵称记账。点两下的后果是发两份交换请求，
     *    而平台侧**没有撤销入口**。
     *
     * ## 只在演示里
     *
     * 这两个动作都比"发一句话"重 —— 发错一句还能解释，微信号给出去了就收不回来。
     * 所以它们挂在 [demoActive] 下，和 `Feature.DEMO` 是同一道闸：
     * 插件页把「全自动演示」关掉，这两项即使开着也不会动。
     */
    private fun demoExchangeStep(): Boolean {
        if (!demoActive) return false
        val cfg = config ?: return false
        val root = targetRoot() ?: return false
        val pkg = root.packageName?.toString() ?: return false
        val profile = Profiles.forPackage(pkg) ?: return false
        // **平台作用域**：这两项只对 BOSS 直聘成立。
        // 用户的要求是"开了限制才可以用；不开、或者不在这个平台上，
        // 哪怕把 BOSS 的包名填进「目标应用」也不生效"。
        //
        // 为什么按包名硬拦、而不是"看 profile 里有没有 exchange 字段"：
        // 别的平台上同样有「同意」这种字（隐私弹窗、授权页、群邀请），
        // 一旦认错就是替用户在别处点了同意 —— 这类误点没有撤销入口。
        if (!Feature.EXCHANGE_ASK.appliesTo(pkg)) return false
        val acceptOn = cfg.featureOn(Feature.EXCHANGE_ACCEPT, pkg)
        val askOn = cfg.featureOn(Feature.EXCHANGE_ASK, pkg)
        if (!acceptOn && !askOn) return false
        // 列表页上也有「同意」这种字（有的平台弹隐私同意），没输入框就不是会话页。
        if (!NodeQuery.hasComposer(root, profile)) return false

        val peer = NodeQuery.peerName(root, profile)
        if (peer.isNotEmpty() && exchangeDonePeer == peer) return false

        if (acceptOn) {
            val node = NodeQuery.exchangeAcceptNode(root, profile)
            if (node != null) {
                if (!tapNode(node, "交换请求卡片上的「同意」")) return false
                exchangeDonePeer = peer
                logAuto("演示：对方发来交换微信 —— 已点「同意」。微信号两边都看得见了")
                mainHandler.postDelayed({ if (demoActive) scheduleNextDemoRound() }, 1_500L)
                return true
            }
        }

        if (!askOn) return false
        val ask = NodeQuery.exchangeAskNode(root, profile) ?: return false
        // 卡片在、只是「同意」没认出来：这次的形态和 dump 不一样，既不同意也不发起。
        if (NodeQuery.exchangeRequestShown(root, profile)) {
            logAuto(
                "演示：这一屏有对方的交换请求，但没认出「同意」按钮 —— 不发起新的交换。" +
                    "把这一屏「抓取界面」存一份，我按它补选择器"
            )
            return false
        }
        if (!tapNode(ask, "顶部的「换微信」")) return false
        exchangeDonePeer = peer
        logAuto("演示：点了顶部「换微信」，等弹窗出来再点「确认」")
        mainHandler.postDelayed({ demoExchangeConfirm() }, 1_200L)
        return true
    }

    /**
     * 弹窗里按「确认」。**只有标题对得上才按。**
     *
     * 点不到（弹窗没出来 / 标题不一样）时做两件事：写清是哪一种，然后**把弹窗收掉** ——
     * 我们点出来的模态框留在这儿的话，后面每一步都在它下面空转，用户看到的是"演示卡死"。
     */
    private fun demoExchangeConfirm() {
        if (!demoActive) return
        val root = targetRoot()
        val pkg = root?.packageName?.toString()
        // 同一道平台闸门：这一拍是 1.2 秒后跑的，中间用户可能已经切到别的应用。
        // 那时前台可能也有个「确认」弹窗（授权、登录），标题对不上会走"收掉弹窗"
        // 那条路 —— 收拾别人的弹窗比不动它危险，所以这里先按作用域拦。
        val profile = if (pkg != null && Feature.EXCHANGE_ASK.appliesTo(pkg)) {
            Profiles.forPackage(pkg)
        } else null
        if (root != null && profile != null) {
            val node = NodeQuery.exchangeConfirmNode(root, profile)
            if (node != null) {
                val ok = tapNode(node, "弹窗里的「确认」")
                logAuto(
                    if (ok) "演示：弹窗里点了「确认」—— 交换请求已发出，等对方同意"
                    else "演示：弹窗里的「确认」点了但没派发出去（手势权限？）—— 这一条先跳过"
                )
                mainHandler.postDelayed({ if (demoActive) scheduleNextDemoRound() }, 1_500L)
                return
            }
            // 走到了这里：要么弹窗没出来，要么出来的是别的弹窗（标题对不上）。
            logAuto(
                "演示：点了「换微信」，但没等到「确定与对方交换微信吗」那个弹窗 —— " +
                    "不按「确认」（怕按到别处），这一段跳过"
            )
            NodeQuery.exchangeCancelNode(root)?.let {
                if (tapNode(it, "弹窗里的「取消」")) logAuto("演示：把这个弹窗关掉了，接着走")
            }
        } else {
            logAuto("演示：点完「换微信」后目标界面不在了 —— 这一段跳过")
        }
        mainHandler.postDelayed({ if (demoActive) scheduleNextDemoRound() }, 1_200L)
    }

    // ---- BOSS「搜索并打招呼」：演示里的另一条主循环 ----
    //
    // 流程：设置里预置关键词 → 点演示 → 在 BOSS 里搜第一个词 → 结果列表逐个点开岗位 →
    // 详情页底部 #btn_chat：
    //   · 含「立即」→ 点它（平台自动发招呼/打开会话），记一笔「已打招呼」；
    //   · 含「继续」→ 已经沟通过，跳过，返回列表；
    //   · 别的文案 → 不认识，返回列表。
    // 列表连续翻 4 屏没有新岗位就换下一个关键词；全部词搜完 / 打够 demoLimit 个岗位就停。
    //
    // 和上层 JobPilot 的 BossRunner 同一套判据与节奏（每两个岗位 60~150 秒、翻 4 屏换词、
    // 按「职位名+公司名」落盘去重），只是把「搜索」这一段补上了。
    //
    // **只在演示里跑**：点「立即沟通」就是替你向招聘方发招呼，和 Feature.DEMO /
    // Feature.BOSS_SEARCH 是同一道闸（两个都出厂关、都过首页二次确认）。

    /** 这个平台这次要不要走「搜索并打招呼」：插件勾了 + 平台在作用域内 + 关键词非空。 */
    private fun bossSearchPlannedFor(cfg: AppConfig, pkg: String): Boolean =
        cfg.featureOn(Feature.BOSS_SEARCH, pkg) && cfg.bossSearchKeywords.isNotEmpty()

    /** 至少有一个目标平台会走搜索模式（启动日志用）。 */
    private fun bossSearchPlanned(cfg: AppConfig): Boolean =
        cfg.targetPackages.filter { it.isNotBlank() }.any { bossSearchPlannedFor(cfg, it) }

    /** 清空一场演示的搜索状态（开始新一场 / 停止时都调）。**不碰落盘的去重账本。** */
    private fun bossSearchReset() {
        bossSearchIdx = 0
        bossSearchActiveKeyword = ""
        bossSearchSubmittedKeyword = ""
        bossSearchSubmittedAt = 0L
        bossSearchPendingKey = ""
        bossSearchPendingTitle = ""
        bossSearchAwaitingGreet = false
        bossSearchGreeted = 0
        bossReplyGreetedTitles.clear()
        bossReplyPhase = BOSS_REPLY_PHASE_OFF
        bossReplyWaitStep = 0
        bossReplyDoneKeys.clear()
        bossReplyPeer = ""
        bossReplyLine = ""
        bossReplyTries = 0
        bossReplyCheckedGreeted = 0
        bossReplyAllTabTapped = false
        bossReplyScrolls = 0
        bossReplyLastScrollSig = ""
        bossReplyAtBottom = false
        bossReplyReclicked = false
        bossSearchSwipeStreak = 0
        bossSearchUnknownTries = 0
        bossSearchEntryTries = 0
        bossSearchBackTries = 0
        bossSearchNextGreetAt = 0L
        bossSearchBusyUntil = 0L
        bossSearchDetailTries = 0
        bossSearchSkipKeys.clear()
        bossResumeChecked = 0
        bossResumePending = false
        bossResumeWindowUntil = 0L
        bossResumeToldCount = 0
    }

    private fun bossSearchStore(): BossSearchStore =
        bossSearchStoreRef ?: BossSearchStore(this).also { bossSearchStoreRef = it }

    private fun bossDemoStore(): BossDemoStore =
        bossDemoStoreRef ?: BossDemoStore(this).also { bossDemoStoreRef = it }

    /**
     * 把本场 BOSS 进度落盘（只在已经打过招呼之后写）。
     *
     * 写的是「这一场打到哪」：`bossSearchGreeted` / `bossReplyCheckedGreeted` /
     * `bossReplyGreetedTitles` / `bossReplyDoneKeys` / 当前查回复阶段。停在哪都存，
     * 用户重开演示时 [bossResumeFromStore] 才能接着跑，而不是从第 1 个岗位重来。
     */
    private fun bossPersistProgress() {
        if (bossSearchGreeted <= 0) return
        runCatching {
            bossDemoStore().save(
                greeted = bossSearchGreeted,
                checked = bossReplyCheckedGreeted + bossResumeChecked,
                phase = bossReplyPhase,
                titles = bossReplyGreetedTitles.toList(),
                doneKeys = bossReplyDoneKeys.toList(),
                session = demoSessionId,
            )
        }
    }

    /**
     * 重开演示时把上一场的进度接回来；返回一行给日志的说明（没接上 = 空串）。
     *
     * 两种情形：
     *  1. 上一场是**打到一半卡住/手动停的** → 优先回消息页，把打过招呼、还没
     *     查过回复的会话查一遍（用户 2026-12-22 的原话：「不能继续回复已经打过
     *     招呼的消息」）；查完如果没到本场上限，再接着往下打，已打数不清零。
     *  2. 上一场**已经收工**（打满上限且查过回复）→ 不再去消息页转一圈，直接重新
     *     从搜索结果页开始（这是上一场真打完的，不算「卡住」）。
     *
     * 不恢复关键词下标/卡片位置 —— 那些依赖屏幕当前停在哪，重开时页面可能早变了。
     */
    private fun bossResumeFromStore(cfg: AppConfig): String {
        if (!bossSearchPlanned(cfg)) return ""
        val p = bossDemoStore().load() ?: return ""
        if (p.greeted <= 0) return ""
        bossSearchGreeted = p.greeted
        bossReplyGreetedTitles.addAll(p.titles.take(BossDemoStore.MAX_TITLES))
        val left = (p.greeted - p.checked).coerceAtLeast(0)
        bossReplyCheckedGreeted = p.checked
        bossResumeChecked = 0
        // 查回复的跑法一律从干净状态开始（doneKeys 也清 —— 账本里留下的该是
        // 「打完招呼、还没回查」这一批，上次查回复查完才落盘的 doneKeys 不该阻止这次再查）
        bossReplyDoneKeys.clear()
        bossReplyTries = 0
        bossReplyWaitStep = 0
        bossReplyPeer = ""
        bossReplyLine = ""
        bossReplyAllTabTapped = false
        bossReplyScrolls = 0
        bossReplyLastScrollSig = ""
        bossReplyAtBottom = false
        bossReplyReclicked = false
        // 已经打过招呼的间隔：重开演示不用等 60~150 秒的第一拍
        bossSearchNextGreetAt = 0L
        bossSearchBusyUntil = 0L
        val fullAndChecked = p.greeted >= demoLimit && p.checked >= p.greeted
        if (fullAndChecked) {
            // 上一场已经打满并查完：不让收工判断再进消息页，直接重新从搜索结果页开始
            bossReplyPhase = BOSS_REPLY_PHASE_OFF
            bossResumePending = false
            bossPersistProgress()
            return "演示：BOSS 接续上一场 —— 上一场已打满 $bossSearchGreeted 个且查过回复，这次重新从搜索结果页开始"
        }
        bossReplyPhase = if (left > 0) BOSS_REPLY_PHASE_LEAVE_SEARCH else BOSS_REPLY_PHASE_OFF
        bossResumePending = left > 0
        bossResumeWindowUntil = SystemClock.elapsedRealtime() + BOSS_RESUME_WAIT_MS
        bossPersistProgress()
        return "演示：BOSS 接续上一场 —— 已打过招呼 $bossSearchGreeted 个，" +
            "还有 $left 个没回查回复；先回消息页把已经打过招呼的消息看一遍" +
            "（再接着打，到本场上限 $demoLimit 个为止，不会从头重来）"
    }

    /**
     * 今天 BOSS 还有「打过招呼但没回查过回复」的账（[BossDemoStore] 里 greeted > checked）。
     * 用于放行「今天已打满 50 个但还没回查」时重开演示（只回查、不再点招呼）。
     */
    private fun bossPendingResume(cfg: AppConfig): Boolean {
        if (!bossSearchPlanned(cfg)) return false
        return bossDemoStore().leftToday() > 0
    }

    /** 排下一拍：登记到 demoRestTask（「停止」撤得掉，心跳知道这是计划内的等待）。 */
    private fun scheduleBossSearch(delayMs: Long) {
        if (!demoActive) return
        val d = delayMs.coerceAtLeast(1L)
        bossSearchBusyUntil = SystemClock.elapsedRealtime() + d
        demoRestTask?.let { mainHandler.removeCallbacks(it) }
        val rest = Runnable {
            demoRestTask = null
            batchStep()
        }
        demoRestTask = rest
        mainHandler.postDelayed(rest, d)
    }

    /** 记下当前岗位「已打过招呼」（落盘）：之后再遇到同一岗位不会再点「立即沟通」。 */
    private fun bossSearchMarkDone() {
        val key = bossSearchPendingKey
        if (key.isNotEmpty()) bossSearchStore().markDone(key)
        bossSearchPendingKey = ""
    }

    /**
     * 打完招呼后这一拍要不要回消息页查回复。
     *
     * 每满 [BOSS_SEARCH_REPLY_EVERY] 个查一次；**达到本场上限时也查一次**
     * （收工前最后看一遍已经打过招呼的 JD）。只认 `% every == 0` 的话，
     * demoLimit 小于 30（例如 15）永远凑不满 30 —— 表现就是一直不回去看消息、
     * 到上限直接停（2026-12-16 用户反馈）。
     */
    private fun bossReplyCheckDue(greeted: Int, limit: Int): Boolean =
        greeted > 0 && (greeted % BOSS_SEARCH_REPLY_EVERY == 0 || greeted >= limit)

    /** 距下一次回消息页查回复还差几个招呼（上限先到就按上限算，0 = 马上查 / 正在查）。 */
    private fun bossReplyCheckLeft(greeted: Int, limit: Int): Int {
        if (bossReplyCheckDue(greeted, limit)) return 0
        val every = BOSS_SEARCH_REPLY_EVERY
        val next = minOf((greeted / every + 1) * every, limit)
        return (next - greeted).coerceAtLeast(0)
    }

    /** 本场已确认回查过的招呼数（收工前判断「还有没有没查过的新招呼」用，和 `bossReplyCheckedGreeted` 同单位）。 */
    private fun bossReplyCheckedCount(): Int = maxOf(bossReplyCheckedGreeted, bossResumeChecked)

    /**
     * 当前是不是在等**用户手动**把 BOSS 切到「消息」页（续跑接续时用）。
     *
     * 场景：上次演示在搜索页卡住/被手动停掉，用户把 App 留在了搜索页或别的页面。
     * 重开演示时我们不清 BOSS 已打数，直接进查回复阶段；但如果用户此刻不在消息页
     * 附近（比如停在别的 App），`bossSearchReplyNavStep` 找消息 tab / 返回键可能点不动。
     * 这里给一个短窗口：窗口内等用户自己切到消息页，切到了就照常查；
     * 窗口过了还不在 → 停掉并说清楚（不硬点、不假装查完了）。
     */
    private fun bossResumeWaitForMessages(profile: PlatformProfile): Boolean {
        if (bossReplyPhase != BOSS_REPLY_PHASE_LEAVE_SEARCH) return false
        if (!bossResumePending) return false
        val root = targetRoot() ?: return false
        if (NodeQuery.messageListPage(root, profile)) {
            bossResumePending = false
            return false
        }
        // 还在窗口内：排一拍再看（等一下用户手动切页）
        if (SystemClock.elapsedRealtime() < bossResumeWindowUntil) {
            scheduleBossSearch(1_500L)
            return true
        }
        bossResumePending = false
        return false
    }

    /**
     * 运行日志里的搜索进度：已打招呼几个、还差几个回消息页查一次回复。
     *
     * 首页只显示最近 4 条，光在「已打满 30 个」那一刻喊一声，用户看不到当前进度、
     * 也不知道聊到哪一步才会回去看消息 —— 所以每次等待/点卡片/进会话都把这段带上。
     */
    private fun bossSearchProgressNote(): String {
        val every = BOSS_SEARCH_REPLY_EVERY
        val left = bossReplyCheckLeft(bossSearchGreeted, demoLimit)
        val tail = if (left <= 0) {
            "马上回消息页查回复"
        } else {
            "还差 $left 个回消息页查回复（每满 $every 个或打完本场上限时查一次）"
        }
        return "已打招呼 $bossSearchGreeted/$demoLimit 个（$tail）"
    }

    private fun bossSearchAdvanceKeyword() {
        bossSearchIdx++
        bossSearchActiveKeyword = ""
        bossSearchSubmittedKeyword = ""
        bossSearchSubmittedAt = 0L
        bossSearchPendingKey = ""
        bossSearchPendingTitle = ""
        bossSearchAwaitingGreet = false
        bossSearchSwipeStreak = 0
        bossSearchUnknownTries = 0
        bossSearchEntryTries = 0
        bossSearchDetailTries = 0
        bossSearchSkipKeys.clear()
        scheduleBossSearch(1_500L)
    }

    /**
     * 点详情页 / 会话页左上角自己的返回键回去（**不用系统全局返回**）。
     *
     * 为什么不用系统全局返回：它是全局动作，用户中途切到别的 App 时会把别人
     * 正在看的页面按掉（项目里踩过）。点 BOSS 自己的 `#iv_back` 只动这个包里的
     * 界面，而且找不到按钮时能停下来告诉你补选择器。
     */
    private fun bossSearchGoBack(root: AccessibilityNodeInfo, profile: PlatformProfile, why: String) {
        bossSearchBackTries++
        if (bossSearchBackTries > BOSS_SEARCH_BACK_MAX) {
            stopDemo(
                "演示停下：连续点返回 $bossSearchBackTries 次也没回到 BOSS 搜索结果列表 —— " +
                    "先手动切到结果列表再点开始演示"
            )
            return
        }
        val back = NodeQuery.jobBackNode(root, profile)
        if (back == null) {
            stopDemo(
                "演示停下：找不到返回按钮（$why）—— " +
                    "把这一屏「抓取界面」存一份，按它补 profiles.json 里 BOSS 的 jobBack"
            )
            return
        }
        if (!tapNode(back, "返回按钮")) {
            stopDemo("演示停下：返回按钮点不动（检查无障碍手势权限）")
            return
        }
        logAuto("演示：BOSS 搜索 —— $why")
        scheduleBossSearch(1_800L)
    }

    /**
     * 收工前（到上限 / 关键词全搜完）如果还有打过招呼但没查过回复的岗位，
     * 先进查回复阶段去消息页看一遍 —— 不能因为没凑满 30 个就直接停。
     *
     * 返回 true = 已排进查回复（这一拍不要 stopDemo）。
     */
    private fun bossSearchCheckBeforeStop(why: String): Boolean {
        // 本场已确认回查过的招呼 = 本轮查回复结束时记下的 + 中途卡住重开时接续查过的。
        // 用 max 而不是相加：重开时 bossReplyCheckedGreeted 已从账本恢复成 p.checked，
        // 两边是同一份账，相加会翻倍、把「还没查」误判成「查过了」。
        if (bossSearchGreeted <= 0 || bossSearchGreeted <= maxOf(bossReplyCheckedGreeted, bossResumeChecked)) {
            return false
        }
        bossReplyPhase = BOSS_REPLY_PHASE_LEAVE_SEARCH
        bossReplyTries = 0
        bossReplyDoneKeys.clear()
        bossReplyAllTabTapped = false
        bossReplyScrolls = 0
        bossReplyLastScrollSig = ""
        bossReplyAtBottom = false
        bossReplyReclicked = false
        bossPersistProgress()
        logAuto(
            "演示：BOSS 搜索 —— $why，收工前先回消息页查一遍已打过招呼的消息" +
                "（共 $bossSearchGreeted 个）"
        )
        scheduleBossSearch(1_200L)
        return true
    }

    /** 一个 tick 只做一件事然后排下一拍（不写 while —— 界面切换要等，且随时能停）。 */
    private fun bossSearchStep(root: AccessibilityNodeInfo, profile: PlatformProfile, cfg: AppConfig) {
        // 只在演示里跑：点「立即沟通」是替你对外发招呼，和 FEATURE.DEMO 同一道闸。
        // batchStep 那边已经判过 demoActive，这里再钉一次 —— 少一道就是「演示停了它还在点」。
        if (!demoActive) return
        // 上一个动作还在等界面反应：任何别的路径叫进来都不许重复点同一张卡片
        if (SystemClock.elapsedRealtime() < bossSearchBusyUntil) return

        // 0) 查回复流程（每 30 个招呼触发一次）：排在 demoLimit 停止之前 ——
        //    第 30 个刚好是上限时，也要先把消息页的回复查完再收工。
        if (bossReplyPhase != BOSS_REPLY_PHASE_OFF) {
            // 接续重开时可能在别的页面：先等用户切到「消息」页（窗口内不硬点返回键）
            if (bossResumeWaitForMessages(profile)) return
            bossSearchReplyStep(root, profile, cfg)
            return
        }

        // 每日硬上限（BOSS 50 个，不受 demoLimit 设置影响）：今天打满后不再点下一个岗位；
        // 先查回复，能自动切到另一个已填包名的平台（58）就切，切不了就停。
        val quotaHit = GreetQuota.exhausted(this, profile.pkg)
        if (bossSearchGreeted >= demoLimit || quotaHit) {
            val why = if (quotaHit) {
                "BOSS 今天已打招呼 ${GreetQuota.used(this, profile.pkg)}/${GreetQuota.DAILY_LIMIT} 个"
            } else {
                "已到本场上限 $demoLimit 个"
            }
            // 收工前把还没查过回复的招呼先查一遍（正常在点最后一个时已进查回复阶段，
            // 这里兜住计数被别的路径改动/上一轮查完又打过招呼的情况）。
            if (bossSearchCheckBeforeStop(why)) return
            // 打到上限 + 都查过了，才是「本场收工」：清掉续跑账本，下一场重新计。
            // 走到这里说明确实没活可干了，不清的话下次重开演示会以为还有招呼要回查。
            bossDemoStore().clear()
            if (switchToQuotaPeer(profile.pkg, why)) return
            stopDemo("演示结束：BOSS 搜索$why（本场已打招呼 $bossSearchGreeted 个）")
            return
        }
        val keywords = cfg.bossSearchKeywords
        if (bossSearchIdx >= keywords.size) {
            // 关键词全搜完 ≠ 直接停：没凑满 30 个也要先回消息页看一遍已经打过招呼的消息，
            // 否则上限 > 招呼数时永远不回消息页。
            val why = "${keywords.size} 个关键词都处理完了（本场已打招呼 $bossSearchGreeted 个）"
            if (bossSearchCheckBeforeStop(why)) return
            bossDemoStore().clear()
            if (switchToQuotaPeer(profile.pkg, why)) return
            stopDemo("演示结束：BOSS 搜索的 $why，上限 $demoLimit")
            return
        }
        val keyword = keywords[bossSearchIdx]

        // 1) 职位详情页：底部有 #btn_chat（或按文案兜底认出「立即沟通/继续沟通」）
        val chatBtn = NodeQuery.jobChatButton(root, profile)
        if (chatBtn != null) {
            bossSearchDetailTries = 0
            bossSearchOnDetail(root, profile, chatBtn)
            return
        }
        // 1b) 详情页已打开（JD 正文可见）但按钮还没加载/改了 id：
        //     必须排在结果列表之前 —— 详情页的 `#rv_list` 是 JD 滚动容器，
        //     当成结果列表会把 JD 一屏屏刷过去再换关键词（看着像"JD 没写关键词就划走"）。
        if (NodeQuery.jobDetailPage(root, profile)) {
            bossSearchOnDetailWait(root, profile)
            return
        }

        // 2) 会话页：刚点完「立即沟通」进来了，或者用户本来停在某个聊天里
        if (NodeQuery.hasComposer(root, profile)) {
            if (bossSearchAwaitingGreet || bossSearchPendingKey.isNotEmpty()) {
                val title = bossSearchPendingTitle.ifEmpty { "这个岗位" }
                bossSearchAwaitingGreet = false
                bossSearchMarkDone()
                logAuto(
                    "演示：BOSS 搜索 —— 已进入「$title」的会话页（平台招呼已发出），不等回复直接返回｜ " +
                        bossSearchProgressNote()
                )
            }
            bossSearchGoBack(root, profile, "离开会话页回结果列表")
            return
        }

        // 3) 搜索输入页 / 联想页：顶栏有可编辑搜索框（BOSS #et_search），且这一屏没有岗位卡片。
        //    **必须排在结果列表之前**：2026-12-15 真机 dump 的联想页下面就是 #recyclerView_list，
        //    先认列表会把它当结果页，卡片又是空的 → 表现是一直上滑但从不点岗位。
        val input = NodeQuery.searchInputNode(root, profile)
        val list = NodeQuery.jobList(root, profile)
        val cards = if (list != null) NodeQuery.jobCards(root, profile) else emptyList()
        if (input != null && cards.isEmpty()) {
            bossSearchEntryTries = 0
            bossSearchOnInput(root, profile, input, keyword)
            return
        }

        // 4) 搜索结果页 / 职位页：有列表容器（或至少能看到职位卡片）
        if (list != null || cards.isNotEmpty()) {
            bossSearchOnResults(root, profile, keyword, cards)
            return
        }

        // 5) 其它页面：先找搜索入口；在消息列表页就先点底部「职位」tab 回去
        val entry = NodeQuery.searchEntryNode(root, profile)
        if (entry != null) {
            bossSearchUnknownTries = 0
            bossSearchEntryTries++
            if (bossSearchEntryTries > BOSS_SEARCH_ENTRY_MAX) {
                stopDemo(
                    "演示停下：点了 $bossSearchEntryTries 次搜索入口也没打开搜索输入页 —— " +
                        "把这一屏「抓取界面」存一份，按它补 searchEntry / searchInput"
                )
                return
            }
            logAuto("演示：BOSS 搜索 —— 点开当前页的搜索入口，准备搜「$keyword」")
            if (!tapNode(entry, "BOSS 搜索入口")) {
                stopDemo("演示停下：搜索入口点不动（检查无障碍手势权限）")
                return
            }
            scheduleBossSearch(1_800L)
            return
        }
        // 只在消息列表页点「职位」tab：这个 tab 在主界面一直在，别的页面反复点它会死循环。
        // 必须用 messageListPage（tab + 会话行）：BOSS 的 messageList 是聊天页的
        // #mRecycleView，消息列表页的列表叫 #recyclerView —— firstMatch(messageList)
        // 在消息页上恒不命中，会一直走到「认不出当前 BOSS 页面」。
        if (NodeQuery.messageListPage(root, profile)) {
            val tab = NodeQuery.searchTabNode(root, profile)
            if (tab != null) {
                bossSearchUnknownTries = 0
                bossSearchEntryTries++
                if (bossSearchEntryTries > BOSS_SEARCH_ENTRY_MAX) {
                    stopDemo(
                        "演示停下：点了 $bossSearchEntryTries 次「职位」tab 也没找到 BOSS 搜索入口 —— " +
                            "先手动切到 BOSS 的「职位」页再点开始演示"
                    )
                    return
                }
                logAuto("演示：BOSS 搜索 —— 先切到 BOSS「职位」页")
                if (!tapNode(tab, "底部「职位」tab")) {
                    stopDemo("演示停下：「职位」tab 点不动（检查无障碍手势权限）")
                    return
                }
                scheduleBossSearch(2_000L)
                return
            }
        }

        bossSearchUnknownTries++
        if (bossSearchUnknownTries <= BOSS_SEARCH_UNKNOWN_MAX) {
            // 页面切换 / 加载中：等一会儿再看，不刷屏
            scheduleBossSearch(1_500L)
            return
        }
        stopDemo(
            "演示停下：认不出当前 BOSS 页面（不是搜索输入页/结果列表/职位详情/会话页）—— " +
                "先手动切到 BOSS 的「职位」页再点开始演示"
        )
    }

    /** 详情页 JD 已出来但底部按钮还没认出来：等它加载几拍，仍没有就跳过并返回（不滑 JD）。 */
    private fun bossSearchOnDetailWait(root: AccessibilityNodeInfo, profile: PlatformProfile) {
        bossSearchDetailTries++
        if (bossSearchDetailTries <= BOSS_SEARCH_DETAIL_WAIT_MAX) {
            scheduleBossSearch(1_200L)
            return
        }
        val title = bossSearchPendingTitle.ifEmpty { "这个岗位" }
        if (bossSearchPendingKey.isNotEmpty()) bossSearchSkipKeys.add(bossSearchPendingKey)
        logAuto(
            "演示：BOSS 搜索 —— 「$title」详情页等了 $BOSS_SEARCH_DETAIL_WAIT_MAX 拍也没认出" +
                "「立即沟通/继续沟通」按钮，跳过这个岗位（只在本次跳过，不写进永久账本）；" +
                "若经常出现请抓一份该详情页 dump 补 jobChatButton"
        )
        bossSearchPendingKey = ""
        bossSearchPendingTitle = ""
        bossSearchAwaitingGreet = false
        bossSearchDetailTries = 0
        bossSearchGoBack(root, profile, "详情页按钮认不出，回结果列表")
    }

    /** 搜索结果页：先确认搜的是当前关键词，再逐个点开没打过招呼的岗位。 */
    private fun bossSearchOnResults(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        keyword: String,
        cards: List<NodeQuery.JobCard>,
    ) {
        if (bossSearchActiveKeyword != keyword) {
            val shown = NodeQuery.searchHint(root, profile)
            val elapsedSubmit = SystemClock.elapsedRealtime() - bossSearchSubmittedAt
            val justSubmitted = bossSearchSubmittedKeyword == keyword &&
                elapsedSubmit < BOSS_SEARCH_SUBMIT_WAIT_MS
            // 放宽关键词核对：只要求结果页确实是这个词（提示可含附加信息），
            // **不再卡 `shown == keyword` 整句相等**。新版搜索栏没有 #tv_search_hint 时
            // searchHint 会退回读 #et_search；仍读不到就按"刚提交且结果页已有岗位"处理。
            val shownNorm = shown.replace('\u00A0', ' ').trim()
            val keywordNorm = keyword.trim()
            val hintMatches = shownNorm.isNotEmpty() && (
                shownNorm.equals(keywordNorm, ignoreCase = true) ||
                    shownNorm.contains(keywordNorm, ignoreCase = true) ||
                    keywordNorm.contains(shownNorm, ignoreCase = true)
                )
            val acceptedWithoutHint = shownNorm.isEmpty() && justSubmitted &&
                elapsedSubmit >= 1_200L && cards.isNotEmpty()
            if (hintMatches || acceptedWithoutHint) {
                // 结果页已经显示的就是这个词（可能刚提交，也可能是用户自己搜好的）
                bossSearchActiveKeyword = keyword
                bossSearchSubmittedKeyword = ""
                bossSearchSwipeStreak = 0
                bossSearchBackTries = 0
                bossSearchEntryTries = 0
                bossSearchDetailTries = 0
                logAuto(
                    "演示：BOSS 搜索 —— 结果页已经是对「$keyword」的搜索" +
                        (if (hintMatches) "" else "（读不到顶部关键词，按刚提交处理）") +
                        "，开始逐个看岗位（不按 JD / 标题是否含关键词筛岗位）｜ " +
                        bossSearchProgressNote()
                )
                scheduleBossSearch(1_000L)
                return
            }
            if (justSubmitted) {
                // 刚提交、结果可能还没刷新：等它一下，别马上又点搜索框
                scheduleBossSearch(1_200L)
                return
            }
            val entry = NodeQuery.searchEntryNode(root, profile)
            if (entry == null) {
                stopDemo(
                    "演示停下：结果页上找不到搜索框 —— 把这一屏「抓取界面」存一份，" +
                        "按它补 profiles.json 里 BOSS 的 searchEntry"
                )
                return
            }
            bossSearchEntryTries++
            if (bossSearchEntryTries > BOSS_SEARCH_ENTRY_MAX) {
                stopDemo(
                    "演示停下：点了 $bossSearchEntryTries 次结果页搜索框也没搜成「$keyword」—— " +
                        "把搜索输入页「抓取界面」存一份，按它补 searchInput / searchSubmit"
                )
                return
            }
            logAuto("演示：BOSS 搜索 —— 点当前页的搜索入口（职位页右上角放大镜 / 结果页搜索条），准备搜「$keyword」")
            if (!tapNode(entry, "BOSS 搜索入口")) {
                stopDemo("演示停下：结果页搜索框点不动（检查无障碍手势权限）")
                return
            }
            scheduleBossSearch(1_800L)
            return
        }

        // 当前关键词的结果页
        bossSearchBackTries = 0
        bossSearchUnknownTries = 0
        val store = bossSearchStore()
        var skipped = 0
        for (card in cards) {
            val key = BossSearchStore.keyOf(card.title, card.company)
            if (store.isDone(key) || key in bossSearchSkipKeys) {
                skipped++
                continue
            }
            // 两个岗位之间隔 60~150 秒（上层 BossRunner 的节奏）：连续点「立即沟通」最像刷量
            val left = bossSearchNextGreetAt - SystemClock.elapsedRealtime()
            if (left > 0) {
                logAuto(
                    "演示：BOSS 搜索 —— 下一个岗位约 ${(left / 1000).coerceAtLeast(1)} 秒后" +
                        "（${BOSS_SEARCH_GAP_MIN_MS / 1000}~${BOSS_SEARCH_GAP_MAX_MS / 1000} 秒内随机）｜ " +
                        bossSearchProgressNote()
                )
                scheduleBossSearch(left)
                return
            }
            bossSearchPendingKey = key
            bossSearchPendingTitle = card.title
            bossSearchAwaitingGreet = false
            bossSearchDetailTries = 0
            bossSearchSwipeStreak = 0
            val label = card.title + if (card.company.isEmpty()) "" else "（${card.company}）"
            if (!tapNode(card.node, "岗位卡片「${card.title}」")) {
                stopDemo("演示停下：点不开岗位卡片「${card.title}」（检查无障碍手势权限）")
                return
            }
            logAuto("演示：BOSS 搜索 —— 点开「$label」｜ " + bossSearchProgressNote())
            scheduleBossSearch(2_200L)
            return
        }

        // 这一屏没有可点的新岗位 → 上滑翻页；连续 4 屏都没有 → 换下一个关键词
        if (skipped > 0) {
            logAuto("演示：BOSS 搜索 —— 这一屏有 $skipped 个岗位已打过招呼/本次跳过，继续翻页")
        }
        bossSearchSwipeStreak++
        if (bossSearchSwipeStreak > BOSS_SEARCH_SWIPE_MAX) {
            logAuto(
                "演示：BOSS 搜索 —— 「$keyword」翻到底了（连续 $BOSS_SEARCH_SWIPE_MAX 屏没有新岗位），" +
                    "换下一个关键词"
            )
            bossSearchAdvanceKeyword()
            return
        }
        val target = NodeQuery.jobList(root, profile) ?: root
        val ok = NodeQuery.scrollJobList(target) ||
            com.autoreply.app.platform.TextWriter.swipeUpIn(this, target)
        logAuto(
            "演示：BOSS 搜索 —— 这一屏没有新岗位，上滑第 $bossSearchSwipeStreak 屏" +
                (if (ok) "" else "（滑不动）") +
                "｜ ${bossSearchProgressNote()}"
        )
        scheduleBossSearch(2_200L)
    }

    /** 搜索输入页：写入关键词 → 提交（按钮「搜索」或键盘搜索键）。 */
    private fun bossSearchOnInput(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        input: AccessibilityNodeInfo,
        keyword: String,
    ) {
        val cur = input.text?.toString()?.trim().orEmpty()
        var justFilled = false
        if (cur != keyword) {
            if (!NodeQuery.fillSearchInput(root, profile, keyword)) {
                // 写不进去：常见是输入框还没拿到焦点 —— 先点一下，下一拍再写
                logAuto("演示：BOSS 搜索 —— 搜索框里写不进「$keyword」（当前读到「$cur」），先点一下输入框")
                if (!tapNode(input, "搜索输入框")) {
                    stopDemo("演示停下：搜索输入框写不进去也点不动（检查无障碍/输入法）")
                    return
                }
                scheduleBossSearch(1_200L)
                return
            }
            justFilled = true
            logAuto("演示：BOSS 搜索 —— 搜索框里已写入关键词「$keyword」")
        }
        // 已经提交过同一个词、结果还没刷出来：等，不要连点提交
        val justSubmitted = bossSearchSubmittedKeyword == keyword &&
            SystemClock.elapsedRealtime() - bossSearchSubmittedAt < BOSS_SEARCH_SUBMIT_WAIT_MS
        if (!justFilled && cur == keyword && justSubmitted) {
            scheduleBossSearch(1_200L)
            return
        }
        val submit = NodeQuery.searchSubmitNode(root, profile)
        if (submit != null) {
            if (!tapNode(submit, "「搜索」按钮")) {
                stopDemo("演示停下：「搜索」按钮点不动（检查无障碍手势权限）")
                return
            }
            logAuto("演示：BOSS 搜索 —— 点了「搜索」提交「$keyword」")
        } else {
            val ok = runCatching {
                input.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.id)
            }.getOrDefault(false)
            if (!ok) {
                stopDemo(
                    "演示停下：找不到「搜索」按钮，键盘搜索键也没派发出去 —— " +
                        "把搜索输入页「抓取界面」存一份，按它补 searchSubmit"
                )
                return
            }
            logAuto("演示：BOSS 搜索 —— 用键盘搜索键提交「$keyword」")
        }
        bossSearchSubmittedKeyword = keyword
        bossSearchSubmittedAt = SystemClock.elapsedRealtime()
        bossSearchSwipeStreak = 0
        bossSearchEntryTries = 0
        scheduleBossSearch(3_000L)
    }

    /** 详情页底部按钮：#btn_chat 的文案决定「点立即 / 跳过继续 / 不认识返回」。 */
    private fun bossSearchOnDetail(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        btn: AccessibilityNodeInfo,
    ) {
        val label = btn.text?.toString()?.trim().orEmpty()
        when {
            label.contains("继续") -> {
                if (bossSearchPendingKey.isNotEmpty()) {
                    val title = bossSearchPendingTitle.ifEmpty { "这个岗位" }
                    bossSearchMarkDone()
                    logAuto("演示：BOSS 搜索 —— 「$title」已经沟通过（按钮「$label」），跳过")
                } else {
                    logAuto("演示：BOSS 搜索 —— 详情页按钮「$label」，已经沟通过，返回结果列表")
                }
                bossSearchAwaitingGreet = false
                bossSearchGoBack(root, profile, "回结果列表")
            }
            label.contains("立即") -> {
                if (bossSearchAwaitingGreet) {
                    // 刚点完「立即沟通」：平台已经把招呼发出去了 —— 不等界面跳转、
                    // 更不等对方回复，看到还停在详情页就直接点返回回结果列表。
                    bossSearchAwaitingGreet = false
                    logAuto("演示：BOSS 搜索 —— 已点「立即沟通」，不等回复直接返回结果列表｜ " + bossSearchProgressNote())
                    bossSearchGoBack(root, profile, "打完招呼直接回结果列表")
                    return
                }
                if (!tapNode(btn, "「立即沟通」")) {
                    stopDemo("演示停下：「立即沟通」点不动（检查无障碍手势权限）")
                    return
                }
                val title = bossSearchPendingTitle.ifEmpty { "这个岗位" }
                if (bossSearchPendingTitle.isNotEmpty()) bossReplyGreetedTitles.add(bossSearchPendingTitle)
                bossSearchAwaitingGreet = true
                bossSearchGreeted++
                bossSearchMarkDone()
                // 每日 50 硬上限账本：点出去成功才记（跳过/按钮认不出不记），跨重启/跨场次累计。
                GreetQuota.record(this, profile.pkg)
                // 场次进度落盘：卡住后重开演示，要接着回查这些已经打过招呼的消息。
                bossPersistProgress()
                // 打过招呼 = 确实发出了一条：让心跳的 sent / idleSec 跟着动。
                // 不记的话后台检测页会把正在跑 BOSS 搜索演示的设备标成「卡住 · 本次已发 0」
                // （2026-12-16 实测 #03 OPPO：demo=true、idleSec 一路涨到 14 小时）。
                noteSentOk()
                val now = SystemClock.elapsedRealtime()
                bossSearchNextGreetAt = now + BOSS_SEARCH_GAP_MIN_MS +
                    kotlin.random.Random.nextLong(BOSS_SEARCH_GAP_MAX_MS - BOSS_SEARCH_GAP_MIN_MS + 1)
                val replyDue = bossReplyCheckDue(bossSearchGreeted, demoLimit)
                logAuto(
                    "演示：BOSS 搜索 —— 已点「立即沟通」：「$title」｜ " +
                        "已打招呼 $bossSearchGreeted/$demoLimit 个，" +
                        if (replyDue) {
                            if (bossSearchGreeted % BOSS_SEARCH_REPLY_EVERY == 0) {
                                "已满 $BOSS_SEARCH_REPLY_EVERY 个，马上回消息页查回复"
                            } else {
                                "已到本场上限 $demoLimit 个，收工前先回消息页查回复"
                            }
                        } else {
                            "还差 ${bossReplyCheckLeft(bossSearchGreeted, demoLimit)} 个" +
                                "回消息页查回复（每满 $BOSS_SEARCH_REPLY_EVERY 个或打完上限时查一次）"
                        }
                )
                // 每打满 30 个招呼、或打完本场上限（上限不足 30 时也能查）：先记下待查回复，
                // 下一拍先点返回退出搜索页，再去消息页看有没有 BOSS 回复。
                if (replyDue) {
                    bossReplyPhase = BOSS_REPLY_PHASE_LEAVE_SEARCH
                    bossReplyTries = 0
                    bossReplyDoneKeys.clear()
                    bossReplyAllTabTapped = false
                    bossReplyScrolls = 0
                    bossReplyLastScrollSig = ""
                    bossReplyAtBottom = false
                    bossReplyReclicked = false
                    // 进查回复的这一刻把阶段也落盘：卡在查回复中间时，重开能接着查
                    bossPersistProgress()
                    logAuto(
                        "演示：BOSS 搜索 —— 已打满 $bossSearchGreeted 个招呼，" +
                            "按节奏退出搜索页去消息页看有没有 BOSS 回复"
                    )
                }
                scheduleBossSearch(1_200L)
            }
            else -> {
                // 按钮文案不认识 ≠ 打过招呼：只在本次演示跳过，**不能写进永久去重账本**
                // （写进去以后这个岗位永远被跳过，表现就是"没几个招呼可以打"）。
                if (bossSearchPendingKey.isNotEmpty()) bossSearchSkipKeys.add(bossSearchPendingKey)
                logAuto(
                    "演示：BOSS 搜索 —— 详情页底部按钮文案不认识：「$label」，本次跳过并返回结果列表" +
                        "（不记入永久去重账本；抓一份详情页 dump 按它补 jobChatButton）"
                )
                bossSearchPendingKey = ""
                bossSearchPendingTitle = ""
                bossSearchAwaitingGreet = false
                bossSearchDetailTries = 0
                bossSearchGoBack(root, profile, "回结果列表")
            }
        }
    }

    // ---- BOSS「每 30 个招呼 → 退出搜索页 → 消息页查回复 → 发固定一句 → 换微信」 ----
    //
    // 用户需求（2026-12-15）：
    //   · 详情页点完「立即沟通」就发出平台招呼，**不等对方回复**，直接点返回结果页继续下一个；
    //   · 每打满 30 个招呼，退出搜索页 → 切底部「消息」tab → 看有没有 BOSS 回复；
    //   · 有回复的会话点开，发设置好的那一句话（固定回复库第一句），再点顶部「换微信」。
    //   · 2026-12-22 收口：只点**带红点**（对方已回复）且岗位对得上的会话，没回复的先搁置；
    //     点行改用真实手势 clickListRow（ACTION_CLICK 在 BOSS 列表行上不跳页）；消息列表
    //     一屏没找到就往下翻，翻到底/翻够上限才收工。
    //
    // 这几段挂在 bossSearchStep 最前面，共用 scheduleBossSearch 的冷却与 demoRestTask 登记
    //（「停止」一样撤得掉、心跳照样认得出这是计划内的等待）。

    /** 查回复流程的一个 tick：按阶段分发。 */
    private fun bossSearchReplyStep(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        cfg: AppConfig,
    ) {
        when (bossReplyPhase) {
            BOSS_REPLY_PHASE_LEAVE_SEARCH -> bossSearchReplyNavStep(root, profile)
            BOSS_REPLY_PHASE_LIST -> bossSearchReplyListStep(root, profile)
            BOSS_REPLY_PHASE_CHAT -> bossSearchReplyChatStep(root, profile, cfg)
            BOSS_REPLY_PHASE_BACK -> bossSearchReplyBackStep(root, profile)
        }
    }

    /** 阶段 1：退出搜索页（结果页/详情页/会话页先点返回）→ 切底部「消息」tab。 */
    private fun bossSearchReplyNavStep(root: AccessibilityNodeInfo, profile: PlatformProfile) {
        if (NodeQuery.messageListPage(root, profile)) {
            bossReplyPhase = BOSS_REPLY_PHASE_LIST
            bossReplyTries = 0
            bossResumePending = false
            bossPersistProgress()
            logAuto("演示：BOSS 回复检查 —— 已到消息页，看看有没有 BOSS 回复")
            scheduleBossSearch(1_200L)
            return
        }
        // 接续重开且用户此刻不在消息页：先喊一声，把窗口留给用户手动切过去。
        // 窗口内不硬点「消息」tab / 返回键（用户可能停在别的 App，或停在结果页被
        // 返回键弹进奇奇怪怪的页）；窗口一过才走下面的常规导航。
        if (bossResumePending) {
            if (bossResumeWaitForMessages(profile)) {
                if (bossResumeToldCount == 0) {
                    bossResumeToldCount++
                    logAuto(
                        "演示：BOSS 接续 —— 请先切到 BOSS 的「消息」页：" +
                            "$BOSS_RESUME_WAIT_MS/1000 秒内会自动接着查已经打过招呼的回复"
                    )
                }
                return
            }
        }
        val tab = NodeQuery.messageTabNode(root, profile)
        if (tab != null) {
            bossReplyTries++
            if (bossReplyTries > BOSS_SEARCH_REPLY_NAV_MAX) {
                stopDemo(
                    "演示停下：点了 $bossReplyTries 次底部「消息」tab 也没进消息页 —— " +
                        "把这一屏「抓取界面」存一份，按它补 profiles.json 里 BOSS 的 messageTab"
                )
                return
            }
            if (!tapNode(tab, "底部「消息」tab")) {
                stopDemo("演示停下：底部「消息」tab 点不动（检查无障碍手势权限）")
                return
            }
            logAuto("演示：BOSS 回复检查 —— 点底部「消息」切到消息页")
            scheduleBossSearch(1_800L)
            return
        }
        val back = NodeQuery.jobBackNode(root, profile)
        if (back != null) {
            bossReplyTries++
            if (bossReplyTries > BOSS_SEARCH_REPLY_NAV_MAX) {
                stopDemo(
                    "演示停下：退出搜索页点了 $bossReplyTries 次返回也没到消息页 —— " +
                        "先手动切到 BOSS 的「消息」页再点开始演示"
                )
                return
            }
            if (!tapNode(back, "返回退出搜索页")) {
                stopDemo("演示停下：返回按钮点不动（检查无障碍手势权限）")
                return
            }
            logAuto("演示：BOSS 回复检查 —— 先退出搜索页，再去消息页")
            scheduleBossSearch(1_800L)
            return
        }
        bossReplyTries++
        if (bossReplyTries > BOSS_SEARCH_REPLY_NAV_MAX) {
            stopDemo(
                "演示停下：退出搜索页时既找不到底部「消息」tab，也找不到返回键 —— " +
                    "把这一屏「抓取界面」存一份，按它补 messageTab / jobBack"
            )
            return
        }
        scheduleBossSearch(1_500L)
    }

    /** 阶段 2：消息列表逐行看，「公司 | 职位」对得上本场打过招呼的岗位才点开确认。 */
    private fun bossSearchReplyListStep(root: AccessibilityNodeInfo, profile: PlatformProfile) {
        if (!NodeQuery.messageListPage(root, profile)) {
            // 还在会话页 / 页面切走了：交给阶段 1 重新导航，别在列表判据上死等
            bossSearchReplyNavStep(root, profile)
            return
        }
        if (bossReplyGreetedTitles.isEmpty()) {
            logAuto("演示：BOSS 回复检查 —— 本场还没记下打过招呼的岗位，直接回搜索")
            bossSearchReplyFinish(root, profile)
            return
        }
        // 先切到消息页的「全部」分类再扫：BOSS 会记住用户上次停在哪个分类，
        // 停在「新招呼」时看到的全是对方主动打招呼的会话，会漏掉本场打过招呼的岗位回复。
        // 每一轮只点一次（点完等它切页；本来就在「全部」上再点也不会坏）。
        if (!bossReplyAllTabTapped) {
            bossReplyAllTabTapped = true
            val allTab = NodeQuery.convAllTabNode(root, profile)
            if (allTab != null && tapNode(allTab, "消息页「全部」标签")) {
                logAuto("演示：BOSS 回复检查 —— 切到消息页「全部」分类再看回复")
                scheduleBossSearch(1_500L)
                return
            }
        }
        val rows = NodeQuery.convRows(root, profile)
        if (rows.isEmpty()) {
            // 消息页刚切过来、会话行还在渲染：等几拍再看。直接按「没有会话」切回职位页
            // 会让人以为从没去看过消息（2026-12-16）。
            bossReplyTries++
            if (bossReplyTries <= BOSS_SEARCH_REPLY_LIST_WAIT_MAX) {
                scheduleBossSearch(1_200L)
                return
            }
            logAuto(
                "演示：BOSS 回复检查 —— 消息页等了 $BOSS_SEARCH_REPLY_LIST_WAIT_MAX 拍仍没有会话行，回职位页"
            )
            bossSearchReplyFinish(root, profile)
            return
        }
        bossReplyTries = 0
        // 只点「带红点（对方已经回复）」且「公司 | 职位」对得上本场打过招呼岗位的会话；
        // 只有平台自动招呼、对方还没回的（没有红点）先搁置，不点开也不发固定回复。
        val candidates = rows.filter { row ->
            row.key !in bossReplyDoneKeys && row.unread && convMatchesGreeted(row.position)
        }
        for (row in candidates) {
            bossReplyPeer = row.key
            bossReplyWaitStep = 0
            bossReplyTries = 0
            bossReplyLine = ""
            bossReplyReclicked = false
            // 用真实手势点行右侧（和普通列表进会话同一条 clickListRow）：BOSS 的行
            // RecyclerView 项用 ACTION_CLICK 会返回已派发但页面不跳 —— 表现就是
            // 「点开后没进到聊天页」（2026-12-22 用户真机截图）。
            if (!clickListRow(row.node)) {
                bossReplyDoneKeys.add(row.key)
                bossPersistProgress()
                logAuto("演示：BOSS 回复检查 —— 会话「${row.name}」点不开，跳过")
                continue
            }
            bossReplyDoneKeys.add(row.key)
            bossPersistProgress()
            logAuto(
                "演示：BOSS 回复检查 —— 点开带红点的「${row.name}」" +
                    "（${row.position}）看有没有回复"
            )
            bossReplyPhase = BOSS_REPLY_PHASE_CHAT
            bossPersistProgress()
            scheduleBossSearch(1_800L)
            return
        }
        // 这一屏没有「带红点 + 对得上本场招呼」的会话：往下翻一屏接着找；翻到底 /
        // 翻不动 / 翻够上限就收工。没有红点的（对方还没回）不点开。
        if (!bossReplyAtBottom) {
            val sig = rows.joinToString("\u0002") { it.key }
            if (sig == bossReplyLastScrollSig) {
                bossReplyAtBottom = true
                logAuto("演示：BOSS 回复检查 —— 消息列表翻到底了，下面没有更多带红点的会话")
            } else if (bossReplyScrolls < BOSS_SEARCH_REPLY_SCROLL_MAX) {
                val recycler = NodeQuery.convListRecycler(root, profile)
                val scrolled = recycler != null && (
                    recycler.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD) ||
                        com.autoreply.app.platform.TextWriter.swipeUpIn(this, recycler)
                    )
                bossReplyScrolls++
                bossReplyLastScrollSig = sig
                if (!scrolled) {
                    bossReplyAtBottom = true
                    logAuto("演示：BOSS 回复检查 —— 消息列表已经翻不动了（到底）")
                } else {
                    logAuto(
                        "演示：BOSS 回复检查 —— 这一屏没有带红点的招呼，往下翻一屏" +
                            "（第 $bossReplyScrolls/$BOSS_SEARCH_REPLY_SCROLL_MAX 次）"
                    )
                    scheduleBossSearch(1_200L)
                    return
                }
            } else {
                logAuto("演示：BOSS 回复检查 —— 已经往下翻了 $bossReplyScrolls 屏，不再翻了")
            }
        }
        logAuto("演示：BOSS 回复检查 —— 本轮带红点且对得上本场招呼的会话都处理完了（没回复的先搁置）")
        bossSearchReplyFinish(root, profile)
    }

    /** 「公司 | 职位」里能不能认出本场打过招呼的岗位名。 */
    private fun convMatchesGreeted(position: String): Boolean {
        if (position.isEmpty()) return false
        // 「公司 | 职位」：BOSS 会把过长的职位名截断成「...」（例：「诸城市律媛法律咨... | 法律顾问」），
        // 截断符不能当字面去比，否则这一行永远对不上本场招呼过的岗位。
        val titlePart = position.substringAfter('|').trim()
            .replace("...", "").replace("…", "").trim()
        // 除了内存里这一场的标题，还要认**上次落到账本里的**：
        // 卡住后重开演示接续时，`bossReplyGreetedTitles` 从 [BossDemoStore] 恢复，
        // 不认账本的话「接着回复已经打过招呼的消息」在第一行就匹配不上。
        val titles = bossReplyGreetedTitles + bossDemoStore().load()?.titles.orEmpty()
        return titles.any { t ->
            val raw = t.trim()
            if (raw.length < 2) return@any false
            val title = raw.replace("...", "").replace("…", "").trim()
            if (title.length < 2) return@any false
            position.contains(raw) || position.contains(title) ||
                (titlePart.isNotEmpty() && (titlePart.contains(title) || title.contains(titlePart)))
        }
    }

    /** 阶段 3：会话页里判断有没有回复 → 写固定一句 → 点发送 → 换微信。 */
    private fun bossSearchReplyChatStep(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        cfg: AppConfig,
    ) {
        if (!NodeQuery.hasComposer(root, profile)) {
            // 会话加载中 / 弹了别的页面：等几次再退回消息列表
            bossReplyTries++
            if (bossReplyTries == 2 && !bossReplyReclicked &&
                NodeQuery.messageListPage(root, profile)
            ) {
                // 还停在消息列表 = 第一下没点进去（列表刚刷新 / 动画没收住）。
                // 用同一套手势再点一次当前这一行，别就此把这一位当成「没进到聊天页」跳过。
                val row = NodeQuery.convRows(root, profile).firstOrNull { it.key == bossReplyPeer }
                if (row != null && clickListRow(row.node)) {
                    bossReplyReclicked = true
                    logAuto("演示：BOSS 回复检查 —— 还停在消息列表，再点一次「${row.name}」")
                    scheduleBossSearch(1_400L)
                    return
                }
            }
            if (bossReplyTries <= 4) {
                scheduleBossSearch(1_200L)
                return
            }
            logAuto("演示：BOSS 回复检查 —— 点开后没进到聊天页，退回消息列表")
            bossSearchReplyLeaveChat()
            return
        }
        val peer = NodeQuery.peerName(root, profile)
        when (bossReplyWaitStep) {
            0 -> bossSearchReplyJudgeStep(root, profile, cfg, peer)
            1 -> bossSearchReplySendTapStep(root, profile, peer)
            2 -> bossSearchReplySendConfirmStep(root, profile, peer)
            3 -> bossSearchReplyExchangeStep(root, profile, cfg, peer)
            4 -> bossSearchReplyExchangeConfirmStep(root, profile)
            else -> {
                logAuto("演示：BOSS 回复检查 —— 这一位处理完，回消息列表")
                bossSearchReplyLeaveChat()
            }
        }
    }

    /** 子步骤 0：读会话最后一条 —— 对方发的才算有回复，才发「设置好的那一句」。 */
    private fun bossSearchReplyJudgeStep(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        cfg: AppConfig,
        peer: String,
    ) {
        val label = peer.ifEmpty { "这个会话" }
        // 0) 对方已经主动发来「交换微信」请求卡片：不再发固定的那一条话术，
        //    直接点「同意」交换微信，然后返回消息列表看下一位（2026-12-16 用户要求）。
        //    同意动作仍受「同意交换请求」插件闸门约束；闸门关着或认不出「同意」时
        //    也不发固定话术 —— 对方已经在等交换，再补一句固定话是多余的。
        val acceptOn = cfg.featureOn(Feature.EXCHANGE_ACCEPT, profile.pkg)
        val acceptReq = NodeQuery.exchangeAcceptNode(root, profile)
        if (acceptReq != null || NodeQuery.exchangeRequestShown(root, profile)) {
            if (acceptOn && acceptReq != null) {
                if (!tapNode(acceptReq, "交换请求卡片上的「同意」")) {
                    logAuto("演示：BOSS 回复检查 —— 「$label」的交换请求「同意」点不动，跳过这一位")
                    bossSearchReplyLeaveChat()
                    return
                }
                exchangeDonePeer = peer
                logAuto(
                    "演示：BOSS 回复检查 —— 「$label」主动发来交换微信请求，已直接点「同意」，" +
                        "不再发固定回复，返回消息列表看下一个"
                )
                bossReplyWaitStep = 5
                scheduleBossSearch(1_500L)
                return
            }
            logAuto(
                "演示：BOSS 回复检查 —— 「$label」有交换微信请求，但" +
                    (if (!acceptOn) "「同意交换请求」没开" else "没认出「同意」按钮") +
                    "，不点同意也不发固定回复，跳过这一位"
            )
            bossSearchReplyLeaveChat()
            return
        }
        val msgs = NodeQuery.readMessages(root, profile, scrollToBottom = false)
        val last = msgs.lastOrNull()
        if (last == null || !last.fromOther) {
            logAuto("演示：BOSS 回复检查 —— 「$label」最后一条不是对方发的，没回复，回消息列表")
            bossSearchReplyLeaveChat()
            return
        }
        val line = cfg.fixedReplyLines.firstOrNull { it.isNotBlank() }?.trim()
            ?: cfg.greetingLines.firstOrNull { it.isNotBlank() }?.trim()
        if (line == null) {
            logAuto("演示：BOSS 回复检查 —— 「$label」有回复，但固定回复库/开场白都空着，跳过发送")
            bossSearchReplyLeaveChat()
            return
        }
        val res = com.autoreply.app.platform.TextWriter.write(this, profile, line)
        if (!res.written && !res.pending) {
            logAuto("演示：BOSS 回复检查 —— 固定回复写不进输入框：${res.note}，跳过这一位")
            bossSearchReplyLeaveChat()
            return
        }
        bossReplyLine = line
        bossReplyWaitStep = 1
        bossReplyTries = 0
        logAuto(
            "演示：BOSS 回复检查 —— 「$label」有回复（「${last.text.take(16)}」），" +
                "准备发固定回复：「$line」（${res.note}）"
        )
        scheduleBossSearch(if (res.pending) 2_500L else 1_600L)
    }

    /** 子步骤 1：固定句已在输入框 → 点发送键（文案按钮优先，其次自绘发送位）。 */
    private fun bossSearchReplySendTapStep(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        peer: String,
    ) {
        val label = peer.ifEmpty { "这个会话" }
        val cur = NodeQuery.inputText(root, profile)
        if (cur != null && cur.isBlank()) {
            // 平台「清空即发送」：框已经空了，交给确认步骤去消息区核对
            bossReplyWaitStep = 2
            bossReplyTries = 0
            scheduleBossSearch(1_200L)
            return
        }
        val btn = NodeQuery.sendTextButton(root, profile)
        if (btn != null) {
            if (!tapNode(btn, "发送固定回复")) {
                logAuto("演示：BOSS 回复检查 —— 「$label」发送键点不动，跳过这一位")
                bossSearchReplyLeaveChat()
                return
            }
        } else {
            val target = NodeQuery.sendTarget(root, profile)
            if (target == null) {
                logAuto("演示：BOSS 回复检查 —— 「$label」找不到发送键，跳过这一位")
                bossSearchReplyLeaveChat()
                return
            }
            val tn = target.node
            val ok = (tn != null && tn.performAction(AccessibilityNodeInfo.ACTION_CLICK)) ||
                com.autoreply.app.platform.TextWriter.tapAt(this, target.x, target.y)
            if (!ok) {
                logAuto("演示：BOSS 回复检查 —— 「$label」发送键点了没派发出去，跳过这一位")
                bossSearchReplyLeaveChat()
                return
            }
            logAuto("点「发送固定回复」：${target.label} → 已派发")
        }
        bossReplyWaitStep = 2
        bossReplyTries = 0
        scheduleBossSearch(1_600L)
    }

    /** 子步骤 2：确认固定句真的发出去了（消息区出现这句，或输入框已清空）。 */
    private fun bossSearchReplySendConfirmStep(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        peer: String,
    ) {
        val label = peer.ifEmpty { "这个会话" }
        val msgs = NodeQuery.readMessages(root, profile, scrollToBottom = false)
        val lastOwn = msgs.lastOrNull { !it.fromOther }?.text.orEmpty()
        val input = NodeQuery.inputText(root, profile)
        val sent = (lastOwn.isNotEmpty() &&
            com.autoreply.app.core.guard.GreetingProgress.similar(bossReplyLine, lastOwn)) ||
            (input != null && input.isBlank())
        if (!sent) {
            bossReplyTries++
            if (bossReplyTries <= BOSS_SEARCH_REPLY_SEND_MAX) {
                scheduleBossSearch(1_500L)
                return
            }
            logAuto("演示：BOSS 回复检查 —— 「$label」固定回复点了发送但没确认发出，跳过换微信")
            bossSearchReplyLeaveChat()
            return
        }
        logAuto("演示：BOSS 回复检查 —— 「$label」固定回复已发出：「$bossReplyLine」")
        // 固定回复也是真的发出去了：同样推进心跳的 sent / idleSec（检测页状态要跟得上）。
        noteSentOk()
        bossReplyWaitStep = 3
        bossReplyTries = 0
        scheduleBossSearch(1_000L)
    }

    /** 子步骤 3：换微信 —— 对方请求优先同意，否则点顶部「换微信」发起。 */
    private fun bossSearchReplyExchangeStep(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        cfg: AppConfig,
        peer: String,
    ) {
        val label = peer.ifEmpty { "这个会话" }
        if (peer.isNotEmpty() && exchangeDonePeer == peer) {
            logAuto("演示：BOSS 回复检查 —— 已和「$label」走过换微信，这一位不再点")
            bossReplyWaitStep = 5
            scheduleBossSearch(800L)
            return
        }
        if (cfg.featureOn(Feature.EXCHANGE_ACCEPT, profile.pkg)) {
            val node = NodeQuery.exchangeAcceptNode(root, profile)
            if (node != null) {
                if (tapNode(node, "交换请求卡片上的「同意」")) {
                    exchangeDonePeer = peer
                    logAuto("演示：BOSS 回复检查 —— 「$label」发来交换微信，已点「同意」")
                }
                bossReplyWaitStep = 5
                scheduleBossSearch(1_500L)
                return
            }
        }
        if (!cfg.featureOn(Feature.EXCHANGE_ASK, profile.pkg)) {
            logAuto("演示：BOSS 回复检查 —— 固定回复已发（「主动换微信」没开，不点换微信）")
            bossReplyWaitStep = 5
            scheduleBossSearch(800L)
            return
        }
        if (NodeQuery.exchangeRequestShown(root, profile)) {
            logAuto("演示：BOSS 回复检查 —— 有对方的交换请求但没认出「同意」，不发起新的交换")
            bossReplyWaitStep = 5
            scheduleBossSearch(800L)
            return
        }
        val ask = NodeQuery.exchangeAskNode(root, profile)
        if (ask == null) {
            logAuto("演示：BOSS 回复检查 —— 聊天页顶部没找到「换微信」，跳过")
            bossReplyWaitStep = 5
            scheduleBossSearch(800L)
            return
        }
        if (!tapNode(ask, "顶部的「换微信」")) {
            bossReplyWaitStep = 5
            scheduleBossSearch(800L)
            return
        }
        exchangeDonePeer = peer
        logAuto("演示：BOSS 回复检查 —— 点了顶部「换微信」，等弹窗出来再点「确认」")
        bossReplyWaitStep = 4
        scheduleBossSearch(1_200L)
    }

    /** 子步骤 4：等「确定与对方交换微信吗？」弹窗，标题对得上才按「确认」。 */
    private fun bossSearchReplyExchangeConfirmStep(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
    ) {
        val confirm = NodeQuery.exchangeConfirmNode(root, profile)
        if (confirm != null) {
            val ok = tapNode(confirm, "弹窗里的「确认」")
            logAuto(
                if (ok) "演示：BOSS 回复检查 —— 已点「确认」，交换微信请求已发出"
                else "演示：BOSS 回复检查 —— 弹窗里「确认」点了没派发出去，跳过"
            )
        } else {
            logAuto("演示：BOSS 回复检查 —— 点了「换微信」没等到「确定与对方交换微信吗」弹窗，不按确认")
            NodeQuery.exchangeCancelNode(root)?.let { tapNode(it, "弹窗里的「取消」") }
        }
        bossReplyWaitStep = 5
        scheduleBossSearch(1_500L)
    }

    /** 从当前会话退回消息列表（阶段 BACK 下一拍看是否到消息页再继续）。 */
    private fun bossSearchReplyLeaveChat() {
        bossReplyPhase = BOSS_REPLY_PHASE_BACK
        bossReplyTries = 0
        bossPersistProgress()
        scheduleBossSearch(1_000L)
    }

    /** 阶段 4：从会话页点 BOSS 自己的返回键回消息列表，到了就回阶段 2。 */
    private fun bossSearchReplyBackStep(root: AccessibilityNodeInfo, profile: PlatformProfile) {
        if (NodeQuery.messageListPage(root, profile)) {
            bossReplyPhase = BOSS_REPLY_PHASE_LIST
            bossReplyTries = 0
            logAuto("演示：BOSS 回复检查 —— 回到消息列表，继续看下一个会话")
            scheduleBossSearch(1_000L)
            return
        }
        val back = NodeQuery.jobBackNode(root, profile)
        if (back != null && NodeQuery.hasComposer(root, profile)) {
            bossReplyTries++
            if (bossReplyTries > BOSS_SEARCH_REPLY_NAV_MAX) {
                stopDemo(
                    "演示停下：从会话返回消息列表点了 $bossReplyTries 次也没回去 —— " +
                        "把这一屏「抓取界面」存一份，按它补 jobBack"
                )
                return
            }
            if (!tapNode(back, "会话页返回")) {
                stopDemo("演示停下：会话页返回键点不动（检查无障碍手势权限）")
                return
            }
            scheduleBossSearch(1_500L)
            return
        }
        bossReplyTries++
        if (bossReplyTries > BOSS_SEARCH_REPLY_NAV_MAX) {
            stopDemo(
                "演示停下：离开会话后认不出当前页面（既不是消息列表也不是聊天页），" +
                    "先手动切到 BOSS 的「消息」页再点开始演示"
            )
            return
        }
        scheduleBossSearch(1_200L)
    }

    /** 这一轮回复查完了：切回「职位」页，继续原来的搜索/打招呼流程。 */
    private fun bossSearchReplyFinish(root: AccessibilityNodeInfo, profile: PlatformProfile) {
        bossReplyPhase = BOSS_REPLY_PHASE_OFF
        bossResumePending = false
        bossReplyWaitStep = 0
        bossReplyPeer = ""
        bossReplyLine = ""
        bossReplyTries = 0
        bossReplyDoneKeys.clear()
        // 这一轮已经查到的招呼数：收工前判断「还有没有没查过的新招呼」就靠它
        bossReplyCheckedGreeted = bossSearchGreeted
        bossResumeChecked = 0
        // 这一轮查完的进度落盘：重开演示时不会把「已经查过的招呼」再查一遍
        bossPersistProgress()
        bossReplyAllTabTapped = false
        bossReplyScrolls = 0
        bossReplyLastScrollSig = ""
        bossReplyAtBottom = false
        bossReplyReclicked = false
        if (bossSearchGreeted >= demoLimit) {
            // 刚好打满上限：不用再切回职位页，下一步 bossSearchStep 会正常收工
            logAuto("演示：BOSS 回复检查 —— 查完了，本场也打满了 $bossSearchGreeted/$demoLimit 个招呼")
            scheduleBossSearch(800L)
            return
        }
        val tab = NodeQuery.searchTabNode(root, profile)
        if (tab == null) {
            stopDemo(
                "演示停下：BOSS 回复查完了，但消息页底部找不到「职位」tab（cl_tab_1）—— " +
                    "把这一屏「抓取界面」存一份，按它补 searchTab"
            )
            return
        }
        if (!tapNode(tab, "底部「职位」tab")) {
            stopDemo("演示停下：「职位」tab 点不动（检查无障碍手势权限）")
            return
        }
        logAuto("演示：BOSS 回复检查 —— 查完了，切回「职位」页继续搜索")
        scheduleBossSearch(2_000L)
    }

    // ---- 58 同城「搜索并投递」：演示里的另一条主循环 ----
    //
    // 流程：设置里预置关键词（和 BOSS 共用）→ 点演示 → 在 58 里搜第一个词 →
    // 结果列表逐个点开岗位 → 详情页底部「申请职位」（#job_detail_contact_apply_button，
    // 文案「申请职位」在子 TextView 里）→ 弹出「投递成功」提示页（#tvRecommendTitle）：
    //   · 看到这一页 = 确实投出去了：落盘去重、计数 +1；
    //   · 点右上角 #ivClose 关掉 → 若回到详情页再点 #ivBack 回结果列表 → 下一个岗位；
    //   · 按钮显示「已申请/已投递/继续沟通」→ 跳过并返回。
    //
    // 和 BOSS 的核心差别：**58 点申请不进入会话**，所以没有「等回复/查回复」那一段，
    // 也不碰聊天输入框。列表连续翻 4 屏没有新岗位就换下一个关键词；全部词搜完 /
    // 投满 demoLimit 个岗位就停。
    //
    // **结果页的规矩**（2026-12-16 真机）：结果页按页面标记认（NodeQuery.jobResultsPage，
    // 不是只看 #recycler_list —— 加载中列表容器还不在树里）。在结果页上只等卡片 / 点卡片：
    //   不点返回（会退回上一页）、不点搜索条/不重搜（会把页面打回加载态）。
    // 结果页的判定排在详情页/搜索输入页之前，防止顶栏关键词框（EditText）被当成输入框。
    //
    // **只在演示里跑**：点「申请职位」= 把简历投给招聘方，和 Feature.DEMO /
    // Feature.WUBA_SEARCH 是同一道闸（两个都出厂关、都过首页二次确认）。

    /** 这个平台这次要不要走 58 同城「搜索并投递」：插件勾了 + 平台在作用域内 + 关键词非空。 */
    private fun wubaSearchPlannedFor(cfg: AppConfig, pkg: String): Boolean =
        cfg.featureOn(Feature.WUBA_SEARCH, pkg) && cfg.bossSearchKeywords.isNotEmpty()

    /** 至少有一个目标平台会走 58 搜索模式（启动日志用）。 */
    private fun wubaSearchPlanned(cfg: AppConfig): Boolean =
        cfg.targetPackages.filter { it.isNotBlank() }.any { wubaSearchPlannedFor(cfg, it) }

    /** 清空一场演示的 58 搜索状态（开始新一场 / 停止时都调）。**不碰落盘的去重账本。** */
    private fun wubaSearchReset() {
        wubaSearchIdx = 0
        wubaActiveKeyword = ""
        wubaSubmittedKeyword = ""
        wubaSubmittedAt = 0L
        wubaPendingKey = ""
        wubaPendingTitle = ""
        wubaAwaitingSuccess = false
        wubaAppliedDone = false
        wubaApplied = 0
        wubaSwipeStreak = 0
        wubaUnknownTries = 0
        wubaEntryTries = 0
        wubaBackTries = 0
        wubaDetailTries = 0
        wubaApplyWaitTries = 0
        wubaSubmitTries = 0
        wubaEmptyWaitTries = 0
        wubaTabTries = 0
        wubaNextApplyAt = 0L
        wubaBusyUntil = 0L
        wubaSkipKeys.clear()
    }

    private fun wubaSearchStore(): WubaApplyStore =
        wubaStoreRef ?: WubaApplyStore(this).also { wubaStoreRef = it }

    /** 排下一拍：登记到 demoRestTask（「停止」撤得掉，心跳知道这是计划内的等待）。 */
    private fun scheduleWubaSearch(delayMs: Long) {
        if (!demoActive) return
        val d = delayMs.coerceAtLeast(1L)
        wubaBusyUntil = SystemClock.elapsedRealtime() + d
        demoRestTask?.let { mainHandler.removeCallbacks(it) }
        val rest = Runnable {
            demoRestTask = null
            batchStep()
        }
        demoRestTask = rest
        mainHandler.postDelayed(rest, d)
    }

    /** 记下当前岗位「已投递」（落盘）：之后再遇到同一岗位不会再点「申请职位」。 */
    private fun wubaSearchMarkDone() {
        val key = wubaPendingKey
        if (key.isNotEmpty()) wubaSearchStore().markDone(key)
        wubaPendingKey = ""
    }

    /** 运行日志里的投递进度：本场已经确认投递几个。 */
    private fun wubaApplyProgressNote(): String =
        "已投递 $wubaApplied/$demoLimit 个"

    private fun wubaSearchAdvanceKeyword() {
        wubaSearchIdx++
        wubaActiveKeyword = ""
        wubaSubmittedKeyword = ""
        wubaSubmittedAt = 0L
        wubaPendingKey = ""
        wubaPendingTitle = ""
        wubaAwaitingSuccess = false
        wubaAppliedDone = false
        wubaSwipeStreak = 0
        wubaUnknownTries = 0
        wubaEntryTries = 0
        wubaDetailTries = 0
        wubaApplyWaitTries = 0
        wubaSubmitTries = 0
        wubaEmptyWaitTries = 0
        wubaTabTries = 0
        wubaSkipKeys.clear()
        scheduleWubaSearch(1_500L)
    }

    /**
     * 点 58 同城自己的返回键回去（**不用系统全局返回**）。
     *
     * 和 BOSS 同一条理由：系统返回是全局动作，用户中途切到别的 App 时会把别人
     * 正在看的页面按掉。按 jobBack 配置找屏上可见的返回键：详情页 `#ivBack`、
     * 搜索结果页 `#sys_actb_back_nav`（投递成功页点 X 后可能直接回结果页，不在详情页）。
     *
     * **已经在搜索结果页时绝不点返回**（2026-12-16 用户明确要求：结果页上该做的是
     * 逐个点开 JD 卡片，不是点返回退回上一页）。这里什么都不点，交给下一拍按结果页流程走。
     */
    private fun wubaSearchGoBack(root: AccessibilityNodeInfo, profile: PlatformProfile, why: String) {
        if (NodeQuery.jobResultsPage(root, profile)) {
            wubaBackTries = 0
            logAuto("演示：58 投递 —— 当前已经在搜索结果页，不点返回（$why），直接看岗位卡片")
            scheduleWubaSearch(800L)
            return
        }
        wubaBackTries++
        if (wubaBackTries > WUBA_SEARCH_BACK_MAX) {
            stopDemo(
                "演示停下：连续点返回 $wubaBackTries 次也没回到 58同城 搜索结果列表 —— " +
                    "先手动切到结果列表再点开始演示"
            )
            return
        }
        val back = NodeQuery.jobBackNode(root, profile)
        if (back == null) {
            stopDemo(
                "演示停下：找不到返回按钮（$why）—— " +
                    "把这一屏「抓取界面」存一份，按它补 profiles.json 里 58同城 的 jobBack"
            )
            return
        }
        if (!tapNode(back, "返回按钮")) {
            stopDemo("演示停下：返回按钮点不动（检查无障碍手势权限）")
            return
        }
        logAuto("演示：58 投递 —— $why")
        scheduleWubaSearch(1_800L)
    }

    /** 一个 tick 只做一件事然后排下一拍（界面切换要等，且随时能停）。 */
    private fun wubaSearchStep(root: AccessibilityNodeInfo, profile: PlatformProfile, cfg: AppConfig) {
        // 只在演示里跑：点「申请职位」是替你对外投简历，和 FEATURE.DEMO 同一道闸。
        if (!demoActive) return
        // 上一个动作还在等界面反应：任何别的路径叫进来都不许重复点同一张卡片
        if (SystemClock.elapsedRealtime() < wubaBusyUntil) return

        // 0) 「投递成功」提示页（点完「申请职位」后出现）：确认 → 记账 → 点 X 关掉。
        if (NodeQuery.applySuccessPage(root, profile)) {
            wubaDetailTries = 0
            wubaUnknownTries = 0
            wubaEntryTries = 0
            if (wubaAwaitingSuccess) {
                wubaAwaitingSuccess = false
                wubaApplyWaitTries = 0
                wubaEmptyWaitTries = 0
                val title = wubaPendingTitle.ifEmpty { "这个岗位" }
                wubaSearchMarkDone()
                wubaAppliedDone = true
                wubaApplied++
                // 每日 50 硬上限账本：看到「投递成功」页才算，跳过/超时没确认的不记。
                GreetQuota.record(this, profile.pkg)
                // 投递成功 = 真的对外做成了一件事：让心跳的 sent / idleSec 跟着动，
                // 后台检测页不会把正在跑 58 投递的设备标成「卡住 · 本次已发 0」。
                noteSentOk()
                val now = SystemClock.elapsedRealtime()
                wubaNextApplyAt = now + WUBA_SEARCH_GAP_MIN_MS +
                    kotlin.random.Random.nextLong(WUBA_SEARCH_GAP_MAX_MS - WUBA_SEARCH_GAP_MIN_MS + 1)
                logAuto(
                    "演示：58 投递 —— 投递成功：「$title」｜ ${wubaApplyProgressNote()}；" +
                        "下一个岗位约 ${(wubaNextApplyAt - now) / 1000} 秒后" +
                        "（${WUBA_SEARCH_GAP_MIN_MS / 1000}~${WUBA_SEARCH_GAP_MAX_MS / 1000} 秒内随机）"
                )
            }
            val close = NodeQuery.applySuccessCloseNode(root, profile)
            if (close == null) {
                stopDemo(
                    "演示停下：58同城 投递成功页上找不到关闭按钮 #ivClose —— " +
                        "把这一屏「抓取界面」存一份，按它补 profiles.json 里 58同城 的 applySuccessClose"
                )
                return
            }
            if (!tapNode(close, "投递成功页关闭按钮")) {
                stopDemo("演示停下：投递成功页关闭按钮点不动（检查无障碍手势权限）")
                return
            }
            logAuto("演示：58 投递 —— 已点 X 关掉「投递成功」推荐页，准备回结果列表")
            scheduleWubaSearch(1_500L)
            return
        }

        // 每日 50 硬上限（58 同城，和 BOSS 一样）：今天投满 50 个就不再点下一个岗位；
        // 先看能不能自动切到另一个已填包名的平台（BOSS），切不了就停。
        val quotaHit = GreetQuota.exhausted(this, profile.pkg)
        if (wubaApplied >= demoLimit || quotaHit) {
            val why = if (quotaHit) {
                "58 同城今天已投递 ${GreetQuota.used(this, profile.pkg)}/${GreetQuota.DAILY_LIMIT} 个"
            } else {
                "已到本场上限 $demoLimit 个"
            }
            if (switchToQuotaPeer(profile.pkg, why)) return
            stopDemo("演示结束：58 同城搜索$why（本场已投递 $wubaApplied 个岗位）")
            return
        }
        val keywords = cfg.bossSearchKeywords
        if (wubaSearchIdx >= keywords.size) {
            val why = "${keywords.size} 个关键词都处理完了（本场已投递 $wubaApplied 个）"
            if (switchToQuotaPeer(profile.pkg, why)) return
            stopDemo("演示结束：58 同城搜索的 $why，上限 $demoLimit")
            return
        }
        val keyword = keywords[wubaSearchIdx]

        // 1) 搜索结果页：按**页面标记**认（#sys_actb_back_nav / #sys_actb_search_bar /
        //    筛选栏 / #recycler_list，见 profiles.json 的 jobResults）—— 不能只看 #recycler_list：
        //    刚提交 / 还在加载 / 空结果时列表容器还不在树里（整屏只剩顶栏），而顶栏
        //    #sys_sach_search_hint 也是 EditText，只认列表会把结果页当成搜索输入页
        //    → 反复点搜索提交、页面永远停在加载中（2026-12-16 真机）。
        //    **结果页排在详情页和输入页之前**：在结果页上只做两件事 —— 等卡片 / 点开卡片；
        //    不点返回（会退到上一页），也不点搜索（会重新加载）。
        if (NodeQuery.jobResultsPage(root, profile)) {
            wubaDetailTries = 0
            // 58 搜索结果页有两个标签页（2026-12-16 用户确认）：搜索后默认落在「全部」页
            // （#tab_layout：全部/找工作/法律咨询），那页不能投递；必须先点「找工作」标签
            // 切到真正的职位结果页（#215 跑通的那页）。切过去之前不点卡片、不点搜索、不点返回。
            val tab = NodeQuery.jobTabNode(root, profile)
            if (tab != null && !NodeQuery.jobTabSelected(root, profile)) {
                if (wubaTabTries >= WUBA_SEARCH_TAB_MAX) {
                    stopDemo(
                        "演示停下：在 58同城 搜索结果页点了 $wubaTabTries 次「找工作」标签也没切到职位结果页 —— " +
                            "先手动点「找工作」标签再点开始演示，并把这一屏「抓取界面」存一份"
                    )
                    return
                }
                wubaTabTries++
                logAuto("演示：58 投递 —— 搜索结果页默认在「全部」标签，先点「找工作」标签切到职位结果页")
                if (!tapNode(tab, "「找工作」标签")) {
                    stopDemo("演示停下：「找工作」标签点不动（检查无障碍手势权限）")
                    return
                }
                scheduleWubaSearch(1_800L)
                return
            }
            wubaTabTries = 0
            val list = NodeQuery.jobList(root, profile)
            val cards = if (list != null) NodeQuery.jobCards(root, profile) else emptyList()
            wubaSearchOnResults(root, profile, keyword, cards)
            return
        }

        // 2) 职位详情页：底部有「申请职位」按钮（#job_detail_contact_apply_button）
        val applyBtn = NodeQuery.jobChatButton(root, profile)
        if (applyBtn != null) {
            wubaDetailTries = 0
            wubaSearchOnDetail(root, profile, applyBtn)
            return
        }
        // 2b) 详情页 JD 已可见但底部按钮还没加载/认不出：
        //     等它加载，绝不能把 JD 滚动容器当成结果列表去滑。
        if (NodeQuery.jobDetailPage(root, profile)) {
            wubaSearchOnDetailWait(root, profile)
            return
        }

        // 3) 搜索输入页：顶栏可编辑搜索框 #etInput（搜索发现页下方的词条不是结果）
        val input = NodeQuery.searchInputNode(root, profile)
        if (input != null) {
            wubaEntryTries = 0
            wubaSearchOnInput(root, profile, input, keyword)
            return
        }

        // 4) 其它页面（58 首页/推荐页等）：找搜索入口
        val entry = NodeQuery.searchEntryNode(root, profile)
        if (entry != null) {
            wubaUnknownTries = 0
            wubaEntryTries++
            if (wubaEntryTries > WUBA_SEARCH_ENTRY_MAX) {
                stopDemo(
                    "演示停下：点了 $wubaEntryTries 次搜索入口也没打开 58同城 搜索输入页 —— " +
                        "把这一屏「抓取界面」存一份，按它补 profiles.json 里 58同城 的 searchEntry / searchInput"
                )
                return
            }
            logAuto("演示：58 投递 —— 点开当前页的搜索入口，准备搜「$keyword」")
            if (!tapNode(entry, "58 搜索入口")) {
                stopDemo("演示停下：搜索入口点不动（检查无障碍手势权限）")
                return
            }
            scheduleWubaSearch(1_800L)
            return
        }

        wubaUnknownTries++
        if (wubaUnknownTries <= WUBA_SEARCH_UNKNOWN_MAX) {
            // 页面切换 / 加载中：等一会儿再看，不刷屏
            scheduleWubaSearch(1_500L)
            return
        }
        stopDemo(
            "演示停下：认不出当前 58同城 页面（不是搜索输入页/结果列表/职位详情/投递成功页）—— " +
                "先手动切到 58同城 的「职位」首页再点开始演示"
        )
    }

    /** 详情页 JD 已出来但底部按钮还没认出来：等它加载几拍，仍没有就跳过并返回（不滑 JD）。 */
    private fun wubaSearchOnDetailWait(root: AccessibilityNodeInfo, profile: PlatformProfile) {
        wubaDetailTries++
        if (wubaDetailTries <= WUBA_SEARCH_DETAIL_WAIT_MAX) {
            scheduleWubaSearch(1_200L)
            return
        }
        val title = wubaPendingTitle.ifEmpty { "这个岗位" }
        if (wubaPendingKey.isNotEmpty()) wubaSkipKeys.add(wubaPendingKey)
        logAuto(
            "演示：58 投递 —— 「$title」详情页等了 $WUBA_SEARCH_DETAIL_WAIT_MAX 拍也没认出" +
                "「申请职位」按钮，跳过这个岗位（只在本次跳过，不写进永久账本）；" +
                "若经常出现请抓一份该详情页 dump 补 jobChatButton"
        )
        wubaPendingKey = ""
        wubaPendingTitle = ""
        wubaAwaitingSuccess = false
        wubaDetailTries = 0
        wubaSearchGoBack(root, profile, "详情页按钮认不出，回结果列表")
    }

    /**
     * 搜索结果页：确认当前结果对应的是当前关键词，再逐个点开没投递过的岗位。
     *
     * 这一页的规矩（2026-12-16 真机 bug）：
     *   · **绝不点返回** —— 结果页的返回会退到上一页；用户明确说这页该点 JD 卡片。
     *   · **绝不反复点搜索提交** —— 结果页顶栏的关键词框读不到、或刚提交还没刷新时，
     *     就按当前结果处理它；掉头重搜会把页面打回加载态，永远出不来。
     *     只有「顶部明确写着另一个关键词」（换关键词后结果页还是上一词）才回搜索条重搜，
     *     而且次数有上限（wubaEntryTries 只在认下结果页时清零）。
     */
    private fun wubaSearchOnResults(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        keyword: String,
        cards: List<NodeQuery.JobCard>,
    ) {
        if (wubaActiveKeyword != keyword) {
            val shown = NodeQuery.searchHint(root, profile)
            val elapsedSubmit = SystemClock.elapsedRealtime() - wubaSubmittedAt
            val justSubmitted = wubaSubmittedKeyword == keyword &&
                elapsedSubmit < WUBA_SEARCH_SUBMIT_WAIT_MS
            val shownNorm = shown.replace('\u00A0', ' ').trim()
            val keywordNorm = keyword.trim()
            val hintMatches = shownNorm.isNotEmpty() && keywordNorm.isNotEmpty() && (
                shownNorm.equals(keywordNorm, ignoreCase = true) ||
                    shownNorm.contains(keywordNorm, ignoreCase = true) ||
                    keywordNorm.contains(shownNorm, ignoreCase = true)
                )
            // 认下这一屏是「当前关键词的结果」：
            //   · 顶部关键词对得上 → 就是；
            //   · 顶部读不到（空）→ 这台设备/版本读不出关键词，按结果页处理，不再重搜；
            //   · 刚提交过（8 秒内）→ 结果还没刷新/关键词还没显示也按这个词算。
            val accept = hintMatches || shownNorm.isEmpty() || justSubmitted
            if (accept) {
                wubaActiveKeyword = keyword
                wubaSubmittedKeyword = ""
                wubaSwipeStreak = 0
                wubaBackTries = 0
                wubaEntryTries = 0
                wubaDetailTries = 0
                wubaSubmitTries = 0
                wubaEmptyWaitTries = 0
                wubaTabTries = 0
                logAuto(
                    "演示：58 投递 —— 结果页已经是对「$keyword」的搜索" +
                        when {
                            hintMatches -> ""
                            shownNorm.isEmpty() -> "（顶部关键词框读不到，按当前结果页处理）"
                            else -> "（刚提交过，按这个词的结果处理）"
                        } +
                        "，开始逐个点开岗位（不按 JD / 标题是否含关键词筛岗位）｜ " +
                        wubaApplyProgressNote()
                )
                scheduleWubaSearch(1_000L)
                return
            }
            // 顶部明确写着别的词（换关键词后结果页还是上一词的）：点搜索条进输入页重搜。
            val entry = NodeQuery.searchEntryNode(root, profile)
            if (entry == null) {
                stopDemo(
                    "演示停下：58同城 结果页上找不到搜索框 —— 把这一屏「抓取界面」存一份，" +
                        "按它补 profiles.json 里 58同城 的 searchEntry"
                )
                return
            }
            wubaEntryTries++
            if (wubaEntryTries > WUBA_SEARCH_ENTRY_MAX) {
                stopDemo(
                    "演示停下：点了 $wubaEntryTries 次结果页搜索框也没搜成「$keyword」" +
                        "（结果页顶部一直显示「$shownNorm」）—— " +
                        "把搜索输入页「抓取界面」存一份，按它补 searchInput / searchHint"
                )
                return
            }
            logAuto(
                "演示：58 投递 —— 结果页顶部显示的是「$shownNorm」（不是「$keyword」），" +
                    "点搜索条重搜「$keyword」"
            )
            if (!tapNode(entry, "58 搜索入口")) {
                stopDemo("演示停下：结果页搜索框点不动（检查无障碍手势权限）")
                return
            }
            scheduleWubaSearch(1_800L)
            return
        }

        // 当前关键词的结果页
        wubaBackTries = 0
        wubaUnknownTries = 0
        if (cards.isEmpty()) {
            // 刚提交 / 页面还在加载（只剩顶栏）：先等卡片出来，别把"加载中"当成"这一屏没岗位"去上滑，
            // 更不许回去点搜索条重搜（会把页面打回加载态）。等满上限还是没有，才按这个词没结果换词。
            wubaEmptyWaitTries++
            if (wubaEmptyWaitTries <= WUBA_SEARCH_EMPTY_WAIT_MAX) {
                scheduleWubaSearch(1_500L)
                return
            }
            logAuto(
                "演示：58 投递 —— 「$keyword」结果页等了 $WUBA_SEARCH_EMPTY_WAIT_MAX 拍仍没有岗位卡片" +
                    "（只等不重搜），按这个词没有结果换下一个关键词｜ ${wubaApplyProgressNote()}"
            )
            wubaSearchAdvanceKeyword()
            return
        }
        wubaEmptyWaitTries = 0
        val store = wubaSearchStore()
        var skipped = 0
        for (card in cards) {
            val key = WubaApplyStore.keyOf(card.title, card.company)
            if (store.isDone(key) || key in wubaSkipKeys) {
                skipped++
                continue
            }
            // 两个岗位之间隔 60~150 秒（和 BOSS 同一套拟人节奏）：连点「申请职位」最像刷量
            val left = wubaNextApplyAt - SystemClock.elapsedRealtime()
            if (left > 0) {
                logAuto(
                    "演示：58 投递 —— 下一个岗位约 ${(left / 1000).coerceAtLeast(1)} 秒后" +
                        "（${WUBA_SEARCH_GAP_MIN_MS / 1000}~${WUBA_SEARCH_GAP_MAX_MS / 1000} 秒内随机）｜ " +
                        wubaApplyProgressNote()
                )
                scheduleWubaSearch(left)
                return
            }
            wubaPendingKey = key
            wubaPendingTitle = card.title
            wubaAwaitingSuccess = false
            wubaAppliedDone = false
            wubaDetailTries = 0
            wubaSwipeStreak = 0
            wubaEmptyWaitTries = 0
            val label = card.title + if (card.company.isEmpty()) "" else "（${card.company}）"
            if (!tapNode(card.node, "岗位卡片「${card.title}」")) {
                stopDemo("演示停下：点不开岗位卡片「${card.title}」（检查无障碍手势权限）")
                return
            }
            logAuto("演示：58 投递 —— 点开「$label」｜ " + wubaApplyProgressNote())
            scheduleWubaSearch(2_200L)
            return
        }

        // 这一屏没有可点的新岗位 → 上滑翻页；连续 4 屏都没有 → 换下一个关键词
        if (skipped > 0) {
            logAuto("演示：58 投递 —— 这一屏有 $skipped 个岗位已投递/本次跳过，继续翻页")
        }
        wubaSwipeStreak++
        if (wubaSwipeStreak > WUBA_SEARCH_SWIPE_MAX) {
            logAuto(
                "演示：58 投递 —— 「$keyword」翻到底了（连续 $WUBA_SEARCH_SWIPE_MAX 屏没有新岗位），" +
                    "换下一个关键词"
            )
            wubaSearchAdvanceKeyword()
            return
        }
        val target = NodeQuery.jobList(root, profile) ?: root
        val ok = NodeQuery.scrollJobList(target) ||
            com.autoreply.app.platform.TextWriter.swipeUpIn(this, target)
        logAuto(
            "演示：58 投递 —— 这一屏没有新岗位，上滑第 $wubaSwipeStreak 屏" +
                (if (ok) "" else "（滑不动）") +
                "｜ ${wubaApplyProgressNote()}"
        )
        scheduleWubaSearch(2_200L)
    }

    /** 搜索输入页：写入关键词 → 提交（58 没有搜索按钮，走键盘搜索键）。 */
    private fun wubaSearchOnInput(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        input: AccessibilityNodeInfo,
        keyword: String,
    ) {
        val cur = input.text?.toString()?.trim().orEmpty()
        var justFilled = false
        if (cur != keyword) {
            if (!NodeQuery.fillSearchInput(root, profile, keyword)) {
                logAuto(
                    "演示：58 投递 —— 搜索框里写不进「$keyword」（当前读到「$cur」），先点一下输入框"
                )
                if (!tapNode(input, "搜索输入框")) {
                    stopDemo("演示停下：58同城 搜索输入框写不进去也点不动（检查无障碍/输入法）")
                    return
                }
                scheduleWubaSearch(1_200L)
                return
            }
            justFilled = true
            logAuto("演示：58 投递 —— 搜索框里已写入关键词「$keyword」")
        }
        // 已经提交过同一个词、结果还没刷出来：等，不要连点提交
        val justSubmitted = wubaSubmittedKeyword == keyword &&
            SystemClock.elapsedRealtime() - wubaSubmittedAt < WUBA_SEARCH_SUBMIT_WAIT_MS
        if (!justFilled && cur == keyword && justSubmitted) {
            scheduleWubaSearch(1_200L)
            return
        }
        wubaSubmitTries++
        if (wubaSubmitTries > WUBA_SEARCH_SUBMIT_MAX) {
            stopDemo(
                "演示停下：58同城 搜索页提交了 $wubaSubmitTries 次「$keyword」也没进结果页 —— " +
                    "把这一屏「抓取界面」存一份；若是没有键盘搜索键，按它补 searchSubmit"
            )
            return
        }
        val submit = NodeQuery.searchSubmitNode(root, profile)
        if (submit != null) {
            if (!tapNode(submit, "「搜索」按钮")) {
                stopDemo("演示停下：「搜索」按钮点不动（检查无障碍手势权限）")
                return
            }
            logAuto("演示：58 投递 —— 点了「搜索」提交「$keyword」")
        } else {
            // 58 同城搜索输入页（2026-12-16 dump）只有 #etInput 和「取消」，没有搜索按钮。
            val ok = runCatching {
                input.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.id)
            }.getOrDefault(false)
            if (!ok) {
                stopDemo(
                    "演示停下：58同城 搜索页找不到「搜索」按钮，键盘搜索键也没派发出去 —— " +
                        "把搜索输入页「抓取界面」存一份，按它补 searchSubmit"
                )
                return
            }
            logAuto("演示：58 投递 —— 用键盘搜索键提交「$keyword」")
        }
        wubaSubmittedKeyword = keyword
        wubaSubmittedAt = SystemClock.elapsedRealtime()
        wubaSwipeStreak = 0
        // **不清 wubaEntryTries**：它记的是「点了几次搜索入口/搜索条」。
        // 在这里清零的话，结果页没被认下 → 点搜索条 → 提交 → 再没认下 … 会变成无限循环；
        // 只有在结果页被认下（wubaSearchOnResults 里）才清零。
        scheduleWubaSearch(3_000L)
    }

    /** 详情页底部按钮：按文案决定「点申请 / 已投递跳过 / 不认识返回」。 */
    private fun wubaSearchOnDetail(
        root: AccessibilityNodeInfo,
        profile: PlatformProfile,
        btn: AccessibilityNodeInfo,
    ) {
        // 刚才投递成功页已确认并关闭，现在回到了详情页：直接返回结果列表，别再点一次。
        if (wubaAppliedDone) {
            wubaAppliedDone = false
            wubaPendingTitle = ""
            logAuto("演示：58 投递 —— 投递成功的岗位已记账，点返回回结果列表｜ ${wubaApplyProgressNote()}")
            wubaSearchGoBack(root, profile, "回结果列表")
            return
        }
        // 58 的按钮是 ViewGroup，文案在子 TextView 里（BOSS 是 TextView 本体）
        val label = NodeQuery.jobButtonLabel(btn)
        if (wubaAwaitingSuccess) {
            // 刚点了「申请职位」，还在等「投递成功」提示页弹出来。按钮已变成「已申请/已投递」
            // 说明平台已经受理，也按成功算（把账记上并返回）。
            if (label.contains("已申请") || label.contains("已投递") || label.contains("继续沟通")) {
                wubaAwaitingSuccess = false
                wubaApplyWaitTries = 0
                val title = wubaPendingTitle.ifEmpty { "这个岗位" }
                wubaSearchMarkDone()
                wubaAppliedDone = false
                wubaApplied++
                // 按钮变成「已申请/已投递/继续沟通」也按投递成功算，同样入每日 50 账本。
                GreetQuota.record(this, profile.pkg)
                noteSentOk()
                val now = SystemClock.elapsedRealtime()
                wubaNextApplyAt = now + WUBA_SEARCH_GAP_MIN_MS +
                    kotlin.random.Random.nextLong(WUBA_SEARCH_GAP_MAX_MS - WUBA_SEARCH_GAP_MIN_MS + 1)
                logAuto(
                    "演示：58 投递 —— 按钮已变成「$label」，「$title」算投递成功｜ " +
                        wubaApplyProgressNote()
                )
                wubaSearchGoBack(root, profile, "已投递，回结果列表")
                return
            }
            wubaApplyWaitTries++
            if (wubaApplyWaitTries <= WUBA_APPLY_WAIT_MAX) {
                scheduleWubaSearch(1_200L)
                return
            }
            // 等了几拍都没见到「投递成功」：不写永久账本，只在本次跳过，返回列表。
            if (wubaPendingKey.isNotEmpty()) wubaSkipKeys.add(wubaPendingKey)
            logAuto(
                "演示：58 投递 —— 点了「申请职位」等了 $WUBA_APPLY_WAIT_MAX 拍没看到「投递成功」页" +
                    "（按钮仍是「$label」），本次跳过返回；若常出现抓一份投递后的 dump"
            )
            wubaAwaitingSuccess = false
            wubaApplyWaitTries = 0
            wubaPendingKey = ""
            wubaPendingTitle = ""
            wubaSearchGoBack(root, profile, "回结果列表")
            return
        }
        when {
            label.contains("已申请") || label.contains("已投递") || label.contains("继续沟通") -> {
                val title = wubaPendingTitle.ifEmpty { "这个岗位" }
                wubaSearchMarkDone()
                logAuto("演示：58 投递 —— 「$title」已经投递过/沟通过（按钮「$label」），跳过")
                wubaPendingTitle = ""
                wubaSearchGoBack(root, profile, "回结果列表")
            }
            label.contains("申请") -> {
                if (!tapNode(btn, "「申请职位」")) {
                    stopDemo("演示停下：「申请职位」点不动（检查无障碍手势权限）")
                    return
                }
                val title = wubaPendingTitle.ifEmpty { "这个岗位" }
                wubaAwaitingSuccess = true
                wubaApplyWaitTries = 0
                logAuto(
                    "演示：58 投递 —— 已点「申请职位」：「$title」，等「投递成功」提示页｜ " +
                        wubaApplyProgressNote()
                )
                scheduleWubaSearch(1_200L)
            }
            else -> {
                // 按钮文案不认识 ≠ 投递过：只在本次跳过，**不能写进永久去重账本**
                if (wubaPendingKey.isNotEmpty()) wubaSkipKeys.add(wubaPendingKey)
                logAuto(
                    "演示：58 投递 —— 详情页底部按钮文案不认识：「$label」，本次跳过并返回结果列表" +
                        "（不记入永久去重账本；抓一份详情页 dump 按它补 jobChatButton）"
                )
                wubaPendingKey = ""
                wubaPendingTitle = ""
                wubaDetailTries = 0
                wubaSearchGoBack(root, profile, "回结果列表")
            }
        }
    }

    /**
     * 点一个节点：先 `ACTION_CLICK`，派发失败再按它的中心来一记真实触摸。
     *
     * 顺序和 [NodeQuery.clickNextUnread] 相反，是**故意的**：那里点的是自绘悬浮球
     * （`performAction` 返回 true 却不生效），这里点的是普通 TextView/LinearLayout ——
     * 走无障碍点击不经过屏幕，别人的面板（我们自己的输入法）盖在上面也照样生效。
     */
    private fun tapNode(node: AccessibilityNodeInfo, what: String): Boolean {
        val box = Rect().also { node.getBoundsInScreen(it) }
        val label = "${node.viewIdResourceName?.substringAfterLast('/') ?: node.className}" +
            "「${node.text?.toString()?.take(12).orEmpty()}」[${box.left},${box.top},${box.right},${box.bottom}]"
        val ok = node.performAction(AccessibilityNodeInfo.ACTION_CLICK) ||
            com.autoreply.app.platform.TextWriter.tapAt(
                this, box.exactCenterX(), box.exactCenterY(),
            )
        logAuto("点「$what」：$label → ${if (ok) "已派发" else "没派发出去"}")
        return ok
    }

    /**
     * 演示：这个平台没有未读了 → 按设置里的顺序切下一个平台。
     *
     * 和连点那条"绝不自动切平台"是刻意相反的。连点不切是因为"真没有未读"和
     * "按钮没认出来"在代码里长得一样，判错会当着人来回弹；演示本来就是要
     * 把整条链路跑给人看，而且有上限、有停止。
     *
     * 但**必须记住这一轮看过哪些平台**：全部看过就休息一分钟左右再来。
     * 不记的话前台会疯狂来回切——一分钟切几十次，既不像人，也把手机电量烧光。
     */
    /**
     * 用户是否把 BOSS 与 58 两个包名都填进了「目标应用」—— 只有两个都填了才自动互切。
     */
    private fun bothQuotaPkgsConfigured(cfg: AppConfig): Boolean {
        val pkgs = cfg.targetPackages.filter { it.isNotBlank() }
        return pkgs.contains(GreetQuota.BOSS_PKG) && pkgs.contains(GreetQuota.WUBA_PKG)
    }

    /**
     * 一个平台跑到头（每日 50 / 本场上限 / 关键词全处理完）之后，自动切到另一个
     * 已经填进「目标应用」的平台继续跑（2026-12-19 用户要求：BOSS 与 58 互相接力）。
     *
     * 条件：BOSS、58 两个包名都在 targetPackages；对方今天还没满 50；对方能跑当前模式
     * （演示：搜索模式已开或会话配置可用；连点：会话配置可用）。不满足返回 false，
     * 由调用方按原来的方式停演示/停连点。这里只切前台 + 排下一拍，不发送、不读消息。
     */
    private fun switchToQuotaPeer(pkg: String, why: String): Boolean {
        val cfg = config ?: return false
        if (!bothQuotaPkgsConfigured(cfg)) return false
        val peer = when (pkg) {
            GreetQuota.BOSS_PKG -> GreetQuota.WUBA_PKG
            GreetQuota.WUBA_PKG -> GreetQuota.BOSS_PKG
            else -> return false
        }
        if (demoActive && peer in demoFinishedPkgs) return false
        if (GreetQuota.exhausted(this, peer)) {
            logAuto("${GreetQuota.labelOf(peer)} 今天也打满了 ${GreetQuota.DAILY_LIMIT} 个，不再切换")
            return false
        }
        val pf = Profiles.forPackage(peer) ?: return false
        val runnable = if (demoActive) {
            (peer == GreetQuota.BOSS_PKG && bossSearchPlannedFor(cfg, peer)) ||
                (peer == GreetQuota.WUBA_PKG && wubaSearchPlannedFor(cfg, peer)) ||
                pf.message.isNotEmpty()
        } else {
            pf.message.isNotEmpty()
        }
        if (!runnable) return false
        val err = bringTargetToFront(peer)
        if (err != null) {
            logAuto("切到「${GreetQuota.labelOf(peer)}」失败：$err")
            return false
        }
        if (demoActive) demoFinishedPkgs.add(pkg)
        demoServedPeer = ""
        demoServedAt = 0L
        frontFailCount = 0
        logAuto(
            "${if (demoActive) "演示" else "连点"}：$why → 自动切到「${GreetQuota.labelOf(peer)}」接着跑" +
                "（今天 ${GreetQuota.labelOf(pkg)} ${GreetQuota.used(this, pkg)}/${GreetQuota.DAILY_LIMIT}，" +
                "${GreetQuota.labelOf(peer)} ${GreetQuota.used(this, peer)}/${GreetQuota.DAILY_LIMIT}）"
        )
        if (batchActive) mainHandler.postDelayed({ if (batchActive) batchStep() }, 2_000L)
        return true
    }

    /**
     * 交友/聊赚平台触及单日硬上限时的收口：若目标清单里还有其他未满额平台，切过去继续；
     * 否则立刻停下演示（不进入「等未读箭头」循环）。
     */
    private fun stopOrRotateChatQuota(pkg: String, msg: String) {
        demoFinishedPkgs.add(pkg)
        val cfg = config
        val hasOther = cfg != null && cfg.targetPackages.any { p ->
            p.isNotBlank() && p != pkg && p !in demoFinishedPkgs &&
                !ChatRiskGuard.exhausted(this, p) && !GreetQuota.exhausted(this, p)
        }
        if (hasOther) {
            demoRotatePlatform(msg)
        } else {
            stopDemo("演示停下：$msg —— 防风控保护，今天不再继续全自动（仍可手动点「生成下一条 / 换一句」辅助聊天）")
        }
    }

    private fun demoRotatePlatform(why: String) {
        if (!demoActive) return
        val cfg = config ?: run { stopDemo("演示停下：配置读不到"); return }
        val all = cfg.targetPackages.filter { it.isNotBlank() }
        if (all.isEmpty()) {
            stopDemo("演示停下：设置里没填目标应用（要填包名）")
            return
        }

        val here = rootInActiveWindow?.packageName?.toString()?.takeIf { isTarget(it) } ?: lastTargetPkg
        if (here != null) demoTriedPkgs.add(here)

        if (all.all { demoTriedPkgs.contains(it) }) {
            demoTriedPkgs.clear()
            val waitMs = 45_000L + kotlin.random.Random.nextLong(45_000L)
            // **措辞必须诚实。**
            //
            // 原来写的是「暂时没有未读会话」，可实际判据只是"这个聊天页上没有
            // 「下一个未读」按钮" —— 用户屏幕上明明还有 4 个红点（2026-12-05 真机）。
            // 把自己的能力不足说成"没有未读"，是最误导人的一种日志：
            // 用户会去反复点刷新、以为平台出了问题，而不是去看该配哪个选择器。
            //
            // 顶栏未读数（`#tv_unread_count`）能把它说清楚：还剩 N 条，只是没找到入口。
            val pf = here?.let { Profiles.forPackage(it) }
            val leftNow = targetRoot()?.let { r -> pf?.let { NodeQuery.unreadLeft(r, it) } }
            val leftWhy = when {
                leftNow != null && leftNow > 0 ->
                    // 向量已经不看列表页了，顶栏是唯一还能说清"还有几条"的地方。
                    "顶栏还剩 $leftNow 条未读，但「下一个未读」箭头没认出来 —— " +
                        "「抓取界面」看一眼聊天页右下角那颗球，viewId 还是不是 profiles.json 里 nextUnread 那个"
                leftNow != null -> "顶栏未读数是 0，确实没有未读了"
                else -> "${all.size} 个平台都没找到「下一个未读」箭头（这不等于真的没有未读）"
            }
            logAuto("演示：$leftWhy —— 等 ${waitMs / 1000} 秒再看")
            demoRestTask?.let { mainHandler.removeCallbacks(it) }
            val task = Runnable {
                demoRestTask = null
                if (demoActive) batchStep()
            }
            demoRestTask = task
            mainHandler.postDelayed(task, waitMs)
            return
        }

        val next = all.firstOrNull { p ->
            !demoTriedPkgs.contains(p) && p !in demoFinishedPkgs &&
                (cfg.drillMode || !ChatRiskGuard.exhausted(this, p)) &&
                !GreetQuota.exhausted(this, p)
        } ?: run {
            stopDemo("演示停下：$why —— 所有目标平台均已跑完或达今日上限")
            return
        }
        val err = bringTargetToFront(next)
        if (err != null) {
            // 起不来（没装 / 包名写错）：记下来试下一个，别卡死在这一个上
            demoTriedPkgs.add(next)
            logAuto("演示：切到「${labelOf(next)}」失败（$err），跳过这个平台")
            mainHandler.postDelayed({ if (demoActive) demoRotatePlatform("上一个起不来") }, 400L)
            return
        }
        logAuto("演示：$why → 切到「${labelOf(next)}」")
        // 换平台了，上一个平台"已服务过谁"的记录一律作废。
        // 不清 demoServedAt 的话，两个都没配 peerName 的平台会互相拖累：
        // 在 A 回过一条，切到 B 后 5 分钟内的每一条都会被当成"刚回过"跳过。
        demoServedPeer = ""
        demoServedAt = 0L
        // 给系统 2 秒把新 App 顶上来，再继续主循环
        mainHandler.postDelayed({ if (demoActive) batchStep() }, 2_000L)
    }

    fun startBatch(count: Int = config?.batchSize ?: 5) {
        // 演示在自己跑的时候点「连点」：先停演示，再继续开连点。
        // 这一句**必须放在 batchActive 判空之前** —— 演示期间 batchActive 也是 true，
        // 放在后面会被直接 return 掉，用户点了按钮什么都没发生，
        // 而且更危险的那个（代发）还在跑。
        if (demoActive) stopDemo("切到连点，先停掉演示")
        if (batchActive) return
        // 每日 50 硬上限（BOSS / 58）：今天打满就禁止再跑连点（半自动）。
        // 「目标应用」里两个包名都填了、另一个还没满 → 自动切过去继续；都满 / 没法切就拒绝开始。
        val herePkg = rootInActiveWindow?.packageName?.toString()?.takeIf { isTarget(it) } ?: lastTargetPkg
        if (herePkg != null && GreetQuota.isQuotaPkg(herePkg) && GreetQuota.exhausted(this, herePkg)) {
            val msg = "${GreetQuota.labelOf(herePkg)} 今天已打招呼 " +
                "${GreetQuota.used(this, herePkg)}/${GreetQuota.DAILY_LIMIT} 个（${GreetQuota.resetHint()}刷新）"
            if (!switchToQuotaPeer(herePkg, msg)) {
                logAuto("连点没有开始：$msg —— 今天禁止再运行全自动/半自动")
                return
            }
        }
        batchActive = true
        batchLeft = count
        batchWaitStart = 0L
        batchResumeUntil = 0L
        // 新一轮：上一轮"已填过谁"一律作废，否则第二轮一进来就被当成填过而直接跳走。
        batchServedPeer = ""
        logAuto("连点开始：$count 个")

        // **必须先把目标应用拉到前台。**
        // 无障碍能拿到目标 App 的节点（它在 windows 列表里，哪怕是分屏的另一半），
        // 但 dispatchGesture 的手势会落在**有焦点的那个窗口**上。
        // AutoReply 自己在前台时，每一记点击都被自己接走了 ——
        // 表现就是"在本应用里点按钮完全没反应，切到目标 App 里才有用"。
        //
        // 但"拉前台"只在真需要时做：当前前台已经是目标 App（比如你就看着同城），
        // 就不要再 startActivity —— 那会把列表里第一个配置的平台拉起来，
        // 看起来就是"连点自己换了平台"（见 bringTargetToFront 的说明）。
        bringTargetToFront()?.let { logAuto("切到目标应用失败：$it") }

        // 给系统一点时间切过去，切完再开始第一步
        mainHandler.postDelayed({ batchStep() }, 1200L)
    }

    /**
     * 手动切到下一个平台。
     *
     * 为什么从"自动"改成"手动"：连点原来会在"这个平台没有未读了"时自动切到另一个 App。
     * 但"真的没有未读"和"按钮没认出来"在代码里长得一模一样，判错就是当着人来回弹 ——
     * 而切前台恰恰是整套流程里最显眼的动作。这种事交给人决定，代价只是多点一下。
     *
     * @return 一句给人看的结果（面板状态行直接显示）
     */
    fun switchToNextPlatform(): String {
        val list = config?.targetPackages.orEmpty().filter { it.isNotBlank() }
        if (list.isEmpty()) return "没配目标应用：先去设置里填包名"
        if (list.size < 2) return "只配了一个平台，没有可切的"

        // 当前平台：先看正在前台的那个，退而用最近读到的那个
        val here = rootInActiveWindow?.packageName?.toString()?.takeIf { isTarget(it) }
            ?: lastTargetPkg
        val idx = list.indexOf(here)
        // 认不出当前平台（比如现在停在桌面）就从第一个开始
        val next = if (idx < 0) list.first() else list[(idx + 1) % list.size]

        // 已有的 labelOf 走 PackageManager（"同城夜聊"），拿不到再退到 profiles.json 的 label
        val name = labelOf(next).ifEmpty {
            Profiles.forPackage(next)?.label?.takeIf { it.isNotEmpty() } ?: next
        }
        val err = bringTargetToFront(next)
        if (err != null) return "切到「$name」失败：$err"
        logAuto("手动切到「$name」")
        return "已切到「$name」"
    }

    /**
     * 把目标应用弄到前台。返回 null 表示成功，否则是失败原因。
     *
     * **只用 `startActivity`，绝不能用返回键。** 上一版用 `GLOBAL_ACTION_BACK`
     * 想"退出自己、回到上一个应用"，但 AutoReply 是从桌面图标启动的全屏
     * Activity —— 按 BACK 直接退到桌面，把用户的界面整个关掉了，
     * 而且并没有切到目标应用。这是实测出来的错误，别再改回去。
     *
     * `startActivity` 在 Android 10+ 后台会被限制，但**有悬浮窗
     * （SYSTEM_ALERT_WINDOW）权限就豁免**。没权限时它会失败，
     * 那就让用户自己切 —— 反正他本来就要回到目标应用里点发送。
     */
    private fun bringTargetToFront(prefer: String? = null): String? {
        // **隐式调用（连点启动 / 看不到目标界面时）绝不在平台之间横跳。**
        //
        // 之前这里无条件 startActivity(candidates.first())，而 candidates 是
        // 「设置里配置的顺序」。结果：用户在平台 B 上点「连点」→ 列表第一个是平台 A
        // → 直接被拉走。表现就是"连点会自己切到另一个平台，根本看不到它在本平台干活"。
        // 当前前台本来就是某个目标 App 时，什么都不用做 —— 它已经在最前面了。
        //
        // 显式调用（prefer != null，来自「切下一个平台」）不受这个约束：
        // 那是用户明确要求换 App。
        if (prefer == null) {
            val cur = rootInActiveWindow?.packageName?.toString()
            if (cur != null && isTarget(cur)) {
                lastTargetPkg = cur
                return null
            }
            // 连点进行中：只允许回到"这一轮在干的平台"，绝不换成配置里的另一个。
            // 连点跨平台是最难排查的一种混乱 —— 日志里两个平台的会话交替出现，
            // 用户也看不出到底哪一句发到了哪。
            if (batchActive) {
                val here = lastTargetPkg
                // here == null：服务启动后还没见过任何目标界面（刚装完、刚开读屏
                // 就直接点了演示/连点）。这时"不跨平台"无从谈起 —— 一个都没去过，
                // 往下走按配置列表挑第一个才是对的。
                // 原来这里 `?: return "连点中但不知道在哪个平台"` 直接失败，
                // 结果是**第一次点演示必定空转 16 秒然后停下**。
                if (here != null) {
                    val intent = packageManager.getLaunchIntentForPackage(here)
                        ?: return "「$here」启动不了（没装或包名写错）"
                    intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    traceAction("切→$here（连点中，就地接管）")
                    return try {
                        startActivity(intent)
                        null
                    } catch (e: Exception) {
                        "启动 $here 失败：${e.javaClass.simpleName}"
                    }
                }
            }
        }
        val candidates = buildList {
            if (prefer != null) {
                add(prefer)
            } else {
                // 隐式：先回"最近真正读到过的那个平台"，再退到配置列表。
                // 配置列表的顺序是"启动时的选择顺序"，不代表用户此刻在哪。
                lastTargetPkg?.let { add(it) }
            }
            addAll(config?.targetPackages.orEmpty())
            lastTargetPkg?.let { add(it) }
        }.distinct().filter { it.isNotBlank() }

        if (candidates.isEmpty()) return "设置里没填目标应用包名"

        for (pkg in candidates) {
            val intent = packageManager.getLaunchIntentForPackage(pkg) ?: continue
            // **只 NEW_TASK，不带 RESET_TASK_IF_NEEDED。**
            //
            // 2026-12-10 真机（720x1600 那台）：用户停在「知性的小溪流」的聊天页里点
            // 「开始演示」，程序把他拉回**消息列表**，列表上找不到可识别的未读角标
            // （这台的红点不进无障碍树），演示当场停下 —— 然后单条自动回复照样把
            // 草稿填进输入框，看起来就是"能填、但没人点发送"。而在 1080 那台能跑，
            // 只是因为那台的列表角标是文字、读得到，程序自己能点进去。
            //
            // RESET_TASK_IF_NEEDED 的语义是"把这个任务重置到根 Activity"，
            // 也就是**每次点演示都把目标 App 踢回首页**。去掉它之后，NEW_TASK
            // 启动一个已存在的任务会把它带到前台并**保留原来的栈顶** ——
            // 用户停在哪个会话，演示就在哪个会话就地接管。
            //
            // 这条对"从列表进不去"的平台是唯一能用的路（BOSS 那种没有可读未读标记的
            // 平台同理），所以不能靠 `listUnread` 配得全来兜。
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            traceAction("切→$pkg")
            return try {
                startActivity(intent)
                null
            } catch (e: Exception) {
                "启动 $pkg 失败：${e.javaClass.simpleName}"
            }
        }
        // 一个都启动不了 —— 最常见的原因是设置里填的是应用名而不是包名
        return "启动不了 ${candidates.joinToString("/")}：设置里要填包名（如 com.huwei.fox），不是应用名"
    }

    fun stopBatch(note: String = "连点已停止", watch: Boolean = false) {
        invalidateReplyReads()
        // 演示跟连点共用 batchActive 这个心跳。从面板「停止」进来的是本函数，
        // 所以这里必须把演示状态一起清掉（clearDemoState 里已把 demoActive 置 false，
        // 不会再递归回 stopDemo）。
        if (demoActive) clearDemoState()
        batchActive = false
        batchLeft = 0
        batchWaitStart = 0L
        batchServedPeer = ""
        // 收工后要不要继续观察：只在"暂时没有新未读"这条路上开。
        // 名额用完 / 用户点停止 / 平台不支持这些情况一律关掉 ——
        // 否则点了「停止」，十秒后它自己又动起来，那是惊吓不是功能。
        batchResumeUntil = if (watch) {
            SystemClock.elapsedRealtime() + BATCH_RESUME_WINDOW_MS
        } else {
            0L
        }
        batchWatchdog?.let { mainHandler.removeCallbacks(it) }
        batchWatchdog = null
        // 没发完的断句一起丢掉：停下来了就不该再往任何会话里填东西
        com.autoreply.app.core.guard.DraftQueue.clear()
        logAuto(note)
    }

    private fun batchStep() {
        if (!batchActive || batchReadEpoch != null) return
        // 主循环"活着"的痕迹：心跳拿它区分「没人排下一步」和「正在自己重试」。
        stepAt = SystemClock.elapsedRealtime()
        val cfg = config ?: return
        // 演示的闸门在这里查，而不是只在发送后：卡在"找不到发送按钮"的那次
        // 永远不会走到发送后，只有时长能把这种"看起来在跑、其实没动"收掉。
        if (demoActive) {
            if (!demoGuardOk()) return
        } else if (batchLeft <= 0) {
            stopBatch("连点结束：这一轮处理完了")
            return
        }
        if (autoRunning) {
            // 回调丢了就强制复位，别让整条连点死在这里
            val waited = SystemClock.elapsedRealtime() - autoStartedAt
            if (waited > AUTO_STUCK_TIMEOUT_MS) {
                autoRunning = false
                logAuto("上一步超时（${waited / 1000} 秒没有回调），已强制复位，继续往下走")
            } else {
                // **这个 return 必须带重新排队，否则整条链就断在这里。**
                //
                // 连点的主循环靠"你点发送"叫醒，演示靠自己的 postDelayed；
                // 一旦在这里静默 return，两条链都没有下一个人 —— 永久停摆，
                // 而且**一行日志都不会多**。
                //
                // 真机 2026-12-05 就是这样踩的：点「开始」那一刻，L1 刚收到通知
                // 正在生成（autoRunning=true，14 秒前刚 log 过「提问」），
                // 演示第一下 batchStep 撞上就死了。用户看到的是
                // 「开了全自动，草稿还是躺在输入框里等我自己点发送」。
                noteStepWait("等上一步生成完", waited)
                mainHandler.postDelayed({ batchStep() }, STEP_RETRY_MS)
                return
            }
        }

        // 统一处理「看不到目标界面」的所有情况：
        //   1. AutoReply 自己在前台（手势会被它接走）
        //   2. 系统的「AutoReply 想要打开同城夜聊」确认框在最上层
        //   3. 应用切换动画还没结束
        //
        // **这三种都不该立刻 stop。** 之前只在第 1 种上等待，第 2 种
        // （那个确认框）会直接落到下面的 targetRoot()==null → 停止，
        // 日志表现就是"连点开始"后隔 1 秒"连点停止：目标界面不在前台"。
        val root = targetRoot()
        if (root == null) {
            frontFailCount++
            if (frontFailCount > 25) {
                // **16 秒都拉不回来，得说清是哪一种「看不到」** —— 三种处理完全不同：
                //  · 停在桌面 → 系统把 App 顶下去了 / 拦了后台启动（MIUI 常见，且没弹窗）
                //  · 停在别的 App → 有东西抢焦点
                //  · 前台是 null → 服务没绑上
                // 原来一律"请确认目标应用在前台"，用户看了也不知道从哪下手。
                val cur = rootInActiveWindow?.packageName?.toString()
                val onDesk = cur == null || cur == "com.miui.home" ||
                    cur == "com.android.launcher3" || cur.endsWith(".launcher")
                val why = if (onDesk) {
                    "整机在桌面（$cur），**不是停在会话列表页** —— 所以列表兜底在这条路上用不上。" +
                        "两种可能：系统把目标 App 顶下去了，或者拦了后台启动" +
                        "（MIUI 的「后台弹出界面」没开时 startActivity 会静默失败，连询问框都不弹）。"
                } else {
                    "前台是「$cur」。"
                }
                stopWork(
                    (if (demoActive) "演示停下：" else "连点停止：") +
                        "16 秒内看不到目标界面。${why}\n窗口轨迹（新→旧）：\n" +
                        windowTrace(10).joinToString("\n") { " · $it" }
                )
                // **顺手上报一份现场。** 界面上它只是一句话（而且四格马上会被挤掉），
                // 但面板上那条能带着窗口轨迹 + 60 行日志尾 —— "整机被顶到桌面"
                // 这种形态，只有现场包能说清是谁顶的。去重 24h ≤3 条，刷不爆。
                config?.let { c ->
                    runCatching {
                        Diag.fail(
                            this, c, "TARGET_LOST",
                            "16 秒内看不到目标界面（前台=$cur）",
                            JSONObject().put("win", cur ?: "null").put(
                                "trace",
                                JSONArray().apply { windowTrace(10).forEach { put(it) } },
                            ),
                        )
                    }
                }
                return
            }
            if (frontFailCount == 1) {
                val err = bringTargetToFront()
                // 这句是给"看不到目标界面"配的现场，三种原因长得完全一样：
                //   前台就是这个平台 → 是 isTarget 判错了（配置或 profiles 的问题）
                //   前台是 null      → 拿不到窗口（服务没绑上 / 权限）
                //   前台是别的       → 有东西在抢焦点（弹窗、输入法、别的 App）
                // 只有包名能区分这三者，没有它只能靠猜。
                logAuto(
                    "看不到目标界面：前台是「${rootInActiveWindow?.packageName ?: "null"}」，" +
                        "可见窗口 ${windows?.size ?: 0} 个"
                )
                logAuto(
                    when {
                        err == null -> "正在切到目标应用…（若弹出询问请选「始终允许」）"
                        else -> "请手动切到目标应用：$err"
                    }
                )
                // **顺带把最近几次窗口切换写进日志。**
                //
                // 界面上只有 4 格，这几行马上会被下面的「还看不到目标界面」挤掉 ——
                // 但 [RunLog] 会一行不落地写进 `files/log/run-*.log`。
                // 「谁把它顶到桌面」只能从这里看出来：桌面、输入法、系统弹窗
                // 都不是目标平台，事件进来时历来在 isTarget 那行就被丢了。
                val trace = windowTrace(6)
                logAuto(
                    "最近的窗口切换（新→旧）：" +
                        if (trace.isEmpty()) "（一条都没有 —— 服务可能刚被系统重新绑定）"
                        else "\n" + trace.joinToString("\n") { " · $it" }
                )
                // **切完 0.8 秒回看一眼：到底切过去没有。**
                //
                // 「正在切到目标应用…」这句话只说明 startActivity 没抛异常，
                // **不代表系统真的切了**：MIUI 关掉「后台弹出界面」时，后台启动
                // 会被静默丢弃（连询问框都不弹），startActivity 照样返回成功。
                // 720 那台的表现就是这句话之后一直等到 16 秒才报超时 ——
                // 用户以为它在等动画，实际早就被拒了。
                // 回看一眼就能把 16 秒的悬案变成 1 秒的结论，且不动任何行为
                //（不改判定、不重试、不切平台，只是说一句话）。
                mainHandler.postDelayed({
                    if (!batchActive) return@postDelayed
                    val after = runCatching { rootInActiveWindow?.packageName?.toString() }.getOrNull()
                    if (after == null || !isTarget(after)) {
                        logAuto(
                            "切了 ${SWITCH_VERIFY_MS} 毫秒，前台还是「${after ?: "null"}」" +
                                " —— 这次启动被系统拦了，不是还在等动画。" +
                                "去系统设置里给「${getString(R.string.app_name)}」开「后台弹出界面」和「自启动」"
                        )
                    }
                }, SWITCH_VERIFY_MS)
            } else if (frontFailCount == 8) {
                // 第 8 次（约 6 秒）还没看到，多半是那个确认框在等用户点
                logAuto("还看不到目标界面 —— 如果屏幕上有「想要打开同城夜聊」的询问，请点打开并勾选始终允许")
            } else if (frontFailCount % 8 == 0) {
                logAuto("等待目标界面…还剩约 ${(25 - frontFailCount) * 8 / 10} 秒")
            }
            mainHandler.postDelayed({ batchStep() }, 800L)
            return
        }
        frontFailCount = 0

        val profile = Profiles.forPackage(root.packageName?.toString() ?: "") ?: run {
            stopWork("这个平台没有配置（profiles.json 里没有它的包名）")
            return
        }
        // 每日 50 硬上限（BOSS / 58）：今天打满的当天禁止再跑全自动/半自动，次 9:00 才刷新。
        // 搜索模式（BOSS 搜索 / 58 搜索）由各自的 step 处理（先查回复、再切另一个平台），这里只管会话模式。
        if (GreetQuota.isQuotaPkg(profile.pkg) && GreetQuota.exhausted(this, profile.pkg) &&
            !(demoActive && (bossSearchPlannedFor(cfg, profile.pkg) || wubaSearchPlannedFor(cfg, profile.pkg)))
        ) {
            val msg = "${GreetQuota.labelOf(profile.pkg)} 今天已打招呼 " +
                "${GreetQuota.used(this, profile.pkg)}/${GreetQuota.DAILY_LIMIT} 个（${GreetQuota.resetHint()}刷新）"
            if (switchToQuotaPeer(profile.pkg, msg)) return
            stopWork("$msg —— 今天禁止再运行全自动/半自动")
            return
        }
        // 交友 / 聊赚平台每日硬上限（仅拦全自动演示，演练豁免；满额先试切平台、切不了就停）。
        if (demoActive && !cfg.drillMode && ChatRiskGuard.exhausted(this, profile.pkg)) {
            val msg = "${ChatRiskGuard.labelOf(profile.pkg)} 今天全自动演示已达上限 " +
                "${ChatRiskGuard.used(this, profile.pkg)}/${ChatRiskGuard.limitOf(profile.pkg)} 条" +
                "（${ChatRiskGuard.resetHint()}刷新）"
            stopOrRotateChatQuota(profile.pkg, msg)
            return
        }
        // 全自动演示的每小时硬上限（手动点「生成下一条 / 换一句」或半自动连点不在此受限）。
        if (demoActive && !cfg.drillMode && !ChatRiskGuard.isExemptPkg(profile.pkg)) {
            val pacerSt = PacerGuard(this, cfg).status()
            if (pacerSt.usedThisHour >= pacerSt.hourlyCap) {
                stopDemo(
                    "演示停下：本小时已达上限 ${pacerSt.hourlyCap} 条（防风控限流，下小时再跑；手动点「生成下一条 / 换一句」仍可继续）"
                )
                return
            }
        }
        // 平台已经在页面上报警（限流/验证/发送失败）—— 一步都不要再走。
        // 放在最前面：后面每一个动作（生成、填草稿、点下一个未读）都是"对外行为"。
        if (haltIfRiskBanner(root, cfg)) return
        // 剪贴板交付靠人粘贴、人点发送，没有"检测到发送 → 自动切下一个"这条链，
        // 连点在这里只会空转。明确停掉并说清该用什么，比让它撞墙好。
        // 演示模式同理，而且它更没得救：剪贴板模式下草稿根本不在输入框里，
        // 「输入框有字才点发送」这道闸永远过不去。
        if (cfg.clipboardOnly || profile.clipboardPreferred) {
            stopWork(
                if (demoActive) "演示停下：这个平台走剪贴板交付，没法代发（草稿不在输入框里）"
                else "剪贴板模式不连点：生成后回聊天页长按粘贴、自己点发送，" +
                    "要处理下一个会话请手动切过去再点「生成下一条」"
            )
            return
        }
        // 会话列表读不到的平台（他趣：整棵树被 noimp 摘掉）根本没有"下一个未读"可点，
        // 连点在这里只会白转三圈然后报"所有平台都没有未读了"。
        // 直接说清楚，比让它自己撞墙好。
        //
        // 注意：他趣现在**不再**走上面那条剪贴板分支（读降级、写走输入法），
        // 所以这句话要指向"手动逐个处理"，不能再让人去开剪贴板开关。
        // 58 同城搜索模式是例外：这个仓库还没配 58 的会话字段（只配了搜索/详情/投递成功），
        // 但它本来就不进聊天框 —— 由下面的 wubaSearchStep 接管，不在这里拦。
        if (profile.message.isEmpty() && !(demoActive && wubaSearchPlannedFor(cfg, profile.pkg))) {
            stopWork("这个平台读不到会话列表（他趣这类），连点和演示都用不了 —— 手动点「生成下一条」，发完自己切下一个会话")
            return
        }

        // ---- BOSS「搜索并打招呼」：演示里的另一条主循环 ----
        //
        // 条件四半：演示在跑（上面已判）+ 插件项勾了 + 平台在作用域内 + 关键词非空
        //（后三半都在 bossSearchPlannedFor 里，走的是 featureOn 那条按平台算的闸）。
        // 缺任何一半都不走：尤其不能只判 feature(...)，那会让别的平台也去点搜索框。
        if (demoActive && bossSearchPlannedFor(cfg, profile.pkg)) {
            bossSearchStep(root, profile, cfg)
            return
        }

        // ---- 58 同城「搜索并投递」：演示里的另一条主循环 ----
        //
        // 和 BOSS 同样四半（demoActive + 插件项 + 平台作用域 + 关键词非空，都在
        // wubaSearchPlannedFor 里）。排在消息/聊天判据之前：58 点「申请职位」不进对话框、
        // 只弹「投递成功」，整个流程不经过会话页。
        if (demoActive && wubaSearchPlannedFor(cfg, profile.pkg)) {
            wubaSearchStep(root, profile, cfg)
            return
        }

        // ---- 先确认"现在是不是在聊天里" ----
        //
        // 演示开始时用户很可能就停在会话**列表**上；发完一条退回列表也一样。
        // 这一步不能省，因为列表页上：
        //   · 每行最后一条消息会被当成"会话内容"读出来（列表里也有文本节点）
        //   · 按输入框算出来的坐标会落在某个列表行上 —— 点下去就是**跳走**
        // 真机 2026-12-05 用户看到的「草稿填了、没发出去、还直接退出了会话」
        // 就是这两件事叠在一起。
        if (!NodeQuery.hasComposer(root, profile)) {
            // 到列表页了 —— 只可能是「开始演示时就停在列表上」或者用户自己切过去的。
            // 运行中演示不再主动回列表（见 batchStep 尾部），所以这里只负责"进去"。
            val listRoots = allTargetRoots().filter { it.packageName?.toString() == profile.pkg }
                .ifEmpty { listOf(root) }
            // 先按红点找（准）；找不到再退一步按「最上面一行」兜底（这台设备读不到红点）。
            var row = listRoots.firstNotNullOfOrNull { NodeQuery.listUnreadRow(it, profile) }
            if (row == null) {
                row = listFallbackRow(listRoots, profile)
            }
            if (row == null) {
                val leftOnList = listRoots.firstNotNullOfOrNull {
                    NodeQuery.listUnreadCount(it, profile)
                }
                if (profile.listItem.isEmpty()) {
                    logAuto("现在停在会话列表页（这个界面没有输入框）—— 这个平台没配 listItem，没法从列表进入未读会话")
                    stopDemo(
                        "演示停下：停在会话列表页。先点开一个未读会话再点「开始演示」；" +
                            "或把列表行的 id 配进 profiles.json 的 listItem、未读角标配 listUnread，" +
                            "之后演示就能自己从列表点进去"
                    )
                } else {
                    // 数得出几行、和一行都数不出来，是两种完全不同的故障。
                    // 前者多半是角标没配（或翻到了没有未读的那一屏），
                    // 后者是 listItem 本身没命中 —— 说清楚，别让用户去猜。
                    //
                    // `leftOnList` 是**带红点的行数**，不是命中行数。原来这里写
                    // 「命中 N 行」害过一次：720 那台报「列表上有 0 行」，用户以为
                    // 列表是空的，其实 cl_content 一行行都命中了，只是这台的红点
                    // 压根不进无障碍树。判据和文案必须说同一件事。
                    logAuto(
                        "会话列表页上没找到带「未读」标记的行" +
                            (if (leftOnList == null) "（listItem 一行都没命中）"
                            else "（带红点的行：$leftOnList）")
                    )
                    stopDemo(
                        if (leftOnList == null)
                            "演示停下：listItem 没命中任何一行 —— 先「抓取界面」看一眼列表页的行容器 id " +
                                "还是不是配置里那个；也可以手动点进一个会话，再点「开始演示」，演示就地接管"
                        else
                            "演示停下：列表页上没有可识别的未读角标 —— listUnread 配的 id 在这台设备上一行都没命中。" +
                                // 兜底试过几次也要说：不然用户以为程序一次都没试。
                                // 0 次 = 没走这条路（非演示 / 没配 listItem），不能写成"试了 0 次"。
                                (if (listFallbackTry > 0)
                                    "已经按「最上面一行」试过 $listFallbackTry 次（连续点到同一个会话就停了）。"
                                else "") +
                                "两条路：① 手动点进一个会话，再点「开始演示」，演示会就地接管（不用列表）；" +
                                "② 抓一份这台设备的会话列表 dump，按它的红点重配 listUnread"
                    )
                }
                return
            }
            val rowName = NodeQuery.listRowName(row, profile)
            if (!clickListRow(row)) {
                stopDemo("演示停下：找到了会话行，但点击没派发出去（检查无障碍手势权限）")
                return
            }
            // 兜底进来的那行不一定带红点，文案不能写"未读会话"（再说一遍谎就没人信日志了）。
            logAuto("在会话列表页点开${if (rowName.isEmpty()) "一个会话" else "「$rowName」"}，等它渲染…")
            enterChatFromList(attempt = 1)
            return
        }

        // 当前会话如果还有对方没被回过的消息，先处理它，别急着切走 ——
        // 否则一按连点就把眼前这条跳过去了
        var messages = NodeQuery.readMessages(root, profile)
        val peer = NodeQuery.peerName(root, profile)

        // ---- 演示：刚切进来的会话，消息区可能还没渲染出来 ----
        //
        // 2026-12-10 真机（同城夜聊）：点了「全自动」，会话一个接一个被点过去，
        // 草稿一条都没有 —— 用户的原话是「不等待输入框粘贴进回复之后就会切换到下一条」。
        // 形状是「点箭头 → 读消息 → 读到 0 条 → 判『这个会话不用回』→ 又点箭头」。
        //
        // **读空 ≠ 没有消息**（同一条判据见 readMessages 的注释与 MEMORY）：
        // 刚换会话时消息区还在渲染，隔一秒再读就有了。所以空读**先重读**，
        // 不许立刻判死；重读到上限才往下走（并留一行说明为什么跳过）。
        if (demoActive) {
            if (messages.any { it.fromOther }) {
                demoEmptyRetry = 0
            } else if (messages.isEmpty() && demoEmptyRetry < DEMO_EMPTY_RETRY_MAX) {
                demoEmptyRetry++
                logAuto(
                    "演示：这个会话一条消息都没读出来，等它渲染再看一眼" +
                        "（第 $demoEmptyRetry/$DEMO_EMPTY_RETRY_MAX 次）"
                )
                mainHandler.postDelayed({ if (demoActive && batchActive) batchStep() }, 1_200L)
                return
            } else if (messages.isNotEmpty()) {
                // **读到消息、却没有对方的话** —— 和「一条都没读到」是同一种失败。
                //
                // 爱聊的 `#system_info` 灰框和平台引导卡都插在列表**尾部**，
                // 而 readMessages 会先滚到底 —— 看到的就是那堆卡，对方那句在上一屏。
                // 不救的话，往下会写「读到 N 条，最后一句是我方说的」然后切走，
                // 用户看到的就是「有灰框就不回」。
                //
                // 与 ReplyRunner 走同一个 NodeQuery.searchPeerWord（一份实现两处调用）：
                // 两边各写一遍的话，一处改成 5 页、另一处还是 2 页，
                // 症状会变成「点生成能回、演示照样跳」，而两边日志都正常。
                val unreadHere = NodeQuery.unreadLeft(root, profile)
                val noticesHere = NodeQuery.noticeCount(root, profile)
                if ((unreadHere ?: 0) > 0 || noticesHere > 0) {
                    val epoch = replyReadEpoch
                    val windowId = root.windowId
                    batchReadEpoch = epoch
                    var current: AccessibilityNodeInfo = root
                    replyReadDelay.start({ result ->
                        if (batchReadEpoch == epoch) batchReadEpoch = null
                        if (isReplyReadCurrent(epoch) && batchActive && demoActive) {
                            val found = result.getOrNull()
                            if (found == null) {
                                // Do not continue on the new chat as if it were the old one.
                                stopWork("回读期间会话已切换或读取失败，已停止本轮")
                            } else if (demoGuardOk()) {
                                if (found.hasPeerWord) {
                                    logAuto("已自动上滑 ${found.pages} 页找到对方的话")
                                } else {
                                    logAuto("读消息现场：${NodeQuery.readScene(current, profile, found.messages)}｜上滑 ${found.pages} 页")
                                }
                                continueBatchChat(current, profile, peer, found.messages)
                            }
                        }
                    }) {
                        NodeQuery.searchPeerWord(root, profile, messages) {
                            replyReadDelay.after(250L) {
                                resumeReplyRoot(epoch, windowId, profile, peer, messages)
                            }?.also { current = it }
                        }
                    }
                    return
                }
            }
        }

        continueBatchChat(root, profile, peer, messages)
    }

    private fun continueBatchChat(
        root: AccessibilityNodeInfo, profile: PlatformProfile, peer: String, initial: List<ChatMessage>,
    ) {
        val dedup = com.autoreply.app.core.guard.ReplyDedup(this)
        var messages = initial
        // 对方插话 → 已经拆好、还没轮到发的后几段立刻作废。
        //
        // 场景：我的回复被拆成 2~3 段，第 1 段刚发出去，对方就说了新话。
        // 这时再把第 2 段填进去，答的是**上一句**，看起来像没在听。
        // 清空之后会针对对方的新话重新生成。
        // 同一条保护（见 maybeAutoReplyOnChange）：填入后 8 秒内读到的那条
        // "对方消息"多半就是生成时用的那条，不是新插话。
        val justFilled = lastFillAt > 0L &&
            SystemClock.elapsedRealtime() - lastFillAt < 8_000L
        if (!justFilled && com.autoreply.app.core.guard.DraftQueue.size() > 0 &&
            messages.lastOrNull()?.fromOther == true
        ) {
            com.autoreply.app.core.guard.DraftQueue.clear()
            logAuto("对方插话：丢掉还没发的分段，按新话重新生成")
        }
        // 每一步都留一行：出问题时能看出"卡在谁身上、还剩几个"，
        // 而不是只看到一句"已写入"反复出现。
        //
        // 带上顶栏未读数（同城的 `#tv_unread_count`）：这是**唯一**能把
        // 「真的没有未读了」和「我没找到入口」分开的东西。没有它，
        // 用户只能看着列表上的红点怀疑程序坏了（2026-12-05 真机）。
        val left = NodeQuery.unreadLeft(root, profile)
        val leftTxt = if (left == null) "" else " · 顶栏还剩 $left 条未读"
        if (demoActive) {
            logAuto("演示：已发 $demoSent/$demoLimit · 「${peer.ifEmpty { "（读不到昵称）" }}」$leftTxt")
        } else {
            logAuto("连点：剩 $batchLeft 个 · 「${peer.ifEmpty { "（读不到昵称）" }}」$leftTxt")
        }

        // ---- 「最后一句是我方说的」只有**到底了**才算数 ----
        //
        // 2026-12-13 真机（新设备）：切进一个会话后程序上滑找过对方的话
        // （searchPeerWord / 平台自己把列表停在半路），接着往下滑**没到底**就停住 ——
        // 读到的最新一条是我方那条，它下面还有一条平台代发的招呼（「来自缘分小助手」）
        // 没进视口。于是 lastOther 指向更早那句、被去重判成「已经回过」，
        // 这个明明还能回的会话就被跳过去了。
        //
        // 判据只能是「末条是我方」这一个形状：末条是对方时本来就要回，不用多滚一次。
        // 而且必须走 readBottomTail —— 它会清掉 2 秒节流。上滑刚刷新过 lastScrollAt，
        // 默认这次读取根本不滚，读数一模一样、日志也看不出异常。
        if (batchActive && !justFilled && messages.isNotEmpty() && !messages.last().fromOther) {
            val tail = NodeQuery.readBottomTail(root, profile) { targetRoot() }
            if (tail.any { it.fromOther }) {
                // 这里不重取 root：本函数上面第 3523 行的 readMessages 本来就会滚到底，
                // 之后一直用同一个 root —— 同一窗口的节点树是原地更新的。
                messages = tail
                logAuto(
                    "末条是我方 → 滚到底又看到 ${tail.count { it.fromOther }} 条对方的话" +
                        "（含平台代发招呼），这个会话不跳过"
                )
            }
        }

        val lastOther = messages.lastOrNull { it.fromOther }
        val pendingHere = lastOther != null &&
            !dedup.isDuplicate(
                peer, lastOther.text, System.currentTimeMillis(),
                selfText = messages.lastOrNull { !it.fromOther }?.text.orEmpty(),
            )

        // 演示：当前会话**又来了对方的新消息**（最后一条是对方发的）就留下来再回一句，
        // 不急着切下一个会话（2026-12-16 用户要求：「哪怕在当前的会话多发一句」）。
        // 只有「当前会话没有等我们回的新话」时，才按「一个会话只回一条」跳过并切下一个 ——
        // 否则对方秒回一次整场演示会停在一个人身上（原来的一刀切做法）。
        //
        // 两条判据：读得到昵称就按昵称认人；读不到（profiles.json 没配 peerName）
        // 就只能按时间 —— 同一平台 5 分钟内不再回。宁可少回一条，
        // 也不要对着同一个人连发两句，后者在演示里最难解释。
        val peerSpokeAgain = messages.lastOrNull()?.fromOther == true
        val demoSkip = demoActive && !peerSpokeAgain && when {
            peer.isNotEmpty() -> peer == demoServedPeer
            else -> demoServedAt > 0L &&
                SystemClock.elapsedRealtime() - demoServedAt < DEMO_SAME_PEER_GUARD_MS
        }
        // 连点（只填草稿、不代发）：同一个会话这一轮只填一次。
        // 填完等用户点发送（20 秒看门狗），到点没发就跳过它 —— 而"跳过"必须是
        // **切到下一个会话**，不是对同一个会话再填一遍：框里还留着上一句，
        // 重读会被「输入框已有内容，不覆盖」挡住，接着 12 秒看门狗每踢一次就重来一遍，
        // 永远卡在这一个会话上（2026-12-26 模拟器实测）。
        val batchSkip = !demoActive && batchActive && peer.isNotEmpty() && peer == batchServedPeer

        if (pendingHere && !demoSkip && !batchSkip) {
            // 这个会话又有话要接了 —— 冷却的等待结束了（下一次找不到箭头再重新进）。
            if (demoActive) leaveDemoCool("这个会话又来了新消息")
            // 在生成前就记下来，而不是等发送确认之后：
            // 填入即视为"这个会话已经服务过"，下一轮 batchStep 就不会再回它。
            if (demoActive) {
                demoServedPeer = peer
                demoServedAt = SystemClock.elapsedRealtime()
            } else {
                batchServedPeer = peer
            }
            runAuto(null, manual = true) { r -> afterBatchFill(r) }
            return
        }

        if (!demoActive && batchSkip) {
            // 必须留一行：否则用户看到日志里"连点：剩 N 个 · 「某人」"之后直接跳到下一个，
            // 会以为这个会话被跳过了。
            logAuto("这个会话这一轮已经填过草稿了，换下一个（不重复生成）")
        }

        // 演示：这条不生成 → **必须留一行「为什么」**。
        //
        // 这是整个循环里唯一不留痕迹的出口。没有它，界面上看到的就是
        // "一个会话接一个会话地切"，日志里只有一行行「演示：已发 N/M · 昵称」，
        // 分不清是「没读到消息」「读到了但最后一句是我方说的」还是「刚回过一条」——
        // 三种原因的处置完全不同（等渲染 / 加选择器 / 正常跳过），只能靠猜。
        if (demoActive) {
            val why = when {
                lastOther == null && messages.isEmpty() ->
                    "消息区一条都没读出来（重读了 $DEMO_EMPTY_RETRY_MAX 次仍是空的）"
                lastOther == null ->
                    "读到 ${messages.size} 条，最后一句是我方说的"
                demoSkip -> "这个会话刚替它回过一条（对方没有新消息）"
                else -> "最后那句已经回过（30 分钟内不重复）"
            }
            logAuto("演示：这个会话不生成 —— $why，去看下一个")
        }

        // **切会话之前，框里不能留着字。**
        //
        // 两个后果，都是最难解释的那种：
        //   · `commitText` 是**插入**不是覆盖 —— 下一段会接在旧字后面，变成
        //     「上一句 + 这一句」连在一起发出去；
        //   · 或者就这么把一条写好的回复丢在**别人的对话框**里，谁也发不出去。
        //
        // 2026-12-07 真机就是这么停在"一整句躺在框里、程序不动"上的。
        // 框里有字就先把它处理掉（是我们写的那句就发出去，见 demoSendWhatIsThere）；
        // 认不出是谁写的就往下走，绝不覆盖。
        if (demoActive) {
            if (demoBoxHasText(root, profile) &&
                demoSendWhatIsThere("切下一个会话之前，输入框里还留着字")
            ) return
        }

        // 点之前重新取一次根节点：上面 readMessages 会把列表滚到底，
        // 之前那个 root 可能已经过期（子节点被回收），在过期的树上找按钮会"找不到"。
        val clickRoot = targetRoot() ?: root
        // 用**所有**窗口去找那个按钮：它有时挂在同一个 App 的另一个窗口里
        // （浮层 / 悬浮按钮），只搜 targetRoot() 会"明明看得见却找不到"。
        // 只看**当前这个平台**的窗口。同时配了同城和心遇时，
        // allTargetRoots() 会把另一个 App 的窗口也列出来（它在 windows 里，
        // 只是不在前台）—— 在那棵树上找到的按钮，坐标落在前台 App 上，
        // 点下去是乱点，还可能把会话切到别的平台去。按包名过滤掉。
        val roots = allTargetRoots().filter { it.packageName?.toString() == profile.pkg }
            .ifEmpty { listOf(clickRoot) }
        // 点之前留一份指纹：读不到昵称的平台靠它判断"到底换没换会话"（见下方校验）。
        val beforePrint = NodeQuery.sessionPrint(clickRoot, profile)
        val clicked = NodeQuery.clickNextUnread(
            roots, profile,
            tap = { n -> com.autoreply.app.platform.TextWriter.tapNode(this, n) },
            onNote = { note -> logAuto(note) },
        )
        if (!clicked) {
            // **「找不到下一个未读按钮」不等于「没有未读消息」** ——
            // 这类按钮通常只在"还有别的未读会话"时才出现，
            // 当前会话本身没处理完时它也是不显示的。
            // 不确认就换台，就会出现"这边还有话没接，程序已经跑去开另一个 App"。
            // **「还有没接的话」= 对方的话还没处理过**（pendingHere），不是「最后一条是对方发的」。
            // 2026-12-25 模拟器实测：安全模式只读（或 30 分钟去重命中）时 pendingHere=false，
            // 消息已被 dedup.mark 标成处理过；若只看 fromOther，这里会一直判「还有没接的话」，
            // 每 3 秒空转一次、永不让位（「七月」会话空转了 2 分钟）。
            val lastIsOther = messages.lastOrNull()?.fromOther == true && pendingHere
            val alreadyHandled = com.autoreply.app.core.guard.DraftQueue.size() > 0 ||
                SystemClock.elapsedRealtime() - lastFillAt < 60_000L
            // 演示：这个会话已经回过一条（对方没有新消息了，所以 demoSkip 生效），
            // 没有新话就按「一个会话一条」往下切；不排除的话这里会白等 3×3 秒。
            if (lastIsOther && !alreadyHandled && platformWait < 3 && !demoActive) {
                platformWait++
                logAuto("当前会话还有没接的话，先不换台（第 $platformWait 次确认）")
                mainHandler.postDelayed({ batchStep() }, 3000L)
                return
            }
            platformWait = 0

            // 刚发完那一下，「下一个未读」按钮常常还没重新出现：
            // 列表在重排，或者这个按钮只在"确实还有别的未读"时才渲染出来。
            // 原来这里立刻判"没有未读了"→ 切平台 → 收工，
            // 于是连点在你点完发送的一两秒内就结束了 ——
            // 表现正是「我发了，它不往下走」。
            // 冷却中**不再走**那三次短重试：它们是给"刚发完、列表还在重排"的约 7 秒窗口
            // （1.2 / 2.4 / 3.6 递增）。冷却的节奏由 enterDemoCool 的退避管（4~20 秒），
            // 不跳过的后果是真机上看到每轮冷却都先刷三行「稍等再看」，退避也被拖成 7 秒起
            // （2026-12-07 本机实测）。
            if (demoCoolStart == 0L && nextMiss < nextMissLimit) {
                nextMiss++
                logAuto("没看到「下一个未读」，稍等再看（第 $nextMiss 次）")
                // 1.2 / 2.4 / 3.6 秒递增：发送后列表重排最多也就这几秒。
                // 再等不到不是"坏了"，是这一轮真没别的未读了 —— 交给下面的冷却，
                // 所以这里不需要把窗口拉得特别长（拉长了用户只会看到它在空转）。
                mainHandler.postDelayed({ batchStep() }, 1_200L * nextMiss)
                return
            }
            nextMiss = 0

            // ---- 演示：找不到「下一个未读」入口 → 冷却待命，不回列表 ----
            //
            // 同城右下角那颗 `>>` 悬浮球**本身就是未读的存在证明**：还有别的
            // 未读会话它才挂出来，没有就消失。所以一直留在会话页、用箭头换会话，
            // **不回列表** —— 回列表要按一次返回，返回按多了就直接退出 App；
            // "程序把我的聊天关了"是最难解释的那种副作用
            // （2026-12-06 用户明确要求：箭头不在就等于没有未读）。
            //
            // **措辞必须留余地**：2026-12-06 那份 dump 里那颗球**压根不在无障碍树里**
            // （右下角 `#fl_bannner` 是个三页轮播，一页广告、一页才是球），
            // 而屏幕上它明明就在。所以不能说"这个平台没有未读了"——
            // 那是把"我看不到"说成"它不存在"，用户看着球会以为程序坏了。
            if (demoActive) {
                // **箭头不在，有两种完全不同的原因。** 分开处理，别混成一句"做完了"。
                //
                // 2026-12-06 两份 dump 对比出来的事实：同城的快捷回复条
                //（`#fastreplyview`，那颗球就挂在它里面）**在框里有字时整体 hidden** ——
                // `[754,1768,1050,1856]` → `[1050,1862,1050,1862] hidden`。
                // 也就是说"框里还留着我们没发出去的回复"和"真的没有别的未读了"
                // 画面上长得一模一样（都是箭头不见了），而两者的处理**完全相反**：
                //   · 框里有字 = 上一条根本没发出去 → 停下并说清（发一条空气泡是撤不回的）
                //   · 框里没字 = 这一轮真没别的未读了 → **冷却待命**，不是结束
                //
                // 冷却这条是用户 2026-12-07 点出来的：「重新出现下一个会话的时候，
                // 就不会自动再点击下一个会话」。原来这里直接 stopDemo，
                // 而"对面几分钟后才回"是这个平台的常态 —— 于是新会话永远等不到自动切。
                // **「右端是发送键」只有在框里真有字时才算"留着没发"。**
                // 有些平台的发送键**恒常可见**（有 id、有文案，就是一个普通按钮），
                // 那一格和框里有没有字无关 —— 只看形状会把"已经发完、框是空的"
                // 也判成"上一条没发出去"，然后在这条分支上来回打转。
                // 输入框读得到就**以内容为准**，读不到（摘出无障碍树的那类平台）
                // 才退回形状 —— 但形状只能证明"这一排右端空出了一格"，
                // 不能证明"框里有字"（见 [demoBoxHasText]）。
                val tail = NodeQuery.inputRowTail(root, profile)
                if (tail == NodeQuery.InputRowTail.SEND && demoBoxHasText(root, profile)) {
                    // **框里还留着没发出去的那句 —— 自己点发送，不要让人手动点。**
                    //
                    // 原来这里直接 stopDemo（"先手动点一下发送，再点开始演示续上"）。
                    // 2026-12-07 真机：平台清空两次之后界面上正是一整句草稿 + 亮着的
                    // 发送键，程序却停在这里等一个人来点 —— 用户看到的就是
                    // 「无论输入框有没有内容，都会一直卡在这里，不点发送」。
                    // 演示的定义是"替你点发送"，那就点。
                    if (demoSendWhatIsThere("输入框里还留着没发出去的那句（箭头被它挤没了）")) {
                        return
                    }
                    stopDemo(
                        "演示结束：已发 $demoSent/$demoLimit 条。但输入框里**还留着没发出去的那句**" +
                            "（右端已经是发送键，箭头被它挤没了，而且框里那句不是自动写进去的）—— " +
                            "先手动点一下发送，再点「开始演示」续上"
                    )
                    return
                }
                val left = NodeQuery.unreadLeft(root, profile)
                enterDemoCool(
                    "没看到「下一个未读」入口" +
                        (if (left != null && left > 0) {
                            "（顶栏还剩 $left 条未读，可能只是还没渲染出来）"
                        } else {
                            ""
                        })
                )
                return
            }

            // **不再自动换平台。**
            //
            // 换 App 是整套流程里最显眼的动作（前台连切两次），而"这个平台真的没有未读了"
            // 和"按钮没认出来"在代码里长得一模一样 —— 判错的代价是当着人来回弹。
            // 现在改成：停在这里说清楚，要不要换由人点面板上的「切下一个平台」。
            //
            // **但在同一个平台里「等新未读」是要的。** 真机上踩到：一轮处理完、
            // 暂时没有未读，过了几分钟对方才回 —— 那时连点已经停了，
            // 于是新会话永远等不到自动切换。这里改成"待命"：
            // 每 10 秒看一眼，最多等 5 分钟；这期间只要「下一个未读」出现就接着走。
            // 当前会话来了新消息也没关系 —— batchStep 开头会先处理它。
            // 第一次进待命：记下起点，说明在等什么
            if (batchWaitStart == 0L) {
                batchWaitStart = SystemClock.elapsedRealtime()
                logAuto(
                    "连点待命：暂时没有未读，最多等 ${BATCH_WAIT_LIMIT_MS / 60_000} 分钟 —— " +
                        "有新未读会自动切过去（点「停止」可结束）"
                )
                mainHandler.postDelayed({ batchStep() }, BATCH_WAIT_POLL_MS)
                return
            }
            if (SystemClock.elapsedRealtime() - batchWaitStart >= BATCH_WAIT_LIMIT_MS) {
                batchWaitStart = 0L
                stopBatch(
                    "连点结束：等了 ${BATCH_WAIT_LIMIT_MS / 60_000} 分钟没有新未读。" +
                        "接着 ${BATCH_RESUME_WINDOW_MS / 60_000} 分钟里若出现新未读会自动接着干，" +
                        "要彻底结束或换 App 请点「停止」/「切下一个平台」",
                    // 观察期：待命结束不等于这件事结束。对方几分钟后才回是常态，
                    // 那之后还得有人去点「下一个未读」。
                    watch = true,
                )
                return
            }
            mainHandler.postDelayed({ batchStep() }, BATCH_WAIT_POLL_MS)
            return
        }
        nextMiss = 0
        batchWaitStart = 0L
        // 箭头回来了 → 冷却结束（并把等待的时间补回时长预算）
        leaveDemoCool("「下一个未读」回来了")

        // 换会话了，上一段没发完的断句必须丢掉，
        // 否则会把 A 会话的第二句发给 B
        com.autoreply.app.core.guard.DraftQueue.clear()

        // **「这个会话已经回过一条」这笔账，要等"真的换过去了"再清。**
        //
        // 这里原来是无条件清零，而"到底换没换"是 800 毫秒之后才验的 —— 于是
        // 「点了箭头、平台没反应」那条重试路径（下面 [sameSession] 分支）转回来时，
        // demoServedPeer 已经是空的了：同一个会话被当成"还没回过"，
        // 再生成一句、再发一条。真机表现（2026-12-12）就是
        // **同一个人一口气收到好几条意思一样的回复**，而日志里每一步都正常 ——
        // 这正是用户说的「一次性重复很多条发送在同一个会话」。
        //
        // 现在只在确认切换成功之后清零（见下方 `!sameSession` 那段）。
        // 检验失败时标记留着，重试那一下会被 `demoSkip` 挡住，只重试点箭头。

        // 等会话渲染完再读。太短会读到上一个会话的残留节点，
        // 800~1200ms 是实测能稳定读到新会话内容的区间。
        mainHandler.postDelayed({
            if (!batchActive) return@postDelayed
            // **先确认真的换会话了。**
            //
            // 「点了」和「切过去了」是两件事：同城那个 `#tv_next` 是自定义 View，
            // performAction 返回 true 但界面不动（真机踩过）。原来不验证的话，
            // 程序以为切走了，接着在同一个会话里再生成一遍 ——
            // 用户看到的就是"不往下走，还重复"。
            val fresh = targetRoot()
            val afterPeer = fresh?.let { NodeQuery.peerName(it, profile) }.orEmpty()
            // **读不到昵称时，原来的校验是空转的。**
            //
            // 老写法是 `afterPeer.isNotEmpty() && afterPeer == peer`：
            // 同城这类平台两个昵称都是空串，条件直接跳过去，于是"点了没反应"
            // 被当成"切过去了" —— 接着在同一个会话里再生成一遍，日志上还会写
            // 「已切到「(空)」」。这里加一条不需要昵称的判据：会话指纹。
            val sameSession = when {
                afterPeer.isNotEmpty() -> afterPeer == peer
                // 两边都读不到昵称：用"最后两条消息 + 条数"比。
                // 指纹为空（连消息都读不到）时不作结论 —— 那种平台上没法判，交给后面正常流程。
                else -> {
                    val f = fresh
                    beforePrint.isNotEmpty() && f != null &&
                        NodeQuery.sessionPrint(f, profile) == beforePrint
                }
            }
            if (sameSession) {
                nextMiss++
                if (nextMiss > nextMissLimit) {
                    if (demoActive) {
                        demoRotatePlatform("点了「下一个未读」但会话没换（按钮没反应）")
                    } else {
                        stopBatch("连点停下：点了「下一个未读」但还停在「$peer」，按钮没反应")
                    }
                } else {
                    logAuto("点了「下一个未读」但会话没换，重试（第 $nextMiss 次）")
                    mainHandler.postDelayed({ batchStep() }, 700L)
                }
                return@postDelayed
            }
            // 确认**真的**换了一个会话了 —— 到这里才清「这个会话已经回过一条」的账。
            //
            // 演示：同时清掉"本轮看过哪些平台"—— 这台平台上又有活干了，
            // 之后再轮转时要重新按顺序看一圈。
            if (demoActive) {
                demoServedPeer = ""
                demoServedAt = 0L
                demoTriedPkgs.clear()
                // 换会话了 —— 上一条会话的"读空重读"额度作废，新会话配新额度。
                demoEmptyRetry = 0
            }
            // 写一句"切过去了"，连点的每一步在首页都能看到 ——
            // 出错时才知道停在哪一步，而不是只有一句"已写入"反复出现。
            if (afterPeer.isNotEmpty()) logAuto("已切到「$afterPeer」")
            // 连点：这里紧接着就要给新会话生成/填草稿了，记下"这个会话这一轮已服务" ——
            // 否则下一拍 batchStep 回到同一个会话会再生成一遍（框里已有草稿 → 又转圈）。
            if (!demoActive && afterPeer.isNotEmpty()) batchServedPeer = afterPeer
            runAuto(null, manual = true) { r -> afterBatchFill(r) }
        }, 800L + kotlin.random.Random.nextLong(400))
    }

    /**
     * 等用户点发送。
     *
     * 45 秒还没发，就当他不想发这一条（可能觉得内容不合适），跳到下一个。
     * 没有这个看门狗，连点会永远卡在某一步 —— 而用户根本不知道卡在哪。
     */
    /**
     * 连点填完之后干什么。
     *
     * 正常情况是"等你点发送"（挂 20 秒看门狗）。
     * 但如果是**输入法没切**导致根本没填进去，那这 20 秒纯属空转 ——
     * 用户看到的是"一口气把未读全点完、什么也没填"，比卡住还费解。
     * 这种情况直接停下，把要做的那一步说清楚。
     */
    private fun afterBatchFill(result: ReplyRunner.Result) {
        if (result.needsIme) {
            stopWork("填不进去：默认输入法不是「简输入」—— 回 App 点「切换输入法」选它")
            return
        }
        // 演示：填完不是等人按，是自己按。护栏全在 armDemoSend 里。
        if (demoActive) {
            // **只有真的写进去才点发送。**
            // 没写进去最常见的原因不是坏了，而是这条本来就不用回：
            // 最后一句是我方说的、这个会话已经回过一条、或者只剩一个引用框。
            // 这时候去点空输入框，会被自己的保护逻辑判成
            // 「点了两次还有字 → 那个按钮可能不是发送键」，然后整场演示停下 ——
            // 把"这条不用回"错报成"按钮坏了"，是最难查的一类假故障。
            // 正确动作是往下走（下一步会点「下一个未读」，没有就切平台）。
            // 只认 filled：copied（复制到剪贴板）时输入框还是空的，点了等于对着空框点。
            // 记下**写进去的是哪句**：确认发出时拿它去消息区里找原文，
            // 不靠"我方消息条数 +1"（那个会被重排/多读一条骗过）。
            if ((result.filled || result.pending) && result.draft.isNotBlank()) {
                // **记的是实际填进去的那一段**，不是整段原文。
                // 分条时输入框里只有 parts.first()；平台清空后的回调带的正是它，
                // 拿整段去比会判成「不是当前这条」→ 不重放 → 第一段丢掉、
                // 只发出后半句（2026-12-07 本机实测就这么丢了一段）。
                demoDraftText = result.filledText.ifBlank { result.draft }
                // 换了一条草稿 → 心跳的"已救过一次"清零（新草稿该有自己的那次机会），
                // 上一条被跳过的那句也作废（不能让它在下一个会话里被认成"我们的"）。
                demoRescued = false
                demoSkippedDraft = ""
                // 充上重放预算，并且记下这句是写给谁的。
                // 只有**真的交付过**才充 —— 没交付时 demoDraftText 里躺着的是上一条，
                // 这时候重放等于把旧话再发一遍。
                demoReplayLeft = DEMO_REPLAY_MAX
                demoDraftPeer = targetRoot()?.let { r ->
                    Profiles.forPackage(r.packageName?.toString() ?: "")
                        ?.let { NodeQuery.peerName(r, it) }
                }.orEmpty()
            }
            if (result.filled) {
                armDemoSend()
            } else if (result.pending) {
                // **挂起不等于没写进去。**
                //
                // 同城夜聊的输入框不在无障碍树里，走输入法通道；`commit` 常常因为
                // 焦点还没建立而挂起，TextWriter 会替用户点一下输入框，草稿随即上屏。
                // 这时候往下走（点下一个未读）就会把会话切走 ——
                // 真机 2026-12-05 用户看到的是「草稿填进去了、但没发、还退出了会话」。
                logAuto("草稿还在等输入框焦点（输入法已挂起），等它上屏再点发送")
                demoAwaitFill(0)
            } else {
                logAuto("这条不用回（没写进去），往下走")
                mainHandler.postDelayed({ if (demoActive) batchStep() }, 600L)
            }
            return
        }
        // 连点（只填草稿、不代发）：**没写进去就别等 20 秒"你点发送"** ——
        // 框里一个字都没多，等下去只会空转；而且更不能对同一个会话重试（会死循环，见 batchSkip）。
        // 直接往下走：等一下 batchStep 会因为 batchServedPeer 命中而点「下一个未读」。
        if (!result.filled && !result.pending) {
            logAuto("这条没写进去（${result.note}），不空等，换下一个会话")
            mainHandler.postDelayed({ if (batchActive) batchStep() }, 600L)
            return
        }
        armBatchWatchdog()
    }

    /**
     * 消息区最后一条我方消息，是不是刚写进去的那句。
     *
     * 演示确认「发出去没有」只有这一条硬证据：**文本**，不是条数。
     * 抽成函数是因为现在有两个地方要看它 —— 发送后的确认（demoAfterTap）
     * 和"重放之前先确认它其实已经发出去了"（demoReplayDraft）。
     * 两处各写一份，迟早会在某个平台上给出相反结论。
     */
    private fun demoSeenOwnDraft(root: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        if (demoDraftText.isBlank() || profile.message.isEmpty()) return false
        val lastOwn = NodeQuery.readMessages(root, profile)
            .lastOrNull { !it.fromOther }?.text.orEmpty()
        return lastOwn.isNotEmpty() &&
            com.autoreply.app.core.guard.GreetingProgress.similar(demoDraftText, lastOwn)
    }

    /**
     * **框里现在有没有我们没发出去的那句** —— 全项目唯一判据。
     *
     * 这份判据原来散在四处（迟到清空回调 / 切会话前 / 箭头不见 / 发框里剩下的字），
     * 每处都写一遍 "读得到就比内容，读不到就看形状，判不了按有字"。四处一起错的时候，
     * 症状不像 bug，像"程序不肯往下走"。
     *
     * ## 为什么形状判不了「有没有字」（2026-12-11，720x1600 那台）
     *
     * 形状判据的前提是「空框时右端那格贴屏幕右缘，有字时才空出一格」。两份真机 dump
     * 摆在一起，这个前提在**窄屏上不成立**：
     *
     * | 机器 | 形态 | 表情键右距 | 占屏宽 |
     * |---|---|---|---|
     * | 1080x2248 | 空框 | 33px | 3.1% |
     * | 1080x2248 | **有字** | 201px | **18.6%** |
     * | 720x1600 | **空框** | 160px | **22.2%** |
     *
     * 22.2% > 18.6% —— 这台空框时的右边距，比那台**有字**时还大。任何单一比例
     * （`RIGHT_EDGE_RATIO` 取 0.10 也好、0.20 也好）都会把其中一台判反。
     * 所以这台机器上 `inputRowTail` 的空框就恒回 SEND，形状永远说"框里有字"。
     *
     * 后果不是"点不中发送键"（那已在 2026-12-10 用 `sendSlotPoint` 修掉），
     * 而是**每发完一条，下一轮都以为框里还留着没发出去的那句**：
     * 走到 [demoSendWhatIsThere] → 发现消息区已经有这句 → [demoSkipDraft] → 本轮返回，
     * 永远走不到下面那句"点下一个未读"。1080 那台因为空框判 NO_SEND，从来没暴露。
     *
     * ## 所以：形状只能证明"右端有发送位"，不能证明"框里有字"
     *
     * 读不到内容时，必须有第二个证人 —— 只能是**我们自己的账**：
     * [demoDraftText] / [demoSkippedDraft] 只在"写进去了、但还没确认发出"时非空，
     * 确认发出那一刻就清（见 [demoConfirmSent]）。有账 = 框里那句是我们的/我们还没发掉；
     * 没账 = 框是空的（或者里头是用户自己打的，那不归我们管，见下方说明）。
     *
     * **代价写在这里**：用户自己手打了半句、我们账上又没有 —— 这个函数会说"没字"，
     * 于是切会话时那半句留在原会话里。这是**故意**的：原来四处一律按"有字"处理，
     * 结果是窄屏机器上一轮也过不去；而"认不出是谁写的就往下走，绝不覆盖"本来就是
     * 那几处注释里写下的原则（`demoSendWhatIsThere` 认不出就不发，照样往下走）。
     */
    private fun demoBoxHasText(root: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        val text = NodeQuery.inputText(root, profile)
        // 读得到内容：以内容为准，这是最硬的一条。
        if (text != null) return text.isNotEmpty()
        // 读不到：右端只有表情/加号 → 这一排没有发送位，框里不可能有字。
        if (NodeQuery.inputRowTail(root, profile) == NodeQuery.InputRowTail.NO_SEND) return false
        // 右端空出一格 ≠ 框里有字（窄屏上那格恒常可见）。只认我们自己的账。
        return demoDraftText.isNotBlank() || demoSkippedDraft.isNotBlank()
    }

    /**
     * 「写不进去了，可框里也许已经有字」—— **就把框里现有的字发出去**。
     *
     * 这是 2026-12-07 真机那个死结的出口：平台连着清空两次，重放预算烧完，
     * 最后一次写入其实留住了（截图上输入框里就是一整句、发送键也亮着），
     * 而所有"重放"的出口都是 `return false` → 调用方停/跳过 →
     * 界面就定在那里，一个字都不动。用户的原话：
     * 「无论输入框有没有内容，都会一直卡在这里，不点发送」。
     *
     * **判据统一走 [demoBoxHasText]**（框里读不到内容时它也只认我们自己的账），
     * 两处给相反结论的话，就会出现"这里说没字、那里说有字"的死循环。
     *
     * 只发**我们自己写的那句**：框里的字跟草稿对不上（用户自己打了一半）
     * 就返回 false —— 替他发一句他没写完的话，比少发一条糟得多。
     *
     * @param quiet 轮询里用：框里没字 / 不是我们那句都**不写日志**（3 秒一次会把日志刷满）。
     * @return true = 已接手（排上了点发送；或消息区已经有这句，算发出去了）。
     */
    private fun demoSendWhatIsThere(why: String, quiet: Boolean = false): Boolean {
        if (!demoActive) return false
        // 知道刚写的是哪句吗？当前这条草稿，或者**上一条被跳过的那句**
        // （平台自己把草稿恢复回输入框时，屏幕上躺着的就是它）。
        val usingSkipped = demoDraftText.isBlank()
        val ours = if (usingSkipped) demoSkippedDraft else demoDraftText
        // 什么都不知道 → 框里的字**不能认成我们的**（可能是用户自己打的），一律不发。
        if (ours.isBlank()) return false
        val root = targetRoot()
        val profile = root?.let { Profiles.forPackage(it.packageName?.toString() ?: "") }
        if (root == null || profile == null || !NodeQuery.hasComposer(root, profile)) return false

        val text = NodeQuery.inputText(root, profile)

        // 消息区已经有这句 → 平台"清空即发送"，不必再点。
        if (!usingSkipped && demoSeenOwnDraft(root, profile)) {
            if (demoPendingSend) {
                demoConfirmSent("消息区出现了刚写的那句")
            } else {
                logAuto("$why —— 但消息区已经有这句了，算它发过，往下走")
                demoSkipDraft("这句已经发出去了，不再点发送")
                return true
            }
            return true
        }

        // 判据只有一份（[demoBoxHasText]）。走到这里 `ours` 已经非空，
        // 所以读不到内容时它一定判"有字" —— 与调用方的结论天然一致。
        if (!demoBoxHasText(root, profile)) return false

        // 认不出框里那句是不是我们的，就不替他发：
        //   · 读得到内容 → 逐字比（"跳过的那句"必须**完全**是它）；
        //   · 读不到内容 → 当前这条草稿可以按形状发（它刚写进去）；
        //     用"跳过的那句"时必须**再加一条证据：剪贴板里就是这句** ——
        //     那说明用户是长按粘贴把这个句子放进框里的（我们默认是输入法，
        //     读剪贴板是系统允许的）。没有这条证据宁可不动。
        if (text == null) {
            if (usingSkipped) {
                val clip = com.autoreply.app.ime.AutoReplyImeService.instance?.clipboardDraft()
                val clipOk = clip != null &&
                    com.autoreply.app.core.guard.GreetingProgress.similar(ours, clip)
                if (!clipOk) {
                    if (!quiet) {
                        logAuto("$why —— 这个平台读不到输入框内容，「跳过的那句」没法确认（剪贴板里也不是它），不动")
                    }
                    return false
                }
                logAuto("$why —— 读不到输入框内容，但剪贴板里就是这句（长按粘贴进来的），按形状发")
            }
        } else if (!com.autoreply.app.core.guard.GreetingProgress.similar(ours, text)) {
            if (!quiet) {
                logAuto("$why —— 框里的字不是我们写的那句（「${text.take(10)}」），不替人发")
            }
            return false
        }

        // 已经排上点发送了（另一条链刚排的）：什么都不用做。
        // 再排一次会把"马上就要点"改回"再等 800ms"，本机实测就是这么点了一下的
        // 又补一次空框重试（2026-12-08：粘进去之后两条链同时看见框里有字）。
        if (demoSendTask != null) return true
        logAuto("$why —— 框里还有字，直接把这句发出去（不再重写、也不重新生成）")
        // 800ms：这句话早就在框里了，不需要再等"发送键从灰变亮"那一小段。
        armDemoSend(0, 800L)
        return true
    }

    /**
     * 草稿重放两次都没留住、框里确实是空的：**停在这一页等你手动粘**（最多 90 秒）。
     *
     * 为什么不能直接跳过这一条：2026-12-08 真机，平台连着清空两次、草稿进了剪贴板，
     * 用户长按输入框粘了进去 —— 而程序早就"跳过"了，之后**谁都不再点发送**。
     * 用户的体感是"手动粘贴也没用，它就是不发了"。
     * 粘贴这个动作本身没有任何事件能通知我们（输入框变化会被平台的清空逻辑吞掉），
     * 所以只能自己隔几秒看一眼：框里出现这句就点发送。
     *
     * 等不到才跳过（[demoSkipDraft]），整场演示继续 —— 不会因此停掉。
     */
    private fun demoAwaitPaste(reason: String) {
        if (!demoActive) {
            cancelPasteWait()
            return
        }
        // **已经在等了：让那条链自己轮询。**
        // 再起一条的话两件事都会错：① 两个链各自点一次发送（本机实测真的点了两下）；
        // ② 先到期的那条跳过之后，后到期的那条会在**下一个会话**上重新开一次
        //   90 秒等待 —— 一条草稿留不住变成"卡两分半"，正是这次要根治的症状。
        if (demoPasteUntil != 0L) return
        demoPasteUntil = SystemClock.elapsedRealtime() + DEMO_PASTE_WAIT_MS
        val token = ++demoPasteSeq
        logAuto(
            "$reason —— 草稿在剪贴板里，框是空的。" +
                "**停在这一页等你粘一下**（${DEMO_PASTE_WAIT_MS / 1000} 秒内粘进输入框我就点发送，" +
                "不粘才跳过这一条继续）"
        )
        pollPasteWait(token)
    }

    /**
     * 等粘贴的轮询：框里出现这句就点发送，等满 [DEMO_PASTE_WAIT_MS] 才跳过这一条。
     *
     * @param token 这一轮等待的编号。跳过 / 发送确认 / 停止 / 开新一场都会把它作废
     *   （[cancelPasteWait]），排着的旧轮询一到点就自己退出 —— 否则它会跑在
     *   **下一个会话**上，把别人框里刚写好的那句再点一次发送。
     */
    private fun pollPasteWait(token: Long) {
        if (!demoActive || token != demoPasteSeq || demoPasteUntil == 0L) return
        // 框里已经有字（你粘了，或者平台把草稿自己贴回来了）→ 立刻发。
        if (demoSendWhatIsThere("你把草稿粘进输入框了", quiet = true)) {
            cancelPasteWait()
            return
        }
        if (SystemClock.elapsedRealtime() >= demoPasteUntil) {
            cancelPasteWait()
            demoSkipDraft("等了 ${DEMO_PASTE_WAIT_MS / 1000} 秒没等到你把草稿粘进输入框")
            return
        }
        mainHandler.postDelayed({ pollPasteWait(token) }, DEMO_PASTE_POLL_MS)
    }

    /** 关掉「等粘贴」这扇门，并作废所有还排着的轮询（见 [pollPasteWait] 的 token）。 */
    private fun cancelPasteWait() {
        demoPasteUntil = 0L
        demoPasteSeq++
    }

    /**
     * 这条草稿救不回来了（框里也是空的）：**跳过它，往下走**，不是整场停下。
     *
     * 原来这里全是 `stopDemo(…手动粘贴…)`。用户的体感是"卡住不干活"：
     * 一场演示因为一条消息留不住就彻底结束，而下面还有一屏未读会话。
     * 草稿已经在剪贴板里（[com.autoreply.app.ime.AutoReplyImeService.verifyWritten] 放的），
     * 用户想发随时能粘 —— 程序该做的是接着处理下一个会话。
     */
    private fun demoSkipDraft(reason: String) {
        // 先清这条草稿的状态：不清的话，下一个会话的空框会让 demoReplayDraft
        // 把**上一个人**的话再写一遍（跨会话发错人是最坏的一种错）。
        // 但**留一份**到 demoSkippedDraft：平台常把草稿自己恢复回输入框，
        // 到那时只有它还认得"框里这句子是我们的"。
        if (demoDraftText.isNotBlank()) demoSkippedDraft = demoDraftText
        demoDraftText = ""
        demoReplayLeft = 0
        demoDraftPeer = ""
        demoRescued = false
        demoPendingSend = false
        // 跳过就是真的走了：等粘贴的那扇门必须关上，否则下一轮心跳还以为在等人粘；
        // 排着的轮询也要作废 —— 不然它到点还在下一个会话上找"我们的那句"。
        cancelPasteWait()
        logAuto("$reason —— 这一条跳过，本场演示继续（草稿在剪贴板里，想发随时粘）")
        if (!demoActive) return
        mainHandler.postDelayed({ if (demoActive && batchActive) batchStep() }, 800L)
    }

    /**
     * 草稿没留在输入框里时：**把同一句再写一遍**，绝不重新生成。
     *
     * 为什么这件事必须单独拎出来：有些平台会在写入后 200~300ms 把输入框清空
     * （同城真机实测，`AutoReplyImeService.verifyWritten` 的 250ms 回读就是这么
     * 发现"被 App 清空了"的），我们顺手把草稿放进了剪贴板。原来的处置是
     * 「等 5~6 秒 → 跳过这个会话 → batchStep 重新生成一条」——
     * 结果同一条消息让模型说了两遍（2026-12-07 真机：「最后重复生成了一次」），
     * 而两次的措辞不同，用户根本不知道该发哪一条。
     *
     * 实测第二次写入通常是能留住的，所以正确动作是**原样重放**。
     * 两次都留不住也**不许停在这里**：先看框里有没有字（有就发，见
     * [demoSendWhatIsThere]），真没有才跳过这一条。
     *
     * @return true = 已经接手（重放排上了，或发现其实已经发出去了 / 已排上发送），调用方不要再往下走。
     */
    private fun demoReplayDraft(why: String): Boolean {
        if (!demoActive) return false
        if (demoDraftText.isBlank() || demoReplayLeft <= 0) {
            val whyNot = if (demoDraftText.isBlank()) {
                "不知道刚才写的是哪句"
            } else {
                "同一句已经重写 $DEMO_REPLAY_MAX 次"
            }
            logAuto("$why —— 不再重写（$whyNot）")
            // **还没完**：写不进去不等于框里没有字。框里有就发出去。
            return demoSendWhatIsThere("$why（$whyNot）")
        }
        val root = targetRoot()
        val profile = root?.let { Profiles.forPackage(it.packageName?.toString() ?: "") }
        if (root == null || profile == null || !NodeQuery.hasComposer(root, profile)) return false

        // **先确认它是不是其实已经发出去了。**
        // 有的平台「清空输入框」本身就是发出的信号；不看这一眼就重放，
        // 对方会收到两条一样的话 —— 那比少发一条糟得多。
        if (demoSeenOwnDraft(root, profile)) {
            if (demoPendingSend) {
                demoConfirmSent("消息区出现了刚写的那句")
            } else {
                logAuto("$why —— 消息区已经有这句了，算它发过，往下走")
                demoSkipDraft("这句已经发出去了，不再重写")
            }
            return true
        }

        // 换过会话就不重放：把 A 的句子写进 B 的对话框是最坏的一种错。
        val peerNow = NodeQuery.peerName(root, profile)
        if (demoDraftPeer.isNotEmpty() && peerNow.isNotEmpty() && peerNow != demoDraftPeer) {
            logAuto("$why —— 但已经换到「$peerNow」，这句是给「$demoDraftPeer」的，不重放")
            demoReplayLeft = 0
            return false
        }

        demoReplayLeft--
        demoRescued = false
        val nth = DEMO_REPLAY_MAX - demoReplayLeft
        logAuto("$why —— 不重新生成，把同一句再写一遍（第 $nth/$DEMO_REPLAY_MAX 次）")
        val w = com.autoreply.app.platform.TextWriter.write(this, profile, demoDraftText)
        if (w.draftProtected) {
            stopDemo(w.note)
            return true
        }
        if (!w.written && !w.pending) {
            logAuto("重写也没写进去：${w.note.take(48)}")
            return demoSendWhatIsThere("重写也没写进去")
        }
        // 等它上屏再点发送。读不到输入框内容的平台会看右端那一格的形状（demoAwaitFill 里）。
        demoAwaitFill(0)
        return true
    }

    /**
     * 草稿已交给输入法、等着上屏 —— 等它真的出现再点发送。
     *
     * 为什么不能直接点：焦点还没建立时输入法里排着队，这时候点发送发出去的是**空框**。
     * 为什么不能直接往下走：草稿 200 毫秒后就出现在框里了，那时会话已经被切走，
     * 用户看到的是"字填进去了却没发，而且自己退出了会话"。
     *
     * 最多等 4 轮 × 1.2 秒。等不到就把这条当成"没交付"跳过 —— 宁可少发一条，
     * 也不要对着空输入框点发送（那一下在平台上就是一次空消息）。
     */
    private fun demoAwaitFill(attempt: Int) {
        if (!demoActive) return
        // 输入法还在分段打字（Feature.TYPING_SIM）：这时框里只有前半句，
        // 读到的字数/非空都不代表写完了 —— 等它打完再判上屏。
        if (com.autoreply.app.ime.AutoReplyImeService.instance?.isTyping() == true) {
            mainHandler.postDelayed({ if (demoActive) demoAwaitFill(attempt) }, 300L)
            return
        }
        val root = targetRoot()
        val profile = root?.let { Profiles.forPackage(it.packageName?.toString() ?: "") }
        if (root == null || profile == null) {
            if (attempt < 3) {
                mainHandler.postDelayed({ demoAwaitFill(attempt + 1) }, 1_200L)
            } else {
                stopDemo("演示停下：草稿在等输入框焦点，但一直看不到目标界面")
            }
            return
        }
        if (!NodeQuery.hasComposer(root, profile)) {
            stopDemo("演示停下：草稿在等输入框焦点，可这个界面已经没有输入框了（会话被切走了）")
            return
        }
        val draft = NodeQuery.inputText(root, profile)
        when {
            draft == null -> {
                // 容器在、读不到字（同城这种）。再等一轮，然后按"已填入"处理：
                // 但**先看这一排的形状** —— 右端还是表情键就说明字根本没上屏，
                // 交回 demoAwaitRowText 继续等（或跳过），绝不点空框。
                if (attempt < 3) {
                    mainHandler.postDelayed({ demoAwaitFill(attempt + 1) }, 1_200L)
                } else if (NodeQuery.inputRowTail(root, profile) == NodeQuery.InputRowTail.NO_SEND) {
                    logAuto("读不到输入框内容，右端那一格还是表情键 —— 草稿没上屏")
                    demoAwaitRowText(0)
                } else {
                    logAuto("读不到输入框内容（这个平台的输入框不在无障碍树里），按已填入处理")
                    armDemoSend(0, 1_200L)
                }
            }
            draft.isEmpty() -> {
                if (attempt < 3) {
                    mainHandler.postDelayed({ demoAwaitFill(attempt + 1) }, 1_200L)
                } else if (demoReplayDraft("等了约 5 秒草稿还没上屏")) {
                    // 重放或"框里剩下的字"已经排上，它会再回到这里等上屏。
                } else {
                    // **不许 batchStep 重新生成**（那会让模型把同一条消息说两遍），
                    // 也不许整场停在这里 —— 但更不许直接走人：停在这一页等用户手动粘。
                    demoAwaitPaste("这 ${4 * 1200 / 1000} 秒里草稿一直被平台清掉，框里是空的")
                }
            }
            else -> {
                // 已经有人排上点发送了（粘贴那条链 / 另一条等待链）：别再排、也别再喊一行。
                if (demoSendTask != null) return
                logAuto("草稿已上屏（${draft.trim().length} 字），点发送")
                armDemoSend(0, 900L)
            }
        }
    }

    /**
     * 框里还读不到字时，等**右端那一格从表情键变成发送键**。
     *
     * 为什么这是最硬的判据：这类平台（同城）的输入框压根不进无障碍树，
     * "框里有没有字"读不到 —— 但界面自己会说：
     * 没字时右端是表情键（贴屏幕右缘），一有字就变成发送键（表情键被挤到左边）。
     * 见 [NodeQuery.inputRowTail] 的两份 dump 差值。
     *
     * 为什么**必须等**而不是"照点"：那一格在没字时是表情键，点下去弹表情面板 ——
     * 手势成功、日志写着「已点发送」、平台一条没收到，然后 demoAfterTap 判"没发出去"，
     * 换招再点一次…… 用户看到的就是「框里还没字就开始连点发送」（2026-12-06 第三轮真机）。
     *
     * 最多 4 轮 × 1.2 秒。等不到就**跳过这条**去下一个会话 —— 宁可少发一条，
     * 也不要对着空框点发送（那一下在平台上就是一次空操作，还会把表情面板弹出来）。
     */
    private fun demoAwaitRowText(attempt: Int) {
        if (!demoActive) return
        // 分段打字进行中：右端那一格在第一小段上屏时就可能变成发送键，
        // 必须等整句打完，否则点发送只发出前半句。
        if (com.autoreply.app.ime.AutoReplyImeService.instance?.isTyping() == true) {
            mainHandler.postDelayed({ if (demoActive) demoAwaitRowText(attempt) }, 300L)
            return
        }
        val root = targetRoot()
        val profile = root?.let { Profiles.forPackage(it.packageName?.toString() ?: "") }
        if (root == null || profile == null) {
            if (attempt < 3) {
                mainHandler.postDelayed({ demoAwaitRowText(attempt + 1) }, 1_200L)
            } else {
                stopDemo("演示停下：草稿在等上屏，但一直看不到目标界面")
            }
            return
        }
        if (!NodeQuery.hasComposer(root, profile)) {
            stopDemo("演示停下：草稿在等上屏，可这个界面已经没有输入框了（会话被切走了）")
            return
        }
        when (NodeQuery.inputRowTail(root, profile)) {
            NodeQuery.InputRowTail.SEND -> {
                logAuto("右端那格已经变成发送键（框里有字了），点发送")
                // 给界面一点时间把键盘/布局稳定下来再点
                armDemoSend(0, 800L)
            }
            NodeQuery.InputRowTail.NO_SEND -> {
                if (attempt < 4) {
                    mainHandler.postDelayed({ demoAwaitRowText(attempt + 1) }, 1_200L)
                } else if (demoReplayDraft("等了约 6 秒，右端还是表情键（框里没字）")) {
                    // 重放（或"框里剩下的字"发送）已排上，它会回到 demoAwaitFill 重新等形状。
                } else {
                    // 同上：**不许 batchStep 重新生成**，也不整场停 —— 停在这里等你手动粘。
                    demoAwaitPaste("这个平台把自动填入的内容清掉了（同一句重写 $DEMO_REPLAY_MAX 次都没留住）")
                }
            }
            // 判不了（没开 sendEdgeTap 的平台走不到这里）：退回老办法，照点 + 用原文确认
            else -> armDemoSend(0, 800L)
        }
    }

    private fun armBatchWatchdog() {
        batchWatchdog?.let { mainHandler.removeCallbacks(it) }
        val task = Runnable {
            if (!batchActive) return@Runnable
            // 队列里还有没发的段 → 说明用户其实发了，只是"发送检测"没命中
            //（消息列表刷新有延迟，或者 App 把内容改写了一点）。
            // 这时直接填下一段，别让整轮卡死在这里。
            val root = targetRoot()
            val profile = root?.let { Profiles.forPackage(it.packageName?.toString() ?: "") }
            if (root != null && profile != null && fillNextSegment(root, profile)) return@Runnable

            // 这条日志很重要：没有它，用户只看到"发完就不动了"，
            // 完全不知道程序在等什么、等了多久。
            logAuto("等了 ${BATCH_SEND_TIMEOUT_MS / 1000} 秒没收到发送信号，这条跳过，看下一个会话")
            // 跳过了就**作废这个会话剩下的分段**：不清的话，下一拍 batchStep 会把它
            // 当成「对方插话」再报一行（"丢掉还没发的分段，按新话重新生成"），
            // 而这里根本不是插话，是我们自己放弃的。
            com.autoreply.app.core.guard.DraftQueue.clear()
            // 看门狗已经跑完：清掉引用，别让卡死看门狗（batchWatchdog == null）从此失效。
            batchWatchdog = null
            batchLeft--
            batchStep()
        }
        batchWatchdog = task
        mainHandler.postDelayed(task, BATCH_SEND_TIMEOUT_MS)
    }

    /** 检测到真的发了新消息时推进连点。 */
    private fun onBatchSent() {
        if (!batchActive) return
        // 演示：这可能是我们刚替人点的那一条。交给 demoConfirmSent 统一计数，
        // 它和"输入框已清空"是两条判据，靠 demoPendingSend 保证只算一次。
        //
        // 不是我们点的那条（demoPendingSend=false）就忽略 —— 演示期间人手动发的
        // 消息不该让程序以为"该切下一个会话了"，那会把正在等的发送确认搅乱。
        if (demoActive) {
            // 能走到这里说明 SentTracker 的**文本**判据命中了
            //（条数判据在演示里已经不算数，见上面 sentConfirmed 那一段）。
            if (demoPendingSend) demoConfirmSent("消息区出现了刚写的那句")
            return
        }
        batchWatchdog?.let { mainHandler.removeCallbacks(it) }
        batchWatchdog = null
        batchLeft--
        // 等新气泡渲染完再切，否则读到的还是上一屏。
        // 400~800ms：发完一条就该往下走，用户不会等着看对方回不回。
        // 仍然带随机 —— 固定 400 这种等距节奏本身就是特征。
        mainHandler.postDelayed({ batchStep() }, 400L + kotlin.random.Random.nextLong(400))
    }

    private var nextSegmentTask: Runnable? = null

    /**
     * 分条兜底：**盯着输入框**，空了就填下一段。
     *
     * 连点模式有 [armBatchWatchdog] 兜底，手动点「生成并填入」时没有 ——
     * 那时一旦漏检（列表刷新慢、切了一下应用、界面没变化就没有事件），
     * 第二段就永远不出现，用户只能自己再点一次。
     *
     * 早先这里是「12 秒后无条件填下一段」，两个毛病：
     *   1. 漏检时只能等死 12 秒，用户体感就是「第二句要等很久，有时两分钟」（被别的界面事件叫醒的）；
     *   2. 12 秒到了不管输入框里还有没有字，直接覆盖 —— 你正在改第一句，它给你换掉。
     *
     * 现在改成轮询：每 [AppConfig.burstGapSeconds] 秒看一眼输入框，
     *   输入框有字 → 你还没发（或正在改），继续等，绝不覆盖；
     *   输入框空了 → 上一句发出去了，立刻填下一段。
     * 所以间隔调小也不会变成连发，只是「更快发现你已经发出」。
     */
    fun scheduleNextSegment(firstMs: Long? = null) {
        if (com.autoreply.app.core.guard.DraftQueue.size() == 0) return
        // 连点有自己的看门狗，别重复。
        // **但演示要它** —— 演示里 batchActive 也是 true，如果这里一起 return，
        // 分条的第二段就再也没人填：发送确认之后主循环会切走会话，
        // 切会话时 DraftQueue 被清掉，表现就是"演示里每条回复只说半句"。
        if (batchActive && !demoActive) return
        nextSegmentTask?.let { mainHandler.removeCallbacks(it) }
        nextSegmentTask = null
        // 间隔可调（设置页「发出上一句后，最快几秒填下一句」）。下限 2 秒防 0。
        val gap = (config?.burstGapSeconds ?: 8).coerceAtLeast(2) * 1000L
        // 第一拍可以更短：演示刚确认这条发出（判据就是"框已经空了"），
        // 没必要再花一整个轮询间隔去等一个已知事实。见 [DEMO_SEGMENT_AFTER_SEND_MS]。
        val first = firstMs?.coerceAtLeast(300L) ?: gap
        val deadline = SystemClock.elapsedRealtime() + NEXT_SEGMENT_MAX_WAIT_MS
        // 输入框连续读不到内容的第一刻（0 = 现在是读得到的）。
        // 有些平台的编辑器不暴露 text：那种情况下"盯着输入框"这件事本身做不到，
        // 只能退回老办法（等够时间直接填），否则分段会永远停在第二段。
        var blindAt = 0L
        val task = object : Runnable {
            override fun run() {
                // 队列被清空（对方插话 / 换会话 / 停止连点）→ 立刻收手。
                //
                // **但"收手"不等于"没人管了"**（2026-12-13）。原来这里只是
                // `nextSegmentTask = null; return` —— 而演示此刻没有别的定时器，
                // 于是整场就停在这里：面板每 30 秒喊一次「没有任何动作」，
                // 人眼看着就是卡死。队列是**别人**（对方插话那条路）清掉的，
                // 清掉之后该由主循环重新决定下一步，不该由这个轮询原地撒手。
                if (com.autoreply.app.core.guard.DraftQueue.size() == 0) {
                    nextSegmentTask = null
                    demoHandBack("分条的队列在别处被清掉了（多半是对方插话 / 换了会话）")
                    return
                }
                // **正在等手动粘贴的时候，框是空的 ≠ 上一段发出去了。**
                //
                // 2026-12-08 真机：平台把草稿连着清掉，我们把这一段放进剪贴板、停在
                // 这一页等人粘；而这把分条定时器把"空框"读成"上一段发出去了"，
                // 直接在用户粘之前把**下一段**写进框里 —— 用户粘进来的那句要么被挤掉，
                // 要么和下一段拼成一句（commitText 是插入）。等粘贴结束再看。
                if (demoActive && demoPasteUntil != 0L) {
                    mainHandler.postDelayed(this, gap)
                    return
                }
                val nowEl = SystemClock.elapsedRealtime()
                if (nowEl > deadline) {
                    nextSegmentTask = null
                    logAuto("分条兜底超时，剩下的分段不再自动填（重新生成会更快）")
                    demoHandBack("分条兜底等够 ${NEXT_SEGMENT_MAX_WAIT_MS / 60_000} 分钟也没等到输入框空")
                    return
                }
                val root = targetRoot()
                val profile = root?.let { Profiles.forPackage(it.packageName?.toString() ?: "") }
                if (root == null || profile == null) {
                    // 切走了 / 锁屏 / 目标页还没回来：过一会儿再看，**不要直接放弃**。
                    // 原来的写法在这里 return，于是"发完第一句顺手切了个应用"就再也等不到
                    // 第二句 —— 真机上表现为"有时要等两分钟"，其实是被别的界面事件叫醒的。
                    mainHandler.postDelayed(this, gap)
                    return
                }
                // 分段打字（模拟打字）进行中：这一句还没写完，不能当成"上一段已发/框空"。
                if (com.autoreply.app.ime.AutoReplyImeService.instance?.isTyping() == true) {
                    mainHandler.postDelayed(this, 250L)
                    return
                }
                val cur = NodeQuery.inputText(root, profile)
                if (cur == null) {
                    // 读不到输入框（编辑节点不在树里 / 页面还没渲染好）。
                    // 短时间等一等，久了就说明这个平台根本读不出来 —— 见 blindAt。
                    if (blindAt == 0L) blindAt = nowEl
                    if (nowEl - blindAt >= BLIND_FILL_AFTER_MS) {
                        logAuto("输入框内容读不到，按固定时长兜底填下一段")
                        if (fillNextSegment(root, profile)) return
                        nextSegmentTask = null
                        demoHandBack("输入框内容读不到，按固定时长兜底也填不进去")
                        return
                    }
                    mainHandler.postDelayed(this, gap)
                    return
                }
                blindAt = 0L
                // 输入框还有字 → 你还没发（或正在改字），继续等。这就是"绝不连发"的保证。
                if (cur.isNotEmpty()) {
                    mainHandler.postDelayed(this, gap)
                    return
                }
                // 输入框空了 → 上一段发出去了（也可能是你删掉了，那种也算这轮结束）。
                if (fillNextSegment(root, profile)) return
                nextSegmentTask = null
                demoHandBack("框已经空了，可下一段填不进去")
            }
        }
        nextSegmentTask = task
        mainHandler.postDelayed(task, first)
    }

    /**
     * 「这一轮没有人接着往下走了」—— 唯一的收口。
     *
     * 2026-12-13 新设备：回复跑得好好的，忽然停住，面板每 30 秒刷一行
     * 「没有任何动作」，一条都不发。查下来是**某条分支把最后一件事交出去之后，
     * 接管的那个人没能接手**（分条队列被"对方插话"清掉、分段填不进去、
     * 兜底超时…）。那一刻三个定时器全空，谁都不会再来叫主循环。
     *
     * 所以凡是"我本来要接着做、但现在不该/不能做了"的出口，都要经过这里 ——
     * 统一判断一次"现在真的没事在跑吗"，是就把主循环叫回来。
     *
     * 三道防线（少一道就会把别人正在做的事抢掉）：
     *   · 已经有东西排着（点发送 / 两条之间歇着 / 分条轮询）→ 不叫；
     *   · 有一条正在等确认 / 正在算 / 在冷却 / 在等粘贴 → 不叫；
     *   · 只留一个待跑的（[demoHandBackTask]），两处都来叫时不会叠成两个 batchStep。
     */
    private fun demoHandBack(why: String) {
        if (!demoActive || !batchActive) return
        if (demoSendTask != null || demoRestTask != null || nextSegmentTask != null) return
        if (demoPendingSend || autoRunning) return
        if (demoPasteUntil != 0L || demoCoolStart != 0L) return
        if (demoHandBackTask != null) {
            // 已经排上了：把原因追加进去（两个出口常常前后脚到）。
            logAuto("演示：$why —— 已经排着回主循环，不重复排")
            return
        }
        logAuto("演示：$why —— 回主循环接着走")
        val task = Runnable {
            demoHandBackTask = null
            if (demoActive && batchActive) batchStep()
        }
        demoHandBackTask = task
        mainHandler.postDelayed(task, 700L)
    }

    /**
     * 输入法面板点「用开场白」写入多发第 1 条时，顺手把当前屏幕的发送基线钉住。
     *
     * 不钉基线的话，新会话发出第 1 条时 SentTracker 第一次运行会走初始化分支返回 false，
     * 导致第 2 条只能干等 12 秒兜底定时器；钉住后用户一点发送立刻就能自动填第 2 条。
     */
    fun armGreetingBaseline(firstText: String, greetTotal: Int = 0) {
        val root = targetRoot() ?: return
        val pkg = root.packageName?.toString() ?: return
        val profile = Profiles.forPackage(pkg) ?: return
        if (profile.message.isEmpty()) return
        val msgs = NodeQuery.readMessages(root, profile, scrollToBottom = false)
        val peer = NodeQuery.peerName(root, profile)
        val sessionKey = peer.ifEmpty { msgs.firstOrNull()?.text?.take(12).orEmpty() }
        val now = System.currentTimeMillis()
        val tracker = SentTracker(this)
        tracker.markPending(peer, firstText, now)
        tracker.markBaseline(sessionKey, msgs.count { !it.fromOther })
        // 面板这条路也要落游标：不然"面板点一下、发一条、退出 App"之后
        // 剩下两条同样接不上 —— 而面板正是最常用的入口。
        if (greetTotal > 0 && sessionKey.isNotEmpty()) {
            com.autoreply.app.core.guard.GreetingProgress(this)
                .mark(sessionKey, greetTotal, 0, firstText, now)
        }
        noteFill()
    }

    /**
     * 断句的下一段：填进去，不切会话。
     *
     * @return true 表示还有下一段要发，调用方应当停下（别急着切会话）
     */
    private fun fillNextSegment(root: AccessibilityNodeInfo, profile: PlatformProfile): Boolean {
        // 在 poll **之前**读：poll 会把序号推到下一条。
        val greetIdx = com.autoreply.app.core.guard.DraftQueue.greetingIndex()
        val next = com.autoreply.app.core.guard.DraftQueue.poll() ?: return false
        nextSegmentTask?.let { mainHandler.removeCallbacks(it) }
        nextSegmentTask = null
        // 续段仍须保护用户输入，拒写后不得继续调度发送。
        val res = com.autoreply.app.platform.TextWriter.write(
            this, profile, next, replaceExisting = true,
        )
        if (res.draftProtected) {
            com.autoreply.app.core.guard.DraftQueue.clear()
            when {
                demoActive -> stopDemo(res.note)
                batchActive -> {
                    // 连点里走到这儿只有一种来路：上一段填好后 20 秒没等到你点发送，
                    // 看门狗（armBatchWatchdog）想续填下一段，而上一段还留在框里 ——
                    // 只能拒写（绝不覆盖用户眼前这句）。
                    //
                    // 2026-12-26 模拟器实测：这里原来直接 stopBatch(res.note)，
                    // 于是「拆成 2 段」的回复只要 20 秒没点发送，**整轮连点就停了**；
                    // 同样没点发送的单段回复却只是跳过这个会话、换下一个。
                    // 两段/单段不能是两种命运：按单段的超时处理走 ——
                    // 草稿留在框里不覆盖，跳过这个会话，换下一个。
                    logAuto("等了 ${BATCH_SEND_TIMEOUT_MS / 1000} 秒没收到发送信号，这条跳过，看下一个会话")
                    batchWatchdog?.let { mainHandler.removeCallbacks(it) }
                    batchWatchdog = null
                    if (batchLeft > 0) batchLeft--
                    batchStep()
                }
                else -> logAuto(res.note)
            }
            return true
        }
        // 这一段属于「多发开场白」→ 游标跟着走。
        //
        // 不跟的话，你发完第 1 条、它自动填了第 2 条、然后你退出 App：
        // 游标还停在"已填 1 条、下一条 2"，回来时判据看到第 1 条确实发出去了，
        // 于是把**第 2 条再填一遍**。这句重复填进输入框很难解释，也容易误发。
        //
        // 只在真的交付了才记：写失败说明这一条还悬着，下轮该重试，
        // 提前推进会让它直接从"没发出去"变成"跳过去"。
        if (greetIdx >= 0 && (res.written || res.pending)) {
            com.autoreply.app.core.guard.GreetingProgress(this)
                .mark("", 0, greetIdx, next, System.currentTimeMillis())
        }
        // 走哪条通道决定提示怎么写 —— 没有输入法时这段是放剪贴板，
        // 用户需要知道"去粘一下"，而不是站在那儿等它自己出现在输入框里
        logAuto(
            when {
                res.written -> "上一句已发，接着填：${next.take(16)}"
                res.pending -> "上一句已发，已排队：${next.take(16)}"
                else -> "上一句已发，下一段已复制到剪贴板：${next.take(16)}"
            }
        )
        // 新的一段等于重新开始等发送，看门狗要重新计时
        if (batchActive) {
            // 演示：下一段也是自己点发送，不是等人按。
            // 同时把"刚写进去的是哪句"换成这一段 —— 不换的话，确认发出时
            // 拿上一段的文本去找，永远找不到（于是重试、换招、最后停下）。
            if (demoActive) {
                // 挂起（pending）也算"这句话已经交给输入法了"：它随时会上屏，
                // 上屏之后如果被平台清掉，重放要靠 demoDraftText 才知道该写回哪一句。
                if ((res.written || res.pending) && next.isNotBlank()) {
                    demoDraftText = next
                    demoRescued = false
                    demoSkippedDraft = ""
                    // 新的一段有自己的重放预算 —— 不充的话，第二段被平台清空时
                    // demoReplayDraft 直接返回 false，只能停下来（第一段有，第二段没有）。
                    demoReplayLeft = DEMO_REPLAY_MAX
                    demoDraftPeer = NodeQuery.peerName(root, profile)
                }
                armDemoSend()
            } else {
                armBatchWatchdog()
            }
        }
        // 队列里还有就为它排兜底。
        //
        // 不排的话，第三段只能靠"检测到发送"这一条路 ——
        // 而检测一漏（列表刷新慢、刚好在看别的地方），第三段就永远不出现。
        // 实测三句开场白：第一段、第二段都出来了，第三段没了。
        if (com.autoreply.app.core.guard.DraftQueue.size() > 0) scheduleNextSegment()
        return true
    }

    /**
     * 界面驱动的自动触发 —— 不依赖通知。
     *
     * 为什么需要这个：同城夜聊和他趣都**不发系统通知**，未读只在 App 内显示红点
     * （用户实测两个平台都收不到通知）。但消息一到，列表就多一条，
     * 无障碍事件必然触发 —— 这是比通知更可靠的信号。
     *
     * 而且它比通知信息更全：通知只有一句摘要，这里能拿到整段对话。
     */
    /** 已经排过的补检时刻（elapsedRealtime）。0 = 没排。 */
    private var deferredCheckAt = 0L

    /**
     * 防抖期满后补查一次。
     *
     * 只挂一次：无障碍事件一来就是十几条，每次都 post 一个延时任务会让
     * "补查"叠成一串，同一秒里跑七八遍。
     */
    private fun scheduleDeferredAutoCheck(delayMs: Long) {
        val at = SystemClock.elapsedRealtime() + delayMs
        if (deferredCheckAt > 0L && Math.abs(deferredCheckAt - at) < 800L) return
        deferredCheckAt = at
        mainHandler.postDelayed({
            deferredCheckAt = 0L
            if (!batchActive && !autoRunning) maybeAutoReplyOnChange()
        }, delayMs)
    }

    private fun maybeAutoReplyOnChange() {
        // 判定链刚说过"先等等" —— 到点之前别再判了
        if (SystemClock.elapsedRealtime() < autoPostponedUntil) return
        val cfg = config ?: return

        val root = targetRoot() ?: return
        val pkg = root.packageName?.toString() ?: return
        val profile = Profiles.forPackage(pkg) ?: return
        // 读不到消息的平台（他趣：整棵树被 noimp 摘掉）只能等通知，
        // 而它们偏偏不发通知 —— 这类平台只能手动，或者靠输入法方案
        if (profile.message.isEmpty()) return
        if (!NodeQuery.isChatPage(root, profile)) return

        val messages = NodeQuery.readMessages(root, profile)
        val peer = NodeQuery.peerName(root, profile)

        // 数据闭环：她回了一句 → 给上一条发出去的话回填"有没有被回、回多长"。
        // 内部只补最近一条 replied_at=0 的记录，重复调用不会重复计。
        // 写库必须离开主线程：这段跑在无障碍回调里。
        if (messages.lastOrNull()?.fromOther == true) {
            val lastLen = messages.last().text.length
            dbAsync {
                com.autoreply.app.core.memory.SessionStore.markReplied(this, pkg, peer, lastLen)
            }
        }

        // 对方插话 → 断句的后几段立刻作废（自动触发这条路也要，不能只写在连点里）
        //
        // **刚填完这几秒不算插话。** 填入本身就会改变界面，这个回调立刻重进一次，
        // 那时读到的还是同一条旧消息 —— 不分青红皂白清队列，第 2 段就永远发不出去，
        // 表现为「回复只剩半句」。2026-12-06 实测：填入后 231 毫秒就被清掉了。
        val justFilled = lastFillAt > 0L &&
            SystemClock.elapsedRealtime() - lastFillAt < 8_000L
        if (!justFilled && com.autoreply.app.core.guard.DraftQueue.size() > 0 &&
            messages.lastOrNull()?.fromOther == true
        ) {
            com.autoreply.app.core.guard.DraftQueue.clear()
            logAuto("对方插话：丢掉还没发的分段，按新话重新生成")
            // **清掉之后必须有人接着走。**（2026-12-13）
            //
            // 队列清空的那一刻，等它的那把分条轮询会自己退出（队列没了），
            // 而这个回调下面紧接着就是 `if (batchActive) return` —— 演示里
            // 没有人再排下一步。真机症状：打招呼三条只发了一条，对方回了一句，
            // 整场就停在那里，面板每 30 秒喊一次「没有任何动作」。
            // 这里把主循环叫回来：它会判「这个会话刚回过一条」→ 去下一个会话。
            demoHandBack("对方插进了新话，没发完的分段作废")
        }

        // ★ 发送检测必须最先做，不受下面任何"要不要自动回"的条件约束。
        //
        // 这里踩过一次：把它放在防抖后面，结果"填完草稿 2 秒后点发送"
        // 这个最常见的情况永远检测不到 —— 已发计数不涨、连点不推进、
        // 断句的第二段也不出现，三个症状全都由这一个顺序错误引起。
        //
        // 判断依据是「同一个会话里，我发的最后一条变了」，不依赖草稿被原样发出
        //（用户可能改几个字，也可能自己手打，那些同样是真实发送）。
        val nowWall = System.currentTimeMillis()
        val tracker = SentTracker(this)
        val sentByCount = tracker.detectNewSent(messages, peer, nowWall)
        // 第二条判据：**填进去的那句话自己出现在右侧**。
        //
        // 条数判据有个已知盲区 —— 消息列表只读可见区域，发完之后旧气泡滚出屏幕、
        // 新气泡滚进来，条数可能**不变**，于是"明明发出去了"被判成"没发"：
        // 配额不涨、连点不推进、断句的第二段永远不填。三个症状同一个原因。
        //
        // 只在 90 秒内认：更早的 pending 本身就该作废，
        // 否则会和历史里一句同款的旧气泡混淆，把"还没发"误判成"发了"。
        val pendingRecent = tracker.pending?.let { nowWall - it.at < 90_000L } == true
        val sentByText = !sentByCount && pendingRecent &&
            tracker.confirmIfSent(messages, peer, nowWall)

        // **演示只认文本。**
        //
        // 条数判据在演示里靠不住：2026-12-06 真机，那一下点到了表情键，
        // 表情面板弹起来把消息区顶得重排，readMessages 多读出一条 →
        // 条数 +1 → 日志写「已发出 1/30 条」，框里那句还在、对方一条没收到。
        // 「条数是读到了几条，文本才是读到的是不是我写的那句」。
        //
        // 演示走自己的确认（demoAfterTap，宽松到 similar ≥ 0.55），
        // 这里只把「文本命中」当成推进信号；命中不了的交给那边的轮询。
        if (sentByCount) tracker.clear()
        val sentConfirmed = if (demoActive) sentByText else (sentByCount || sentByText)
        if (sentConfirmed) {
            recordPacerSent(cfg, nowWall)
            noteSentOk()
            // 记下"我说了什么、有没有带问号"，这些都是回复率的分析维度
            val myLastSent = messages.lastOrNull { !it.fromOther }?.text.orEmpty()
            dbAsync {
                com.autoreply.app.core.memory.SessionStore.rememberSent(
                    this, pkg, peer, myLastSent, source = "auto", now = nowWall,
                )
            }
            // 断句：这句话是拆开发的，先接着填下一句 —— 不切会话
            if (fillNextSegment(root, profile)) return
            // 连点模式下，"你点了发送"就是推进信号
            onBatchSent()
        }

        // ★ 以下才是"要不要自动生成草稿"，三个门都只该管这件事
        //
        // 连点进行中：两条路都跑 runAuto 会互相踩（连点填完一句、自动触发又填一次
        // 就是「你好啊你好啊」），而且自动触发会被精力和冷却拦住刷出一堆日志。
        if (batchActive) return
        if (autoRunning) return
        // 刚填过字的 5 秒内不触发：填入让输入框变化，那个变化本身又会触发一次
        // content_changed —— 不拦的话"填了"会被当成"有新消息"。
        val sinceFill = SystemClock.elapsedRealtime() - lastFillAt
        if (sinceFill < 5_000L) {
            // 防抖是用来挡"自己填入触发的界面变化"，但它会把对方 2~3 秒内的**秒回**
            // 一起吞掉 —— 而那条消息之后可能再也没有事件把程序叫醒。
            // 补一次：防抖期满 +200ms 再查一遍（同一时间点只挂一次，避免堆积）。
            scheduleDeferredAutoCheck(5_000L - sinceFill + 200L)
            return
        }
        // L0 档不自动：那个档位的定义就是"人自己停在页面里，程序只负责填"
        if (cfg.level < AppConfig.LEVEL_NOTIFY) return

        // 最后一条如果是**我方的**（刚发完招呼、或刚发完一句），就不该自动生成。
        //
        // 真机症状（2026-11-28）：发完开场白后程序又写了一句，屏幕上看着像"在回我自己"。
        // 根因是下面只取"最后一条**对方**消息"，对方那句旧招呼照样会被拿去生成。
        // 判定链里也有一道同样的门（ReplyFlow），这里先拦是为了**连模型都不调**。
        //
        // ---- 但有一件事必须在这里做：多发开场白的续发 ----
        //
        // 「最后一条是我方的」正是续发的场景（我说了第 1 条、对方还没回）。
        // 所以先问一句"这套开场白还要不要接着发"，要就由它接手、直接 return。
        // 判据全在 GreetingProgress 里：上次那条确认发出 + 离开够久 + 同一天。
        if (messages.lastOrNull()?.fromOther != true) {
            if (tryResumeGreeting(messages, peer, nowWall)) return
            return
        }

        val last = messages.lastOrNull { it.fromOther } ?: return
        // 对方回话了 → 这套多发开场白到此为止。
        //
        // 不清的话，游标会一直挂着；等你哪天又把最后一条变成"我方"，
        // 它就会突然从第 2 条开始补 —— 而那早就是另一段对话了。
        //
        // **必须比 key**：游标同时只跟一个会话，这里清的是"当前这个会话"的。
        // 不比的话，在 A 里看到对方回话会把 B 还没补完的那套一起清掉。
        val gp = com.autoreply.app.core.guard.GreetingProgress(this)
        val gpKey = peer.ifEmpty { messages.firstOrNull()?.text?.take(12).orEmpty() }
        if (gpKey.isNotEmpty() && gp.state()?.key == gpKey) {
            gp.clear()
            logAuto("对方回了，这套开场白结束")
        }
        // 指纹必须带昵称。交友平台大量新会话第一句都是「你好」，
        // 只按「条数 + 文本」判断的话，从 A 会话切到 B 会话，
        // 两边都是 1 条「你好」→ 指纹相同 → 判定成"消息没变"，那条招呼就被漏掉。
        //
        // 分隔符用 U+241F：昵称或消息里都可能出现竖线，撞上会把两个会话粘成一个。
        val fingerprint = "$peer\u241F${messages.size}\u241F${last.text.trim()}"
        if (fingerprint == lastSeenFingerprint) return
        lastSeenFingerprint = fingerprint

        runAuto(null)
    }

    /** 最近一次「开场白被拒」写进日志的时刻，60 秒内不重复写。 */
    private var lastGreetNoteAt = 0L

    /**
     * 多发开场白的续发：上次填的那条已经发出、对方还没回、离开够久 → 补下一条。
     *
     * 这里只做"该不该问"，判据全在 [com.autoreply.app.core.guard.GreetingProgress]：
     * 上次那条对得上（确认发出）+ 隔了 8 分钟以上 + 同一天。
     * 三条缺一条就什么都不做 —— "对方不回就连甩三条"是这套行为里最像脚本的一种。
     *
     * @return true 表示已经接手（调用方应当停下）。
     */
    private fun tryResumeGreeting(
        messages: List<ChatMessage>,
        peer: String,
        now: Long,
    ): Boolean {
        val cfg = config ?: return false
        if (!cfg.greetingMulti || !cfg.greetingEnabled) return false
        if (!cfg.feature(Feature.GREETING)) return false
        // 连点 / 正在生成时不插手：这两条路各有各的节奏，插一句进去会踩在一起。
        if (autoRunning || batchActive) return false
        // 刚填过字：那次界面变化是自己造成的，不代表你在这个会话里待够了
        if (SystemClock.elapsedRealtime() - lastFillAt < 5_000L) return false

        val sessionKey = peer.ifEmpty { messages.firstOrNull()?.text?.take(12).orEmpty() }
        if (sessionKey.isEmpty()) return false

        val lastSelf = messages.lastOrNull { !it.fromOther }?.text.orEmpty()
        val progress = com.autoreply.app.core.guard.GreetingProgress(this)
        // 必须在 resumeIndex 之前取原因：resumeIndex 判定不通过时会先 clear() 清掉游标，
        // 之后再调 whyNot 只会读到 null，导致被拒原因永远打不进日志。
        val why = progress.whyNot(sessionKey, lastSelf, now)
        val idx = progress.resumeIndex(sessionKey, lastSelf, now)
        if (idx < 0) {
            // 只在"已经有结论"时写一句，且 60 秒内不重复 ——
            // 界面每 900ms 变一次，每次都写会把有用的日志淹掉。
            if (why != null && now - lastGreetNoteAt > 60_000L) {
                lastGreetNoteAt = now
                logAuto("开场白续发：$why")
            }
            return false
        }
        val total = progress.state()?.total ?: 0
        logAuto("开场白续发：补第 ${idx + 1}/$total 条（上次那条已发出、对方未回）")
        runAuto(null, greetingPart = idx)
        return true
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event == null) return
        // **所有事件都数一遍**（不只是窗口切换）：这个计数是"事件流还活着吗"的
        // 唯一证人 —— 2026-12-11 720 那台有 30 秒一条事件都没进来，而轨迹里
        // 看不出这 30 秒是"没人切窗口"还是"服务根本没在收事件"。见 [armFgWatch]。
        evRecv++
        val pkg = event.packageName?.toString()
        // 用户主页（没有输入框）的「私聊打招呼」浮签：按当前页面显隐（人点一次才动）。
        // 不把「窗口列表变化」那类事件算进来：太密（弹菜单/滚动都刷），
        // 只留窗口切换与内容变化两类，足够覆盖「进主页 / 进聊天页 / 切走」。
        if (event.eventType == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED ||
            event.eventType == AccessibilityEvent.TYPE_WINDOW_CONTENT_CHANGED
        ) {
            com.autoreply.app.platform.ProfileGreetBubble.wake(this)
        }

        // **窗口轨迹要在"只认目标平台"之前记。**
        //
        // 把它顶到桌面的那个窗口，恰恰永远不是目标平台（桌面 / 输入法 /
        // 系统的「想要打开…」确认框）。原来越过下面那行 isTarget 就 return，
        // 于是"为什么掉到桌面"在设备上一点痕迹都没有，只剩"看不到目标界面"
        // 这个结果 —— 2026-12-11 720 那台就是靠用户截图才看出前台是 launcher。
        if (event.eventType == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) {
            traceWindow(pkg, event.className?.toString())
        }

        if (pkg == null) return

        // 系统安装界面：只有用户开了「装的时候自动点安装」才动手，
        // 而且只在我们**刚发起过安装**的那 3 分钟里（[UpdateChecker.shouldTapInstaller]）。
        //
        // **必须排在 isTarget 之前**：安装器的包名永远不属于任何目标平台，
        // 放到 isTarget 后面等于这段代码永远不会执行 —— 和"开关没开"一模一样。
        if (UpdateChecker.isInstallerPackage(pkg)) {
            armInstallTap()
            return
        }

        // 自己的界面永不缓存。少了这一行，用户切回来点「抓取」，
        // 缓存里就是自己这一页的节点树 —— 看起来像抓取坏了，其实是抓错对象。
        if (pkg == packageName) return

        if (!isTarget(pkg)) return

        // 摘树平台顺手采最近无障碍事件里的文本，方便排查事件层有没有吐出消息
        recordDiagnosticEvent(pkg, event)

        // 有挂起的通知时，目标 App 的每一次界面变化都试一次。
        // 用户点开会话的那一刻就是这个时机，抓不到就只能等他再点。
        if (pendingHit != null) tryAutoReply()

        // 界面驱动的自动触发。平时节流 900ms：读消息要遍历树，
        // 而列表滚动一次能发几十个事件，不节流会把主线程拖住。
        //
        // 但连点模式下（或还有断句没发完），"及时切下一个"比省这点 CPU 重要得多 ——
        // 发完一条就该走，没人会在那儿等着对方回复。所以这时收到 350ms。
        val elapsed = SystemClock.elapsedRealtime()
        val urgent = batchActive || com.autoreply.app.core.guard.DraftQueue.size() > 0
        // 200ms 而不是 350：断句的第二段要等"检测到发送 → 再填"，
        // 这个间隔直接叠加到用户感知的延迟上。再把每轮遍历树的成本压到
        // 可接受范围 —— 只读一次消息列表，不跑判定链。
        val interval = if (urgent) 200L else AUTO_CHECK_INTERVAL_MS
        if (elapsed - lastAutoCheckElapsed >= interval) {
            lastAutoCheckElapsed = elapsed
            maybeAutoReplyOnChange()
        }

        // 连点收工后的观察期：界面上任何一次变化都可能是"来了新的未读会话"。
        // 放在自动回复之后 —— 先保证正常回消息，再考虑要不要接着连点。
        if (!batchActive) maybeResumeBatch(pkg)

        // 演示冷却期间的"提前叫醒"：箭头一出现就接上，不等 4~20 秒后的那个轮询点。
        // 上面那条只在 !batchActive 时干活，恰是演示冷却的反面（那时 batchActive 还是 true），
        // 两者不会同时生效。
        wakeDemoCool(pkg)

        val now = SystemClock.elapsedRealtime()
        if (now - lastDumpElapsed < MIN_DUMP_INTERVAL_MS) return

        val root = targetRoot() ?: return
        lastDumpElapsed = now
        cachedDump = NodeDumper.dump(root, labelOf(pkg))
        cachedAtWall = System.currentTimeMillis()
        cachedPkg = pkg
    }

    override fun onInterrupt() {}

    override fun onUnbind(intent: Intent?): Boolean {
        invalidateReplyReads()
        com.autoreply.app.platform.ProfileGreetBubble.hide(this)
        instance = null
        cachedDump = ""
        attached = false
        // 接线要跟着撤：不撤的话回调会打到 instance == null 的服务上，
        // 真机表现是"通知还在收、但每一次都空转"。
        MessageNotificationListener.removeListener(hitListener)
        MessageNotificationListener.diag = null
        unregisterClipListener()
        stopDiagBeat()
        stopFgWatch()

        // 返回 true：接受系统以后再绑回来，那时走 `onRebind`（服务实例不重建）。
        // 返回 false 也能用 —— 系统会改走 `onServiceConnected`。两条路现在都接到
        // 同一个 `attachAsConnected` 上，所以这不影响"能不能恢复"；true 的语义
        // 只是更准：这是系统界面的常驻读取者，不存在"这次用完别再绑"。
        return true
    }

    /**
     * 系统重新绑上来（[onUnbind] 返回 true 之后才有这条路径）。
     *
     * 不接管这条回调的后果不是崩溃，是**静默**：服务对象还活着、开关也开着，
     * 但通知监听 / 剪贴板 / 心跳全没接回去 —— 从外面看就是"开了但什么都没发生"，
     * 日志一行都不报。
     */
    override fun onRebind(intent: Intent?) {
        super.onRebind(intent)
        // 服务实例没被销毁，config / Profiles 都还在，不用重读。
        attachAsConnected()
        logAuto("读屏服务已重新连接")
    }

    /** 配置的目标包名集合。空表示"没指定，任何非系统界面都算"。 */
    fun targets(): List<String> = config?.targetPackages ?: emptyList()

    /**
     * 系统界面判断 —— 这些永远不是要抓的对象。
     *
     * 这里踩过两次坑，两次都表现为"抓取看起来能跑，但抓到的不是目标"：
     *
     * 1. 包名留空时规则是"非本 App 即目标"，而导航栏、状态栏、桌面、输入法
     *    统统满足"非本 App" → 抓到 com.android.systemui 的 navigation_bar_frame。
     *    更糟的是 systemui 的窗口内容事件极频繁（状态栏时间每秒刷新），
     *    缓存一直被它覆盖，表现为"换几个 App 都抓到同一份"。
     *
     * 2. 分屏 / 自由窗口模式下，窗口容器的包名是 `android`（不是 systemui），
     *    抓到的是 #flexible_task_caption_view_root 这种标题栏（最小化/关闭按钮）。
     *    所以必须单独排除 `android` 这个包名。
     *
     * 用关键字匹配而不是枚举全部包名：各家 ROM 的 launcher / 输入法包名太多，
     * 穷举必然漏。
     */
    private fun isSystemUi(pkg: String): Boolean {
        if (pkg == packageName) return true
        // 系统框架自身的窗口：分屏/自由窗口的标题栏、Toast、音量条都在这里
        if (pkg == "android") return true
        if (pkg.startsWith("com.android.systemui")) return true
        if (pkg.startsWith("com.android.settings")) return true
        if (pkg.contains("launcher", ignoreCase = true)) return true
        if (pkg.contains("inputmethod", ignoreCase = true)) return true
        if (pkg.contains("permissioncontroller", ignoreCase = true)) return true
        if (pkg.startsWith("com.android.packageinstaller")) return true
        return false
    }

    /**
     * 包名 → 应用名。拿不到就返回空，不影响 dump 的其他部分。
     *
     * 存在的理由很实际：用户装了多个同类 App 时，光看 `com.huwei.fox`
     * 根本分不清是哪个软件，而去系统设置里翻应用信息又要多跑一趟。
     * 抓一次就把「这是谁」和「界面长什么样」一起给出来。
     */
    private fun labelOf(pkg: String?): String {
        if (pkg.isNullOrEmpty()) return ""
        return try {
            val pm = packageManager
            pm.getApplicationLabel(pm.getApplicationInfo(pkg, 0)).toString()
        } catch (_: Exception) {
            ""
        }
    }

    fun isTarget(pkg: String?): Boolean {
        if (pkg == null) return false
        if (isSystemUi(pkg)) return false
        val list = targets()
        // 设置里没填（也没在设置页勾任何已装平台）= 认所有在 profiles.json 里配过的平台。
        //
        // 原来写的是"没填就认任意包名"，结果是：用户切到任何一个 App，
        // 都可能被当成目标界面拿进来，然后在 forPackage 那里失败，
        // 报一句"这个平台没有配置" —— 但用户根本没让它去认那个 App。
        // 改成"只认配置过的"，新增平台只要加一段 json 就能直接用，
        // 不必再去设置页手填包名。
        //
        // 填了（或设置页勾了）就**只认填的那些**。原来这里写的是
        // `list.contains(pkg) || configured`，导致勾选框选「只运行一个」时
        // 其他内置平台照样被当目标 —— 单个 / 多个的选择形同虚设。
        if (list.isEmpty()) return Profiles.forPackage(pkg) != null
        return list.contains(pkg)
    }

    /**
     * 只接受「应用窗口」。
     *
     * 单看包名不够：TYPE_SYSTEM 的窗口可以属于任何包名，
     * 而 TYPE_APPLICATION 才是真正承载 App 界面的那一层。
     * 分屏时有多个 TYPE_APPLICATION 窗口，按 z-order 取第一个命中目标的。
     */
    private fun isAppWindow(w: android.view.accessibility.AccessibilityWindowInfo): Boolean =
        w.type == android.view.accessibility.AccessibilityWindowInfo.TYPE_APPLICATION

    /**
     * 目标 App 的根节点。
     *
     * **不要用 rootInActiveWindow 直接判"目标在不在"**：
     * 用户开分屏/小窗时，目标 App 明明就在屏幕上，rootInActiveWindow
     * 返回的却可能是标题栏或另一个窗口。先看活动窗口，不是就遍历 windows 按包名找。
     */
    /**
     * 该 App 的所有窗口根。弹窗盖住时，输入框往往在"下面那个窗口"里。
     */
    fun allTargetRoots(): List<AccessibilityNodeInfo> {
        val out = ArrayList<AccessibilityNodeInfo>(4)
        runCatching {
            rootInActiveWindow?.let { if (isTarget(it.packageName?.toString())) out.add(it) }
            windows?.forEach { w ->
                runCatching {
                    val r = w.root
                    if (r != null && isTarget(r.packageName?.toString())) out.add(r)
                }
            }
        }
        return out
    }

    /**
     * 「按住 说话」：在聊天页那个按钮上按住 [holdMs] 毫秒再松开，平台自己录、自己发。
     *
     * ## 为什么只能这么做
     *
     * 平台不会接收外部音频 —— 发语音条只能是**它自己调麦克风**录。
     * 而"按住说话"是按压式交互，无障碍又没有"按下不放"的 API，
     * 唯一办法是 `dispatchGesture` 画一个"停在原地 N 毫秒"的手势（API 24+）。
     * 这样录进去的是**用户真声**，不是合成的，也不是我们注入的音频。
     *
     * ## 为什么按文本找，不按坐标
     *
     * 心遇那排功能图标（礼物/红包/表情…）全是无 id 的 ImageView，
     * 按坐标点错一下就是**送礼物**（真扣钱）。文本「按住 说话」是唯一稳的锚点；
     * 找不到就返回 false，绝不猜。
     */
    fun holdToTalk(holdMs: Int): Boolean {
        if (android.os.Build.VERSION.SDK_INT < 24) return false
        val node = findVoiceButton() ?: return false
        if (com.autoreply.app.platform.TextWriter.holdNode(this, node, holdMs)) {
            logAuto("语音：按住「${node.text ?: "说话"}」${holdMs / 1000} 秒（平台自己录、自己发）")
            return true
        }
        return false
    }

    /**
     * 当前是不是已经在"语音模式"（树里有没有「按住 说话」）。
     *
     * 两个模式是**互斥**的，这是这次踩的坑：
     * 有键盘 = 文字模式（没有语音按钮）；语音模式 = 平台把输入框换成录音条，
     * 输入法跟着收起，面板上的按钮就点不到了。所以不能"先在面板点按钮再切模式"，
     * 必须**由程序替你切**（见 [prepareVoiceMode]）。
     */
    fun isVoiceMode(): Boolean = findVoiceButton() != null

    /**
     * 准备语音模式：已经在就返回 true；不在就点一下输入框左边的模式切换键，返回 false
     * （切换有动画，调用方要等几百毫秒再确认）。
     *
     * 模式切换键的找法：**和输入框同一水平带、整体在输入框左侧、可点击**的最靠右那个节点。
     * 为什么不写死坐标：不同机型分辨率不同，写死必然偏；而"输入框左边那颗键"
     * 是这个布局里稳定的语义关系。它也不像礼物/红包那样会扣钱 —— 点错最多弹个表情面板，
     * 再点一次就回来了。
     */
    fun prepareVoiceMode(): Boolean {
        if (isVoiceMode()) return true
        val sw = findModeSwitch() ?: return false
        val ok = com.autoreply.app.platform.TextWriter.tapNode(this, sw)
        if (ok) logAuto("语音：已切到语音模式（点输入框左侧的切换键）")
        return false
    }

    private fun findVoiceButton(): android.view.accessibility.AccessibilityNodeInfo? {
        for (root in allTargetRoots()) {
            val hit = NodeQuery.collect(root) { n ->
                val t = n.text?.toString().orEmpty()
                val d = n.contentDescription?.toString().orEmpty()
                (t.contains("按住") && (t.contains("说话") || t.contains("录音"))) ||
                    (d.contains("按住") && (d.contains("说话") || d.contains("录音")))
            }.firstOrNull()
            if (hit != null) return hit
        }
        return null
    }

    private fun findModeSwitch(): android.view.accessibility.AccessibilityNodeInfo? {
        for (root in allTargetRoots()) {
            val pkg = root.packageName?.toString().orEmpty()
            val profile = Profiles.forPackage(pkg) ?: continue
            val input = NodeQuery.firstMatch(root, profile.input) ?: continue
            val ir = android.graphics.Rect()
            input.getBoundsInScreen(ir)
            if (ir.width() <= 0) continue

            // 和输入框同一水平带（垂直重叠超过一半）、整体在它左边、可点的节点
            val cands = NodeQuery.collect(root) { n ->
                if (!n.isClickable) return@collect false
                val r = android.graphics.Rect()
                n.getBoundsInScreen(r)
                val overlap = minOf(r.bottom, ir.bottom) - maxOf(r.top, ir.top)
                r.right <= ir.left && overlap > ir.height() / 2 && r.width() > 0
            }
            // 取最靠右的（离输入框最近的那个才是模式切换键，再往左是"更多"之类）
            return cands.maxByOrNull {
                val r = android.graphics.Rect()
                it.getBoundsInScreen(r)
                r.right
            }
        }
        return null
    }

    fun targetRoot(): AccessibilityNodeInfo? {
        val active = rootInActiveWindow
        val activePkg = active?.packageName?.toString()
        if (isTarget(activePkg)) {
            lastTargetPkg = activePkg
            return active
        }

        val list = windows ?: return null
        for (w in list) {
            if (w == null) continue
            if (!isAppWindow(w)) continue
            val r = w.root ?: continue
            val pkg = r.packageName?.toString()
            if (isTarget(pkg)) {
                lastTargetPkg = pkg
                return r
            }
        }
        return null
    }

    /** 目标 App 窗口在屏幕上的位置。分屏时它只占半屏，任何区域计算都要按这块算。 */
    fun targetWindowBounds(): Rect? {
        val list = windows ?: return null
        for (w in list) {
            if (w == null) continue
            if (!isAppWindow(w)) continue
            val r = w.root ?: continue
            if (!isTarget(r.packageName?.toString())) continue
            val rect = Rect()
            w.getBoundsInScreen(rect)
            if (rect.width() > 0 && rect.height() > 0) return rect
        }
        return null
    }

    /**
     * 当前所有窗口的概览，供排查用。
     *
     * 抓错东西时，光看抓到的节点树无法判断"为什么抓到了它"；
     * 附上窗口清单就能一眼看出：当时屏幕上有哪些窗口、都是什么类型、谁在前。
     */
    fun describeWindows(): String {
        val list = windows ?: return "（拿不到窗口列表：无障碍服务可能未连接）"
        if (list.isEmpty()) return "（窗口列表为空）"
        val sb = StringBuilder()
        for ((i, w) in list.withIndex()) {
            if (w == null) {
                sb.append("# $i null\n")
                continue
            }
            val pkg = w.root?.packageName?.toString() ?: "?"
            val type = when (w.type) {
                android.view.accessibility.AccessibilityWindowInfo.TYPE_APPLICATION -> "APP"
                android.view.accessibility.AccessibilityWindowInfo.TYPE_INPUT_METHOD -> "IME"
                android.view.accessibility.AccessibilityWindowInfo.TYPE_SYSTEM -> "SYS"
                android.view.accessibility.AccessibilityWindowInfo.TYPE_ACCESSIBILITY_OVERLAY -> "A11Y"
                android.view.accessibility.AccessibilityWindowInfo.TYPE_SPLIT_SCREEN_DIVIDER -> "DIVIDER"
                else -> "OTHER(${w.type})"
            }
            val rect = Rect()
            w.getBoundsInScreen(rect)
            sb.append("# $i $type $pkg ")
                .append("[${rect.left},${rect.top},${rect.right},${rect.bottom}]")
                .append(if (w.isActive) " active" else "")
                .append(if (w.isFocused) " focused" else "")
                .append('\n')
        }
        return sb.toString()
    }

    /**
     * 兜底：未登记包名的 App，也要能抓一份给它"上户口"。
     *
     * 新平台第一次接入时，profiles.json 里还没有它 → isTarget() 返回 false →
     * targetRoot() 拿不到 → 抓取按钮只会甩一句"没抓到界面"。可这时窗口明明在
     * （就是本机爱聊那次：窗口清单里有 `APP com.mosheng [0,0,1080,2400]`，
     * 说明根节点可读的，不是 App 屏蔽了无障碍）。
     *
     * 所以取面积最大、非本 App、非系统 UI 的 TYPE_APPLICATION 窗口 ——
     * 也就是"用户正盯着的那个别的 App"。抓到的树只用于排查，不进缓存。
     */
    private fun fallbackAppRoot(): AccessibilityNodeInfo? {
        val list = windows ?: return null
        var best: AccessibilityNodeInfo? = null
        var bestArea = 0
        for (w in list) {
            if (w == null || !isAppWindow(w)) continue
            val r = w.root ?: continue
            val pkg = r.packageName?.toString() ?: continue
            if (pkg == packageName || isSystemUi(pkg)) continue
            val rect = Rect()
            w.getBoundsInScreen(rect)
            val area = rect.width() * rect.height()
            if (area > bestArea) {
                bestArea = area
                best = r
            }
        }
        return best
    }

    /** 前台是不是目标 App。L0 档要靠它决定能不能动作。 */
    fun isTargetForeground(): Boolean = isTarget(rootInActiveWindow?.packageName?.toString())

    data class Snapshot(val text: String, val source: String)

    /**
     * 前台就是目标时抓实时；否则退回最近一次缓存；再不行抓一个未登记平台兜底。
     *
     * 不管走哪条路，末尾都附一份「当前窗口」清单 —— 抓错对象时，
     * 光看节点树看不出为什么抓到了它；有窗口清单就能直接看到
     * 当时屏幕上有哪些窗口、什么类型、谁在前。
     */
    fun snapshot(): Snapshot? {
        val body: String
        val source: String
        val root = targetRoot()
        if (root != null) {
            body = NodeDumper.dump(root, labelOf(root.packageName?.toString()))
            cachedDump = body
            cachedAtWall = System.currentTimeMillis()
            cachedPkg = root.packageName?.toString() ?: ""
            source = "实时"
        } else {
            // 未登记的平台：抓一份进来，好让人照着往 profiles.json 加选择器。
            // 不写缓存 —— 缓存代表"这个平台的树"，混进别的 App 会误导后续判断。
            val other = fallbackAppRoot()
            if (other != null) {
                val pkg = other.packageName?.toString().orEmpty()
                body = buildString {
                    append("# （未登记的平台：").append(pkg).append("）\n")
                    append("# 这份只是排查用。设置 → 目标应用包名 里加上它，或把它写进 profiles.json，\n")
                    append("# 下次抓取才会当成正式目标（也才会被自动回复链路使用）。\n\n")
                    append(NodeDumper.dump(other, labelOf(pkg)))
                }
                source = "实时（未登记 $pkg）"
            } else if (cachedDump.isNotEmpty()) {
                body = cachedDump
                val who = if (cachedPkg.isEmpty()) "" else "（$cachedPkg）"
                source = "缓存于 ${agoText(cachedAtWall)}$who"
            } else {
                return null
            }
        }
        val dumpedPkg = root?.packageName?.toString().orEmpty().ifEmpty { cachedPkg }
        val isSparseTree = body.contains("# 节点 1，") || body.contains("# 节点 0，")
        val evDiag = if (isSparseTree) {
            val lines = recentEventsFor(dumpedPkg)
            buildString {
                append("\n\n# ---- 最近无障碍事件文本（排查用）----\n")
                if (lines.isEmpty()) {
                    append("# （无：目标 App 在无障碍事件中未输出聊天文本）\n")
                } else {
                    lines.forEach { append(it).append('\n') }
                }
            }
        } else {
            ""
        }
        val text = body + evDiag + "\n\n# ---- 当前窗口（排查用）----\n" + describeWindows()
        return Snapshot(text, source)
    }

    private fun agoText(at: Long): String {
        if (at <= 0L) return "未知时间"
        val seconds = (System.currentTimeMillis() - at) / 1000
        return when {
            seconds < 60 -> "${seconds} 秒前"
            seconds < 3600 -> "${seconds / 60} 分钟前"
            else -> "${seconds / 3600} 小时前"
        }
    }
}
