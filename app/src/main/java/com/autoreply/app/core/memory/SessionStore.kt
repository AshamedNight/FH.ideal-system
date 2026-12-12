package com.autoreply.app.core.memory

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import com.autoreply.app.core.llm.Turn

/**
 * 会话记忆库：**只存"对方是谁"，不存聊天原文**。
 *
 * ## 为什么是数据库、为什么只有两张表
 *
 * 内存里的 [com.autoreply.app.core.llm.ConversationMemory] 解决"这一段时间内别忘"，
 * 但它一杀进程就没了；而且从会话 A 切到 B、再切回 A 时，只要那一屏读出来的东西
 * 和缓存的最后一条对不上，就会整段重置 —— 用户看到的是"消息明明还在，它却像没见过"。
 *
 * 这里存的是**抽取后的事实**（年龄/城市/职业/婚育/诉求/雷区），
 * 事实不随窗口滚动消失，也不随重启丢失，而且很小 —— 进提示词只要一百多 token。
 *
 * 刻意**不存原文**：聊天内容落盘是另一个量级的隐私问题（"聊天记录"开关默认就是关的）。
 * 重启后丢掉的只是逐字对话，而"她是谁、聊到哪"还在，这才是要守的部分。
 *
 * ## 表
 *
 * - `sessions(pkg, peer, last_active, msg_count)`：一人一行，给"会话记忆"页展示用
 * - `facts(pkg, peer, k, v, confidence, updated_at)`：k 固定几个，值短
 */
object SessionStore {

    private const val DB_NAME = "session_memory.db"
    private const val DB_VER = 7

