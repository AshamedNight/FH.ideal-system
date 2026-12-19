package com.autoreply.app.core.guard

import android.content.Context
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.Feature
import com.autoreply.app.core.llm.ReplyEngine
import com.autoreply.app.core.llm.Turn
import com.autoreply.app.core.persona.NecessityJudge
import com.autoreply.app.core.persona.PersonaLoader
import kotlin.random.Random

/**
 * 把五个判定串成一条决策链。
 *
 * 顺序不能换，每一步都在拦不同性质的问题：
 *
 *   1. PacerGuard   平台风险：这一小时还能不能再动
 *   2. Necessity    该不该开口：这条值不值得回
 *   3. Energy       现在累不累：要不要拖着
 *   4. ReplyEngine  写什么，顺便过输入边界和禁忌词
 *   5. DraftRisk    这句话说错了代价大不大：能不能自动填
 *
 * 前四步是"能不能做"，第五步是"该不该替人做决定"。
 * 这五步分开写而不是塞进一个大函数，是为了出问题时能一眼看出是哪一层拦的。
 *
 * [decide] 会阻塞（内部调模型），调用方必须放在后台线程。
 */
class ReplyFlow(context: Context, private val config: AppConfig) {

    private val pacer = PacerGuard(context, config)
    private val energy = Energy(context)

    /** 人设只加载一次，整条链共用同一份。 */
    private val persona = PersonaLoader.load(context, config)
    private val engine = ReplyEngine(config, persona)

    sealed class Outcome {
        /**
         * 可以填。risk 只用于界面标注，不影响填充。
         *
         * token 字段一路带出来，是为了让界面还能显示真实用量 ——
         * 判定链包了一层，不该把"花了多少钱"这个信息吃掉。
         */
        data class Fill(
            val text: String,
            val risk: DraftRisk.Verdict,
            val attempts: Int = 1,
            val inputTokens: Int = 0,
            val outputTokens: Int = 0,
            val estimatedInputTokens: Int = 0,
            /** 已经是完整一条，不要再断句。见 [ReplyEngine.Result.Draft.single]。 */
            val single: Boolean = false,
            /**
             * 已经切好的多条（多发开场白）。非空时按它一条一条填，
             * 不再过 SentenceSplitter —— 用户写的三句是整句，不该按逗号再拆。
             */
            val parts: List<String> = emptyList(),
            /**
             * 「多发开场白」这一套共几条，0 = 无关。
             * 非 0 时调用方要把它记进持久化游标，否则中途退出就接不上了。
             */
            val greetingTotal: Int = 0,
            /** 这一次填的是第几条（0 基）。续发时如实带出来。 */
            val greetingIndex: Int = 0,
        ) : Outcome()

        /** 生成了，但风险太高不自动填。只把内容摆出来让人自己决定。 */
        data class Hold(
            val text: String,
            val risk: DraftRisk.Verdict,
            val reason: String,
            val inputTokens: Int = 0,
            val outputTokens: Int = 0,
        ) : Outcome()

        /** 现在不该动，等 afterMs 之后再说。 */
        data class Wait(val afterMs: Long, val reason: String) : Outcome()

        /** 这条不参与。 */
        data class Silent(val reason: String) : Outcome()

        data class Error(val reason: String) : Outcome()
    }

    /**
     * 最近一次 [decide] 的逐层判定记录。
     *
     * 存在的理由：五层链任何一层都能拦下这条消息，但用户只看到"没填"。
     * 没有这份记录，"为什么没填"就只能靠猜 —— 是平台限流、还是判定不该回、
     * 还是精力低、还是风险太高？四种原因的处置完全不同。
     */
    private val traceBuffer = ArrayList<String>(6)
    val lastTrace: List<String> get() = traceBuffer.toList()

    /**
     * 上一次生成"要不要带提问"的判定说明（"会问" / "不问：距上次提问 3 分钟"…）。
     *
     * 用户把概率调到 100 却发现没问 —— 光看结果没法判断是开关、间隔还是演练模式，
     * 所以把这句露出来，直接显示在试填输出和日志里。
     */
    val lastAskNote: String get() = engine.lastAskNote

    private fun step(line: String) {
        traceBuffer.add(line)
    }

