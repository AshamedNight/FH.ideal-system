package com.autoreply.app.core.llm

import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.Feature
import com.autoreply.app.core.persona.Emotion
import com.autoreply.app.core.persona.Persona
import kotlin.random.Random

/**
 * 一轮对话。**故意不直接用 platform 的 ChatMessage** ——
 * 那个类带着 Rect（Android 类型），拉进来会把 core 绑在 Android 上，
 * 单测就跑不了了。platform 层负责把 ChatMessage 映射成这个。
 */
data class Turn(
    val text: String,
    val fromOther: Boolean,
    /** 这条对方消息是否带有平台小助手来源标签（如「来自缘分小助手」「自动打招呼」）。 */
    val fromAssistant: Boolean = false,
)

/**
 * 回复生成。
 *
 * 一次调用做四件事，顺序不能换：
 *   1. 输入侧边界检查 —— 对方提到借钱/报警这类，直接不生成
 *   2. 组装提示词 —— 人设 + 知识库 + 最近几轮
 *   3. 生成，然后清洗（去引号、去前缀、只留一句）
 *   4. 输出侧禁忌词检查 —— 命中就带着"上次错在哪"重写，最多两次
 *
 * 第 1 步和第 4 步是两个方向，不能合并：前者决定"这条不回"，
 * 后者决定"这句不能说"。合成一个词表会导致该沉默的时候回了、该重写的时候沉默了。
 */
