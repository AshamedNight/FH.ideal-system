package com.autoreply.app.core.memory

import com.autoreply.app.core.llm.Turn

/**
 * 从对方说过的话里抽「值得长期记住」的事实。
 *
 * ## 为什么不调模型
 *
 * 抽事实每轮都要做一次。调模型意味着每轮多一次请求：慢、可能失败、
 * 还要在主链路上处理异常 —— 而这里要的东西其实很低级：
 * 年龄、城市、职业、婚育、诉求、雷区，全是可以用正则和关键词命中的。
 *
 * 真抽不到就不记（宁缺勿错）。模型自己会从最近的对话里读到细节；
 * 这里只兜住"跨会话、跨重启之后还能想起来的骨架"。
 *
 * ## 置信度
 *
 * 正则硬命中（"28岁"）给 0.9；关键词沾边（说过"美容"就当职业）给 0.7。
 * 只有 ≥ [MIN_CONFIDENCE] 的才会进提示词，其余留在库里等人看。
 *
 * ## 为什么每条都记来源（[Fact.src]）
 *
 * 抽错了要能一眼看出错在哪句（2026-11-28 真机：把我方说的"淄博"
 * 记成了对方的城市）。只显示结论的话，用户只能猜。
 */
object FactExtractor {

    /** 低于这个值不进提示词 —— 猜错的代价是模型一本正经地报错信息。 */
    const val MIN_CONFIDENCE = 0.7f

    data class Fact(
        val key: String,
        val value: String,
        val confidence: Float,
        /** 抽到它的那句原文（截断），给"会话记忆"页核对用。 */
        val src: String = "",
    )

    /**
     * 城市表。不做省市区识别，只认常见市名 —— 认错了比认不出更糟。
     * 加城市时直接往这里追加，别改逻辑。
     */
    private val CITIES = listOf(
        "淄博", "济南", "青岛", "潍坊", "烟台", "临沂", "济宁", "泰安", "威海", "日照",
        "东营", "滨州", "德州", "聊城", "菏泽", "枣庄",
        "北京", "上海", "广州", "深圳", "杭州", "南京", "苏州", "成都", "重庆", "武汉",
        "西安", "郑州", "天津", "石家庄", "长沙", "昆明", "曲靖", "合肥", "福州", "厦门",
        "南昌", "太原", "哈尔滨", "长春", "沈阳", "大连", "兰州", "贵阳", "南宁", "海口",
    )

    /** 职业词表：命中即记，不试图从句子里切出完整职位（切错比记"做美容"更糟）。 */
    private val JOBS = listOf(
        "美容", "美甲", "护士", "护工", "医生", "老师", "幼师", "销售", "客服", "会计",
        "出纳", "服务员", "工厂", "快递", "外卖", "电商", "主播", "保险", "房产", "银行",
        "餐饮", "前台", "文员", "司机", "保洁", "月嫂", "理疗", "药房", "超市", "服装",
    )

    private val AGE = Regex("""(\d{1,2})\s*岁""")

    /** "今年 28" 这种也算，但只在没有"28岁"时兜底。 */
    private val AGE_ALT = Regex("""今年\s*(\d{1,2})""")

    private val AVOID = Regex("""(讨厌|不喜欢|受不了|别叫|别问|反感)([\u4e00-\u9fa5A-Za-z]{1,6})""")