    /**
     * @param respectEnergy 是否让「精力」这一层拦人。**手动点按钮时传 false。**
     *
     *   精力模型存在的意义是让*自动*回复别太像机器（不秒回、会累、会拖）。
     *   但用户明确点了「生成并填入」就是他的意志，此时程序再替他判断"你累了"
     *   就变成了碍事 —— 连点两次就被压 27 分钟，而人自己明明清醒。
     *
     * @param respectCooldown 是否理会「程序自己歇的那段」长冷却。**手动时同样传 false。**
     *   同理：冷却属于拟人，不属于平台风险。
     *
     * @param respectHourlyCap 是否执行每小时上限。全自动演示和后台自动触发传 true；
     *   手动点「生成下一条 / 换一句 / 打招呼 / 破冰」或半自动连点传 false（由人决定发不发）。
     *
     *   **以上开关都不影响平台真报警后的整段熔断（haltedUntil）**—— 平台报警时必须等。
     */
    fun decide(
        turns: List<Turn>,
        selfSaidAgoSeconds: Int = Int.MAX_VALUE,
        now: Long = System.currentTimeMillis(),
        respectEnergy: Boolean = true,
        respectCooldown: Boolean = true,
        /** 对方昵称，只往上传给开场白的 `{昵称}` 槽位。读不到就留空。 */
        peer: String = "",
        /**
         * 这次是用户**手动**点的。
         *
         * 手动时"时机"类的判断全部让路：精力、长冷却、以及第②层的
         * 「想回但先等」。后者原来没让路，于是出现最难受的一种死锁 ——
         * 对方回了个「在」，总分 0.28 被判"等 4 分钟"，
         * 用户看着输入框空的，点「生成并填入」也纹丝不动，以为程序坏了。
         *
         * **内容类的判断不让路**：SILENT（这条不该回）和话术风险照旧生效 ——
         * 那是"说错代价大"，不是"时机不对"。
         */
        manual: Boolean = false,
        /**
         * 是否执行每小时发送上限。默认非手动时生效（`!manual`）；
         * 全自动演示即使走 `manual = true` 也会显式传 `true`，保持严管。
         */
        respectHourlyCap: Boolean = !manual,
        /**
         * 「关于对方」的事实（"28 岁"、"在淄博"…），来自会话记忆库。
         * 读不到昵称的平台这里是空的 —— 那时宁可什么都不带，也不能串到别人身上。
         */
        facts: List<String> = emptyList(),
        /**
         * 她提过、还没下文的事（"我明天要面试"）。
         *
         * 有它时**强制**在结尾问一句 —— 这类事有时效，不能靠概率。
         * 也是主动提问唯一不像查户口的素材来源。
         */
        followup: String = "",
        /**
         * 我自己以前说过、且被对方接住了的话（正样例）。
         *
         * 给模型学"我的语感"，而不是学"通用的礼貌"。没有就是空 —— 冷启动时正常。
         */
        goodReplies: List<String> = emptyList(),
        /**
         * 破冰模式：对方沉默时由用户**显式**触发，主动换个话头。
         *
         * 只放行"最后一句是我方"这一道门，平台风险闸门、禁忌词、边界照旧生效。
         * 自动触发永远传 false —— 绝不自动连发。
         */
        reengage: Boolean = false,
        /**
         * 主动打招呼：用户显式点了「打招呼」，不等对方消息、直接出一句开场白。
         *
         * 只跳过「有没有对方消息 / 最后一句是谁 / 值不值得回 / 累不累」这几道
         * 面向"回复"的判断 —— 平台风险闸门、边界词、禁忌词、输入边界照旧生效。
         */
        greetOnly: Boolean = false,
        /** 她提过的一个具体细节（"我妈的血压"），用来问后续。 */
        detail: String = "",
        /**
         * 你们之前聊过多久（"第一次是 12 天前，上次是 3 天前"）。
         * 空串 = 第一次聊或认不出是谁 —— 那就不提，绝不能对陌生人说"好久不见"。
         */
        recap: String = "",
        /**
         * 「多发开场白」续发第几条（0 基），-1 = 不续发。
         *
         * 续发的定义就是"我已经说过话、对方还没回"，所以它要放行下面那道
         * 「最后一句是我说的就不追」的门 —— 但**只放行这一条**，
         * 平台闸门、边界、禁忌词照旧生效。
         */
        greetingPart: Int = -1,
        /** 当前关系阶段（"newbie" / "familiar" / "close" / ""），放 user 段不破前缀缓存。 */
        relationStage: String = "",
        /**
         * 当前会话所在的平台包名。**决定 BOSS 那几项在不在作用域内**。
         *
         * 调用方必须传真实的那个（`profile.pkg`），不要在这里猜：
         * 传空等于"不知道现在停在哪"，那时固定回复库会整条让路、走模型 ——
         * 这是故意的失败方向（宁可多花一次 token，也不把 BOSS 的话术
         * 发到交友平台上）。
         */
        pkg: String = "",
    ): Outcome {
        traceBuffer.clear()

        if (followup.isNotBlank()) step("⓪ 跟进：${followup.take(20)}")

        // ---- 1. 平台风险闸门 ----
        // 手动/半自动辅助（respectHourlyCap = false）放开每小时上限，只保留平台报警熔断；
        // 全自动演示与后台自动触发（respectHourlyCap = true）严格执行每小时上限 + 熔断。
        when (val d = pacer.check(now, respectCooldown, respectHourlyCap)) {
            is PacerGuard.Decision.Block -> {
                step("① 平台闸门：拦截 — ${d.reason}")
                return Outcome.Wait(d.retryAfterMs, d.reason)
            }
            is PacerGuard.Decision.Allow -> {
                val st = pacer.status(now)
                val suffix = if (respectHourlyCap) "" else "，手动/半自动不限"
                step("① 平台闸门：通过（本小时 ${st.usedThisHour}/${st.hourlyCap}$suffix）")
            }
        }

        if (!greetOnly && turns.isEmpty()) {
            step("② 该不该回：不参与（没有对话消息）")
            return Outcome.Silent("没有对话消息")
        }

        val last = turns.lastOrNull { it.fromOther }
        if (!greetOnly && last == null && !reengage) {
            step("② 该不该回：不参与（没有对方发来的消息）")
            return Outcome.Silent("对方还没回，想主动换话题请点「破冰」")
        }
        if (greetOnly) {
            step("② 主动打招呼：不等对方消息，直接出一句开场白")
        }

        // ---- 2 之前：对方还没回，就别追一句 ----
        //
        // 真机症状（2026-11-28）：刚发完开场白，程序又写了一句，
        // 而屏幕最后一条是我方气泡 —— 看起来像"它在回复我自己"。
        // 根因是这里只取"最后一条**对方**消息"，不检查它是不是**最后一条消息**：
        // 我发完招呼之后，对方那句「你好」还是旧的，却照样被拿去生成。
        //
        // 判据取最硬的那条：最新一条不是我方的，才叫"对方说了新话"。
        //
        // **手动也拦**（2026-11-29）：原来给手动留了例外，理由是"用户明确要求"。
        // 但点得快的时候，我方气泡可能还没渲染出来、或者人忘了自己刚发过 ——
        // 生成出来就是一句回复自己的话，比"点了没反应"更糟。
        // 真想主动补一句，面板上有常用短语和话题页，不必走模型。
        val lastIsMine = turns.lastOrNull()?.fromOther != true
        val resumingGreeting = greetingPart >= 0
        if (!greetOnly && lastIsMine && !reengage && !resumingGreeting) {
            step("② 该不该回：对方还没回（最后一句是我说的），不主动追")
            return Outcome.Silent("对方还没回（最后一句是你发的），等对方回了再生成")
        }
        if (lastIsMine && reengage) {
            step(
                if (last == null) "② 破冰模式：视口全是我方消息，结合记忆主动换话头"
                else "② 破冰模式：允许在对方沉默后主动换话头"
            )
        }
        if (lastIsMine && resumingGreeting) {
            // 和破冰同一个位置放行，但**不走破冰那条提示词**：
            // 这句是用户自己写死的固定开场白，不需要模型发挥。
            step("② 多发开场白续发：第 ${greetingPart + 1} 条（上次那条已发出、对方未回）")
        }

        // ---- 2. 该不该开口 ----
        // 破冰不是"回最后一句"，所以不做 NecessityJudge —— 那套判据里
        // "说太近""对方在敷衍"这些理由在破冰场景下全都不适用。
        // 续发同理：这句话是用户写死的，不是"要不要接话"的判断对象。
        val judgment = if (greetOnly || reengage || resumingGreeting || last == null) null else NecessityJudge.judge(
            text = last.text,
            persona = persona,
            isPrivate = true,
            selfSaidAgoSeconds = selfSaidAgoSeconds,
        )
        if (judgment != null) when (judgment.action) {
            NecessityJudge.Action.SILENT -> {
                step("② 该不该回：沉默（${judgment.reasons.joinToString("；")}）")
                return Outcome.Silent(judgment.reasons.joinToString("；"))
            }
            NecessityJudge.Action.WAIT -> {
                if (manual) {
                    // 你是手动点的 = 你决定现在就回，程序不再替你判断时机
                    step(
                        "② 该不该回：本来想等（${judgment.reasons.joinToString("；")}），" +
                            "手动点击 → 直接回"
                    )
                } else {
                    step("② 该不该回：想回但先等（${judgment.reasons.joinToString("；")}）")
                    return Outcome.Wait(
                        // 6 分钟而不是 12：交友平台上"等 34 分钟"的代价是对方已经走了。
                        // 再乘精力倍数（累了最多 3 倍）和抖动，实际落点约 4~23 分钟。
                        delayMs(baseMinutes = 6, now = now),
                        "想回但先等等：" + judgment.reasons.joinToString("；"),
                    )
                }
            }
            NecessityJudge.Action.REPLY -> step(
                "② 该不该回：该回（${"%.2f".format(judgment.score)}）" +
                    judgment.reasons.take(3).joinToString(" ")
            )
        }

        // ---- 3. 累不累 ----
        val tired = energy.isTired(now)
        val energyNow = "%.2f".format(energy.current(now))
        if (tired && respectEnergy && !greetOnly) {
            step("③ 精力：$energyNow 偏低，稍等一下")
            return Outcome.Wait(
                // 3 分钟而不是 8：精力低只该让人"慢一点"，不该让人"回不了"。
                // 8 分钟乘上精力倍数（最多 3 倍）= 24 分钟，交友平台上对方早走了。
                delayMs(baseMinutes = 3, now = now),
                "精力低（$energyNow），稍等再回",
            )
        }
        if (tired) {
            // 手动放行：说出来而不是悄悄放过，用户才知道"如果这是自动的，它本来会等"
            step("③ 精力：$energyNow 偏低，但你是手动点的，不拦")
        } else {
            step("③ 精力：$energyNow 正常")
        }

        // ---- 4. 生成（内部已过输入边界与禁忌词） ----
        // 插件里勾着、但当前平台不在作用域内：**写一行日志**。
        // 不写的话，用户看到的是"开关开了、库也填了，回复却还是模型写的"，
        // 只会得出"功能坏了"这一个结论。作用域这件事在界面上看不出来。
        if (config.feature(Feature.FIXED_REPLY) && !Feature.FIXED_REPLY.appliesTo(pkg)) {
            step("④ 固定回复库：开关开着，但当前平台不在作用域（只对 BOSS 直聘生效）→ 走模型")
        }

        val result = engine.generate(
            turns = turns,
            peer = peer,
            facts = facts,
            followup = followup,
            goodReplies = goodReplies,
            reengage = reengage,
            greetOnly = greetOnly,
            detail = detail,
            recap = recap,
            greetingPart = greetingPart,
            relationStage = relationStage,
            pkg = pkg,
        )
        val draftRes = when (result) {
            is ReplyEngine.Result.Blocked -> {
                step("④ 生成：拦下 — ${result.reason}")
                return Outcome.Silent(result.reason)
            }
            is ReplyEngine.Result.Failed -> {
                step("④ 生成：失败 — ${result.reason.take(60)}")
                return Outcome.Error(result.reason)
            }
            is ReplyEngine.Result.Draft -> {
                // 把来源一起写进判定链：库和开场白不调模型，token 是 0。
                // 不标的话，"本次 0 token" 会被当成"模型没接上"，
                // 而用户拿去对账的那句话其实根本不是模型写的。
                step("④ 生成：第 ${result.attempts} 次成稿 · 来源 ${result.source}")
                result
            }
        }

        // 生成本身不记入平台配额 —— 配额盯的是"真发出去几条"，
        // 由 SentTracker 在确认发送时调 PacerGuard.recordSent()。
        // 精力仍然在这里扣：那是"我打了多少字"的疲劳，和对外行为无关。
        energy.consume(now)

        // ---- 5. 这句话说错代价大不大 ----
        val draft = draftRes.text
        val risk = DraftRisk.classify(draft)
        return if (risk.fillable) {
            step("⑤ 风险：${risk.level} → 可填")
            Outcome.Fill(
                draft, risk,
                attempts = draftRes.attempts,
                inputTokens = draftRes.inputTokens,
                outputTokens = draftRes.outputTokens,
                estimatedInputTokens = draftRes.estimatedInputTokens,
                single = draftRes.single,
                parts = draftRes.parts,
                greetingTotal = draftRes.greetingTotal,
                greetingIndex = draftRes.greetingIndex,
            )
        } else {
            step("⑤ 风险：${risk.level}（${risk.hits.joinToString("、")}）→ 不填")
            Outcome.Hold(
                draft,
                risk,
                "涉及" + risk.hits.joinToString("、") + "，这类话不替你填，你看着改",
                inputTokens = draftRes.inputTokens,
                outputTokens = draftRes.outputTokens,
            )
        }
    }

    fun status(now: Long = System.currentTimeMillis()): String {
        val s = pacer.status(now)
        return "本小时 ${s.usedThisHour}/${s.hourlyCap} · 连续 ${s.burstCount}/${s.burstLimit} " +
            "· 精力 ${"%.2f".format(energy.current(now))}"
    }

    /**
     * 等待时长 = 基准分钟 × 精力倍数 × [0.8, 1.3] 抖动。
     *
     * 三层乘法缺一不可：基准是业务节奏，精力让疲惫时拖更久，
     * 抖动保证两次等待不会一模一样（固定值本身就是指纹）。
     */
    private fun delayMs(baseMinutes: Int, now: Long): Long {
        val minutes = baseMinutes * energy.delayMultiplier(now)
        return (minutes * 60_000L * Random.nextDouble(0.8, 1.3)).toLong()
    }
}