class ReplyEngine(
    private val config: AppConfig,
    /**
     * 人设由外部传入，不在这里加载 —— 这样这个类不依赖 Context，
     * 判定逻辑可以脱离 Android 单测。
     */
    private val persona: Persona,
) {

    /**
     * 上一次生成关于"要不要带提问"的判定说明。
     *
     * 存在的理由很具体：用户把概率调到 100 还是没看到提问，而界面上
     * 完全没有线索区分"开关关了 / 还在间隔里 / 演练模式直出"。
     * 把判定原因写出来，一眼就知道该改哪个。
     */
    @Volatile
    var lastAskNote: String = ""
        private set

    sealed class Result {
        /**
         * [inputTokens]/[outputTokens] 是这一次**累计**（重写也算钱），来自服务端 usage，网关不返回时为 0。
         *
         * [estimatedInputTokens] 是本地按字符估的，只用来和服务端的数字做对照 ——
         * 中转/网关有可能改写 usage（把自带的 system prompt、工具定义一起算进去），
         * 那时 4301 这种数字就跟"我们发了多少"没关系了，成本判断也就失真。
         */
        data class Draft(
            val text: String,
            val attempts: Int,
            val inputTokens: Int = 0,
            val outputTokens: Int = 0,
            val estimatedInputTokens: Int = 0,
            /**
             * 这句已经是一条写好的完整消息，**不要再交给 SentenceSplitter 拆**。
             *
             * 只有固定开场白会置 true。库里的每一行是连着写的（铺垫 + 问句），
             * "做手工做到现在，你有上瘾的事没" 这种按逗号拆成两条发出去，
             * 用户只点一次发送就只发出前半句 —— 问句丢了，这句开场白等于白发。
             */
            val single: Boolean = false,
            /**
             * 已经切好的多条消息（目前只有「多发开场白」会用到）。
             *
             * 非空时 `text` 是这几条拼起来的全文（给人看），真正填字按这个列表
             * 一条一条来：先填第一条，剩下的进队列，发出去再填下一条。
             */
            val parts: List<String> = emptyList(),
            /**
             * 这句是**哪来的**：模型 / 话术库 / 开场白库 / 演练。
             *
             * 为什么要标：库和开场白这两条路**不调模型、不花 token**，
             * 但判定链原来一律写"第 1 次成稿"，用户看到"本次 0 token"就以为模型没接上。
             * 更糟的是他会拿库里的句子去和输入框里的模型输出对账 —— 永远对不上。
             */
            val source: String = "模型",
            /**
             * 「多发开场白」这一套一共几条。
             *
             * 0 = 与多发开场白无关。非 0 时调用方要拿它去 arm 持久化游标
             * （[com.autoreply.app.core.guard.GreetingProgress]），
             * 否则中途退出就再也接不上了 —— 那正是"设了三条只发一条"的成因。
             */
            val greetingTotal: Int = 0,
            /**
             * 这一次填的是第几条（0 基）。续发时要如实带出来 ——
             * 落游标时按它推进，永远记成 0 会让同一条被反复填进输入框。
             */
            val greetingIndex: Int = 0,
        ) : Result()
        /** 不该回：要么没有对方的消息，要么触了输入侧边界。 */
        data class Blocked(val reason: String) : Result()
        data class Failed(val reason: String) : Result()
    }

    /**
     * 同步执行，会阻塞（网络请求）。调用方必须放在后台线程。
     *
     * @param peer 对方昵称，只给开场白的 `{昵称}` 槽位用。读不到就传空 ——
     *   带该槽位的那几条会被跳过，而不是把花括号发出去。
     * @param facts 「关于对方」的事实（"28 岁"、"在淄博"、"做美容"…），来自
     *   [com.autoreply.app.core.memory.SessionStore]。放这里而不是 persona 里：
     *   persona 是"我是谁"，这些是"她是谁"，而且按会话变 ——
     *   混进 persona 会让每换一个人都重建那份大提示词。
     * @param followup 她之前说过、还没下文的事（"我明天要面试"）。
     *   有它时**强制**在结尾问一句进展 —— 这比题库里随机挑一句有用得多，
     *   也是主动提问唯一"不像查户口"的来源。
     */
    fun generate(
        turns: List<Turn>,
        peer: String = "",
        facts: List<String> = emptyList(),
        followup: String = "",
        goodReplies: List<String> = emptyList(),
        /**
         * 破冰：对方沉默后由人显式触发，生成一句**换话头**的开场。
         * 与正常回复的区别：不回答"最后一句"，所以不提问、不接话，
         * 只顺着已知信息自然抛一句。
         */
        reengage: Boolean = false,
        /**
         * 主动打招呼：用户显式点了「打招呼」，不等对方说话、只要一句开场白。
         *
         * 和破冰的区别：破冰仍要上下文并交给模型；打招呼手里一条消息都没有，
         * 直接用开场白库（或内置钩子库）**只出一条** —— 不走多发、不调模型。
         */
        greetOnly: Boolean = false,
        /**
         * 她说过的**一个具体细节**（"我妈的血压"、"我家那只猫"）。
         *
         * 和 recall（整句回扣）不同：这个用来问"后来怎么样了"。
         * 只在她隔了几小时以上说的才会被取到（见 SessionStore.takeDetail）。
         */
        detail: String = "",
        /**
         * 你们不是第一次聊（"第一次是 12 天前，上次是 3 天前"）。
         *
         * 空串表示第一次聊、或者认不出是同一个人 —— 那时宁可不说，
         * 也不能对着陌生人讲"好久不见"。
         */
        recap: String = "",
        /**
         * 「多发开场白」第几条（0 基）。-1 = 不续发。
         *
         * 由 [com.autoreply.app.core.guard.GreetingProgress] 算出来，不在这里算 ——
         * 这个类不碰 Context，读不了 SP，而且"上次那条到底发出去没有"要靠读屏，
         * 那是 platform 层的事。这里只负责"按给定的序号填一条"。
         */
        greetingPart: Int = -1,
        /**
         * 当前关系阶段（"newbie" / "familiar" / "close" / ""）。
         * 来自 [com.autoreply.app.core.memory.SessionStore.relationStage]，只放 user 段不破缓存。
         */
        relationStage: String = "",
        /**
         * 当前会话所在的平台包名（`com.hpbr.bosszhipin` 之类）。读不到就留空。
         *
         * 只用来判断"这一项在不在作用域内"：BOSS 那几项（固定回复库）绑死在
         * 一个平台上，别的平台即使把开关打开、库也填满，也不走这条路。
         * 传空 = 不知道在哪 → 一律按"不在作用域内"处理（失败方向是不做）。
         */
        pkg: String = "",
    ): Result {
        if (turns.isEmpty() && !greetOnly) {
            return Result.Blocked("没有对话消息")
        }
        val last = turns.lastOrNull { it.fromOther }
        if (last == null && !reengage && !greetOnly) {
            return Result.Blocked("没有对方发来的消息")
        }

        // 输入侧边界：命中就整条转人工，不生成（破冰且视口无对方消息时跳过）
        //
        // 但**不能只看"有没有这两个字"**（2026-12-05 真机）：对方说
        // 「自己自愿的，没法报警。你撞得那里还疼吗？」—— 他在讲自己那场事故，
        // 因为句子里有「报警」，整条被转人工，回不了。判据改成 boundaryHit。
        if (last != null) {
            val boundary = boundaryHit(last.text, persona.boundaries)
            if (boundary != null) {
                return Result.Blocked("对方提到「$boundary」，这类话题交给人工")
            }
        }

        val userBanned = config.bannedWords.split('\n', '，', ',')
            .map { it.trim() }
            .filter { it.isNotEmpty() }

        // 固定开场白：这个会话我还没说过话，而你配了开场白 —— 直接用，不调模型。
        // 省 token 只是顺带的好处，主要价值是"同一批人收到同一套招呼"，
        // 比每人一段风格飘忽的开场更像同一个人。
        val iSaidAlready = turns.any { !it.fromOther }
        val greetings = config.greetingLines

        // 还有一个条件：**对方先说的得是招呼**（或是带「来自缘分小助手」等标签的平台代发招呼）。
        //
        // 只看"我没说过话"是不够的 —— 心遇这类平台对方可能一上来就问
        // 「你多大」「哪的人」，那是具体问题，该正面答，
        // 拿模板开场白糊过去等于答非所问（对方会觉得你在敷衍）。
        val lastOtherTurn = turns.lastOrNull { it.fromOther }
        val peerOpenedWithGreeting = lastOtherTurn != null &&
            (lastOtherTurn.fromAssistant || isJustGreeting(lastOtherTurn.text))

        val echo = lastOtherTurn?.text.orEmpty()
        // 插件闸门与用户偏好分开：greetingEnabled 是"我勾没勾"，
        // Feature.GREETING 是"这个功能装没装"。两者都得成立才走模板。
        val greetAllowed = config.greetingEnabled && config.feature(Feature.GREETING)

        // ---- 主动打招呼（他趣/觅友这类读不到页面的平台，人显式点）----
        //
        // 不等对方说什么、也不看「开场白库」开关：点「打招呼」就是要主动出一句。
        // **只出一条**、不走多发 —— 连发几条是风控眼里最像脚本的形态
        //（2026-12-18 欢友封号那台就是三条开场白连发 1.4 秒一条）。
        // 也不调模型：主动打招呼手里没有任何上下文，模型只会写得更空泛。
        // 用户库里有填得上的就用库（游标轮换，尽量不跟上次撞句），
        // 全带 {昵称}/{原话} 填不上时用内置钩子库兜底；都没得填就明说。
        if (greetOnly) {
            pickGreeting(greetings, peer, echo)?.let {
                return Result.Draft(it, 1, 0, 0, 0, single = true, source = "开场白库")
            }
            pickGreeting(GreetingHooks.DEFAULT, peer, echo)?.let {
                return Result.Draft(it, 1, 0, 0, 0, single = true, source = "开场白库（内置）")
            }
            return Result.Blocked("开场白库里没有填得上的句子（都带 {昵称}/{原话}，而这里读不到）")
        }

        // ---- 续发：这一套还没发完，这次只补第 N 条 ----
        //
        // 走到这里的条件是"我已经说过话、对方还没回、离开够久"（判据全在
        // [com.autoreply.app.core.guard.GreetingProgress.resumeIndex]）。
        // 所以它**必须放在 !iSaidAlready 那道门外面** —— 续发的定义就是我已经说过了。
        //
        // 只发一条，且不塞 DraftQueue：一次只推进一格，出去的那句要不要"接着自动填"
        // 由下一次进入会话重新判。这样无论中途退出、锁屏、还是切走，
        // 状态都只记在游标里，不会出现"队列里还剩两句、进程没了就永远丢了"。
        if (greetAllowed && config.greetingMulti && greetingPart >= 0) {
            val filled = multiFilled(peer, echo)
            val text = filled.getOrNull(greetingPart)
            if (text != null) {
                return Result.Draft(
                    text = text,
                    attempts = 1,
                    single = true,
                    source = "开场白（续发 ${greetingPart + 1}/${filled.size}）",
                    greetingTotal = filled.size,
                    greetingIndex = greetingPart,
                )
            }
            // 序号越界（这套已经发完，或者你刚删掉了一条）→ 当没这回事，往下走。
        }

        if (greetAllowed && !iSaidAlready && peerOpenedWithGreeting) {
            // ---- 多发开场白：用户自己写的第一…五条，按顺序一条一条填 ----
            //
            // 优先级高于开场白库：勾了「多发」就是明确要用这几条。
            // 依然遵守"一条一条来"—— 这里只决定要发哪几句，
            // 什么时候填第二条由 DraftQueue + 发送检测决定，绝不连发。
            // **填几条发几条**：`multiFilled` 先把空行和填不上的滤掉，
            // greetingTotal 用过滤后的条数 —— 所以只填两条就真的只有两条，
            // 不会因为"五格里空了三格"而把空串也排进队列。
            if (config.greetingMulti) {
                val filled = multiFilled(peer, echo)
                if (filled.isNotEmpty()) {
                    return Result.Draft(
                        text = filled.joinToString("\n"),
                        attempts = 1,
                        single = true,
                        // 只有一条时 parts 留空，走"单条"那条老路更简单
                        parts = if (filled.size > 1) filled else emptyList(),
                        source = "开场白（多条）",
                        greetingTotal = filled.size,
                        // 显式写 0，不靠默认值：这条默认值将来一改，
                        // 游标就会从第 1 条开始记，表现是"第一条被跳过"
                        greetingIndex = 0,
                    )
                }
                // 全空或全填不上 → 往下走库 / 模型，别让用户对着空白卡住
            }

            // 用户自己配的库优先。
            //
            // 这一段的旧实现是 `chunked(3)` + 按「对方那句话的 hashCode」取模选组，
            // 两个后果都不好：所有说「你好」的人 hashCode 相同、永远同一组（轮换形同虚设）；
            // 而且对方还没回就连发三条，是整套行为里最像脚本的一种。
            // 现在按游标依次取，一条库项 = 一条消息。
            pickGreeting(greetings, peer, echo)?.let {
                return Result.Draft(it, 1, 0, 0, 0, single = true, source = "话术库")
            }

            // 库为空、但开着演练模式 → 用**内置钩子库**兜底。
            //
            // 不兜底会怎样：演练模式退去 few_shot 里查 `q=你好`，命中
            // 「突然有点想认识你」「在吗？」这类**开场型样例**，于是每开一个新会话
            // 都把同一句开场白再说一遍。用户清空开场白库的本意就是"别再发那句"，
            // 结果被样例接了回来 —— 这正是"改了设置还在发旧话术"的成因之一。
            if (greetings.isEmpty() && config.drillMode) {
                pickGreeting(GreetingHooks.DEFAULT, peer, echo)?.let {
                    return Result.Draft(it, 1, 0, 0, 0, single = true, source = "开场白库")
                }
            }
            // 配了却一条都填不上（比如整库带 {昵称}、而昵称没读到）→ 交给模型写。
            // 这一路会多花一次 token，但比发一条带花括号的话强。
        }

        // 二次招呼：已经打过招呼/聊过，且最新一条是对方（或缘分小助手等系统代发）再次打招呼。
        // 二次招呼话术库**填了就生效、留空就走模型**；独立游标轮换、每次发 1 条（区别于首次开场白，不走多发三条）。
        val isRejoinGreeting = !reengage &&
            iSaidAlready &&
            turns.lastOrNull()?.fromOther == true &&
            peerOpenedWithGreeting
        if (isRejoinGreeting) {
            val rejoinLines = config.rejoinGreetingLines
            if (rejoinLines.isNotEmpty()) {
                pickRejoinGreeting(rejoinLines, peer, echo)?.let {
                    return Result.Draft(it, 1, 0, 0, 0, single = true, source = "二次招呼库")
                }
            }
        }

        // 固定回复库：**插件里那一项开着**且库里有话，就用库、完全不调模型。
        //
        // 放在模型之前，是因为这套库的用法是"这段时间只说这几句"——
        // BOSS 上「打招呼 → 引到微信」就全靠一两句固定话，模型每次换着写反而更难跟。
        // 上面开场白/二次招呼已经各自走过自己的库，走到这里的都是"已经聊起来"的回复。
        // 库为空时即使开着也不拦（清空库的意思是"别再说那句"，不是"别回了"）。
        //
        // 开关只有**一个**：插件页的 `Feature.FIXED_REPLY`（出厂关）。
        // 这里不再看 AppConfig 里的任何布尔值 —— 两处各管一次的话，
        // 用户开了插件那项、这一处没开，表现就是"开了没反应"（2026-12-14 收口）。
        //
        // **必须走 [AppConfig.featureOn] 而不是 [AppConfig.feature]**（2026-12-14 晚）：
        // 这一项只对 BOSS 直聘成立。用户的要求是"开了限制才可以用，不开的话哪怕
        // 把 BOSS 的包名填进「目标应用」也不生效"。单参那个只回答"勾打了没有"，
        // 用它就等于"任何平台都走这批固定话术"—— 交友平台上这是骚扰。
        if (config.featureOn(Feature.FIXED_REPLY, pkg)) {
            val fixed = config.fixedReplyLines
            if (fixed.isNotEmpty()) {
                pickFixedReply(fixed, peer, echo)?.let {
                    return Result.Draft(it, 1, 0, 0, 0, single = true, source = "固定回复库")
                }
            }
        }

        // BOSS 限制模型调用：**在拼 prompt / 建 client 之前硬拦**，一次 `client.chat` 都不发。
        //
        // 为什么放在固定回复库之后：开场白 / 二次招呼 / 固定回复库全是固定话术，
        // 它们不调模型，应该在前面正常生效。走到这里说明这一个会话没有可用的固定话术
        //（对应库没开，或者库为空、槽位填不上）—— 这时候宁可这一轮不生成，也绝不
        // 悄悄退回聊天模型：模型写的是陪聊风格，放在 BOSS 招聘场景里并不合适。
        //
        // 必须走 [AppConfig.featureOn] 而不是单参 feature()：这一项只对 BOSS 直聘成立；
        // 单参只回答"勾打了没有"，会让别的平台也莫名其妙禁止调模型。
        // 开关关掉之后才允许继续走到后面的 client.chat。
        if (config.featureOn(Feature.BOSS_NO_MODEL, pkg)) {
            return Result.Blocked(
                "BOSS 限制模型调用开着（只用固定回复库）：固定话术没命中或库为空，这一轮不调模型"
            )
        }

        // 长度跟着对方走：对方说了一大段，回一句 15 字会显得敷衍；
        // 对方就几个字，回 70 字又像在写小作文。
        // 这是真人最自然的节奏，也是"接不上话"和"啰嗦"两个毛病的同一个解。
        //
        // 分条（偶尔）：掷一次骰子，命中就让模型把它拆成 2~3 条短消息。
        // **掷骰子只发生在这一处**，所以同一次生成里重试的几次都保持同一策略，
        // 不会"第一次单条、重写时又变三条"。
        // 破冰只发轻松的一句，不触发分条连发（对方已经沉默，再连发 2~3 条更像刷屏）。
        // 概率也按人设节奏收一次：设置页是上限，小陈真实一轮 66% 会连发、小张只有 37%，
        // 全局一个默认值满足不了两个人（见 Persona.effectiveBurstChance）。
        val burstPct = persona.effectiveBurstChance(config.burstChance)
        val burst = !reengage && config.feature(Feature.BURST) &&
            burstPct > 0 && Random.nextInt(100) < burstPct

        // 回完递个话头：概率命中 **且** 距上次提问够久。
        //
        // 两个条件缺一不可 —— 只有概率的话，连着三轮命中就会连着追问三轮，
        // 对方的感觉从"会聊天"变成"查户口"。间隔是硬闸门。
        //
        // 但 **概率 100 是"每条都问"的明确选择**，间隔不再拦它：
        // 真机上用户把概率拉到 100 发现还是没问，第一反应就是"功能坏了"。
        // 想让 100% 也节流，把概率降到 99，语义比暗地里加闸门清楚。
        val askGapMs = config.askGapMinutes * 60_000L
        val nowWall = System.currentTimeMillis()
        // 按会话隔离"上次提问时间"：A 会话刚问过，不该把 B 会话也锁 10 分钟。
        // peer 为空（读不到昵称）时退回全局值 —— 那种情况下也无法区分会话。
        val lastAskAt = if (peer.isBlank()) config.lastAskAt else lastAskByPeer[peer] ?: 0L
        val sinceAsk = nowWall - lastAskAt
        // 有跟进项时**不走概率**：她明天面试，今天不问就过期了。
        // 概率管的是"要不要没话找话"，管不了"该不该回访"。
        val askByFollowup = followup.isNotBlank()
        val ask = if (reengage) {
            lastAskNote = "不问：破冰只换话头"
            false
        } else if (askByFollowup) {
            lastAskNote = "会问：跟进「${followup.take(16)}」"
            true
        } else when {
            !config.feature(Feature.ASK) -> {
                lastAskNote = "不问：插件里把「主动提问」关了"
                false
            }
            !config.askAfterReply -> {
                lastAskNote = "不问：开关关着（面板「风格」页或设置里打开）"
                false
            }
            config.askChance <= 0 -> {
                lastAskNote = "不问：概率是 0"
                false
            }
            config.drillMode -> {
                lastAskNote = "不问：演练模式用样例回复，样例里没有提问"
                false
            }
            config.talkStyle == "cool" -> {
                lastAskNote = "不问：当前是「高冷」风格"
                false
            }
            config.askChance < 100 && askGapMs > 0 && sinceAsk < askGapMs -> {
                lastAskNote = "不问：距上次提问才 ${sinceAsk / 60_000} 分钟（间隔 ${config.askGapMinutes} 分钟）"
                false
            }
            config.askChance < 100 && Random.nextInt(100) >= config.askChance -> {
                lastAskNote = "不问：概率未命中（${config.askChance}%）"
                false
            }
            else -> {
                lastAskNote = "会问"
                true
            }
        }

        // 提问分三种模式。**这是"问得生硬"的根因修复**：
        // 原来只要决定"要问"，就把题库随机 6 条塞进提示词 ——
        // 模型看到一堆和当前话题无关的现成句子，最省力的做法就是抄一句，
        // 于是出现"聊她妈体检，回完突然问你几点睡"。
        //
        // 现在的规矩：对方刚说了有信息量的话 → 只许顺着追问（不给题库）；
        // 只有对方回"嗯/好的"这种没法追的短句，才允许换题，且只给 3 条。
        // 对方在喊累 / 生气 / 难受时不提问。
        //
        // 原来这件事只靠 buildUser 里一句"例外：不要提问"兜着，但 system 末尾和
        // user 最后一行都在催"必须真的写出来" —— 三处指令互相打架，
        // 模型只会挑最响的那句执行，于是"我累死了"换来一句"你平时几点下班"。
        // 这里直接从源头把提问模式关掉，三处就不再矛盾。
        //
        // 跟进项（她说过"明天面试"）例外：那件事有时效，问进展不算跑题。
        val mood = if (!reengage && last != null) Emotion.moodOf(last.text) else Emotion.Mood.NEUTRAL
        val askMode = when {
            !ask -> AskMode.NONE
            followup.isNotBlank() -> AskMode.FOLLOWUP
            Emotion.needsComfort(mood) -> AskMode.NONE
            else -> {
                val bare = turns.lastOrNull { it.fromOther }?.text.orEmpty()
                    .replace(Regex("""[\s\p{Punct}，。！？、～~…]"""), "")
                if (bare.length >= 5 && FILLER_REPLIES.none { bare == it }) AskMode.ON_TOPIC
                else AskMode.CHANGE_TOPIC
            }
        }
        when (askMode) {
            AskMode.FOLLOWUP -> lastAskNote = "会问（跟进：${followup.take(12)}）"
            AskMode.ON_TOPIC -> lastAskNote = "会问（紧扣当前话题）"
            AskMode.CHANGE_TOPIC -> lastAskNote = "会问（对方话少，换题钩子）"
            AskMode.NONE ->
                if (Emotion.needsComfort(mood)) lastAskNote = "不追问（对方在喊累/难受，先接情绪）"
        }

        // ---- 回扣（callback）：长对话里最"亮"的一下 ----
        //
        // 从**更早**的她的话里捞一条具体细节（"我妈明天体检"这种），
        // 让她听到"你居然还记得"。
        //
        // 三条限制，都是为了不变成复述：
        // 1. 只要 2 条之前的（最近的用 tail 里已经有了）；
        // 2. 只要 6~40 字、且带「我」的（那是她自己的事，不是我俩的寒暄）；
        // 3. 概率 35% —— 每条都回扣会显得刻意，甚至像在背她的话。
        val recall = if (turns.size >= 6 && Random.nextInt(100) < 35) {
            turns.dropLast(2).lastOrNull {
                it.fromOther && it.text.trim().length in 6..40 && it.text.contains("我")
            }?.text?.trim()
        } else null

        // ---- 极短回复：打破"每条都二十来字"的机器节拍 ----
        //
        // 真人聊天是有长短起伏的，但绝不能在对方认真分享、提问或刚认识时强行敷衍：
        // 只在已经聊熟一点、对方发的是短平消息（≤6 字非问句、非情绪句）时以 10% 概率触发。
        val lastOtherText = last?.text.orEmpty()
        val shortTurn = canUseShortTurn(reengage, askMode, lastOtherText, relationStage, mood) &&
            Random.nextInt(100) < SHORT_TURN_CHANCE

        // ---- 软钩子（非问号递球）：填补「必须提问」与「彻底放任」之间的空白 ----
        //
        // 原来只要没命中提问（askMode == NONE），user 端就完全没有"把球抛回去"的引导，
        // 连续几轮冷却期内模型会退回最省力的纯陈述句（「挺好的」「是这样的」），把话聊死。
        // 现在在不提问、且对方确实在积极聊的轮次，掷一次骰子挑一种低门槛非问句手法
        // （轻猜 / 吐一小点个人具体细节 / 抓词轻调侃），放 user 端既保前缀缓存又不断话题。
        val softHookMode = if (
            canUseSoftHook(
                reengage = reengage,
                askMode = askMode,
                shortTurn = shortTurn,
                talkStyle = config.talkStyle,
                lastOther = last,
                mood = mood,
            )
        ) {
            Random.nextInt(SOFT_HOOK_HINTS.size)
        } else {
            -1
        }

        // system 里只放**稳定**的字数上限：设置页与人设节奏取更小的那个（[Persona.effectiveMaxChars]）。
        // 自适应出来的那个数会随对方消息长度变，放进 system 等于每次都换一份前缀 ——
        // 上游按字面命中缓存，一个字变了就整段重算，费用照样翻倍。
        // 自适应值改在 buildUser 里给（见"这一条的长度"那一段）。
        val baseCap = persona.effectiveMaxChars(config.maxReplyChars)
        val system = buildSystem(persona, baseCap)
        // 原生多轮的历史：合并连续同向气泡 → 纯对话 → user/assistant 交替。
        // 只放原文，不放任何规则（规则在 tail 的那条 user 里）——
        // 让模型以自己的身份延续，而不是读一份"转述的聊天记录"。
        val history = buildHistory(turns.takeLast(CONTEXT_TURNS + OLDER_TURNS))
        val baseUser = buildUser(
            turns, burst, facts, askMode, followup, goodReplies, reengage, recall, shortTurn, detail,
            recap, relationStage, softHookMode,
        )
        val client = LlmClient(effectiveBaseUrl, config.llmApiKey, config.llmModel, config.llmProxy)

        val recentOtherTurns = turns.filter { it.fromOther }.takeLast(4)
        val recentOtherText = recentOtherTurns.joinToString("\n") { it.text }
        val peerHasEmoji = EmojiTokens.containsEmoji(recentOtherText) ||
            recentOtherTurns.any { isEmojiOnly(it.text) }

        var lastHit = ""
        // 只补写一次：再多就是烧钱，而且模型越补越机械。
        // 两类问题共用这一次机会 —— "该问没问" 和 "冒出套话句式"，
        // 因为它们要的重写指令可以合并成一条，没必要各花一次调用。
        var reinforced = false
        var reinforceTail = ""
        var inTokens = 0
        var outTokens = 0
        var estIn = 0
        for (attempt in 1..MAX_ATTEMPTS) {
            val user = when {
                attempt == 1 -> baseUser
                lastHit == REINFORCE -> baseUser + reinforceTail
                else -> baseUser + "\n\n# 上一次的回答被拦截了\n" +
                    "回复里绝对不能出现「$lastHit」这几个字（哪怕对方刚提到过也不行）。" +
                    "直接换一种说法或用代称（比如「你们公司」「那块」「那个」）重写一句，不要再包含「$lastHit」。"
            }

            // 每轮重新组装：system（字节级稳定，缓存友好）+ 历史 + 本轮指令
            val messages = ArrayList<LlmClient.Message>(history.size + 2)
            messages.add(LlmClient.Message("system", system))
            messages.addAll(history)
            messages.add(LlmClient.Message("user", user))
            estIn += messages.sumOf { estimateTokens(it.content) }

            // 演练模式：不联网，用你注入的问答样例拼回复。
            //
            // 为什么不是固定几句话：固定输出验证不了续聊 —— 每轮回复都跟对方说了
            // 什么无关，看不出上下文有没有被用上。查表拼出来的回复会随对方的话变，
            // 于是"有没有真的接上"一眼就能看出来。
            //
            // 后面的禁止词检查照常走：那也是流程的一部分，跳过就测不全。
            val resp = if (config.drillMode) {
                // 每生成一次把扰动 +1：同一条消息连点两次，取到的不是同一条。
                // 只靠 round（对方说过几句）不够 —— 同一条消息重复生成时它不变，
                // 于是三次都给同一句，输入框里还叠成「怎么说怎么说怎么说」。
                val nudge = config.drillNudge
                config.drillNudge = nudge + 1
                val drillText = if (reengage && last == null) {
                    val topics = (TopicBank.of("二选一") + TopicBank.of("轻猜")).map { it.text }
                    if (topics.isNotEmpty()) topics[Math.floorMod(nudge, topics.size)] else "最近忙啥呢"
                } else {
                    DrillReplier.reply(
                        persona, last?.text.orEmpty(), turns.count { it.fromOther }, nudge,
                        // 二次招呼不能再走"查表拿开场白"：样例里 q=你好 的答案是
                        // 「突然有点想认识你」，那是开场白，已经说过一遍了
                        alreadyTalking = iSaidAlready,
                        peerJustGreeted = !reengage && peerOpenedWithGreeting,
                    )
                }
                LlmClient.Result.Ok(drillText)
            } else {
                // 采样参数来自人设：0.75 左右最像人，频率惩罚 0.25 压复读
                client.chat(
                    messages,
                    temperature = persona.tone.temperature,
                    frequencyPenalty = persona.tone.frequencyPenalty,
                )
            }
            if (resp is LlmClient.Result.Err) return Result.Failed(resp.reason)
            val ok = resp as LlmClient.Result.Ok
            // 重写也要算钱，所以累加而不是覆盖
            inTokens += ok.inputTokens
            outTokens += ok.outputTokens

            // 去掉句号：小陈/小张打字都不发句号（微习惯，见人设 few_shot；两份真实语料
            // 110/64 条消息一个句号都没有）。原来只去末尾一个，中间管不到；
            // 现在句中的「。」也换成逗号（见 stripPeriods）。问号、感叹号、省略号保留 —— 那些有意义。
            // 同时还原模型偶发吐出的英文表情短码或直译英文词（如对方发 🌙，模型写成 moon）。
            val text = EmojiTokens.restorePeerEmojiWords(
                stripPeriods(clear(ok.text)),
                recentOtherText,
            )
            if (text.isEmpty()) {
                lastHit = "空回复"
                continue
            }

            val hit = hitTaboo(text, persona.tabooWords, userBanned)
            if (hit == null) {
                // 两个"内容不合格"的判据，合并进**一次**补写：
                //
                // 1) 要求了提问但模型没照做 —— 真机：日志写"会问"，草稿里没问号；
                // 2) 冒出了 AI 套话句式（"不是A而是B""总之"）—— 这类句子一出现就露馅。
                //
                // 为什么合并：两次独立重写=两次调用，而这两件事的修法都是"重写一遍"，
                // 放在同一条指令里更省也更稳（MAX_ATTEMPTS 只有 2，本来就不够分）。
                val needAsk = ask && !looksLikeQuestion(text)
                val slop = oocOf(
                    text,
                    last?.text.orEmpty(),
                    burst,
                    reengage,
                    peerUsedEmoji = peerHasEmoji,
                )
                // 把平台的运营话当聊天内容接 —— 2026-12-12 真机那句
                // 「在呢，缘分小助手是给你派对象的那种吗」就是它。
                //
                // 上下文那头已经不再递平台的名字（见 [ASSISTANT_TURN_TEXT]），可
                // 模型仍会自己联想出「金币」「热聊话题」「回赠礼物」这些词（人设里、
                // 历史里都可能有），而这类话一出口就是**平台客服**的语气，不是在跟人聊天。
                // 所以生成后再验一遍：命中就重写，重写完还命中就不发（宁可这一轮空着，
                // 也不要在对方那儿留下"这人怎么知道我送了多少金币"）。
                //
                // 例外：**对方自己说过这个词**（真人在聊"红包"、"积分"）时允许接，
                // 否则连正常的话题都会被判死。代发招呼不算"对方说"——
                // 它的文本是平台写的标签，正是要拦的那类。
                val peerSaid = if (last != null && !last.fromAssistant) last.text else ""
                val jargon = platformJargonOf(text, peerSaid)
                // 单条超长：提示词里的"每条最多 N 字"是软约束，首轮 93 题里 73/93 长度不合；
                // 超过上限时和没提问 / 套话共用上面那唯一一次重写机会，让它自己压短或拆成两条。
                // 分条时逐行判，单条时就是整段。
                val overlong = overlongLine(text, baseCap)
                if ((needAsk || slop != null || jargon != null || overlong > 0) && !reinforced) {
                    reinforced = true
                    reinforceTail = buildString {
                        append("\n\n# 重写")
                        if (needAsk) {
                            append(
                                "\n- 你上一条没有提问。这次末尾必须真的带一个具体的问题" +
                                    "（一句，只问一个点）。"
                            )
                        }
                        if (overlong > 0) {
                            // 未触发分条时不能叫它「拆成两行」：分行是 burst 专用的形状，
                            // 第二轮 12 题试跑里 2/8 条小陈草稿没掷中分条却仍是两行（均条数 2.17，
                            // 真实 1.67）就是这么来的。非 burst 只让它砍内容，不许多出一行。
                            append(
                                "\n- 你上一条太长了（最长一行 $overlong 字，上限 $baseCap 字）。" +
                                    if (burst) {
                                        "压到 $baseCap 字以内：能拆成两条短的就拆成两行，不然只留最要紧的那一句，" +
                                            "别把'接话 + 反问'硬塞进同一句。"
                                    } else {
                                        "这次只发一条，不要分行：只留最要紧的那一句，次要的半句直接砍掉，" +
                                            "压到 $baseCap 字以内，别把'接话 + 反问'硬塞进同一句。"
                                    }
                            )
                        }
                        if (slop != null) {
                            // 跑题和"用了某个句式"的修法不是一回事：前者要它重新正面回答，
                            // 后者要它换个说法。混成一句会写出「这次不要用这种句式」去修一个
                            // 根本没有句式的毛病。
                            if (slop.startsWith(OFF_TOPIC)) {
                                append("\n- 你上一条没有回答对方问的那件事。这次第一句就正面回答它，答完再说明的。")
                            } else if (slop.startsWith(PERFUNCTORY)) {
                                append(
                                    "\n- 你上一条太敷衍，把话聊死了。对方刚认真发了不少内容，" +
                                        "这次先接住对方话里的具体细节，再顺带吐一句自己的小看法、轻猜对方或留个话口，让对方想接着聊。"
                                )
                            } else {
                                append("\n- 你上一条用了「$slop」，这次不要用这种句式。")
                            }
                        }
                        if (jargon != null) {
                            append(
                                "\n- 你上一条提到了「$jargon」，那是这个 App 自己的东西" +
                                    "（金币、礼物、热聊话题、小助手这类），不是在跟人聊天。" +
                                    "把它整段删掉重写：只接对方说的那句人话，一个字都别碰平台的事。"
                            )
                        }
                        append("\n意思可以不变，但要像真人发微信，别像在写总结。")
                    }
                    lastHit = REINFORCE
                    continue
                }
                if (jargon != null) {
                    // 两次都带着平台用语 → 这一轮不生成。上层会像"没写进去"那样往下走，
                    // 不会把这句话发出去。
                    lastHit = "提到平台机制「$jargon」"
                    continue
                }
                if (needAsk) {
                    lastAskNote = "会问，但两次都没带问句（把问题库写得更具体些试试）"
                }
                // 只要这一次指令下发成功就记时间（不管模型有没有真问出来）。
                // 为什么不判"文本里有没有问号"：模型会用「说说你那边」这种不带问号的问法，
                // 按问号判会误判成"没问"→ 下一轮又问，反而更容易变成连珠炮。
                // 宁可漏问一轮，也不要连续追问。
                if (askMode != AskMode.NONE) {
                    val t = System.currentTimeMillis()
                    config.lastAskAt = t
                    if (peer.isNotBlank()) {
                        lastAskByPeer[peer] = t
                        if (lastAskByPeer.size > 64) lastAskByPeer.remove(lastAskByPeer.keys.first())
                    }
                }
                // 分条：模型按提示用换行分开的几句，各自是一条要发出去的消息。
                // 只有真的拆出 2 条以上才走 parts —— 只回了一条就和普通回复完全一样。
                if (burst) {
                    val parts = text.split('\n')
                        .map { it.trim() }
                        .filter { it.isNotEmpty() }
                        .take(config.burstMax)
                    if (parts.size >= 2) {
                        return Result.Draft(
                            text = parts.joinToString("\n"),
                            attempts = attempt,
                            inputTokens = inTokens,
                            outputTokens = outTokens,
                            estimatedInputTokens = estIn,
                            single = true,
                            parts = parts,
                            source = sourceLabel(),
                        )
                    }
                }
                return Result.Draft(text, attempt, inTokens, outTokens, estIn, source = sourceLabel())
            }
            lastHit = hit
        }

        return Result.Failed("连续 $MAX_ATTEMPTS 次都命中禁止内容（最后一次：$lastHit）")
    }

    // ------------------------------------------------------------------ 提示词

    /**
     * 把真正要发出去的提示词原样取出来，用于在没有 Key / 没有网络时检查
     * 「人设到底有没有生效」。
     *
     * 这一步比接模型更能说明问题：如果 few_shot 不在提示词里，
     * 换任何模型都写不出你要的语气，而这一点靠看输出是反推不出来的。
     */
    fun previewSystem(): String = buildSystem(persona, persona.effectiveMaxChars(config.maxReplyChars))

    fun previewUser(turns: List<Turn>): String = buildUser(turns)

    /** 假模型标记，UI 用来提示"这不是真模型写的"。 */
    /**
     * 实际用的接口地址。演练模式下强制 "mock"（本地假模型，不联网不花钱），
     * 这样用户不用改设置里的地址，关掉开关就恢复。
     */
    private val effectiveBaseUrl: String
        get() = if (config.drillMode) "mock" else config.llmBaseUrl

    val isMockModel: Boolean
        get() = effectiveBaseUrl.trim().equals("mock", ignoreCase = true)

    /** 演练模式标记。UI 必须显著提示，否则用户会以为这些是模型写的。 */
    val isDrill: Boolean
        get() = config.drillMode

    /**
     * 这句来自哪里。判定链要显示它 ——
     * "本次 0 token" 只有配上"来源：话术库"才解释得通；
     * 否则用户会以为"接了模型但没生效"，然后拿库里的句子去和输入框对账。
     */
    private fun sourceLabel(): String = if (isMockModel) "演练" else "模型"

    /**
     * 这段文字里有 AI 套话句式吗？返回命中的那句，没有就是 null。
     *
     * 规则来自开源项目 talk-normal 的实践：AI 味最扎眼的不是用词，而是**句式**——
     * 否定式对比、总结标签、条件菜单。这三样在三条消息的聊天里一出现就露馅，
     * 而且**可以用正则检测**，所以能做成"检测到就重写一次"，而不是只写在提示词里求它别用。
     *
     * 只收真人聊天里几乎不会出现的句式，宁可漏判：误判会白花一次调用。
     *
     * 可见性由 private 放宽到 internal：`core/persona/VoiceCheck` 要拿它跑
     * 「示范句会不会被自己拦下」。让体检**调用真函数**而不是另抄一份判据 ——
     * PC 侧的 voice_profile.py 只能从源码正则抽，抽错了就假绿。
     */
    internal fun oocOf(
        text: String,
        lastOtherText: String,
        burst: Boolean,
        reengage: Boolean = false,
        peerUsedEmoji: Boolean = isEmojiOnly(lastOtherText) || EmojiTokens.containsEmoji(lastOtherText),
    ): String? {
        // ⓪ 答非所问。只判「对方问的是一件答案可枚举的事」那四类（天气 / 吃 / 几点 / 睡觉），
        //    判据与取舍全在 [Grounding] —— 宁可漏判：误伤会把一条好回复改坏，还要多花一次调用。
        //    排在最前，是因为它比标点问题严重：标点错只是不够像人，跑题是答了句废话。
        if (!reengage) Grounding.offTopic(text, lastOtherText)?.let { return it }

        // ① AI 套话 / 总结腔 / 客服腔
        if (NEGATION_FRAME.containsMatchIn(text)) return "不是…而是…这种总结腔"
        // 对偶 / 折中句式 —— 补 NEGATION_FRAME 的漏网。
        //
        // 那一句只抓「不是…而是…」，而模型露出书面腔的方式不止一种：
        // 「既…又…」「与其说…不如说」「一方面…另一方面」都是同一个毛病 ——
        // 它在**组织答案**，不是在说话。
        //
        // 「既」字本身就是判据：真人打字说「又便宜又好吃」，不会说「既便宜又好吃」。
        // 所以不必看句长，出现「既…又…」就该重写（「既然」是口语，要放过）。
        if (PARALLEL_FRAME.containsMatchIn(text)) return "对偶句式（在组织答案，不是在说话）"
        val tags = listOf(
            "总之", "一句话说", "说到底", "综上所述", "总结一下",
            "希望对你有帮助", "如果你想的话", "我还可以帮你", "需要的话我",
            "理解你的感受", "确实不容易", "加油哦", "祝你",
            // 空洞安慰四句。它们的问题不是没礼貌，是**把人往外推**：对方说住院，
            // 回「别担心，会好起来的」，等于说"这事我不想接"。
            "会好起来", "别担心", "想开点", "多喝热水",
            // 压制情绪三句。「别生气」不是安慰，是让对方的情绪闭嘴 ——
            // 比不给回应更让人来气，真人绝不会对刚被欺负的人说这句。
            "别生气", "冷静一下", "冷静点",
            "值得注意的是", "总的来说", "听起来很不错", "很有意思呢",
        )
        tags.firstOrNull { text.contains(it) }?.let { return "像客服套话「$it」" }
        if (LIST_MARKER.containsMatchIn(text)) return "分点罗列（真人发微信不列 1. 2. 3.）"

        // ② 违背人设标点：波浪号始终拦；表情符号仅在 tone.emoji <= 10 且对方近期消息没带表情时拦 ——
        // 对方发了表情（单发或夹在句子里，如 🌙绿泡泡）时，允许直接用真实表情呼应，
        // 避免逼着模型在重写时把表情翻译成英文单词（如 moon）。
        if (text.contains('~') || text.contains('～')) return "用了波浪号"
        if (persona.tone.emoji <= 10 && !peerUsedEmoji && EMOJI.containsMatchIn(text)) {
            return "用了表情符号"
        }
        // 感叹号与「哈哈」从"出现即拦"改成"刷屏才拦"（2026-12-03）。
        //
        // 这两样是中文聊天里最便宜的情绪出口：「真的？！」「哈哈哈哈」本身就是真人写法。
        // 原先 `!!` 一出现就判破功，模型为了不被重写，干脆一条感叹号都不写 ——
        // 于是每条都是陈述句，用户的原话是"说话太正经、没有情绪"。
        // 现在只拦"堆"：三个以上感叹号、六个以上哈。
        if (BIG_EXCLAIM.containsMatchIn(text)) return "堆感叹号"
        if (BIG_LAUGH.containsMatchIn(text)) return "刷「哈哈哈哈」"

        // ③ 鹦鹉学舌：直接照搬对方 8 个字以上
        val mine = text.replace(Regex("""[\s\p{Punct}，。！？、～~…]"""), "")
        val hers = lastOtherText.replace(Regex("""[\s\p{Punct}，。！？、～~…]"""), "")
        if (hers.length >= 8 && mine.length >= 10) {
            for (i in 0..hers.length - 8) {
                if (mine.contains(hers.substring(i, i + 8))) return "复述了对方的话"
            }
        }

        // ④ 节奏失衡：对方只回几个字，这边写小作文。
        // 破冰模式或视口无对方消息（lastOtherText 为空）时不套用此条，避免把破冰句误判为「对方只回了几个字」。
        if (!burst && !reengage && lastOtherText.isNotEmpty() && lastOtherText.length <= 4 && text.length > 48) {
            return "对方只回了几个字，你写得太长"
        }

        // ⑤ 实质消息下的纯敷衍：对方认真说了不少内容，我方却丢回一句「挺好的 / 嗯嗯 / 是这样的」把话封死。
        // VoiceCheck 体检传 lastOtherText="" 时自动跳过，不影响示范句与基线对账；
        // 对方在道别/先去忙（开会/洗澡/晚安）或对方本来就发冷淡词/难受时同样豁免。
        if (isPerfunctoryReply(text, lastOtherText, reengage)) {
            return "${PERFUNCTORY}把话聊死了"
        }
        return null
    }

    /**
     * 这一轮是否允许触发「极短随口应一声（3~8 字）」。
     *
     * 只有已经聊熟一点、对方发的本身就是短平消息（非问句、非情绪句、非长分享）才放行；
     * 对方认真发一段话、在提问、或刚认识（newbie）时绝不强制敷衍。
     */
    internal fun canUseShortTurn(
        reengage: Boolean,
        askMode: AskMode,
        lastOtherText: String,
        relationStage: String,
        mood: Emotion.Mood,
    ): Boolean {
        if (reengage || askMode != AskMode.NONE) return false
        if (relationStage == "newbie") return false
        if (Emotion.needsComfort(mood) || mood == Emotion.Mood.HAPPY) return false
        if (Grounding.isQuestion(lastOtherText)) return false
        val bare = lastOtherText.replace(PUNCT_STRIP, "")
        return bare.isNotEmpty() && bare.length <= 6
    }

    /**
     * 这一轮（不带问号时）是否应注入「软钩子」把话递回去。
     *
     * 避免连续几轮处于提问冷却期时，模型全部退回「挺好的 / 是这样的」这类无抓手陈述句；
     * 高冷风格、对方冷淡、对方在难受/喊累、破冰、极短轮、纯招呼或道别场景一律不打扰。
     */
    internal fun canUseSoftHook(
        reengage: Boolean,
        askMode: AskMode,
        shortTurn: Boolean,
        talkStyle: String,
        lastOther: Turn?,
        mood: Emotion.Mood,
    ): Boolean {
        if (reengage || askMode != AskMode.NONE || shortTurn) return false
        if (talkStyle == "cool") return false
        if (lastOther == null || lastOther.fromAssistant) return false
        if (Emotion.needsComfort(mood) || mood == Emotion.Mood.COLD) return false
        val text = lastOther.text
        if (isJustGreeting(text) || isEmojiOnly(text) || isClosingRemark(text)) return false
        val bare = text.replace(PUNCT_STRIP, "")
        return bare.length >= 4 || Grounding.isQuestion(text)
    }

    /** 对方在说先去忙/开会/睡觉/道别 —— 这类收口消息回「嗯嗯好的喔」是礼貌，不算敷衍。 */
    private fun isClosingRemark(text: String): Boolean =
        CLOSING_REMARKS.any { text.contains(it) }

    /**
     * 对方发了有信息量的实质内容，但我方只回了纯附和/无抓手短词（把话聊死）。
     */
    internal fun isPerfunctoryReply(
        reply: String,
        lastOtherText: String,
        reengage: Boolean = false,
    ): Boolean {
        if (reengage || lastOtherText.isBlank()) return false
        if (isJustGreeting(lastOtherText) || isEmojiOnly(lastOtherText) || isClosingRemark(lastOtherText)) {
            return false
        }
        val peerBare = lastOtherText.replace(PUNCT_STRIP, "")
        if (peerBare.length < 8) return false
        val peerMood = Emotion.moodOf(lastOtherText)
        if (peerMood == Emotion.Mood.COLD || Emotion.needsComfort(peerMood)) return false
        val myBare = reply.replace(PUNCT_STRIP, "")
        if (myBare.isEmpty()) return false
        if (myBare in PERFUNCTORY_REPLIES) return true
        return peerBare.length >= 12 && myBare.length <= 4 && !looksLikeQuestion(reply)
    }

    /**
     * 输出侧禁忌词判定。
     *
     * 用户在设置里手填的 [userBanned] 始终按子串严格拦；
     * 人设自带的 [personaTaboo] 里，兼容老预设留下的单词「机器人」——
     * 真机踩坑（2026-11-30）：对方说自己在「机器人公司」上班，模型顺嘴回一句就被「机器人」连拦两次卡死。
     * 「机器人」本意是防自曝，只拦「我是机器人 / AI机器人 / 自动回复机器人」这类自曝句式，不误杀正常名词。
     */
    private fun hitTaboo(text: String, personaTaboo: List<String>, userBanned: List<String>): String? {
        userBanned.firstOrNull { text.contains(it) }?.let { return it }
        return personaTaboo.firstOrNull { w ->
            if (w == "机器人") BOT_SELF_EXPOSE.containsMatchIn(text) else text.contains(w)
        }
    }

    /**
     * 回复里出现了**这个 App 自己的东西**。
     *
     * 这些词在交友平台上是运营话术（充值、送礼、任务、亲密度），从"我"嘴里说出来，
     * 对方听到的就不是一个刚认识的人，而是平台客服 / 一个用了脚本的号。
     * 2026-12-12 真机：「在呢，缘分小助手是给你派对象的那种吗」。
     *
     * ## 为什么只收这些，不收「礼物」「红包」
     *
     * 那两个是**真人也会聊**的正常词（"过年给你发红包"）。收了就会把好句子
     * 打回去重写，重写完还是可能带，白烧一次 token 还让语气变形。
     * 这里只列"只有平台会这么说"的：小助手系、金币、积分、热聊话题、收益加成、
     * 亲密度、爱情树、开宝箱、搭讪礼物、回赠礼物。
     *
     * @param peerSaid 对方（真人）这轮说的话。里面出现过的词**放行** ——
     *   对方自己在聊"亲密度"的时候，接一句才是正常的。
     */
    private fun platformJargonOf(text: String, peerSaid: String): String? =
        PLATFORM_JARGON.firstOrNull { w -> text.contains(w) && !peerSaid.contains(w) }

    private val PLATFORM_JARGON = listOf(
        "缘分小助手", "小助手", "缘分天使", "丘比特", "热聊话题", "热聊",
        "收益加成", "金币", "积分", "宝箱", "爱情树", "亲密度",
        "搭讪礼物", "回赠礼物",
    )

    private val NEGATION_FRAME = Regex("""不是[^。！？\n]{1,14}[，,]\s*而是""")

    /**
     * 对偶 / 折中句式。
     *
     * 三份实现（这里、`tools/voice_profile.py`、`tools/persona_studio.html`）必须一致，
     * `tools/verify_voice_sync.py` 会逐字比这个正则 —— 改一处要改三处。
     *
     * 为什么是这四个而不是更宽：只收「中文微信里几乎不会出现」的连词。
     * 「又…又…」不收（真人天天说），收了会把好句子打回去重写。
     *
     * **写成一行不拆**：`voice_profile.load_ooc()` 用 `Regex("""…""")` 抽这一行，
     * 拆成 `"""…""" + """…"""` 的话它只抽到第一段，剩下三条悄悄丢掉 ——
     * 而丢掉的后果是"命令行说干净、手机说破功"，最难查的那一类。
     */
    private val PARALLEL_FRAME = Regex("""既(?!然)[^。！？\n]{1,10}[，,]?\s*又|与其说[^。！？\n]{1,20}不如说|一方面[^。！？\n]{1,25}另一方面|看似[^。！？\n]{1,20}实则""")

    /**
     * 这条回复里有没有"在问对方"。
     *
     * 判据故意宽松：宁可把"没问"误判成"问了"（不重试、少花钱、不破坏原文），
     * 也不要把"问了"误判成"没问"（白花一次调用，还可能把句子改坏）。
     * 所以只看两件事：问号，以及**最后一句**是否落在疑问句常见的收尾/疑问词上。
     */
    /**
     * 去掉句号。真实语料里「我」的消息 110/64 条一个句号都没有：想停一下用逗号、
     * 换行、或者干脆没有标点。
     *
     * 原来只去**句尾**那一个（stripTrailingPeriod），首轮 93 题里小陈 8/72、小张 5/57
     * 条草稿带着句中句号（「A。B」）原样留下 —— 真人的微信里不会出现它。
     * 规则：每行句中的连续「。」换成「，」，行尾的「，」「。」去掉，连续逗号并成一个。
     * 问号、感叹号、省略号不动 —— 那些是有意义的。
     */
    private fun stripPeriods(s: String): String {
        val lines = s.split('\n').map { raw ->
            var t = raw.trim().replace(Regex("。+"), "，")
            t = t.replace(Regex("，{2,}"), "，")
            t.trim().trimEnd('，')
        }
        return lines.filter { it.isNotEmpty() }.joinToString("\n")
    }

    /**
     * 第一行超过字数上限的那一行有多长（没超 = 0）。
     * 单条时整段就是一行；分条时每行各自是一条要发出去的消息，逐行判。
     */
    private fun overlongLine(text: String, cap: Int): Int {
        if (cap <= 0) return 0
        val line = text.split('\n').map { it.trim() }.firstOrNull { it.isNotEmpty() && it.length > cap }
        return line?.length ?: 0
    }

    private fun looksLikeQuestion(text: String): Boolean {
        if (text.contains('？') || text.contains('?')) return true
        // 分条时问句在最后一条，所以只看最后一行
        val tail = text.trimEnd().lineSequence().lastOrNull()?.trim().orEmpty()
        if (tail.isEmpty()) return false
        if (tail.endsWith("吗") || tail.endsWith("么")) return true
        // "呢"单独用太常见（我还大二呢），只在它是**短句收尾**时才认
        if (tail.endsWith("呢") && tail.length <= 14) return true
        return listOf(
            "怎么样", "咋样", "什么", "多少", "几点", "哪里", "哪儿", "哪的",
            "要不要", "是不是", "有没有", "能不能", "会不会",
        ).any { tail.contains(it) }
    }

    /**
     * 按对方这条消息的长度决定回复上限。**只收紧，绝不越过 [base]。**
     *
     * 原来固定 base=35 时还按对方字数反过来放宽（≥40 字翻倍到 40~90）；接上人设节奏之后
     * 那套是反的：真实语料里对方发得再多，本人回的仍然是短句 ——
     * 小陈对方 0~4 / 5~10 / 11~20 字时，本人均长 5.9 / 5.6 / 6.5，平的；
     * 小张 8.8 / 8.6 / 11.6，也只微微抬一点。所以对方长就按满 base，短就缩到 0.75 base。
     */
    private fun adaptiveMaxChars(turns: List<Turn>, base: Int): Int {
        val lastOther = turns.lastOrNull { it.fromOther } ?: return base
        val len = lastOther.text.length
        return when {
            // 对方发了 ≥6 字实质分享或在提问：保留完整基准字数，给足「反应 + 接话 + 递球」的空间
            len >= 6 || Grounding.isQuestion(lastOther.text) -> base
            // 对方只回几个字：收一点，但别低到写不出一句话（最多收到 base，绝不反超）
            else -> (base * 0.75).toInt().coerceAtLeast(minOf(base, 6))
        }
    }

    /**
     * 从库里取一条**能填满槽位**的开场白，并把轮换游标前移。
     *
     * 槽位填不上就试下一条 —— 绝不能把「{昵称}，这名字谁给你起的」原样发出去，
     * 一次就够毁掉这个号。昵称是纯数字系统号时 [GreetingHooks.fill] 也会返回 null。
     *
     * @return null = 整库一条都填不上（那就交给模型，不硬发）
     */
    private fun pickGreeting(lines: List<String>, peer: String, echo: String): String? =
        pickRotatingLine(lines, config.greetingCursor, peer, echo) { config.greetingCursor = it }

    /**
     * 「多发开场白」三条里**真能发**的那几条（按原顺序）。
     *
     * 抽出来是因为它现在有两个调用点：首次填（一次塞全套）和续发（只取第 N 条）。
     * 两处必须用**同一个列表**取索引 —— 一份跳过空行、一份不跳，
     * 续发就会错位一格，表现是"第一条发了两遍、第三条永远发不出去"。
     *
     * 槽位填不上（整条只有 {昵称}、而昵称没读到）也在这里被跳过，
     * 和开场白库同一套规则 —— 绝不把花括号发出去。
     */
    private fun multiFilled(peer: String, echo: String): List<String> =
        config.greetingMultiLines
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .mapNotNull { GreetingHooks.fill(it, peer, echo, timeWord()) }

    private fun pickRejoinGreeting(lines: List<String>, peer: String, echo: String): String? =
        pickRotatingLine(lines, config.rejoinGreetingCursor, peer, echo) {
            config.rejoinGreetingCursor = it
        }

    private fun pickFixedReply(lines: List<String>, peer: String, echo: String): String? =
        pickRotatingLine(lines, config.fixedReplyCursor, peer, echo) {
            config.fixedReplyCursor = it
        }

    private fun pickRotatingLine(
        lines: List<String>,
        cursor: Int,
        peer: String,
        echo: String,
        onAdvance: (Int) -> Unit,
    ): String? {
        if (lines.isEmpty()) return null
        for (offset in lines.indices) {
            val i = Math.floorMod(cursor + offset, lines.size)
            val filled = GreetingHooks.fill(lines[i], peer, echo, timeWord()) ?: continue
            onAdvance((i + 1) % lines.size)
            return filled
        }
        return null
    }

    /**
     * 小时数 + 时段词。两处都要用（给模型的完整时间描述、开场白的 `{时段}` 槽位），
     * 拆出来是为了让"设置里手动指定时段"这件事只有一处实现 ——
     * 两份 `when` 早晚会走偏，那时候模型以为现在是晚上、开场白却写着"凌晨"。
     */
    private fun hourAndPeriod(): Pair<Int, String> {
        val cal = java.util.Calendar.getInstance()

        // 设置里手动指定了时段就用那个，否则跟系统时钟。
        // 有些场景系统时间不可信（或者你想让它是"晚上"），手动开关比改系统时间省事。
        val forced = when (config.timeOfDay) {
            "morning" -> "上午" to 10
            "afternoon" -> "下午" to 15
            "evening" -> "晚上" to 20
            "night" -> "深夜" to 23
            else -> null
        }
        val hour = forced?.second ?: cal.get(java.util.Calendar.HOUR_OF_DAY)
        val period = forced?.first ?: when (hour) {
            in 0..4 -> "凌晨"
            in 5..8 -> "早上"
            in 9..11 -> "上午"
            in 12..13 -> "中午"
            in 14..17 -> "下午"
            in 18..22 -> "晚上"
            else -> "深夜"
        }
        return hour to period
    }

    /** 只取时段词，给开场白的 `{时段}` 槽位。 */
    private fun timeWord(): String = hourAndPeriod().second

    /** 给模型看的"现在几点"，顺带把明显不合时宜的说法堵住。 */
    private fun nowDescription(): String {
        val cal = java.util.Calendar.getInstance()
        val (hour, period) = hourAndPeriod()
        val weekend = when (cal.get(java.util.Calendar.DAY_OF_WEEK)) {
            java.util.Calendar.SATURDAY, java.util.Calendar.SUNDAY -> "，周末"
            else -> ""
        }
        val ban = when (hour) {
            in 9..16 -> "别说\"刚下班\"\"还没下班\"\"下班回家\"这类话，这个点人在上班或午休。"
            in 17..19 -> "可以说下班、路上这类话。"
            in 22..23, in 0..4 -> "可以说准备睡了、熬夜这类话，别说早上好。"
            else -> ""
        }
        return "${period}${hour}点${weekend}。$ban".trim()
    }

    private fun buildSystem(persona: Persona, maxChars: Int): String = buildString {
        appendLine(persona.identity.trim())
        if (persona.coreTension.isNotBlank()) {
            appendLine()
            appendLine("# 这个人身上的反差感")
            appendLine(persona.coreTension.trim())
        }

        // 注：「现在几点」和「说话风格（TalkStyle）」都放在 buildUser 里，不放这里。
        //
        // system 提示词是**按前缀命中缓存**的，里面只要有一个字随时间或临时切换变掉，
        // 整段 3000 字人设都要按未命中重算。挪到 user 末尾既保护缓存，又让模型对
        // 语气调整的注意力远强于埋在 system 顶部。
        appendLine()
        appendLine(persona.styleRules(maxChars))

        // 情绪层。只用 tone.emotion + voice 决定，不含任何随时间/对话变化的内容 ——
        // 同一个人设下这段永远一样，前缀缓存照样命中。
        //
        // 放在 styleRules **之后**：styleRules 管"多长、多正式"，这段管"有没有反应"，
        // 后者是更细的动作，紧跟着读才不会被前面的字数要求盖过去。
        appendLine()
        appendLine(Emotion.systemBlock(persona.tone.emotion, persona.voice, persona.emotionPattern))

        // 不重复提问。这条规则是固定的，不随对话变 —— 前缀缓存照样能命中。
        //
        // 真机表现（截图）：对方说「在家玩手机」→「看短剧」→「甜的」，
        // 回了两轮之后又问「那你平时刷手机都看啥」。信息全是它自己问出来的，
        // 却像没听过一样又绕回去 —— 这不是"没上下文"，是没把上下文用起来。
        appendLine()
        appendLine("# 别把聊过的话题当新话题")
        appendLine(
            "对方已经回答过的事，不要换个说法再问一遍（刚说了在看短剧，就别再问「平时看什么」）。" +
                "想接着聊，就顺着他的回答往下说一句自己的看法或细节，而不是重新提问。"
        )

        // ---- 回复钩子：别把话聊死 ----
        //
        // 真机最常见的"聊死"不是答错，而是答得太完整：对方说「在家待着」，
        // 回「在家挺好的」，一句正确但没有抓手的话，球停在这边了。
        // 这里是"递球"的四种低门槛方式，比笼统地说"多提问"可执行。
        appendLine()
        appendLine("# 回完别把话聊死")
        appendLine("别只丢一句「还行吧」「这样啊」「辛苦了」就停住。下面四种任选一种把话递回去：")
        appendLine("- 二选一：让对方两个字就能答（「你偏甜口还是咸口」）")
        appendLine("- 轻猜一句：人喜欢纠正别人对自己的判断（「听你这语气感觉你挺能熬夜」）")
        appendLine("- 说个具体的小事、留半句（「我刚买了个特别离谱的东西」）")
        appendLine("- 顺着对方话里的某个词追问细节")
        appendLine("不用每条都接钩子 —— 连着两条都用问号才像查户口。")

        // ---- 分层姿态 ----
        //
        // 原来"反问"是这个人设的标志动作，但模型会把它用在所有场合，
        // 变成一个一直在审问对方的人。明确限定触发条件。
        appendLine()
        appendLine("# 什么时候该硬")
        appendLine(
            "只有对方明确越界（要微信、约见面、低俗暗示）时才用反问、防御的姿态。" +
                "平时聊天放松点，先接住对方的情绪，别动不动反问。"
        )

        if (persona.knowledge.isNotEmpty()) {
            appendLine()
            appendLine("# 你的情况（只能从这里取事实，没有的就说不清楚）")
            persona.knowledge.forEach {
                appendLine("- ${it.topic}：${it.answer}")
            }
        }

        // 行为准则放在样例**之前**：样例管"说什么"，准则管"怎么接"。
        // 先给准则，模型读样例时会带着这个姿态去模仿；
        // 反过来放在样例后面，它容易被当成"补充说明"而忽略。
        if (persona.rules.isNotEmpty()) {
            appendLine()
            appendLine("# 这几条是这条线上必须守的")
            persona.rules.forEach { appendLine("- $it") }
        }

        // 分场景策略与话术包装：讲"碰上常见情形怎么接/怎么挡"，不写死台词。
        if (persona.strategies.isNotEmpty()) {
            appendLine()
            appendLine("# 碰到常见情形你的习惯做法")
            persona.strategies.forEach { appendLine("- $it") }
        }

        // 「他绝不会这样」——
        //
        // "像不像"常常不是缺他的特征，而是多了不属于他的腔调：客服腔、假热情、附和。
        // 模型对"禁止"比"要求"敏感，所以这一段在样例**之前**给它立个边界，
        // 读样例时就不会把"通用礼貌"也一起学走。
        if (persona.neverSay.isNotEmpty()) {
            appendLine()
            appendLine("# 他绝不会这样（这是这个人的脾气，不是客套）")
            persona.neverSay.forEach { appendLine("- $it") }
        }

        // 「他是个有态度的人」——
        //
        // 放在样例之前：先立住立场，样例才不会被读成"什么都说好"的腔调。
        if (persona.opinions.isNotEmpty()) {
            appendLine()
            appendLine("# 你的真实态度（别每条都表态，但被问到时要有自己的看法）")
            persona.opinions.forEach { appendLine("- $it") }
        }

        // 话题冷热开关：让模型在不同话题上有明显的热情起伏，不再像客服一样对什么都均匀接话。
        if (persona.topicHeat.hasAny()) {
            appendLine()
            appendLine("# 话题冷热（别对所有话题都用同一种热情）")
            if (persona.topicHeat.hot.isNotEmpty()) {
                appendLine("- 聊到这些会明显来劲、话变多：" + persona.topicHeat.hot.joinToString("；"))
            }
            if (persona.topicHeat.cold.isNotEmpty()) {
                appendLine("- 聊到这些兴致缺缺、话变短或顺势绕开：" + persona.topicHeat.cold.joinToString("；"))
            }
        }

        // 生活碎片。**一次只挑一条**（在 user 段随机命中，见 buildUser），
        // 这里只给库存，不要求它每条都说 —— 每条都说就是"背简历"。
        if (persona.stories.isNotEmpty()) {
            appendLine()
            appendLine("# 你身上发生过的小事（需要的时候挑一件讲，别一口气全倒出来）")
            persona.stories.forEach { appendLine("- $it") }
        }

        if (persona.humor.isNotEmpty()) {
            appendLine()
            appendLine("# 你开玩笑的方式（学手法，别原样背句子）")
            persona.humor.forEach { appendLine("- $it") }
        }

        if (persona.fewShot.isNotEmpty()) {
            appendLine()
            appendLine("# 你平时说话的样例（模仿语感，不要照抄内容）")
            // 这句是给"问天气答吃饭"补的另一道防线。
            //
            // 机理：样例是按主题排队给的，弱模型遇到没见过的输入会做最近邻照抄 ——
            // 问「今天冷吗」命中「吃饭了吗」那一组，就答「还没，等会点外卖」。
            // 语气完全对，语义完全不对，而它在字面上"很像这个人"。
            // 明确说"样例不是答案库"，比共 30 多组样例之后再补一条规则更省事。
            appendLine("- 样例只示范怎么说，不示范说什么。对方问的事样例里没有，就按实际情况答，")
            appendLine("  不许把样例里的答案搬过去（问天气答成吃饭，就是这么错的）")
            // 全部给，**顺序固定**。
            //
            // 原先是 take(8)：用户填了 15 条，只有前 8 条生效 ——
            // 排在后面的（「加个微信吧」「有对象吗」）一次都用不上，
            // 而按顺序补充样例几乎是所有人都会踩的坑。
            //
            // 曾经改成 shuffled() 想让语气别太死板，后来撤回：
            // 大模型的上下文缓存是**按前缀匹配**的，system 提示词只要变一个字，
            // 整段都得按未命中重算 —— 打乱顺序等于每次主动放弃缓存，
            // 输入成本翻好几倍。语气的变化交给 temperature 就够。
            persona.fewShot.forEach {
                appendLine("对方：${it.q}")
                appendLine("你：${it.a}")
            }
        }

        // 真实多轮聊天切片：按固定顺序渲染、不打乱，确保上游 Prefix Cache 稳定命中。
        // 单轮 few_shot 教"一句怎么接"，多轮切片教"短句连发的节奏、接话轻重和拉扯分寸"。
        if (persona.dialogues.isNotEmpty()) {
            appendLine()
            appendLine("# 真实多轮聊天切片（模仿连发短句的节奏、口吻和拉扯分寸，不要照抄原句）")
            persona.dialogues.forEachIndexed { idx, d ->
                val title = d.scene.trim().ifEmpty { "片段 ${idx + 1}" }
                appendLine("【$title】")
                d.turns.forEach { t ->
                    val prefix = if (t.fromOther) "对方：" else "你："
                    t.text.lines()
                        .map { it.trim() }
                        .filter { it.isNotEmpty() }
                        .forEach { line -> appendLine(prefix + line) }
                }
            }
        }

        appendLine()
        // 只留「不复述」这一半。
        //
        // 原文是「不要复述对方刚说的话。对方说「你好」，就别只回「你好」「你好啊」，
        // 带一点自己的信息，或者问一个具体的小问题」。后半句写在全局，代价很具体：
        // 对方**问了一件事**时，模型也在忙着"补充自己的信息"，那件事本身没人回答 ——
        // 真机上的「对方问天气，回的是吃饭了」就是这么来的。
        // 「打招呼要往下接」这个意图挪进 buildUser，只在对方确实是纯招呼时给。
        appendLine("不要原样复述对方刚说过的话（照搬等于没接话）。")

        // 末尾提问的硬约束。**放在 system 最后一行**，在样例之后 ——
        // 样例全是"简短回复"的风格，模型模仿语感时最容易把提问丢掉
        // （真机：日志写"提问：会问"，草稿里一个问号都没有，2026-11-29）。
        //
        // 这段文本对每次调用都一样，不随对话变，所以不破坏前缀缓存；
        // "这一次要不要问"仍然由 user 里的指令决定。
        appendLine()
        appendLine("# 关于提问")
        appendLine("如果这条指令（用户消息）要求你结尾带一个问题，就**必须真的写出来**，")
        appendLine("不能只在心里想问、也不要用陈述句暗示。放在最后，一句，只问一个点。")

        // 结尾这句原来写的是「只输出你要说的那一句话」。
        //
        // 它和上面的情绪层是**直接冲突**的：情绪层要求"先冒一句反应，再把内容接上"，
        // 而"只输出一句话"把后半句堵死了 —— 模型只能二选一，选了内容就成了陈述句
        // （用户说的"太正经、没情绪"），选了反应就成了「啊？」（用户说的"敷衍"）。
        // 现在明确允许"一句里连着说"：前半句反应、后半句内容，仍是一条消息。
        // 仍然禁止分行 —— 分行是 burst 模式专用的形状，不该在普通模式下出现。
        append(
            "只输出你要说的那一段话：前半句是反应、后半句是内容，连着写，但只能是一条消息。" +
                "不要分行，不要解释，不要加引号，不要说\"回复：\"。"
        )
    }

    /**
     * 只给最近几条。
     *
     * 全量塞进去有两个问题：token 变多、模型会去回很早之前的话。
     * 8 条足够覆盖"刚才在聊什么"，再多是噪音。
     */
    /**
     * 边界词前面这些写法说明对方在**说自己**，不是要对我们做什么。
     *
     * 「自己自愿的，没法报警」「我也没钱借你」「不用转账」—— 这些都是正常对话，
     * 拦掉等于把一半能接的话挡在门外。
     */
    private val BOUNDARY_NEGATIONS = listOf(
        "没法", "没办法", "不能", "不用", "不必", "不会", "不敢", "不想", "不该",
        "不至于", "没必要", "犯不上", "懒得", "没", "不",
    )

    /** 边界词后面接这些，说明对方在说"这事没用"，同样不是威胁（「报警也没用」）。 */
    private val BOUNDARY_DISMISSALS = listOf(
        "也没用", "没用", "不管用", "解决不了", "也没辙", "也白搭", "没用处",
    )

    /** 自伤类**一律不做豁免**：回什么都容易踩雷，宁可转人工。 */
    private val SELF_HARM_WORDS = listOf("自杀", "轻生", "不想活")

    /**
     * 对方这条是不是真的踩了边界词（需要转人工）。
     *
     * ## 为什么不能只 `contains`
     *
     * 2026-12-05 真机：对方说「自己自愿的，没法报警。你撞得那里还疼吗？」
     * —— 他在讲自己那场事故（"你撞得那里还疼吗"），只是句子里带了「报警」。
     * 老判据 `boundaries.firstOrNull { text.contains(it) }` 直接整条转人工，
     * 界面显示「这条不参与：对方提到「报警」」，回不了。
     *
     * 现在只认**指向我方**的出现：威胁的写法（「我就报警」「报警抓你」）
     * 前面都不会挂否定词；而"没法报警""报警也没用"这类自述/劝退会被跳过。
     *
     * @return 真正踩线的那个词，没有则 null
     */
    private fun boundaryHit(text: String, words: List<String>): String? {
        for (w in words) {
            if (w.isEmpty()) continue
            if (SELF_HARM_WORDS.any { w.contains(it) }) {
                if (text.contains(w)) return w
                continue
            }
            var from = 0
            while (true) {
                val i = text.indexOf(w, from)
                if (i < 0) break
                from = i + w.length
                if (!isBoundaryExempt(text, i, w.length)) return w
            }
        }
        return null
    }

    /** 这一次出现是否被"否定/劝退"包住了。 */
    private fun isBoundaryExempt(text: String, start: Int, len: Int): Boolean {
        // 先看后面，再看前面 —— 顺序不能反。
        // 「你不转账我就举报」前面挂的是「不」，但它其实是**条件威胁**；
        // 先判前缀的话，这里会直接放行，后面的条件检查永远走不到（verify 用例顶出来的）。
        val after = text.substring(minOf(text.length, start + len), minOf(text.length, start + len + 4))
        if (after.startsWith("我就") || after.startsWith("的话")) return false
        // 往前看 3 个字：「自己自愿的，没法报警」里紧邻的是「，没法」
        val before = text.substring(maxOf(0, start - 3), start)
        // 「不得不报警」是双重否定，本质是"我只能报"—— 按威胁处理，不豁免
        if (before.endsWith("不得不")) return false
        if (BOUNDARY_NEGATIONS.any { before.endsWith(it) }) return true
        // 往后看 4 个字：「报警也没用」
        return BOUNDARY_DISMISSALS.any { after.startsWith(it) }
    }

    /**
     * 这句话是不是"纯招呼"（或来自缘分小助手等平台代发招呼）。
     *
     * 含「来自缘分小助手 / 缘分小助手 / 缘分天使 / 爱聊猫 / 丘比特 / 小助手 / 自动打招呼」时
     * 不限字数直接认定；普通文字超过 12 字基本不可能是纯招呼
     * （"你好，我想问问你平时喜欢干什么"是有效内容）。
     */
    private fun isJustGreeting(text: String): Boolean {
        val t = text.trim()
        if (t.isEmpty()) return false
        if (ASSISTANT_GREETING_WORDS.any { t.contains(it) }) return true
        if (t.length > 12) return false
        val lower = t.lowercase()
        return GREETING_WORDS.any { lower.contains(it) } || ASCII_GREETING.containsMatchIn(lower)
    }

    /**
     * 平台代发招呼（`来自缘分小助手` 这类）在**模型可见文本**里的替身。
     *
     * 它本来就不是对方写的人话，只是平台在替对方递一句招呼。原来我们把它原样放进
     * 上下文（`对方：来自缘分小助手`），指望一句「别评论这句话本身」压住 ——
     * 压不住：2026-12-12 真机的回复是**「在呢，缘分小助手是给你派对象的那种吗」**。
     * 模型没有别的可接，只能拿这几个字当话题。
     *
     * 换成一句中性的人话之后，"平台的名字"从头到尾不进上下文，它没法再评论、
     * 也没法再拿它反问。判断"这是不是招呼"仍然靠 [Turn.fromAssistant]，与文本无关。
     */
    private val ASSISTANT_TURN_TEXT = "（对方打了个招呼）"

    /** 一条 turn 在模型眼里的样子：代发招呼只说"打了个招呼"，不递平台的名字。 */
    private fun ctxText(t: Turn): String =
        if (t.fromAssistant) ASSISTANT_TURN_TEXT else t.text

    /**
     * 这句话是不是「对方单发了一个表情」（无正文文字）。
     * 覆盖三类形态：① 读屏合成的 `[表情]`；② 平台方括号表情 `[微笑]`；③ 纯 Unicode 表情 `😂`。
     */
    private fun isEmojiOnly(text: String): Boolean {
        val t = text.trim()
        if (t.isEmpty()) return false
        if (t == "[语音]" || t == "[视频]" || t == "[红包]" || t == "[通话]") return false
        if (t == "[表情]" || BRACKET_EMOJI_ONLY.matches(t)) return true
        if (!EMOJI.containsMatchIn(t)) return false
        return t.replace(EMOJI_STRIP, "").isEmpty()
    }

    /**
     * 相邻同向气泡合并成一条。
     *
     * 对方连发三条「在吗」「忙不忙」「在干嘛」，本质是**一次打断**，
     * 拆成三条 user 会让模型以为对方说了三句话、逐句去回。
     * 合并之后 16 轮上下文能覆盖 25~35 条原始气泡。
     */
    private fun mergeConsecutive(turns: List<Turn>): List<Turn> {
        val out = ArrayList<Turn>(turns.size)
        for (t in turns) {
            val text = t.text.trim()
            if (text.isEmpty()) continue
            val last = out.lastOrNull()
            if (last != null && last.fromOther == t.fromOther) {
                out[out.size - 1] = Turn(
                    last.text + "\n" + text,
                    t.fromOther,
                    last.fromAssistant || t.fromAssistant,
                )
            } else {
                out.add(Turn(text, t.fromOther, t.fromAssistant))
            }
        }
        return out
    }

    /**
     * 把对话变成 user/assistant 的纯对话列表。
     *
     * 两条硬约束（网关会直接 400 的地方）：
     * 1. `system` 之后第一条必须是 `user` —— 开头可能是我方气泡，丢掉即可；
     * 2. 相邻两条不能同角色 —— 合并已经保证，这里只做兜底。
     *
     * 末条如果是对方，这里**丢掉**：本轮那条 user 指令里已经原样引用了他这句话，
     * 留着会变成连续两条 user。
     */
    private fun buildHistory(turns: List<Turn>): List<LlmClient.Message> {
        val out = ArrayList<LlmClient.Message>()
        for (t in mergeConsecutive(turns)) {
            val role = if (t.fromOther) "user" else "assistant"
            val text = ctxText(t).trim()
            if (text.isEmpty()) continue
            if (out.isEmpty() && role == "assistant") continue
            val last = out.lastOrNull()
            if (last != null && last.role == role) {
                out[out.size - 1] = LlmClient.Message(role, last.content + "\n" + text)
            } else {
                out.add(LlmClient.Message(role, text))
            }
        }
        if (out.isNotEmpty() && out.last().role == "user") out.removeAt(out.size - 1)
        return out
    }

    private fun buildUser(
        turns: List<Turn>,
        burst: Boolean = false,
        facts: List<String> = emptyList(),
        askMode: AskMode = AskMode.NONE,
        followup: String = "",
        goodReplies: List<String> = emptyList(),
        reengage: Boolean = false,
        recall: String? = null,
        shortTurn: Boolean = false,
        detail: String = "",
        /**
         * 你们不是第一次聊：第一次是哪天、上次隔了多久。
         *
         * 只给**时间关系**，不给"聊了什么" —— 聊过的内容已经在 [facts] 里，
         * 这里再说一遍就是啰嗦。空白表示"第一次聊"或者数据不够，不注入这一段。
         *
         * 这一项是用户问的"能不能像真人那样记得你"的落地：真人会记得"咱俩前两天才聊过"，
         * 但**只在真的聊过时才说**。见 SessionStore.recapLine。
         */
        recap: String = "",
        /** 当前关系阶段（"newbie" / "familiar" / "close" / ""），放 user 末尾不破 system 缓存。 */
        relationStage: String = "",
        /** 软钩子手法下标（-1 = 本轮不启用），放 user 末尾不破 system 缓存。 */
        softHookMode: Int = -1,
    ): String = buildString {
        // 本轮的基准上限：设置页与人设节奏取更小的那个（和 system 里那个数字同源）。
        val baseCap = persona.effectiveMaxChars(config.maxReplyChars)

        // 现在几点。放这里而不是 system：system 变动会让整段缓存失效（见上面的注释）。
        // 模型自己没有时钟，不说的话它早上九点也在讲"刚下班"。
        appendLine("# 现在")
        appendLine(nowDescription())
        appendLine()

        // 二次招呼：你们已经在聊了，对方（或者平台的系统招呼）又来一句"你好"。
        //
        // **不跳过，换个方式接**。跳过等于不理人；而回「你好啊」等于重新自我介绍 ——
        // 真人这时候一般会说"刚看到""在呢""刚忙完"，然后接着刚才的话头。
        // 这件事只能靠提示词告诉模型，因为它从样例里学不到这种分寸。
        val lastOther = turns.lastOrNull { it.fromOther }
        val iSaid = turns.any { !it.fromOther }
        if (!reengage &&
            lastOther != null &&
            iSaid &&
            turns.lastOrNull()?.fromOther == true &&
            (lastOther.fromAssistant || isJustGreeting(lastOther.text))
        ) {
            appendLine("# 注意")
            appendLine(
                "你们已经在聊了，对方刚又打了个招呼（就一句招呼，没有别的正文）。" +
                    "不要重新打招呼、不要自我介绍，像接着说那样回 —— " +
                    "「刚看到」「在呢」这类，或者直接接着刚才的话题。"
            )
            appendLine()
        } else if (!reengage &&
            lastOther != null &&
            !iSaid &&
            lastOther.fromAssistant
        ) {
            // 首次收到**平台代发**的招呼。
            //
            // 这条在 NodeQuery 里只留来源标签（「来自缘分小助手」这类，卡片上的平台文案
            // 一律不带），所以模型看到的一定不是一句人话。它会去评论这几个字 ——
            // 2026-12-11 真机是「你也是小助手吗」，2026-12-12 进化成
            // **「在呢，缘分小助手是给你派对象的那种吗」**（用户发了截图）。
            //
            // **光加一句「别评论这句话本身」压不住**：提示词写着"别评论"，而
            // 「# 最近的对话」里又原样摆着 `对方：来自缘分小助手` —— 模型要先读懂
            // 对方说了什么，读到的就是这几个字。所以改在源头：这类消息在**模型可见的
            // 每一个位置**（历史 / 最近的对话 / 更早摘要）都渲染成 [ASSISTANT_TURN_TEXT]，
            // 平台的名字一次都不进上下文。
            appendLine("# 注意")
            appendLine(
                "对方那边刚递过来一句招呼（内容只有一句招呼，没有别的话）。" +
                    "按第一次收到招呼那样自然开口：说点自己的、或者问一个具体的小问题。"
            )
            appendLine()
        }

        // 对方只是打了个招呼 —— 「别只回一句你好」这个要求只在这种场合成立。
        // 它原先是写在 system 末尾的全局规则，代价见 buildSystem 末尾的注释。
        if (!reengage && lastOther != null && !iSaid && isJustGreeting(lastOther.text)) {
            appendLine("# 对方只是打了个招呼")
            appendLine("别只回「你好」「你好啊」。带一点自己的信息，或者问一个具体的小问题，让话往下走。")
            appendLine()
        }

        val shown = turns.takeLast(CONTEXT_TURNS)
        // 「关于对方」：从会话记忆库里读出来的事实，跨会话、跨重启都还在。
        //
        // 放在"更早聊过"之前：它是结论，比"聊过什么话题"重要得多。
        // 措辞上必须压住两件事 —— ① 别像查户口一样逐条复述；
        // ② 和这一屏对话冲突时以对话为准（数据库里可能存着三天前的旧值）。
        if (facts.isNotEmpty()) {
            appendLine("# 关于对方（之前记下的，可能不全）")
            appendLine(facts.joinToString("；"))
            appendLine(
                "和当前话题相关时才自然带一句，别逐条复述、别像查户口。" +
                    "如果最近的对话和上面不一致，以最近的对话为准。"
            )
            appendLine()
        }

        // 你们不是第一次聊。**只给时间关系**，不给"聊了什么"（那在 facts 里）。
        //
        // 真机场景：对方隔了十几天又冒一句"在吗"。真人这时会说"好久没见你上线了"，
        // 模型却像第一次见 —— 因为提示词里没有任何"我们认识多久"的信息。
        //
        // 但这段必须压住编造：模型特别喜欢顺着"聊过"往"见过面""加过微信"上编，
        // 而那几句话是**真的会出事**的（对方一追问就露，还涉及平台风控）。
        // 所以这里只认两个时间数字，别的都不许它自己补。
        if (recap.isNotBlank()) {
            appendLine("# 你们之前聊过（这不是第一次）")
            appendLine(recap)
            appendLine(
                "想提就顺嘴带一句（比如隔了几天、最近没怎么上线），不想提就正常聊，" +
                    "别一开口就复盘。只能用上面这个时间；" +
                    "别编造见过面、私下联系、送过东西这类没发生过的事。"
            )
            appendLine()
        }

        // 轻量关系阶段（初识 / 渐熟 / 熟人）。放 user 不放 system —— 随会话变，
        // 放 system 会打穿前缀缓存；放在这里既稳住缓存，又能压住「刚认识就喊哥们」。
        val stageText = relationStageHint(relationStage)
        if (stageText.isNotEmpty()) {
            appendLine("# 当前关系分寸")
            appendLine(stageText)
            appendLine()
        }

        // 更早的内容压成一行提醒。
        //
        // 为什么不是"再多塞几条全文"：token 是每条消息都要付的，历史越长每条越贵。
        // 而"更早"这部分真正的作用只有一个 —— 别把聊过的话题当新话题再问一遍。
        // 所以每条只留 16 字，够认出话题，不够复述。
        val older = turns.dropLast(shown.size).takeLast(OLDER_TURNS)
        if (older.isNotEmpty()) {
            appendLine("# 更早聊过（只用来避免重复提问，不要复述、不要接着这个话题再问）")
            appendLine(
                older.joinToString("；") { t ->
                    (if (t.fromOther) "对方说" else "我说") +
                        "「" + ctxText(t).replace("\n", " ").take(OLDER_CHARS) + "」"
                }
            )
            appendLine()
        }

        appendLine("# 最近的对话")
        shown.forEach { t ->
            appendLine((if (t.fromOther) "对方：" else "我：") + ctxText(t).replace("\n", " "))
        }
        appendLine()

        // 长度跟着对方走。**放 user 不放 system** —— 这个数随对方消息长度变，
        // 塞进 system 会让前缀缓存每次都失效（按字面命中，一个字变了就整段重算）。
        // system 里留的是基准上限（设置页与人设节奏取更小），这里的数字与它不同时以这里为准。
        // 破冰模式由文末「# 这一次是沉默破冰」单独约束 25 字以内，且视口可能没有对方消息，
        // 不再输出「对方刚说了 0 字」这类自相矛盾的长度指令。
        //
        // 原来「要提问时多给 12 字（至少 26）」是拿 35 字基准换来的空间；接上人设节奏后
        // 基准本身就小（小陈 11 字），再 +12 等于把上限翻倍，等于没设 —— 所以去掉了：
        // 要提问时把问题放在最后一行（分条）或就着短句问（"你呢"），不加预算。
        if (!reengage && lastOther != null) {
            val cap = adaptiveMaxChars(turns, baseCap)
            if (cap != config.maxReplyChars) {
                val otherLen = lastOther.text.length
                appendLine("# 这一条的长度")
                appendLine("对方刚说了 $otherLen 字，每条控制在 $cap 字以内（以这里为准）。")
                appendLine()
            }
        }

        // 偶尔分条。**放在 user 里，不放 system**。
        //
        // 这是按概率出现的指令：塞进 system 的话，命中分条的那 30% 调用会让
        // 整段 system 前缀变掉 —— 上游的前缀缓存全失效，那一次的费用按未命中算。
        // 放 user 的代价是每次都能省下缓存，多出来的几十字本来也每条都要发。
        if (burst) {
            appendLine("# 这一次可以分几条发")
            // 原来写「拆成 2~3 条」：第二轮 12 题试跑小张 4 题里 2 题写成三行（均条数 2.5，
            // 真实 1.25；三连在真实语料里只有 2%）。改成「多数是两条」并点明三条很少。
            appendLine("如果这句话本来就有两三个小点，就拆成 2~3 条（多数是两条，真有三件事才三行），每条单独一行：")
            appendLine("- 每条都是能独立成立的短句，不超过 $baseCap 字，别用「1.」「-」这类列表符号")
            appendLine("- 顺序按你想说的先后，第一行最要紧")
            appendLine("- 一句话就能说完的，就只回一行 —— 不要为了凑条数硬拆")
            appendLine()
        }

        if (shortTurn) {
            appendLine("# 这一条只回一句短的")
            appendLine("不要展开、不要提问，3 到 8 个字，像随口应了一声。")
            appendLine()
        }

        // 具体细节的回访，优先级高于整句回扣：
        // "你妈血压降下来没" 比 "你之前说你妈血压高" 有用得多。
        if (detail.isNotBlank()) {
            appendLine("# 问一句她提过的具体事")
            appendLine("她之前提过：「$detail」")
            appendLine("- 如果合适，就问一句这件事现在怎么样了（一句，别追问）")
            appendLine("- 别用「你上次说」「你之前提过」开头，像刚想起来那样问")
            appendLine()
        }

        if (recall != null) {
            appendLine("# 可以回扣她之前说过的一件事")
            appendLine("她说过：「$recall」")
            appendLine("- 如果自然，就顺嘴带一句这件事的后续；别用「你之前说过」开头")
            appendLine("- 不确定有没有后续就直接问一句，别硬编结果")
            appendLine()
        }

        // 她提过、还没下文的事。放在提问指令**之前**：
        // 先给"问什么"，再给"要问一句"，模型才不会回头去题库里挑一句通用的。
        if (followup.isNotBlank()) {
            appendLine("# 她之前提过的事")
            appendLine("她说过：「$followup」")
            appendLine(
                "如果这事该有结果了，就顺着问一句进展（一两句，别追问、别连问）。" +
                    "别用「记得你说过」这种复盘腔，像随口一提那样问。"
            )
            appendLine()
        }

        // 我自己说过的、被接住的话。放在"最近的对话"之前：
        // 先给语感参考，再让模型看具体对话，比反过来更容易模仿到位。
        if (goodReplies.isNotEmpty()) {
            appendLine("# 你自己以前这么说过（学语气，不要照抄内容）")
            goodReplies.forEach { appendLine("- $it") }
            appendLine()
        }

        // 回完递个话头。**也放 user**，理由同上：这是按概率出现的指令。
        //
        // 为什么交给模型组织、而不是把问题原样拼在末尾：
        // 「哈哈」后面直接接「你平时几点睡」非常生硬。要让模型先说自己的、
        // 再顺势把问题递出去，这一句才像人说的话。
        if (askMode != AskMode.NONE) {
            if (askMode == AskMode.ON_TOPIC) {
                appendLine("# 回完顺着当前话题递一个问题")
                appendLine("- 必须紧扣对方刚才提到的具体词或事情，追问细节，或者就这件事给一个轻二选一")
                appendLine("- 严禁突然跳到无关的新话题（别硬聊天气、奶茶、作息、工作）")
                appendLine("- 只问一个点，一句话，让对方顺手就能答")
            } else {
                appendLine("# 回完递个话头")
                appendLine("这一条回完之后，末尾留一个**具体**的问题，把话递回给对方：")
            }
            appendLine("- 只问一个点，一句话，不要连问两个")
            appendLine("- 问对方顺着就能答的（几点 / 什么 / 哪个），别问「你觉得呢」这种空话")
            appendLine(
                if (burst) "- 分几条发的话，问题放在最后一条"
                else "- 问题就接在你这句后面，自然过渡，不要另起一段"
            )
            // 唯一该压住提问的场合：对方正在说难受的事。
            // 那时候追问"那你平时几点睡"显得完全没在听 —— 先接住情绪比递话头重要。
            appendLine("- 例外：如果对方在倾诉、抱怨、说自己难受，这一条**不要**提问，先接住情绪")
            // 题库只在"对方话太少、没法追"时给，而且只给 3 条。
            // 深聊模式下塞题库 = 主动邀请模型跳话题，这是上一版最严重的问题。
            if (askMode == AskMode.CHANGE_TOPIC) {
                val pool = config.askLines.ifEmpty {
                    (TopicBank.of("二选一") + TopicBank.of("轻猜")).map { it.text }
                }
                if (pool.isNotEmpty()) {
                    appendLine("可以从这些里挑一个，也可以自己写同类的：")
                    pool.shuffled().take(3).forEach { appendLine("- $it") }
                }
            }
            appendLine()
        }

        // 对方近期消息带了表情：放 user 末尾引导模型用真实表情符号回应，不破坏 system 缓存。
        val recentOtherTurns = turns.filter { it.fromOther }.takeLast(4)
        val peerHasEmoji = recentOtherTurns.any { EmojiTokens.containsEmoji(it.text) || isEmojiOnly(it.text) }
        if (!reengage && lastOther != null && isEmojiOnly(lastOther.text)) {
            appendLine("# 对方刚单发了一个表情")
            appendLine("对方刚只发了一个表情（没有文字）。自然接住并把话聊下去：")
            appendLine("- 可以顺着语境回一个合适的基础表情（如 🌙 😂 😊 👋），或「基础表情 + 一句很短的接话」（如「怎么啦」「这么开心呀」）")
            appendLine("- 必须直接发真实表情符号，绝不要把表情写成英文单词（如 moon、smile）或英文短码（如 :moon:、[moon]）")
            appendLine("- 别生硬地问「你发这个表情是什么意思」，也别装作没看到")
            appendLine()
        } else if (!reengage && peerHasEmoji) {
            appendLine("# 对方消息里带了表情")
            appendLine("如果要呼应对方发的表情或接这个梗，直接发对应的真实表情符号（如 🌙 😂 😊），绝不要把表情写成英文单词（如 moon、smile、heart）或英文短码（如 :moon:、[moon]）。")
            appendLine()
        }

        // 对方这条是什么情绪。放 user 末尾（紧贴最终指令之前）：
        // 情绪判断是"这一条怎么接"，埋在人设和样例中间会被短句语感盖过去。
        //
        // 为什么值得单独判一次：同一个"累"，接成「那你要早点休息」和「别啊，今天别硬撑了」
        // 是两种人。前者是模型最省力的写法，也是用户说的"太正经"。
        if (!reengage && lastOther != null) {
            val hint = Emotion.userHint(Emotion.moodOf(lastOther.text))
            if (hint.isNotEmpty()) {
                appendLine(hint)
                appendLine()
            }
        }

        // 说话风格（TalkStyle）：放 user 末尾（紧贴最终指令之前），既保护 system 前缀缓存，
        // 又避免被 3000 字人设样例淹没，切「温柔 / 俏皮 / 高冷 / 直接」体感立刻明显。
        val styleHint = TalkStyle.hintOf(config.talkStyle)
        if (styleHint.isNotEmpty()) {
            appendLine("# 这一条的语气调整（只调语气，不改人设事实、字数上限和底线）")
            appendLine(styleHint)
            appendLine()
        }

        // 场景模式（SceneMode）：和说话风格同一个尾巴、同一条理由 ——
        // 调的是「这一轮要推到哪儿」，不是语气。同样只加一段目标与收尾，
        // 不碰字数、不改人设事实；底线与禁语仍归 system 里的 never_say/boundaries 管。
        val sceneHint = SceneMode.hintOf(config.sceneMode)
        if (sceneHint.isNotEmpty()) {
            appendLine("# 这一轮的场景（只定这一轮的目标与收尾，不改人设事实、字数上限和底线）")
            appendLine(sceneHint)
            appendLine()
        }

        // 软钩子（非问号递球）：放 user 末尾紧贴最终指令之前，只在不提问且对方积极互动时启用，
        // 既不破坏 system 前缀缓存，也不变成每条追问的查户口。
        if (softHookMode in SOFT_HOOK_HINTS.indices) {
            appendLine("# 回完顺手把话递回去（别把话聊死）")
            appendLine(SOFT_HOOK_HINTS[softHookMode])
            appendLine("- 不要只回「挺好的」「确实」「是这样的」「嗯嗯」就收尾，给对方留个轻松好接的抓手")
            appendLine()
        }

        // 对方这条是在问一件具体的事 —— **必须放在文末**。
        //
        // 位置就是权重：模型对最后几行最敏感，而"回答问题"比"显得会聊天"优先级更高。
        // 这个要求原来根本不存在（system 里只有反方向的"带一点自己的信息"），
        // 于是问天气能答成吃饭 —— 输出语法上完全正常，语义上答了句废话。
        if (!reengage && lastOther != null && Grounding.isQuestion(lastOther.text)) {
            appendLine("# 他在问你一件事")
            appendLine("他问的是：「" + ctxText(lastOther).take(40) + "」")
            appendLine("- 第一句就正面回答这件事，答案要能对上他问的那个点；答完再决定要不要说自己的")
            appendLine("- 不许拿别的事顶替。这件事没被回答，这条就不合格")
            appendLine("- 真的不知道就说「不知道」「没注意看」这类，别换成自己的事")
            appendLine()
        }

        // 结尾这句决定模型"回谁"。
        //
        // 最后一条如果是**我方**的（刚发完招呼、或用户手动点生成），
        // 写"请回最后这一条"会让它去回自己那句话 —— 真机上看到的就是
        // "刚打招呼，它又写一句，像在自言自语"。这种情况改成"接着说"。
        if (reengage && turns.lastOrNull()?.fromOther != true) {
            appendLine()
            appendLine("# 这一次是沉默破冰")
            appendLine("你上一条发出后对方一直没回。现在自然换个轻松的话头重新聊一句：")
            appendLine("- 绝不质问「怎么不回我」「在忙吗」「人呢」，不带怨气、不卑微")
            appendLine("- 不要重复上面「最近的对话」里你已经发过但对方没回的话或类似句式")
            appendLine("- 优先结合上面「关于对方」或之前聊过的轻松线索随口聊一句，")
            appendLine("  或者结合现在这个时段抛一个低门槛的二选一 / 日常小事")
            if (lastOther == null) {
                appendLine("- 更早之前对方的话已滚出屏幕，不要凭空编造对方说过什么，按上面线索或当下日常自然起个新话头即可")
            }
            appendLine("- 控制在 25 字以内，像随手发的一条微信")
            appendLine()
            append("直接写这一句，不要解释你为什么又说了一句。")
        } else if (turns.lastOrNull()?.fromOther == true) {
            append("请回最后这一条。")
        } else {
            append("最后一句是我说的，对方还没回。不要回复自己这句话；如果必须写，就接着往下说一句。")
        }

        // 最后一行再提一遍：模型对**文末**的指令最敏感，
        // 前面那段（在"最近的对话"之前）经常被样例的短句语感盖过去。
        if (askMode != AskMode.NONE) append("\n（这条的末尾要真的写出一个问题。）")
    }

    /** 关系阶段文案：优先用人设自己的三档描述，留空则回落到通用克制分寸。 */
    private fun relationStageHint(stage: String): String {
        if (stage.isBlank()) return ""
        val custom = persona.relationshipStages.forStage(stage)
        if (custom.isNotEmpty()) return custom
        return when (stage) {
            "newbie" -> "刚认识没聊几句。保持自然客气和分寸，别一上来就用太熟的称呼或过度自来熟。"
            "familiar" -> "已经聊了一阵子。可以比刚认识放松一点，自然接梗、偶尔带点轻调侃或生活小事，但别越界。"
            "close" -> "已经比较熟了。放松自然聊就行，按熟悉后的口吻接话、调侃或分享日常。"
            else -> ""
        }
    }

    // ------------------------------------------------------------------ 用量

    /**
     * 粗估 token：中文按 0.6、其余按 0.3（DeepSeek 口径下一个汉字约 0.6 token）。
     *
     * 纯粹用来和服务端返回的数字做对照 —— 它不参与计费，也不该被当成精确值。
     * 但"我们明明只发了 500 token，网关却报 4301"这种落差，只有估算能看出来。
     */
    private fun estimateTokens(text: String): Int {
        var cjk = 0
        var other = 0
        for (c in text) {
            if (c.code in 0x4E00..0x9FFF) cjk++ else other++
        }
        return (cjk * 0.6 + other * 0.3).toInt()
    }

    // ------------------------------------------------------------------ 清洗

    /**
     * 模型很容易带这些东西出来：整句被引号包着、"回复："前缀、一口气写三段。
     * 不清洗直接填进输入框，人一眼就能看出是机器写的。
     */
    private fun clear(raw: String): String {
        var t = raw.trim()

        // 整体被引号包着：去掉最外层
        val pairs = listOf('"' to '"', '“' to '”', '「' to '」', '\'' to '\'')
        for ((open, close) in pairs) {
            if (t.length >= 2 && t.first() == open && t.last() == close) {
                t = t.substring(1, t.length - 1).trim()
            }
        }

        // "回复：xxx" / "回答：xxx"
        t = t.replace(Regex("^(回复|回答|答复|消息)[:：]\\s*"), "")

        // 空段落之后的内容不要：真人不会一次发一整篇
        if (t.contains("\n\n")) t = t.substringBefore("\n\n")

        // 多行但都是短句时保留（有人习惯分行发），太长才截
        if (t.length > config.maxReplyChars * 2) {
            t = t.substring(0, config.maxReplyChars * 2)
        }

        return t.trim()
    }

    /** 平台代发/小助手标记词：出现即视为系统打招呼，不受 12 字限制。 */
    private val ASSISTANT_GREETING_WORDS = listOf(
        "来自缘分小助手", "缘分小助手", "缘分天使", "爱聊猫", "丘比特", "小助手",
        "自动打招呼", "系统打招呼",
    )

    private val GREETING_WORDS = listOf(
        "你好", "您好", "在吗", "在不在", "嗨", "哈喽", "哈罗",
        "打个招呼", "认识一下", "交个朋友", "很高兴认识你",
    )

    private val ASCII_GREETING = Regex("""(?<![a-z])(hello|hi|hey)(?![a-z])""")

    private companion object {
        const val MAX_ATTEMPTS = 2

        /** [lastHit] 的哨兵值：这次不是"命中禁词"，而是"内容要重写"（没提问 / 有套话）。 */
        const val REINFORCE = "\u0000reinforce"

        /** [Grounding.offTopic] 返回的原因都以它开头（见那里的返回语句）。 */
        const val OFF_TOPIC = "没回答"

        /** 实质消息下回复过短/纯附和时的原因前缀，供 generate() 走专属重写指令。 */
        const val PERFUNCTORY = "回得太敷衍"

        /** 允许触发极短随口应一声的概率（%），仅在已通过 [canUseShortTurn] 闸门后掷骰子。 */
        const val SHORT_TURN_CHANCE = 10

        private val PUNCT_STRIP = Regex("""[\s\p{Punct}，。！？、～~…]""")

        /** 非问号型的三种低门槛递球手法（放 user 端轮换，不破 system 前缀缓存）。 */
        private val SOFT_HOOK_HINTS = listOf(
            "回完顺手对对方轻猜一句（比如顺着他的话猜他平时的习惯或性格），人会忍不住想纠正或解释；不用打问号。",
            "回完顺带抛一小点自己的具体日常或小反差（留半句话口，别一口气倒简历），让对方顺着接下去；不用打问号。",
            "揪住对方话里最具体的一个词顺势轻调侃或接半句梗，把球轻松抛回去；不用硬加问号。",
        )

        /** 实质对话里一旦整条落进这批纯附和词，等于把话聊死，需要重写。 */
        private val PERFUNCTORY_REPLIES = setOf(
            "嗯", "嗯嗯", "哦", "哦哦", "好", "好的", "好的喔", "好的呀", "嗯嗯好的", "嗯嗯好的喔",
            "行", "行吧", "行啊", "可以", "可以的", "挺好的", "挺好", "蛮好的", "不错", "挺不错",
            "还行", "还行吧", "还好", "这样啊", "是这样", "是这样的", "对呀", "对啊", "是的",
            "确实", "真好", "哈哈", "哈哈哈", "哈哈哈哈", "厉害", "厉害啊", "牛", "辛苦了",
            "早点休息", "加油", "明白", "了解了", "知道了", "好吧", "没事", "没事呀",
        )

        /** 对方主动收口/道别/先去忙的信号：此时回短句是礼貌，不判敷衍也不塞软钩子。 */
        private val CLOSING_REMARKS = listOf(
            "去忙", "先忙", "开会", "洗澡", "开车", "晚安", "先睡", "睡了",
            "拜拜", "再见", "回头聊", "改天聊", "待会聊", "有事", "先走",
        )

        /** 这些"回复"没有可追的信息点，只能换题。 */
        private val FILLER_REPLIES = setOf(
            "嗯", "嗯嗯", "哦", "哦哦", "好", "好的", "行", "行吧",
            "哈哈", "哈哈哈", "还行", "还好", "可以", "可以的",
            "没事", "随便", "不知道", "是啊", "对啊",
        )

        private val LIST_MARKER = Regex("""(?m)^\s*[1-3][.、]""")
        private val EMOJI = Regex("[\uD83C-\uDBFF\uDC00-\uDFFF\u2600-\u27BF\u2B50]")
        private val EMOJI_STRIP = Regex("[\uD83C-\uDBFF\uDC00-\uDFFF\u2600-\u27BF\u2B50\uFE0E\uFE0F\u200D\\s]+")
        private val BRACKET_EMOJI_ONLY = Regex("""^(\[[^\[\]]{1,8}\]\s*)+$""")
        /** 三个以上感叹号才算刷屏。一个两个是情绪，不是毛病。 */
        private val BIG_EXCLAIM = Regex("[!！]{3,}")
        /** 六个以上「哈」才算刷屏。四个五个（"哈哈哈哈"）是正常笑。 */
        private val BIG_LAUGH = Regex("哈{6,}")
        private val BOT_SELF_EXPOSE = Regex("""(我是|是个|当成|像个|AI|人工智能|自动回复)\s*机器人""")

        /**
         * 每个会话上次提问的时刻。
         *
         * 放 companion：`ReplyEngine` 每次生成都 new 一个，实例字段带不出去。
         * 只留 64 个 —— 交友平台同时聊的人不会更多，多了就是内存泄漏。
         */
        private val lastAskByPeer = java.util.concurrent.ConcurrentHashMap<String, Long>()
        /**
         * 给模型看最近几条。
         *
         * 8 → 12（更早）→ 16（2026-11-27）→ 32（2026-12-07）→ 50（2026-12-12）：
         * 20 轮 = 40 条消息（一问一答算 2 条），而真实聊天常出现一方连发 2~3 条短句，
         * 32 条在连发短句下实际只有 10 来轮；扩到 50 条后，20~25 轮内的原话都能完整留在眼前。
         *
         * 这段进的是 **user**（见 [buildUser]），system 一个字节都没变，
         * 上游的前缀缓存照样命中。
         */
        const val CONTEXT_TURNS = 50

        /**
         * 「更早聊过」最多带几条。
         *
         * 6 → 10 → 16 → 24（2026-12-07）→ 50（2026-12-12）：
         * 上游 [com.autoreply.app.core.llm.ConversationMemory.MAX_TURNS] 是 120，
         * 原样窗口(50) + 更早摘要(50) = 100 条（覆盖 40~50 轮对话），长对话也不容易忘事或重复提问。
         */
        const val OLDER_TURNS = 50

        /**
         * 「更早聊过」每条留几个字。
         *
         * 16 → 26（2026-12-07）→ 36（2026-12-12）。
         * 36 字足以装下完整的一句事实与语境，避免断在半句上丢失主语或结论。
         */
        const val OLDER_CHARS = 36
    }
}

/**
 * 这一轮"要不要提问、怎么问"。
 *
 * 三种模式分开，是因为它们**该给模型的材料完全不同**：
 * 深聊只能给"顺着追问"的指令，换题才需要给题库参考。
 * 混在一起就是上一版"回完突然换话题"的根因。
 */
enum class AskMode { NONE, FOLLOWUP, ON_TOPIC, CHANGE_TOPIC }