    /**
     * @param selfIdentity 人设里"我是谁"那段。用来挡一类必然发生的误抽：
     *   方向判错时（气泡在左侧就被当成对方），我方说的「我在淄博做美容」
     *   会被抽成"对方在淄博做美容"。对方的城市/职业正好和我一样的概率很低，
     *   而把这句当成我方说的概率不低 —— 所以命中人设的直接丢掉。
     */
    fun extract(turns: List<Turn>, selfIdentity: String = ""): List<Fact> {
        val mine = selfIdentity.replace("\n", " ")
        val out = LinkedHashMap<String, Fact>()

        fun put(key: String, value: String, conf: Float, src: String) {
            if (value.isBlank() || out.containsKey(key)) return
            out[key] = Fact(key, value, conf, src.take(30))
        }

        // 逐句扫，命中即定 —— 这样每条事实都能带上"从哪句来的"
        for (t in turns) {
            if (!t.fromOther) continue
            val s = t.text
            if (s.isBlank()) continue

            if (!out.containsKey("age")) {
                val age = (AGE.find(s) ?: AGE_ALT.find(s))
                    ?.groupValues?.getOrNull(1)?.toIntOrNull()
                    ?.takeIf { it in 14..60 }
                if (age != null) put("age", "$age 岁", 0.9f, s)
            }

            if (!out.containsKey("city")) {
                CITIES.firstOrNull { s.contains(it) }?.let { put("city", it, 0.8f, s) }
            }

            if (!out.containsKey("job")) {
                JOBS.firstOrNull { s.contains(it) }?.let { put("job", "做$it", 0.7f, s) }
            }

            if (!out.containsKey("marriage")) {
                when {
                    s.contains("离婚") || s.contains("离异") -> put("marriage", "离异", 0.9f, s)
                    s.contains("已婚") || s.contains("结过婚") -> put("marriage", "已婚", 0.9f, s)
                    s.contains("单身") || s.contains("没对象") -> put("marriage", "单身", 0.7f, s)
                }
            }

            if (!out.containsKey("kid")) {
                val kid = listOf("女儿", "儿子", "孩子", "娃").firstOrNull { s.contains(it) }
                if (kid != null) {
                    val kidAge = Regex("""$kid[^。！\n]{0,6}?(\d{1,2})\s*岁""")
                        .find(s)?.groupValues?.getOrNull(1)
                    put("kid", if (kidAge != null) "有$kid $kidAge 岁" else "有$kid", 0.8f, s)
                }
            }

            if (!out.containsKey("want")) {
                when {
                    s.contains("找对象") || s.contains("找老公") || s.contains("找老婆") ||
                        s.contains("结婚") -> put("want", "想找对象", 0.8f, s)
                    s.contains("无聊") || s.contains("寂寞") || s.contains("找人聊") ||
                        s.contains("陪聊") -> put("want", "想找人聊天", 0.7f, s)
                }
            }

            if (!out.containsKey("avoid")) {
                AVOID.find(s)?.let { m -> put("avoid", "不喜欢「${m.groupValues[2]}」", 0.8f, s) }
            }
        }

        // 命中人设的「城市/职业」降成低置信：多半是把我方说的话当成了对方说的。
        //
        // 为什么是"降级"而不是"丢弃"：同城交友平台上，对方真的和我同城
        // （都淄博）一点也不稀奇 —— 直接丢会误杀真事实。
        // 降到 0.5 的效果是：**不进提示词**，但会留在「会话记忆」页并标「不确定」，
        // 用户看一眼来源就知道该确认还是该删。
        val tainted = { v: String ->
            val core = v.removePrefix("做").trim()
            core.isNotEmpty() && mine.contains(core)
        }
        return out.values.map { f ->
            if ((f.key == "city" || f.key == "job") && tainted(f.value)) {
                f.copy(confidence = 0.5f)
            } else {
                f
            }
        }
    }

    /** 事实的固定顺序：稳定的顺序能让上游的前缀缓存更愿意命中。 */
    val ORDER = listOf("age", "city", "job", "marriage", "kid", "want", "avoid")

    /** 键 → 中文名。和 [ORDER] 一起维护，加一个键记得两边都加。 */
    fun labelOf(key: String): String = when (key) {
        "age" -> "年龄"
        "city" -> "城市"
        "job" -> "职业"
        "marriage" -> "婚育"
        "kid" -> "孩子"
        "want" -> "诉求"
        "avoid" -> "雷区"
        else -> key
    }

    // ------------------------------------------------------------ 跟进项

    /** 一条"她说过、还没下文"的事 + 该问的时间点。 */
    data class FollowupDraft(val text: String, val dueAt: Long)

    /** 有时间点的事件，命中就值得回访（不问"你几点睡"这种通用的）。 */
    private val EVENT_WORDS = listOf(
        "面试", "复试", "体检", "复查", "考试", "答辩", "上课", "加班", "出差",
        "请假", "搬家", "看房", "相亲", "见家长", "生日", "纪念日", "发工资",
        "交房租", "手术", "培训", "比赛", "入职", "辞职", "报班", "驾照",
    )

    /**
     * 从她的消息里抽"以后可以问一句结果"的事。
     *
     * 这是主动提问的真正素材：不是从题库里挑「你平时几点睡」，
     * 而是「她昨天说今天要面试」→ 今天问「面试怎么样」。
     *
     * 三条硬规则（都是为了不误伤）：
     * 1. **只要她的消息**（fromOther）；
     * 2. **跳过疑问句** —— 「你明天有空吗」是在问我，不是她的事；
     * 3. 句子里必须有「我」或事件词，否则"明天"这种词到处都是。
     */
    fun extractFollowups(
        turns: List<Turn>,
        now: Long = System.currentTimeMillis(),
    ): List<FollowupDraft> {
        val day = 86_400_000L
        val out = LinkedHashMap<String, FollowupDraft>()

        for (t in turns) {
            if (!t.fromOther) continue
            val s = t.text.trim()
            if (s.length < 4 || s.length > 60) continue
            // 她在问我 → 那不是她的事
            if (s.contains('？') || s.contains('?') || s.endsWith("吗") || s.endsWith("么")) continue

            val hitEvent = EVENT_WORDS.firstOrNull { s.contains(it) }
            if (!s.contains("我") && hitEvent == null) continue

            val due = when {
                s.contains("大后天") -> now + 3 * day
                s.contains("后天") -> now + 2 * day
                s.contains("明天") -> now + day
                s.contains("周末") -> nextWeekend(now)
                s.contains("下周") -> now + 7 * day
                s.contains("下个月") -> now + 30 * day
                s.contains("等会") || s.contains("一会儿") || s.contains("马上") -> now + 2 * 3_600_000L
                s.contains("今晚") || s.contains("晚上") -> tonight(now)
                // 只有事件没有时间（"我明天要面试"已被上面命中；"我在准备面试"落这里）→ 明天问
                hitEvent != null -> now + day
                else -> continue
            }
            val key = s.take(40)
            out[key] = FollowupDraft(key, due)
        }
        return out.values.toList()
    }