    private class Helper(ctx: Context) :
        SQLiteOpenHelper(ctx.applicationContext, DB_NAME, null, DB_VER) {
        override fun onCreate(db: SQLiteDatabase) {
            db.execSQL(
                """
                CREATE TABLE sessions(
                  pkg TEXT NOT NULL,
                  peer TEXT NOT NULL,
                  last_active INTEGER NOT NULL,
                  msg_count INTEGER NOT NULL,
                  first_seen INTEGER NOT NULL DEFAULT 0,
                  PRIMARY KEY(pkg, peer)
                )
                """.trimIndent()
            )
            db.execSQL(
                """
                CREATE TABLE facts(
                  pkg TEXT NOT NULL,
                  peer TEXT NOT NULL,
                  k TEXT NOT NULL,
                  v TEXT NOT NULL,
                  confidence REAL NOT NULL,
                  updated_at INTEGER NOT NULL,
                  src TEXT NOT NULL DEFAULT '',
                  last_seen_at INTEGER NOT NULL DEFAULT 0,
                  used_count INTEGER NOT NULL DEFAULT 0,
                  PRIMARY KEY(pkg, peer, k)
                )
                """.trimIndent()
            )
            // 跟进项：她说过的"还没结果的事"（明天面试、周末体检…）。
            // 主动提问从这里取，而不是从题库里随机抽一句 —— 这是"像在跟她聊"的关键。
            db.execSQL(
                """
                CREATE TABLE followups(
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  pkg TEXT NOT NULL,
                  peer TEXT NOT NULL,
                  text TEXT NOT NULL,
                  due_at INTEGER NOT NULL,
                  asked_at INTEGER NOT NULL DEFAULT 0,
                  created_at INTEGER NOT NULL
                )
                """.trimIndent()
            )
            db.execSQL(
                """
                CREATE TABLE reply_stats(
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  pkg TEXT NOT NULL,
                  peer TEXT NOT NULL,
                  sent_text TEXT NOT NULL,
                  source TEXT NOT NULL,
                  had_question INTEGER NOT NULL,
                  char_len INTEGER NOT NULL,
                  sent_at INTEGER NOT NULL,
                  replied_at INTEGER NOT NULL DEFAULT 0,
                  reply_len INTEGER NOT NULL DEFAULT 0
                )
                """.trimIndent()
            )
            db.execSQL(
                """
                CREATE TABLE good_replies(
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  pkg TEXT NOT NULL,
                  peer TEXT NOT NULL,
                  text TEXT NOT NULL,
                  created_at INTEGER NOT NULL
                )
                """.trimIndent()
            )
            // 细节池：她说过的"具体名词"（我妈的血压 / 我家那只猫）。
            // 用途是**过几天回访** —— 比整句回扣更准，是"记得"而不是"引用"。
            db.execSQL(
                """
                CREATE TABLE details(
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  pkg TEXT NOT NULL,
                  peer TEXT NOT NULL,
                  text TEXT NOT NULL,
                  created_at INTEGER NOT NULL,
                  used_at INTEGER NOT NULL DEFAULT 0
                )
                """.trimIndent()
            )
        }

        override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
            // v1 → v2：加 src（抽到这条事实的那句原文），用来核对"抽错了没有"。
            // 只 ALTER，不重建 —— 重建等于把用户已有的记忆清空。
            if (oldVersion < 2) {
                runCatching {
                    db.execSQL("ALTER TABLE facts ADD COLUMN src TEXT NOT NULL DEFAULT ''")
                }
            }
            // v2 → v3：事实加"最后一次被提到的时刻"（用来做衰减），并建跟进表。
            if (oldVersion < 3) {
                runCatching {
                    db.execSQL("ALTER TABLE facts ADD COLUMN last_seen_at INTEGER NOT NULL DEFAULT 0")
                }
            }
            // v6 → v7：会话加"第一次见到这个人"的时刻。
            // 只用于一句话："你们不是第一次聊，上次是三天前"。
            // 老库升级出来的行 first_seen=0，下一次 observe 会补成当时的时间 ——
            // 也就是说升级前的老关系，第一次记录从升级那天算起。宁可少说，不能说错。
            if (oldVersion < 7) {
                runCatching {
                    db.execSQL("ALTER TABLE sessions ADD COLUMN first_seen INTEGER NOT NULL DEFAULT 0")
                }
            }
            // v5 → v6：事实被"带进提示词多少次"（记忆页用来看哪些记忆是活的）
            if (oldVersion < 6) {
                runCatching {
                    db.execSQL("ALTER TABLE facts ADD COLUMN used_count INTEGER NOT NULL DEFAULT 0")
                }
            }
            // v4 → v5：细节池（她说过的具体名词，用来做几天后的回访）
            if (oldVersion < 5) {
                runCatching {
                    db.execSQL(
                        """
                        CREATE TABLE IF NOT EXISTS details(
                          id INTEGER PRIMARY KEY AUTOINCREMENT,
                          pkg TEXT NOT NULL, peer TEXT NOT NULL,
                          text TEXT NOT NULL, created_at INTEGER NOT NULL,
                          used_at INTEGER NOT NULL DEFAULT 0
                        )
                        """.trimIndent()
                    )
                }
            }
            // v3 → v4：回复效果统计 + 正样例池
            if (oldVersion < 4) {
                runCatching {
                    db.execSQL(
                        """
                        CREATE TABLE IF NOT EXISTS reply_stats(
                          id INTEGER PRIMARY KEY AUTOINCREMENT,
                          pkg TEXT NOT NULL, peer TEXT NOT NULL,
                          sent_text TEXT NOT NULL, source TEXT NOT NULL,
                          had_question INTEGER NOT NULL, char_len INTEGER NOT NULL,
                          sent_at INTEGER NOT NULL,
                          replied_at INTEGER NOT NULL DEFAULT 0,
                          reply_len INTEGER NOT NULL DEFAULT 0
                        )
                        """.trimIndent()
                    )
                }
                runCatching {
                    db.execSQL(
                        """
                        CREATE TABLE IF NOT EXISTS good_replies(
                          id INTEGER PRIMARY KEY AUTOINCREMENT,
                          pkg TEXT NOT NULL, peer TEXT NOT NULL,
                          text TEXT NOT NULL, created_at INTEGER NOT NULL
                        )
                        """.trimIndent()
                    )
                }
            }
            if (oldVersion < 3) {
                runCatching {
                    db.execSQL(
                        """
                        CREATE TABLE IF NOT EXISTS followups(
                          id INTEGER PRIMARY KEY AUTOINCREMENT,
                          pkg TEXT NOT NULL,
                          peer TEXT NOT NULL,
                          text TEXT NOT NULL,
                          due_at INTEGER NOT NULL,
                          asked_at INTEGER NOT NULL DEFAULT 0,
                          created_at INTEGER NOT NULL
                        )
                        """.trimIndent()
                    )
                }
            }
        }
    }

    @Volatile
    private var helper: Helper? = null

    private fun open(ctx: Context): SQLiteDatabase? = runCatching {
        (helper ?: Helper(ctx).also { helper = it }).writableDatabase
    }.getOrNull()

    /**
     * 读：事实按"新鲜度"排序，取前几条直接进提示词。
     *
     * ## 为什么不再固定顺序全给
     *
     * 原来 7 个键固定全上，问题有两个：
     * 1. 旧信息压过新信息 —— 三个月前记的"想找人聊天"和昨天说的"最近在准备考试"
     *    一样权重，模型就会聊回老话题；
     * 2. 没有"记得太久了该淡出"的概念 —— 人不会一直记着三个月前的一句闲聊。
     *
     * 现在按 `confidence × 半衰期衰减` 排序取 top-N：
     * - **稳定事实**（年龄/城市/职业/婚育/孩子）半衰期 60 天 —— 这些本来就不会变；
     * - **易变信息**（诉求/雷区）半衰期 7 天 —— 换工作、心情变了都该跟着变；
     * - 被重新提到一次，`last_seen_at` 刷新，分数回满（跟人一样）。
     */
    fun digest(
        ctx: Context,
        pkg: String,
        peer: String,
        now: Long = System.currentTimeMillis(),
        limit: Int = 10,
    ): List<String> {
        if (pkg.isBlank() || peer.isBlank()) return emptyList()
        val db = open(ctx) ?: return emptyList()
        val rows = runCatching {
            db.query(
                "facts",
                arrayOf("k", "v", "confidence", "last_seen_at"),
                "pkg=? AND peer=? AND confidence>=?",
                arrayOf(pkg, peer, FactExtractor.MIN_CONFIDENCE.toString()),
                null, null, null,
            ).use { c ->
                buildList {
                    while (c.moveToNext()) {
                        add(Triple(c.getString(0), c.getString(1), c.getLong(3)) to c.getFloat(2))
                    }
                }
            }
        }.getOrNull().orEmpty()

        return rows
            .map { (kv, conf) ->
                val seen = if (kv.third > 0L) kv.third else now
                val days = ((now - seen).coerceAtLeast(0L)) / 86_400_000.0
                // 半衰期：稳定事实 60 天，易变信息 7 天（见上面的注释）
                val halfLife = if (kv.first in STABLE_KEYS) 60.0 else 7.0
                val score = conf * Math.exp(-0.693 * days / halfLife)
                Triple(kv.second, score, kv.first)
            }
            .filter { it.second >= 0.30 }
            .sortedByDescending { it.second }
            .take(limit)
            .also { picked ->
                // 记一次"被用"：过几天在记忆页能看出哪些事实是真的在参与生成
                runCatching {
                    // 自增用 execSQL：SQLiteDatabase.update 不支持表达式
                    picked.forEach { row ->
                        db.execSQL(
                            "UPDATE facts SET used_count = used_count + 1 WHERE pkg=? AND peer=? AND k=?",
                            arrayOf(pkg, peer, row.third),
                        )
                    }
                }
            }
            .map { it.first }
    }

    /** 这些事实基本不会变，衰减很慢；其余按"信息会过期"处理。 */
    private val STABLE_KEYS = setOf("age", "city", "job", "marriage", "kid")

    /**
     * 写：抽事实 + 记一次会话活跃。
     *
     * 在后台线程调用（[com.autoreply.app.platform.ReplyRunner] 本来就在后台）。
     * 任何异常都吞掉 —— 记忆是增强项，不能因为它让生成失败。
     */
    fun observe(
        ctx: Context,
        pkg: String,
        peer: String,
        turns: List<Turn>,
        now: Long = System.currentTimeMillis(),
        /** 人设里"我是谁"，用来挡"把我方说的话当成对方说的"这类误抽。 */
        selfIdentity: String = "",
    ) {
        if (pkg.isBlank() || peer.isBlank() || turns.isEmpty()) return
        val facts = FactExtractor.extract(turns, selfIdentity)
        val db = open(ctx) ?: return
        runCatching {
            db.beginTransaction()
            try {
                // first_seen 与 msg_count 必须**先读再写**：CONFLICT_REPLACE 是"删了重插"，
                // 不带上 first_seen 会重置首次时间；不取 maxOf(prevMsgCount, turns.size) 则重启后
                // 屏幕只剩几条时会把累计聊天深度倒退回新号，关系阶段判断也会跟着倒退。
                val prev = runCatching {
                    db.query(
                        "sessions", arrayOf("first_seen", "msg_count"), "pkg=? AND peer=?",
                        arrayOf(pkg, peer), null, null, null,
                    ).use { c -> if (c.moveToFirst()) c.getLong(0) to c.getInt(1) else 0L to 0 }
                }.getOrDefault(0L to 0)
                val firstSeen = if (prev.first > 0L) prev.first else now
                val mergedCount = maxOf(prev.second, turns.size)
                db.insertWithOnConflict(
                    "sessions", null,
                    ContentValues().apply {
                        put("pkg", pkg)
                        put("peer", peer)
                        put("last_active", now)
                        put("msg_count", mergedCount)
                        put("first_seen", firstSeen)
                    },
                    SQLiteDatabase.CONFLICT_REPLACE,
                )
                // 人确认过的那几条（置信度 1.0）不能被自动抽取覆盖 ——
                // 用户把"她 28"改成"她 30"，下次抽取到 28 不该翻回去。
                // 想让它重新自动维护：在「会话记忆」页把那条删掉即可。
                val human = runCatching {
                    db.query(
                        "facts", arrayOf("k"),
                        // 0.99 写成 SQL 字面量：confidence 是 REAL 列，
                        // 用绑定参数传字符串 '0.99' 要靠类型亲和性转换，不同 ROM 的 SQLite 表现可能不一致。
                        "pkg=? AND peer=? AND confidence >= 0.99",
                        arrayOf(pkg, peer), null, null, null,
                    ).use { c ->
                        buildSet { while (c.moveToNext()) add(c.getString(0)) }
                    }
                }.getOrDefault(emptySet())
                facts.forEach { f ->
                    if (f.key in human) return@forEach
                    db.insertWithOnConflict(
                        "facts", null,
                        ContentValues().apply {
                            put("pkg", pkg)
                            put("peer", peer)
                            put("k", f.key)
                            put("v", f.value)
                            put("confidence", f.confidence)
                            put("updated_at", now)
                            put("src", f.src)
                            // 被重新提到一次，新鲜度回满（衰减看的就是这个字段）
                            put("last_seen_at", now)
                        },
                        SQLiteDatabase.CONFLICT_REPLACE,
                    )
                }

                // ---- 跟进项：她说过的"还没结果的事" ----
                //
                // 主动提问的正确素材不是题库，是"她明天要面试"这种**有下文**的事。
                // 只在第一次出现时记；同一件事不重复插，否则每天都问一遍。
                val pendingTexts = runCatching {
                    db.query(
                        "followups", arrayOf("text"),
                        "pkg=? AND peer=? AND asked_at=0", arrayOf(pkg, peer), null, null, null,
                    ).use { c -> buildSet { while (c.moveToNext()) add(c.getString(0)) } }
                }.getOrDefault(emptySet())
                FactExtractor.extractFollowups(turns, now).forEach { fu ->
                    if (fu.text in pendingTexts) return@forEach
                    runCatching {
                        db.insert("followups", null, ContentValues().apply {
                            put("pkg", pkg)
                            put("peer", peer)
                            put("text", fu.text)
                            put("due_at", fu.dueAt)
                            put("asked_at", 0L)
                            put("created_at", now)
                        })
                    }
                }
                // ---- 细节池：她说过的具体名词 ----
                FactExtractor.extractDetails(turns).forEach { d ->
                    if (d.length < 3) return@forEach
                    runCatching {
                        db.insertWithOnConflict(
                            "details", null,
                            ContentValues().apply {
                                put("pkg", pkg); put("peer", peer)
                                put("text", d); put("created_at", now); put("used_at", 0L)
                            },
                            SQLiteDatabase.CONFLICT_IGNORE,
                        )
                    }
                }
                // 30 天没机会问的删掉（真人的"我妈的血压"也不会记一辈子）
                runCatching {
                    db.delete(
                        "details",
                        "pkg=? AND peer=? AND created_at < ?",
                        arrayOf(pkg, peer, (now - 30L * 86_400_000L).toString()),
                    )
                }

                // 清理：问过 3 天以上的、或建了 30 天还没机会问的，删掉。表不能无限长。
                //
                // 注意 selectionArgs 是 `Array<String>`：时间戳必须 toString()。
                // 直接塞 Long 编译不过（CI 报 "inferred type is Long but String! was expected"），
                // 本机不编译，只能靠 CI 抓到 —— 所以 precheck 第 14 步专门查这个。
                runCatching {
                    db.delete(
                        "followups",
                        "pkg=? AND peer=? AND (created_at < ? OR (asked_at > 0 AND asked_at < ?))",
                        arrayOf(
                            pkg, peer,
                            (now - 30L * 86_400_000L).toString(),
                            (now - 3L * 86_400_000L).toString(),
                        ),
                    )
                }
                db.setTransactionSuccessful()
            } finally {
                db.endTransaction()
            }
        }
    }

    /** 会话列表里一行。 */
    data class Session(
        val pkg: String,
        val peer: String,
        val lastActive: Long,
        val msgCount: Int,
    )

    /** 事实一行（含低置信，供「会话记忆」页核对）。 */
    data class FactRow(
        val k: String,
        val v: String,
        val confidence: Float,
        /** 抽到这条事实的那句原文；人工改过的写"人工修改"。 */
        val src: String = "",
        /** 被带进提示词多少次 —— 用来区分"活记忆"和"从没用过的死条目"。 */
        val usedCount: Int = 0,
    )

    /** 全部会话，按最近活跃倒序。 */
    fun sessions(ctx: Context): List<Session> {
        val db = open(ctx) ?: return emptyList()
        return runCatching {
            db.query(
                "sessions", arrayOf("pkg", "peer", "last_active", "msg_count"),
                null, null, null, null, "last_active DESC",
            ).use { c ->
                buildList {
                    while (c.moveToNext()) {
                        add(Session(c.getString(0), c.getString(1), c.getLong(2), c.getInt(3)))
                    }
                }
            }
        }.getOrNull().orEmpty()
    }

    /**
     * "你们不是第一次聊"那一句。数据不够就返回空串 —— 空串表示不提。
     *
     * ## 只给时间，不给内容
     *
     * 内容（她说过什么）已经在 facts / followups 里，这里再说一遍就是啰嗦。
     * 真人回忆关系时最先冒出来的也恰恰是时间感："咱俩上次聊是好几号吧"。
     *
     * ## 什么时候不给
     *
     * - 第一次聊、或者上次就是今天：说"好久不见"是纯瞎编；
     * - 认不出昵称（peer 空）：可能串到别人身上，宁可什么都不说；
     * - 跨平台：pkg + peer 才是主键，同一个昵称在别的平台是另一个人。
     *
     * 老库升级上来的行 first_seen 是 0，这时按"今天第一次记录"处理 ——
     * 少说一句没关系，说错一句对方立刻能感觉到不对。
     */
    fun recapLine(
        ctx: Context,
        pkg: String,
        peer: String,
        now: Long = System.currentTimeMillis(),
    ): String {
        if (pkg.isBlank() || peer.isBlank()) return ""
        val db = open(ctx) ?: return ""
        val row = runCatching {
            db.query(
                "sessions", arrayOf("first_seen", "last_active"), "pkg=? AND peer=?",
                arrayOf(pkg, peer), null, null, null,
            ).use { c -> if (c.moveToFirst()) c.getLong(0) to c.getLong(1) else null }
        }.getOrNull() ?: return ""
        val first = if (row.first > 0L) row.first else row.second
        if (first <= 0L || row.second <= 0L) return ""
        val daysFirst = ((now - first).coerceAtLeast(0L) / DAY_MS).toInt()
        val daysLast = ((now - row.second).coerceAtLeast(0L) / DAY_MS).toInt()
        // 今天刚认识、或者今天刚聊过 —— 没有可说的"关系"
        if (daysFirst < 2 || daysLast < 2) return ""
        return "第一次聊是${agoText(daysFirst)}，上次聊是${agoText(daysLast)}。"
    }

    /** 天数换成人话。精确到天没有意义，模型要的是"多久"这个量级。 */
    private fun agoText(days: Int): String = when {
        days >= 60 -> "${days / 30} 个月前"
        days >= 21 -> "半个多月前"
        days >= 14 -> "两周前"
        else -> "$days 天前"
    }

    /**
     * 轻量关系阶段判定（初识 / 渐熟 / 熟人）。
     *
     * 只看两个客观数字（累计消息条数 + 认识天数），不搞主观好感度打分：
     * - 读不到昵称（peer 空）返回空串，绝不瞎猜；
     * - 初识（≤8 条且认识不足 2 天）→ "newbie"（压住刚认识就自来熟喊哥们）；
     * - 熟人（≥26 条或认识满 3 天）→ "close"（放开接梗吐槽、分享日常）；
     * - 其余 → "familiar"（比初识放松，自然聊但不越界）。
     */
    fun relationStage(
        ctx: Context,
        pkg: String,
        peer: String,
        currentTurns: Int = 0,
        now: Long = System.currentTimeMillis(),
    ): String {
        if (pkg.isBlank() || peer.isBlank()) return ""
        val db = open(ctx) ?: return classifyStage(currentTurns, 0)
        val row = runCatching {
            db.query(
                "sessions", arrayOf("first_seen", "last_active", "msg_count"), "pkg=? AND peer=?",
                arrayOf(pkg, peer), null, null, null,
            ).use { c ->
                if (c.moveToFirst()) Triple(c.getLong(0), c.getLong(1), c.getInt(2)) else null
            }
        }.getOrNull()
        val msgCount = maxOf(row?.third ?: 0, currentTurns)
        val first = when {
            row == null -> 0L
            row.first > 0L -> row.first
            else -> row.second
        }
        val firstDays = if (first > 0L) ((now - first).coerceAtLeast(0L) / DAY_MS).toInt() else 0
        return classifyStage(msgCount, firstDays)
    }

    /** 纯规则分档（脱离 SQLite，方便离线校验脚本直接对齐）。 */
    fun classifyStage(msgCount: Int, firstSeenDays: Int): String = when {
        msgCount <= 0 && firstSeenDays <= 0 -> "newbie"
        msgCount >= STAGE_CLOSE_TURNS || firstSeenDays >= STAGE_CLOSE_DAYS -> "close"
        msgCount <= STAGE_NEWBIE_MAX_TURNS && firstSeenDays < STAGE_FAMILIAR_DAYS -> "newbie"
        else -> "familiar"
    }

    private const val STAGE_NEWBIE_MAX_TURNS = 8
    private const val STAGE_FAMILIAR_DAYS = 2
    private const val STAGE_CLOSE_TURNS = 26
    private const val STAGE_CLOSE_DAYS = 3
    private const val DAY_MS = 86_400_000L

    /**
     * 同一条细节两次提起之间的最短间隔。
     *
     * 一天。见 [takeDetail] 的注释 —— 这个数决定了"记得"和"唠叨"的分界：
     * 隔天问「阿姨血压怎么样了」是关心，隔十分钟问是机器人。
     */
    private const val DETAIL_COOLDOWN_MS = DAY_MS

    /**
     * 某个人的**全部**事实（不过滤置信度）。
     *
     * 界面和提示词的要求不一样：提示词只该看高置信的，
     * 而人核对时要能看到"它到底记了什么"，包括那些不确定的。
     */
    fun facts(ctx: Context, pkg: String, peer: String): List<FactRow> {
        val db = open(ctx) ?: return emptyList()
        val rows = runCatching {
            db.query(
                "facts", arrayOf("k", "v", "confidence", "src", "used_count"),
                "pkg=? AND peer=?", arrayOf(pkg, peer), null, null, null,
            ).use { c ->
                buildList {
                    while (c.moveToNext()) {
                        add(
                            FactRow(
                                c.getString(0), c.getString(1), c.getFloat(2),
                                c.getString(3).orEmpty(), c.getInt(4),
                            )
                        )
                    }
                }
            }
        }.getOrNull().orEmpty()
        return FactExtractor.ORDER.mapNotNull { k -> rows.firstOrNull { it.k == k } }
    }

    /** 人工改一条：置信度直接给 1.0 —— 人确认过的就是准的。 */
    fun putFact(
        ctx: Context,
        pkg: String,
        peer: String,
        key: String,
        value: String,
        now: Long = System.currentTimeMillis(),
    ) {
        val v = value.trim()
        if (v.isEmpty()) {
            deleteFact(ctx, pkg, peer, key)
            return
        }
        val db = open(ctx) ?: return
        runCatching {
            db.insertWithOnConflict(
                "facts", null,
                ContentValues().apply {
                    put("pkg", pkg)
                    put("peer", peer)
                    put("k", key)
                    put("v", v)
                    put("confidence", 1.0f)
                    put("updated_at", now)
                    put("src", "人工修改")
                },
                SQLiteDatabase.CONFLICT_REPLACE,
            )
        }
    }

    fun deleteFact(ctx: Context, pkg: String, peer: String, key: String) {
        val db = open(ctx) ?: return
        runCatching { db.delete("facts", "pkg=? AND peer=? AND k=?", arrayOf(pkg, peer, key)) }
    }

    /** 一条待跟进的"她说过还没下文的事"。 */
    data class Followup(val id: Long, val text: String, val dueAt: Long)

    /**
     * 取一条该问的跟进项（没有就 null）。
     *
     * 判据：没问过、且已经接近/过了时间点。留 6 小时提前量 ——
     * "明天面试"这种事，今晚问"准备得怎么样"比明天下午问更自然。
     */
    fun dueFollowup(
        ctx: Context,
        pkg: String,
        peer: String,
        now: Long = System.currentTimeMillis(),
    ): Followup? {
        if (pkg.isBlank() || peer.isBlank()) return null
        val db = open(ctx) ?: return null
        return runCatching {
            db.query(
                "followups", arrayOf("id", "text", "due_at"),
                "pkg=? AND peer=? AND asked_at=0 AND due_at<=?",
                arrayOf(pkg, peer, (now + 6 * 3_600_000L).toString()),
                null, null, "due_at ASC",
            ).use { c ->
                if (c.moveToFirst()) Followup(c.getLong(0), c.getString(1), c.getLong(2)) else null
            }
        }.getOrNull()
    }

    /** 问过了 → 标记，之后不再拿它当提问素材。 */
    fun markFollowupAsked(ctx: Context, id: Long, now: Long = System.currentTimeMillis()) {
        val db = open(ctx) ?: return
        runCatching {
            db.update("followups", ContentValues().apply { put("asked_at", now) }, "id=?", arrayOf(id.toString()))
        }
    }

    // ------------------------------------------------------------ 回复效果

    /**
     * 我刚发出一条 → 记一笔（`replied_at = 0` 表示还等着对方回）。
     *
     * 这是唯一需要的"闭环数据"：发出去什么、有没有被回、回多长。
     * 两个用途：① 统计开场白/提问的回复率；② 高回复率的话进 [goodReplies] 当样例。
     */
    fun rememberSent(
        ctx: Context,
        pkg: String,
        peer: String,
        text: String,
        source: String,
        now: Long = System.currentTimeMillis(),
    ) {
        val t = text.trim()
        if (pkg.isBlank() || peer.isBlank() || t.isEmpty()) return
        val db = open(ctx) ?: return
        runCatching {
            db.insert("reply_stats", null, ContentValues().apply {
                put("pkg", pkg)
                put("peer", peer)
                put("sent_text", t.take(120))
                put("source", source)
                put("had_question", if (t.contains('？') || t.contains('?')) 1 else 0)
                put("char_len", t.length)
                put("sent_at", now)
                put("replied_at", 0L)
                put("reply_len", 0)
            })
            // 只留最近 500 条，表不能无限长
            db.delete("reply_stats", "id IN (SELECT id FROM reply_stats ORDER BY id DESC LIMIT -1 OFFSET 500)", null)
        }
    }

    /**
     * 对方回了 → 给最近一条还没回填的记录补上时间与长度。
     *
     * 只补一条（`replied_at = 0` 里最新的那条）：对方一句回复对应我上一句，
     * 把它撒给所有历史记录会让回复率虚高。
     */
    fun markReplied(
        ctx: Context,
        pkg: String,
        peer: String,
        replyLen: Int,
        now: Long = System.currentTimeMillis(),
    ) {
        if (pkg.isBlank() || peer.isBlank()) return
        val db = open(ctx) ?: return
        runCatching {
            val row = db.query(
                "reply_stats", arrayOf("id", "sent_text"),
                "pkg=? AND peer=? AND replied_at=0",
                arrayOf(pkg, peer), null, null, "id DESC",
            ).use { c -> if (c.moveToFirst()) c.getLong(0) to c.getString(1) else null } ?: return@runCatching
            db.update(
                "reply_stats",
                ContentValues().apply { put("replied_at", now); put("reply_len", replyLen) },
                "id=?", arrayOf(row.first.toString()),
            )
            // 回复够长（≥6 字）说明这句被接住了 → 收进正样例池
            if (replyLen >= 6 && row.second.length >= 6) {
                rememberGoodReply(ctx, pkg, peer, row.second, now)
            }
        }
    }

    /** 回复率统计（给设置页/记忆页看）。 */
    fun statsOf(ctx: Context, pkg: String, peer: String): Pair<Int, Int> {
        val db = open(ctx) ?: return 0 to 0
        return runCatching {
            db.query(
                "reply_stats", arrayOf("COUNT(*)", "SUM(CASE WHEN replied_at>0 THEN 1 ELSE 0 END)"),
                "pkg=? AND peer=?", arrayOf(pkg, peer), null, null, null,
            ).use { c -> if (c.moveToFirst()) c.getInt(0) to c.getInt(1) else 0 to 0 }
        }.getOrDefault(0 to 0)
    }

    // ------------------------------------------------------------ 统计聚合

    data class OverallStats(val sent: Int, val replied: Int, val avgReplyLen: Int)

    data class PhraseStat(val text: String, val sent: Int, val replied: Int) {
        val rate: Int get() = if (sent == 0) 0 else replied * 100 / sent
    }

    /**
     * 整体回复率（最近 500 条）。
     *
     * 为什么不是全表：三个月前的开场白和现在的不是一回事，
     * 全表统计会让"改过的句子"永远背着旧账。
     */
    fun overallStats(ctx: Context): OverallStats {
        val db = open(ctx) ?: return OverallStats(0, 0, 0)
        return runCatching {
            db.rawQuery(
                """
                SELECT COUNT(*),
                       SUM(CASE WHEN replied_at>0 THEN 1 ELSE 0 END),
                       SUM(CASE WHEN replied_at>0 THEN reply_len ELSE 0 END)
                FROM (SELECT replied_at, reply_len FROM reply_stats ORDER BY id DESC LIMIT 500)
                """.trimIndent(),
                null,
            ).use { c ->
                if (!c.moveToFirst()) return@use OverallStats(0, 0, 0)
                val sent = c.getInt(0)
                val replied = c.getInt(1)
                val lenSum = c.getInt(2)
                OverallStats(sent, replied, if (replied > 0) lenSum / replied else 0)
            }
        }.getOrDefault(OverallStats(0, 0, 0))
    }

    /** 某个时间区间内：发出几条、被回几条。 */
    fun sentRange(ctx: Context, fromMs: Long, toMs: Long): Pair<Int, Int> {
        val db = open(ctx) ?: return 0 to 0
        return runCatching {
            db.rawQuery(
                """
                SELECT COUNT(*), SUM(CASE WHEN replied_at>0 THEN 1 ELSE 0 END)
                FROM reply_stats WHERE sent_at>=? AND sent_at<?
                """.trimIndent(),
                arrayOf(fromMs.toString(), toMs.toString()),
            ).use { c ->
                if (c.moveToFirst()) c.getInt(0) to c.getInt(1) else 0 to 0
            }
        }.getOrDefault(0 to 0)
    }

    /** 按平台聚合（发出 / 被回），用于"哪个平台回复率高"。 */
    fun statsByPkg(ctx: Context): List<Triple<String, Int, Int>> {
        val db = open(ctx) ?: return emptyList()
        return runCatching {
            db.rawQuery(
                """
                SELECT pkg, COUNT(*), SUM(CASE WHEN replied_at>0 THEN 1 ELSE 0 END)
                FROM reply_stats GROUP BY pkg ORDER BY COUNT(*) DESC
                """.trimIndent(),
                null,
            ).use { c ->
                buildList {
                    while (c.moveToNext()) add(Triple(c.getString(0), c.getInt(1), c.getInt(2)))
                }
            }
        }.getOrDefault(emptyList())
    }

    /**
     * 按句子聚合：哪些话更容易被回、哪些发了没动静。
     *
     * 只统计发过 [minSent] 次以上的句子 —— 发一次就 100% 或 0% 的样本
     * 全是噪音，列出来只会误导人。
     */
    fun phraseStats(
        ctx: Context,
        minSent: Int = 2,
        limit: Int = 5,
    ): Pair<List<PhraseStat>, List<PhraseStat>> {
        val db = open(ctx) ?: return emptyList<PhraseStat>() to emptyList()
        val rows = runCatching {
            db.rawQuery(
                """
                SELECT sent_text, COUNT(*) AS c,
                       SUM(CASE WHEN replied_at>0 THEN 1 ELSE 0 END) AS r
                FROM reply_stats
                GROUP BY sent_text
                HAVING c >= ?
                ORDER BY c DESC
                LIMIT 80
                """.trimIndent(),
                arrayOf(minSent.toString()),
            ).use { c ->
                buildList {
                    while (c.moveToNext()) {
                        val text = c.getString(0) ?: continue
                        if (text.length < 4) continue
                        add(PhraseStat(text, c.getInt(1), c.getInt(2)))
                    }
                }
            }
        }.getOrDefault(emptyList())

        if (rows.isEmpty()) return emptyList<PhraseStat>() to emptyList()
        val best = rows.filter { it.rate >= 40 }
            .sortedWith(compareByDescending<PhraseStat> { it.rate }.thenByDescending { it.sent })
            .take(limit)
        val bestTexts = best.map { it.text }.toSet()
        val worst = rows.filter { it.rate < 50 && it.text !in bestTexts }
            .sortedWith(compareBy<PhraseStat> { it.rate }.thenByDescending { it.sent })
            .take(limit)
        return best to worst
    }

    // ------------------------------------------------------------ 正样例池

    /**
     * 记一句"被对方接住了"的我方原话。
     *
     * 和 [com.autoreply.app.core.memory.FactExtractor] 里的事实不同：
     * 这里存的是**我自己说过的、有效的句子**，用来让模型模仿"我"的语感，
     * 而不是记住"对方是谁"。
     */
    fun rememberGoodReply(
        ctx: Context,
        pkg: String,
        peer: String,
        text: String,
        now: Long = System.currentTimeMillis(),
    ) {
        val t = text.trim()
        if (pkg.isBlank() || peer.isBlank() || t.length < 6 || t.length > 80) return
        val db = open(ctx) ?: return
        runCatching {
            // 同一句不重复存
            val exists = db.query(
                "good_replies", arrayOf("id"), "pkg=? AND peer=? AND text=?",
                arrayOf(pkg, peer, t), null, null, null,
            ).use { it.moveToFirst() }
            if (exists) return@runCatching
            db.insert("good_replies", null, ContentValues().apply {
                put("pkg", pkg); put("peer", peer); put("text", t); put("created_at", now)
            })
            db.delete("good_replies", "id IN (SELECT id FROM good_replies ORDER BY id DESC LIMIT -1 OFFSET 200)", null)
        }
    }

    /**
     * 取几条我自己的原话，给本轮做语感参考。
     *
     * 只给 3 条：多了会把模型带成"复读机"，而且 user 段每多 100 字都是钱。
     * 优先最近 30 天的（语气会变，三个月前的自己不像现在的自己）。
     */
    /**
     * 取几条我自己的原话。**故意跨 peer 查**：学的是"我怎么说话"，
     * 不是"跟这个人怎么说话" —— 换个新聊天对象时更需要它（冷启动时最有用）。
     * 反过来按 peer 查的话，跟同一个人聊久了反而会复读刚说过的话。
     */
    fun goodReplies(ctx: Context, pkg: String, limit: Int = 3): List<String> {
        val db = open(ctx) ?: return emptyList()
        return runCatching {
            val cutoff = System.currentTimeMillis() - 30L * 86_400_000L
            db.query(
                "good_replies", arrayOf("text"),
                "pkg=? AND created_at>?",
                arrayOf(pkg, cutoff.toString()), null, null, "id DESC",
            ).use { c ->
                buildList { while (c.moveToNext() && size < limit) add(c.getString(0)) }
            }
        }.getOrDefault(emptyList())
    }

    /**
     * 「昨天聊过、今天还没说话」的人 —— 早安的对象。
     *
     * 判据两条：
     * 1. 会话最后活跃时间落在昨天（[fromMs], [toMs]) 这个区间；
     * 2. 今天还没有我方发出的记录（`reply_stats.sent_at >= 今天 0 点`）。
     *
     * 第 2 条不能省：昨天聊过、今早你已经手动发了一句的人，
     * 再推一次"早上好"是最像机器人的行为。
     */
    fun morningPeers(
        ctx: Context,
        fromMs: Long,
        toMs: Long,
        todayStartMs: Long,
    ): List<Session> {
        if (toMs <= fromMs) return emptyList()
        val db = open(ctx) ?: return emptyList()
        return runCatching {
            val candidates = db.query(
                "sessions", arrayOf("pkg", "peer", "last_active", "msg_count"),
                "last_active>=? AND last_active<?",
                arrayOf(fromMs.toString(), toMs.toString()),
                null, null, "last_active DESC",
            ).use { c ->
                buildList {
                    while (c.moveToNext()) {
                        val peer = c.getString(1) ?: continue
                        if (peer.isBlank()) continue
                        add(Session(c.getString(0), peer, c.getLong(2), c.getInt(3)))
                    }
                }
            }
            candidates.filter { s ->
                val sentToday = db.query(
                    "reply_stats", arrayOf("id"),
                    "pkg=? AND peer=? AND sent_at>=?",
                    arrayOf(s.pkg, s.peer, todayStartMs.toString()), null, null, null,
                ).use { it.moveToFirst() }
                !sentToday
            }
        }.getOrDefault(emptyList())
    }

    /** 一条"记得的细节"（她说过的具体名词）。 */
    data class Detail(val id: Long, val text: String)

    /**
     * 取一条可以拿去回访的细节。
     *
     * 挑的是**当天之前说的**（`created_at <= now - 6 小时`）：她五分钟前刚说的事，
     * 现在再问"怎么样了"就是复读，不是记得。
     *
     * ## 冷却 24 小时，而不是"用过就永久作废"
     *
     * 原先的判据是 `used_at=0` —— 一条细节被取出来一次，[markDetailUsed] 一标，
     * **永远不再给**。规则本身没错（同一条别反复问），但它把"被取出来"当成了
     * "已经问成功了"，而这两件事经常不相等：
     *
     * - 取出来之后这条回复被用户改掉了、或者根本没发；
     * - 或者只是模棱两可地提了一句，对方没接，等于没问成。
     *
     * 于是"我妈的血压"这种真正值得长期惦记的事，一次性消耗完就再也想不起来了 ——
     * 而这正是用户说的「聊长了会忘记之前说过的事实」里最刺眼的部分：
     * 不是窗口太短，是**记住了又被扔掉**。
     *
     * 改成 `used_at <= now - 24h` 之后，同一条细节一天最多被提一次。
     * 真人也是这样：隔天问一句"阿姨血压怎么样了"是关心，一天问三遍是骚扰。
     */
    fun takeDetail(
        ctx: Context,
        pkg: String,
        peer: String,
        now: Long = System.currentTimeMillis(),
    ): Detail? {
        if (pkg.isBlank() || peer.isBlank()) return null
        val db = open(ctx) ?: return null
        val cooldown = now - DETAIL_COOLDOWN_MS
        return runCatching {
            db.query(
                "details", arrayOf("id", "text"),
                "pkg=? AND peer=? AND (used_at=0 OR used_at<=?) AND created_at<=?",
                arrayOf(pkg, peer, cooldown.toString(), (now - 6L * 3_600_000L).toString()),
                null, null, "RANDOM()", "1",
            ).use { c -> if (c.moveToFirst()) Detail(c.getLong(0), c.getString(1)) else null }
        }.getOrNull()
    }

    /** 用过了 → 标记，同一条细节不再反复问。 */
    fun markDetailUsed(ctx: Context, id: Long, now: Long = System.currentTimeMillis()) {
        val db = open(ctx) ?: return
        runCatching {
            db.update("details", ContentValues().apply { put("used_at", now) }, "id=?", arrayOf(id.toString()))
        }
    }

    /** 忘掉某个人（用户手动删、或判定读串了）。 */
    fun forget(ctx: Context, pkg: String, peer: String) {
        val db = open(ctx) ?: return
        runCatching {
            db.delete("facts", "pkg=? AND peer=?", arrayOf(pkg, peer))
            db.delete("followups", "pkg=? AND peer=?", arrayOf(pkg, peer))
            // 新增的两张表也要一起清，否则"忘掉这个人"之后统计和正样例还留着
            db.delete("reply_stats", "pkg=? AND peer=?", arrayOf(pkg, peer))
            db.delete("details", "pkg=? AND peer=?", arrayOf(pkg, peer))
            db.delete("good_replies", "pkg=? AND peer=?", arrayOf(pkg, peer))
            db.delete("sessions", "pkg=? AND peer=?", arrayOf(pkg, peer))
        }
    }

    /** 一键清空（设置页「清空所有会话记忆」）。 */
    fun clear(ctx: Context) {
        val db = open(ctx) ?: return
        runCatching {
            db.delete("facts", null, null)
            db.delete("followups", null, null)
            db.delete("reply_stats", null, null)
            db.delete("details", null, null)
            db.delete("good_replies", null, null)
            db.delete("sessions", null, null)
        }
    }

    /** 会话数，给设置页显示"已记 N 个会话"。 */
    fun sessionCount(ctx: Context): Int {
        val db = open(ctx) ?: return 0
        return runCatching {
            db.rawQuery("SELECT COUNT(*) FROM sessions", null).use { c ->
                if (c.moveToFirst()) c.getInt(0) else 0
            }
        }.getOrDefault(0)
    }
}