    // ------------------------------------------------------------ 细节池

    /** 「谁的什么东西」这种具体名词短语的前缀。只收这两类，避免把"我的意思"抽进来。 */
    private val DETAIL_PREFIX = listOf(
        "我妈", "我爸", "我弟", "我妹", "我哥", "我姐", "我爷爷", "我奶奶",
        "我朋友", "我同事", "我老板", "我室友", "我闺蜜", "我对象", "我前任",
        "我家", "我们店", "我那只", "我养的那只",
    )

    /** 抽完没信息量的短语，直接丢。 */
    private val DETAIL_BAD = setOf(
        // 只放"后面接什么都是废话"的：我家里 / 我家这边 / 我同事们…
        // **不要**放"我们店里""我们店的"——"我们店的房租"是有信息量的。
        "我家里", "我家人", "我家这边", "我家那边",
        "我朋友们", "我同事们", "我朋友说", "我同事说",
    )

    /**
     * 从她的话里抽"具体细节"，用来做几天后的回访。
     *
     * 和 [extract] 的分工：[extract] 抽的是**稳定画像**（年龄/城市/职业），
     * 这里抽的是**具体名词**——"我妈的血压"、"我家那只猫"、"我们店的房租"。
     * 这类东西的价值在于"过几天问一句"：它比整句回扣更准（回扣是引用，这个是记得）。
     *
     * 规则很保守，宁可漏：
     * - 只认上面那些前缀（"我的X"太宽，会把"我的意思"抽进来）；
     * - 前缀后最多带 4 个字（再多就成半句话了）；
     * - 丢弃 "我家里""我家这边" 这类没有信息量的。
     */
    fun extractDetails(turns: List<Turn>): List<String> {
        val out = LinkedHashSet<String>()
        for (t in turns) {
            if (!t.fromOther) continue
            val s = t.text.replace("\n", " ").trim()
            if (s.length < 4) continue
            for (p in DETAIL_PREFIX) {
                var idx = s.indexOf(p)
                while (idx >= 0) {
                    val end = minOf(s.length, idx + p.length + 4)
                    val seg = s.substring(idx, end).trimEnd('，', '。', '！', '？', '、', ' ', '~', '…')
                    // 用 startsWith 而不是 ==：抽到的是"我朋友们都"，而黑名单里是"我朋友们"。
                    // 这类短语（我家这边/我同事们/我朋友说）没有信息量，带尾巴也算它。
                    if (seg.length >= p.length + 1 && seg.length <= 12 &&
                        DETAIL_BAD.none { seg.startsWith(it) }
                    ) {
                        out.add(seg)
                    }
                    idx = s.indexOf(p, idx + 1)
                }
            }
        }
        return out.toList()
    }

    /** 下一个周六上午 10 点。已经过了今天就往后推一周。 */
    private fun nextWeekend(now: Long): Long {
        val c = java.util.Calendar.getInstance().apply {
            timeInMillis = now
            set(java.util.Calendar.HOUR_OF_DAY, 10)
            set(java.util.Calendar.MINUTE, 0)
            set(java.util.Calendar.SECOND, 0)
            set(java.util.Calendar.MILLISECOND, 0)
        }
        val toSat = (java.util.Calendar.SATURDAY - c.get(java.util.Calendar.DAY_OF_WEEK) + 7) % 7
        c.add(java.util.Calendar.DAY_OF_MONTH, if (toSat == 0) 7 else toSat)
        return c.timeInMillis
    }

    /** 今晚 8 点；已经过了就两小时后，别问"昨晚"。 */
    private fun tonight(now: Long): Long {
        val c = java.util.Calendar.getInstance().apply {
            timeInMillis = now
            set(java.util.Calendar.HOUR_OF_DAY, 20)
            set(java.util.Calendar.MINUTE, 0)
            set(java.util.Calendar.SECOND, 0)
            set(java.util.Calendar.MILLISECOND, 0)
        }
        return if (c.timeInMillis > now) c.timeInMillis else now + 2 * 3_600_000L
    }
}
