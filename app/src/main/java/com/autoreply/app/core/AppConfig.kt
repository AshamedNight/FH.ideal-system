package com.autoreply.app.core

import android.content.Context
import com.autoreply.app.BuildConfig
import org.json.JSONObject
import java.util.UUID

/**
 * 全部可调参数集中在这里。
 *
 * 为什么不用 config.json：Android 的私有目录读写要处理权限和路径，
 * 而 SharedPreferences 天生是原子的、跨进程安全、卸载才清。
 * 配置项不多，没必要引入序列化依赖。
 */
class AppConfig(context: Context) {

    private val appContext = context.applicationContext

    private val sp = appContext
        .getSharedPreferences("autoreply", Context.MODE_PRIVATE)

    /**
     * 分发配置（assets/distribution.json）。**文件不存在或 enabled=false 时整份忽略**，
     * 这时 App 跟开发版完全一样：设置页手填接口和 Key。
     *
     * 为什么放 assets 而不是 BuildConfig：不用动 build.gradle.kts，CI 零风险；
     * 而且 precheck 第 5 步本来就会校验 assets 里每个 JSON 是否合法。
     *
     * （这里原本写的是「assets 斜杠星号点 json」。那一对字符是块注释的开头，
     *   而 Kotlin 的块注释支持嵌套 —— 于是又开了一层，后面整个文件都被吞掉，
     *   编译器报 `Missing '}'` + 满屏 Unresolved reference。注释里别写那个组合。）
     */
    private val dist: JSONObject? by lazy {
        val text = try {
            appContext.assets.open("distribution.json").bufferedReader().use { it.readText() }
        } catch (_: Exception) {
            return@lazy null
        }
        val obj = try {
            JSONObject(text)
        } catch (_: Exception) {
            return@lazy null
        }
        // 资产里可以只放一段混淆过的 blob（见 DistBlob）：解出来的字段垫进同一个
        // 对象，下面每个 getter 照旧 optString 取 —— 不必为「内置了但看不见」再分一套分支，
        // 否则「隐藏版」和「明文版」迟早会有一处漏同步。
        val blob = obj.optString("blob", "")
        if (blob.isNotEmpty()) {
            try {
                val inner = JSONObject(DistBlob.decode(blob))
                val names = inner.keys()
                while (names.hasNext()) {
                    val key = names.next()
                    if (!obj.has(key)) obj.put(key, inner.get(key))
                }
            } catch (_: Exception) {
                // blob 坏了就当没有：分发模式自动退回开发版（字段可见可改），
                // 这比「配置解析失败、连界面都进不去」好。
            }
        }
        obj
    }

    /**
     * 是否进入「分发模式」。
     *
     * 三个条件必须同时成立才启用 —— 尤其后两个不能省：分发方漏填 relayUrl 或
     * sharedKey 时，如果照样隐藏设置页，用户就既连不上、又改不了，彻底卡死。
     */
    val distributionEnabled: Boolean
        get() = dist?.optBoolean("enabled", false) == true &&
            (dist?.optString("relayUrl", "") ?: "").isNotBlank() &&
            (dist?.optString("sharedKey", "") ?: "").isNotBlank()

    /**
     * 本机设备编号。首次取用时随机生成并持久化，之后不变。
     *
     * 它不是密钥，只是中转用来分账的 id：每台设备一条额度记录，本机 master
     * 按这个 id 单独调额（relay 的 /admin/devices 会列出来）。
     * 格式对齐服务端 `[A-Za-z0-9_-]{6,32}`。
     *
     * 界面上可以显示（供 master 认领设备），但**不可修改** —— 改了就等于换一台
     * 设备、白拿一份新额度，所以没有 setter。
     */
    val deviceId: String
        get() {
            val saved = sp.getString(KEY_DEVICE_ID, "") ?: ""
            if (saved.isNotBlank()) return saved
            val fresh = "d" + UUID.randomUUID().toString().replace("-", "").take(15)
            sp.edit().putString(KEY_DEVICE_ID, fresh).apply()
            return fresh
        }

    /** 风险档位。0=L0 只填不发，1=L1 通知驱动，2=L2 列表轮询。默认 1。 */
    var level: Int
        get() = sp.getInt(KEY_LEVEL, LEVEL_NOTIFY)
        set(value) = sp.edit().putInt(KEY_LEVEL, value).apply()

    /**
     * 每小时最多处理几条。超过就停到下个小时，不做"攒着补发"。
     *
     * 15 而不是最初的 6：交友平台的活跃时段，一个人一小时回十几条是常态
     * （刚匹配一批人，逐个打招呼）。按 6 算等于把正常使用判成异常，
     * 一被拦就是几十分钟，反而不像真人 —— 真人不会因为回了 6 条就消失。
     */
    var hourlyCap: Int
        get() = sp.getInt(KEY_HOURLY_CAP, 15)
        // 下限 1：用户把输入框清空时 intOf 会得到 0，界面上就显示「本小时 0/0」
        // 并且永久拦截 —— 看起来像程序坏了，其实只是那个字段空着。
        set(value) = sp.edit().putInt(KEY_HOURLY_CAP, value.coerceAtLeast(1)).apply()

    /**
     * 连续处理几条后强制长冷却。
     *
     * 8 而不是 3：3 条就断，用起来就是"点三下被锁 20 分钟"。
     * 8 条之后再歇，更接近"聊了一阵子，放下手机喝口水"。
     */
    var burstLimit: Int
        get() = sp.getInt(KEY_BURST, 8)
        set(value) = sp.edit().putInt(KEY_BURST, value).apply()

    /**
     * 长冷却时长（分钟），下限 3。
     *
     * 下限从 10 降到 3：下限 10 意味着哪怕只想歇一下也要停十分钟，
     * 测试时基本用不下去。真正需要长停的场景是平台提示限流，
     * 那是 [PacerGuard.trip] 的整段熔断（默认 30 分钟），不用这个值。
     */
    var cooldownMinutes: Int
        get() = sp.getInt(KEY_COOLDOWN_MIN, 5)
        set(value) = sp.edit().putInt(KEY_COOLDOWN_MIN, value.coerceAtLeast(3)).apply()

    /** 每条之间的基础间隔（秒），实际会乘一个 0.7~1.8 的随机系数。 */
    var minGapSeconds: Int
        get() = sp.getInt(KEY_GAP_SEC, 45)
        set(value) = sp.edit().putInt(KEY_GAP_SEC, value.coerceAtLeast(30)).apply()

    /**
     * 演练模式：只跑流程，不调真模型、不限速。
     *
     * 用来做"批量发送会不会被封"的实测 —— 那种测试需要短时间内发几十上百条，
     * 而且完全不需要模型参与（内容不重要）。开着它：
     *   - 回复由本机假模型生成，**不花一分钱、不联网**
     *   - 每小时上限 / 连续上限 / 冷却 / 精力全部不生效
     *   - **熔断仍然生效**：那是平台真的报警了，必须停
     *
     * 注意：这些内容是**真的会发出去**的（发送永远由人点），所以只能用于测试。
     */
    var drillMode: Boolean
        get() = sp.getBoolean(KEY_DRILL, false)
        set(value) = sp.edit().putBoolean(KEY_DRILL, value).apply()

    /**
     * 演练模式的取词扰动：每生成一次 +1。
     *
     * 为什么需要：演练模式的取词种子原来是「对方说了哪句话 + 对方说过几句」。
     * 同一条消息连点三次，这两个都不变 —— 于是三次给出**完全一样**的话，
     * 输入框里还会因为插入式写入叠成「怎么说怎么说怎么说」。
     *
     * 有了这个计数器，连点会依次取到池子里的不同条目。
     * 真实模型不需要它（每次本来就不一样），所以只在演练分支用。
     */
    var drillNudge: Int
        get() = sp.getInt(KEY_DRILL_NUDGE, 0)
        set(value) = sp.edit().putInt(KEY_DRILL_NUDGE, value).apply()

    /**
     * 输入法面板是否展开。
     *
     * 默认折叠（一行高度）：展开态约 300dp，占屏幕下半三分之一，
     * 会把聊天内容顶上去。大多数时候用户只是在打字/看消息，
     * 不该一调起输入法就吃掉半屏 —— 需要时点一下把手展开。
     *
     * 状态要持久化：想用的人希望它记住上次的选择，而不是每次重新展开。
     */
    var imePanelExpanded: Boolean
        get() = sp.getBoolean(KEY_IME_EXPANDED, false)
        set(value) = sp.edit().putBoolean(KEY_IME_EXPANDED, value).apply()

    /**
     * 输入法面板停在哪一页：0 = 回复动作，1 = 场景，2 = 风格，3 = 话题。
     *
     * 记住它是因为"我正想调风格"这种事会连着发生几次；
     * 每次都滑回去很烦。**只在换页时写一次**（不是拖拽每一帧都写），
     * 免得手指还没松手就刷了几十次 SharedPreferences。
     *
     * 2026-12-22（D1）：原来只有三页、场景挤在「风格」页第 2 行；现在拆出独立的「场景」页
     * （第 1 页），风格顺延到第 2 页、话题到第 3 页。存着的旧页号最多是 2，落在新
     * 布局里仍然合法（2 = 风格），不会出现越界或"停在空白页"。
     */
    var imePage: Int
        get() = sp.getInt(KEY_IME_PAGE, 0)
        set(value) = sp.edit().putInt(KEY_IME_PAGE, value.coerceIn(0, 3)).apply()

    /**
     * 一次「连点」最多处理几个会话。
     *
     * 上限 20：连点是效率工具，但它同时是这套东西里最接近"批量操作"的行为。
     * 限制单轮数量，等于强制你在每轮之间回来看一眼 —— 那一眼就是人的判断。
     */
    var batchSize: Int
        get() = sp.getInt(KEY_BATCH_SIZE, 5)
        // 演练模式放开到 999：那个模式存在的意义就是"一次发很多条"。
        // 平时仍限制 20 —— 连点是效率工具，不是批量轰炸机。
        set(value) = sp.edit()
            .putInt(KEY_BATCH_SIZE, value.coerceIn(1, if (drillMode) 999 else 20))
            .apply()

    /**
     * 演示模式一轮最多**发出去**几条。到达就停。
     *
     * 这个模式会代替你点发送 —— 全套流程里唯一有对外后果、且撤不回来的动作。
     * 所以它必须有一个写死的数字上限。这个上限防的不是平台，是"忘了关"：
     * 演示演示着人走了，剩下的时间它会一直替你说下去。
     *
     * 默认 30，范围 1~200。按"发送成功"计数，不是按填草稿计数 ——
     * 填了没发出去不算，否则失败几次就把额度耗完了。
     */
    var demoMaxSends: Int
        get() = sp.getInt(KEY_DEMO_MAX_SENDS, 30).coerceIn(1, 200)
        set(value) = sp.edit().putInt(KEY_DEMO_MAX_SENDS, value.coerceIn(1, 200)).apply()

    /**
     * 演示模式最长跑几分钟。默认 90，范围 5~480。
     *
     * 和条数上限是两道独立的闸：卡住不动的时候条数永远不会涨，
     * 只有时长能把这种"看起来在跑、其实没动"的情况收掉。
     */
    var demoMaxMinutes: Int
        get() = sp.getInt(KEY_DEMO_MAX_MINUTES, 90).coerceIn(5, 480)
        set(value) = sp.edit()
            .putInt(KEY_DEMO_MAX_MINUTES, value.coerceIn(5, 480))
            .apply()

    /**
     * 手动指定「现在是什么时候」。空 = 跟系统时钟。
     *
     * 用途：测试不同时段的说话方式（上午 / 下午 / 晚上 / 深夜），
     * 以及系统时间不对、或者你想让它是"晚上"的时候。
     * 取值：""(自动) / "morning" / "afternoon" / "evening" / "night"
     */
    var timeOfDay: String
        get() = sp.getString(KEY_TIME_OF_DAY, "") ?: ""
        set(value) = sp.edit().putString(KEY_TIME_OF_DAY, value).apply()

    /**
     * 说话风格，取值见 [com.autoreply.app.core.llm.TalkStyle.ALL]。
     *
     * 和 [timeOfDay] 一样是"这一阵子怎么说话"的开关，区别是它管**语气**而不是时机。
     * 只在真模型路径生效 —— 演练模式的假模型不读提示词。
     */
    var talkStyle: String
        get() = sp.getString(KEY_TALK_STYLE, "natural") ?: "natural"
        set(value) = sp.edit().putString(KEY_TALK_STYLE, value).apply()

    /**
     * 场景模式（「这一轮想干嘛」），取值见 [com.autoreply.app.core.llm.SceneMode.ALL]。
     *
     * 和 [talkStyle] 并列但分两轴：说话风格调**语气**，场景模式调**这一轮的目标与收尾**。
     * 同样放 user 末尾、只对真模型生效；默认 "normal" = 不加任何指令，老行为不变。
     */
    var sceneMode: String
        get() = sp.getString(KEY_SCENE_MODE, "normal") ?: "normal"
        set(value) = sp.edit().putString(KEY_SCENE_MODE, value).apply()

    /**
     * 精力锁：锁定后不再消耗、也不随时间恢复，永远等于 [energyLockedValue]。
     *
     * 用途很实际：连着测十几条时，程序自己的疲劳曲线会把后面全压住，
     * 而人明明刚坐下。锁上就"永远精神"，测完再关掉。
     * **关掉不会丢你已经设好的值** —— 开关只决定用不用。
     */
    var energyLocked: Boolean
        get() = sp.getBoolean(KEY_ENERGY_LOCKED, false)
        set(value) = sp.edit().putBoolean(KEY_ENERGY_LOCKED, value).apply()

    /** 锁定时的精力值（0~1）。只在 [energyLocked] 为真时生效。 */
    var energyLockedValue: Float
        get() = sp.getFloat(KEY_ENERGY_VALUE, 0.85f)
        set(value) = sp.edit().putFloat(KEY_ENERGY_VALUE, value.coerceIn(0f, 1f)).apply()

    /**
     * 固定开场白是否启用。
     *
     * 关掉只是"不用它开口"，**已经填的那些不会删** —— 下次打开还在。
     */
    var greetingEnabled: Boolean
        get() = sp.getBoolean(KEY_GREETING_ON, true)
        set(value) = sp.edit().putBoolean(KEY_GREETING_ON, value).apply()

    /**
     * 固定的开场白，一行一句。**留空则交给模型写。**
     *
     * 为什么需要这个：开场白是最不需要"智能"的一句 —— 它只是一声招呼，
     * 而且同一批人收到同一套招呼，比每人一段风格飘忽的开场更像同一个人。
     * 另外它不消耗 token：一天打几十个招呼，这一项能省掉几十次调用。
     *
     * **一行 = 一条要发出去的消息**（不再三句一组合并连发）。
     * 支持 {昵称} {原话} {时段} 三个槽位，见 [com.autoreply.app.core.llm.GreetingHooks]。
     */
    var greetingLines: List<String>
        get() = (sp.getString(KEY_GREETINGS, "") ?: "")
            .split('\n')
            .map { it.trim() }
            .filter { it.isNotEmpty() }
        set(value) = sp.edit()
            .putString(KEY_GREETINGS, value.map { it.trim() }.filter { it.isNotEmpty() }.joinToString("\n"))
            .apply()

    /**
     * 常用短语：输入法面板上一排，点一下直接插进输入框。
     *
     * 解决的是"模型没写对，但我自己心里有句话"这个场景（2026-11-27）。
     * 本来想用语音，但这台机器的系统没有语音识别服务，装也装不上；
     * 而他要说的其实翻来覆去就那几句（不加微信、先聊两句、你哪的），
     * 一键插入比说话更快，也不用麦克风、不上传任何东西。
     *
     * 一行一条，原样插入 —— 不填槽位、不改写。
     */
    var quickPhrases: List<String>
        get() = (sp.getString(KEY_QUICK_PHRASES, "") ?: "")
            .split('\n')
            .map { it.trim() }
            .filter { it.isNotEmpty() }
        set(value) = sp.edit()
            .putString(
                KEY_QUICK_PHRASES,
                value.map { it.trim() }.filter { it.isNotEmpty() }.joinToString("\n"),
            )
            .apply()

    /**
     * 开场白库的轮换游标。
     *
     * 存在的理由：原来是拿「对方那句话的 hashCode」取模选一条，结果所有说
     * 「你好」的人 hashCode 一样、永远落到同一条 —— 库再长也只有一两条被用到，
     * 等于没有轮换。改成游标之后，第 1 个会话用第 1 条、第 2 个用第 2 条，
     * 走到底再绕回来，20 条就是真的 20 条。
     *
     * 持久化是必要的：不存的话每次重启都从第一条开始，
     * 而用户通常是一次开一晚上 —— 那反而变成"每晚都用同一条开头"。
     */
    var greetingCursor: Int
        get() = sp.getInt(KEY_GREETING_CURSOR, 0)
        set(value) = sp.edit().putInt(KEY_GREETING_CURSOR, value).apply()

    /**
     * 开场白「多发」：用下面五条自定义内容代替开场白库，按顺序一条一条填。
     *
     * **不会连发**：第一条填进输入框，你发出去了才会填第二条 ——
     * 对方还没回就一条接一条，是整套行为里最像脚本的一种。
     * 五条是上限，填几条发几条（留空的跳过）。
     * 默认关；关着的时候完全走原来的库 + 轮换逻辑。
     */
    var greetingMulti: Boolean
        get() = sp.getBoolean(KEY_GREETING_MULTI, false)
        set(value) = sp.edit().putBoolean(KEY_GREETING_MULTI, value).apply()

    /**
     * 多发开场白的五条内容，**按下标固定**（第一条…第五条）。
     *
     * 空串表示"这一条不发"—— 保留位置而不是压缩，否则"只填第三条"
     * 会变成"发第一条"，和用户在界面上看到的位置对不上。
     * **填几条发几条**：五条是"最多能填几条"，不是"必须发五条"。
     * 槽位规则与开场白库相同（{昵称}{原话}{时段}，填不上则跳过该条）。
     */
    var greetingMultiLines: List<String>
        get() = listOf(
            sp.getString(KEY_GREETING_M1, "") ?: "",
            sp.getString(KEY_GREETING_M2, "") ?: "",
            sp.getString(KEY_GREETING_M3, "") ?: "",
            sp.getString(KEY_GREETING_M4, "") ?: "",
            sp.getString(KEY_GREETING_M5, "") ?: "",
        )
        set(value) {
            val v = value.map { it.trim() }
            sp.edit()
                .putString(KEY_GREETING_M1, v.getOrElse(0) { "" })
                .putString(KEY_GREETING_M2, v.getOrElse(1) { "" })
                .putString(KEY_GREETING_M3, v.getOrElse(2) { "" })
                .putString(KEY_GREETING_M4, v.getOrElse(3) { "" })
                .putString(KEY_GREETING_M5, v.getOrElse(4) { "" })
                .apply()
        }

    /**
     * 二次招呼话术库（一行一句）：**填了就生效，留空则交给模型接着聊**。
     *
     * 场景：你们已经聊过或我方已经打过招呼，对方（或平台的缘分小助手等系统代发）
     * 又发来一句招呼。区别于第一次开场白 —— 不再自我介绍、也不走多发三条，
     * 按独立游标轮换直接发 1 条，零 token。
     * 同样支持 {昵称} {原话} {时段} 三个槽位。
     */
    var rejoinGreetingLines: List<String>
        get() = (sp.getString(KEY_REJOIN_GREETINGS, "") ?: "")
            .split('\n')
            .map { it.trim() }
            .filter { it.isNotEmpty() }
        set(value) = sp.edit()
            .putString(
                KEY_REJOIN_GREETINGS,
                value.map { it.trim() }.filter { it.isNotEmpty() }.joinToString("\n"),
            )
            .apply()

    /** 二次招呼话术库的独立轮换游标，与首次开场白的 [greetingCursor] 互不干扰。 */
    var rejoinGreetingCursor: Int
        get() = sp.getInt(KEY_REJOIN_GREETING_CURSOR, 0)
        set(value) = sp.edit().putInt(KEY_REJOIN_GREETING_CURSOR, value).apply()

    /**
     * 固定回复库（一行一句）：**填了就按顺序轮换，一句一条，不消耗 token**。
     *
     * 走的是和开场白库同一套槽位规则（{昵称} {原话} {时段}），填不上的那条跳过。
     * 留空 → 即使开着也退回模型（绝不让人对着一个空库卡死）。
     *
     * **开关不在这里，在插件页的 `Feature.FIXED_REPLY`（出厂关）。**
     * 原来这里有一个 `fixedReplyOn`，和插件项两处各管一次 —— 那正是
     * 这个项目反复吃过亏的"两个开关管一件事"：用户开了插件页那个、没开这个，
     * 表现是"开了没反应"，反过来也一样。现在只留插件里那一个。
     */
    var fixedReplyLines: List<String>
        get() = (sp.getString(KEY_FIXED_REPLY, "") ?: "")
            .split('\n')
            .map { it.trim() }
            .filter { it.isNotEmpty() }
        set(value) = sp.edit()
            .putString(KEY_FIXED_REPLY, value.map { it.trim() }.filter { it.isNotEmpty() }.joinToString("\n"))
            .apply()

    /** 固定回复库的独立轮换游标：和开场白、二次招呼两个游标互不干扰。 */
    var fixedReplyCursor: Int
        get() = sp.getInt(KEY_FIXED_REPLY_CURSOR, 0)
        set(value) = sp.edit().putInt(KEY_FIXED_REPLY_CURSOR, value).apply()

    /**
     * 招聘平台岗位搜索关键词（一行一个）：**演示**开始后先拿它在 BOSS 直聘 /
     * 58 同城里搜索，再在结果列表里挨个点开岗位。
     *
     * **开关在插件页的 `Feature.BOSS_SEARCH` / `Feature.WUBA_SEARCH`**（都出厂关，
     * 分别只对各自平台生效），两边共用这一份关键词 —— 找工作的词是同一批，
     * 没必要填两遍。这里只存"搜什么"，不再放第二个开关 —— 两处各管一次就是
     * "开了没反应"的老毛病。关键词去重后按顺序用；全部搜完演示停下，不会自己回头重搜。
     *
     * 键名 `boss_search_keywords` 是最早只做 BOSS 时发布的，**不改成** wuba 相关名字
     * （改了等于把用户已经填好的关键词清空）。
     */
    var bossSearchKeywords: List<String>
        get() = (sp.getString(KEY_BOSS_SEARCH_KEYWORDS, "") ?: "")
            .split('\n', ',', '，')
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .distinct()
        set(value) = sp.edit()
            .putString(
                KEY_BOSS_SEARCH_KEYWORDS,
                value.map { it.trim() }.filter { it.isNotEmpty() }.distinct().joinToString("\n"),
            )
            .apply()

    /**
     * 偶尔分条发：这次生成有多大比例会拆成 2~3 条短消息（0~100）。
     *
     * 真人聊天不是每句一回合 —— 想到一句发一句、补一句解释都很常见。
     * 但"每次都连发"立刻像脚本，所以这里是个概率而不是开关：
     * 默认 55（2026-12-21：原来 30 偏低，93 题首轮草稿均 1.39 条/轮、真实 1.56，小陈真实 1.89；
     * 人设自带 `rhythm.burst_pct` 时再取两者较小的，见 [com.autoreply.app.core.persona.Persona.effectiveBurstChance]），
     * 配合 [burstMax] 限制最多几条。设 0 = 关闭。
     *
     * 分条仍然一条一条填：第一条进输入框，发出去才填下一条（见 DraftQueue）。
     */
    var burstChance: Int
        get() = sp.getInt(KEY_BURST_CHANCE, 55).coerceIn(0, 100)
        set(value) = sp.edit().putInt(KEY_BURST_CHANCE, value.coerceIn(0, 100)).apply()

    /** 分条时最多几条（2~3）。再多就不像聊天，像刷屏。 */
    var burstMax: Int
        get() = sp.getInt(KEY_BURST_MAX, 3).coerceIn(2, 3)
        set(value) = sp.edit().putInt(KEY_BURST_MAX, value.coerceIn(2, 3)).apply()

    /**
     * 分条时，发出上一句之后**最快几秒**把下一句填进输入框。
     *
     * 为什么这个数要能被用户改：正常路径是「读屏检测到你发了 → 立刻填下一句」，
     * 但检测会漏（列表刷新慢、切了一下应用、界面没变化就没有事件）。
     * 漏了只能靠兜底，而兜底原来写死 12 秒、**且取不到界面就直接放弃不重试** ——
     * 真机上表现为「第二句有时要等两分钟才出来」。
     *
     * 现在兜底改成「每 N 秒看一次输入框」：输入框空了（= 上一句发出去了）
     * 就填下一句，还挂着就继续等。所以 N 设小也不会把还没发出的第一句覆盖掉，
     * 可以放心调到 2~3 秒。
     *
     * 默认 8 秒（比原来的 12 秒快，但还留出了手滑点错、想改字的余地）。范围 2~120。
     */
    var burstGapSeconds: Int
        get() = sp.getInt(KEY_BURST_GAP, 8).coerceIn(2, 120)
        set(value) = sp.edit().putInt(KEY_BURST_GAP, value.coerceIn(2, 120)).apply()

    /**
     * 回完主动提一个问题。
     *
     * 为什么需要：模型只会接话，不会往下推 —— 对方说「在家待着」，
     * 它回「在家挺好的」，话就断了，接下来只能等对方再开口。
     * 真人这时候会顺手递个话头（"在家都干嘛"），一轮下来话题是往前走的。
     *
     * 默认开、但**不是每次都问**（见 [askChance]）：每句都追问像查户口。
     */
    var askAfterReply: Boolean
        get() = sp.getBoolean(KEY_ASK, true)
        set(value) = sp.edit().putBoolean(KEY_ASK, value).apply()

    /**
     * 这次生成有多大概率在结尾带一个问题（0~100）。0 = 从不问。
     *
     * 默认 25（2026-12-21 从 45 降下来）：93 题首轮草稿问句 38%、真实 27%
     * （小陈 25.5%、小张 21.9%）—— 45 偏高，回两句就追一句像查户口。
     * 100 仍然是"每次都问"的明确选择，不受 [askGapMinutes] 拦。
     */
    var askChance: Int
        get() = sp.getInt(KEY_ASK_CHANCE, 25).coerceIn(0, 100)
        set(value) = sp.edit().putInt(KEY_ASK_CHANCE, value.coerceIn(0, 100)).apply()

    /**
     * 两次主动提问之间至少隔几分钟（0 = 不限）。
     *
     * 光有概率不够：连着三次都命中的话，对方会连着三轮被问 "你呢"。
     * 这个间隔是硬闸门，概率命中了也还得等够时间。
     * 默认 3 分钟（原 8 分钟）：活跃一来一回聊天时 8 分钟会连续锁死 6~10 轮，
     * 让模型只能吐平淡陈述句；3 分钟既避免连珠炮查户口，又不至于把连聊节奏卡死。
     */
    var askGapMinutes: Int
        get() = sp.getInt(KEY_ASK_GAP, 3).coerceIn(0, 240)
        set(value) = sp.edit().putInt(KEY_ASK_GAP, value.coerceIn(0, 240)).apply()

    /** 上一次真正带上提问的时间（毫秒），用来算 [askGapMinutes]。 */
    var lastAskAt: Long
        get() = sp.getLong(KEY_ASK_AT, 0L)
        set(value) = sp.edit().putLong(KEY_ASK_AT, value).apply()

    /**
     * 自己准备的问题（一行一个）。留空则用内置话题库。
     *
     * 这些**不是原样拼到末尾**的 —— 它们作为素材给模型挑，模型自己组织成一句自然的话。
     * 原样拼的话，「哈哈」后面接一句「你平时几点睡」会非常生硬。
     */
    var askLines: List<String>
        get() = (sp.getString(KEY_ASK_LINES, "") ?: "")
            .split('\n').map { it.trim() }.filter { it.isNotEmpty() }
        set(value) = sp.edit()
            .putString(KEY_ASK_LINES, value.map { it.trim() }.filter { it.isNotEmpty() }.joinToString("\n"))
            .apply()

    /**
     * 目标平台包名，可多个（一行一个）。
     *
     * 这个产品不是只服务一个平台，所以包名从一开始就是集合而不是单值。
     * 每接一个新平台，在这里加一行包名 + 在 profiles.json 加一段选择器，
     * 不需要改任何 Kotlin 代码。
     */
    var targetPackages: List<String>
        get() = (sp.getString(KEY_TARGET_PKGS, "") ?: "")
            .split('\n', ',', '，')
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .distinct()
        set(value) = sp.edit()
            .putString(KEY_TARGET_PKGS, value.map { it.trim() }.filter { it.isNotEmpty() }.distinct().joinToString("\n"))
            .apply()

    /** true 时才允许程序点开别的会话（L1/L2）。L0 下恒为 false。 */
    val allowsOpeningConversation: Boolean
        get() = level >= LEVEL_NOTIFY

    /**
     * 接口地址。分发模式下**强制**用内置的穿透域名，忽略设置页里的一切输入。
     *
     * 这是「其他设备上的 key 隐藏且不可复制」的落点：真 Key 在中转上，成员设备
     * 拿到的只是一枚假 key；连地址都不让改，改成别的中转也换不到真 Key。
     * getter 覆盖而不是改调用处，是因为 LlmClient / 首页 Key 检查 / 设置页
     * 三处都读它 —— 在一个地方收口，比改三个地方更不容易漏。
     */
    /**
     * 当前生效的中转根地址（带 /v1）。
     *
     * 分发版默认用包内 distribution.json 的 relayUrl；「地址发现」拉到新地址后
     * （cpolar 免费版随机域名变了），优先用缓存下来的 discoveredRelayUrl ——
     * 模型、心跳、更新检查三处都从这里取，域名变了不用重装包。
     * 只有分发模式才会用到；非分发返回空串。
     */
    val activeRelayUrl: String
        get() {
            if (!distributionEnabled) return ""
            val discovered = discoveredRelayUrl.trim()
            if (discovered.isNotEmpty()) return discovered
            return dist!!.optString("relayUrl").trim()
        }

    var llmBaseUrl: String
        get() = if (distributionEnabled) {
            activeRelayUrl
        } else {
            sp.getString(KEY_LLM_URL, "https://api.deepseek.com/v1") ?: ""
        }
        set(value) = sp.edit().putString(KEY_LLM_URL, value.trim()).apply()

    /**
     * API Key 字段。分发模式下返回 `<deviceId>.<固定假 key>`，正是 relay 的
     * pinned 模式认的令牌格式。
     *
     * 注意它**不是**上游真 Key，只是「入场券」。反编译 APK 拿到它也只能连到
     * 中转、按 deviceId 领一份额度，换不出 sk-xxx。
     */
    var llmApiKey: String
        get() = if (distributionEnabled) {
            "${deviceId}.${dist!!.optString("sharedKey").trim()}"
        } else {
            sp.getString(KEY_LLM_KEY, "") ?: ""
        }
        set(value) = sp.edit().putString(KEY_LLM_KEY, value.trim()).apply()

    /**
     * 模型名。分发模式下如果 distribution.json 里填了 `model`，就用它 ——
     * 成员改成一个上游不认的名字，报错是「模型不存在」，看起来像中转坏了。
     * 没填则沿用默认值（此时成员仍可改，属于有意留的余地）。
     */
    var llmModel: String
        get() {
            if (distributionEnabled) {
                val fixed = dist!!.optString("model").trim()
                if (fixed.isNotEmpty()) return fixed
            }
            return sp.getString(KEY_LLM_MODEL, "deepseek-chat") ?: ""
        }
        set(value) = sp.edit().putString(KEY_LLM_MODEL, value.trim()).apply()

    /**
     * 只给「模型请求」用的代理，例：`http://127.0.0.1:7890` 或 `socks5://127.0.0.1:1080`。
     *
     * 和「手机开系统级 VPN」的区别很大：系统级 VPN 会让**所有 App** 都从代理出去，
     * 目标平台看到的是境外 IP；而这里只有我们发往模型接口的那一次请求走代理，
     * 目标 App 的流量完全不经过它。留空则直连。
     *
     * **分发模式下强制清空**：成员设备的手机不该为了连中转而挂任何代理 ——
     * 那正是「中转方案-手机不挂代理.md」里权重最高的风控信号。中转本身在公网上，
     * 直连即可；留着代理字段反而可能把模型请求导到别人的机器上。
     */
    var llmProxy: String
        get() = if (distributionEnabled) "" else sp.getString(KEY_LLM_PROXY, "") ?: ""
        set(value) = sp.edit().putString(KEY_LLM_PROXY, value.trim()).apply()

    /**
     * 是否上报运行状况。
     *
     * 正常只发心跳（几十字节，不含任何聊天内容）；出错才发一份现场包（几何 / 状态机 / 树摘要）。
     * 两样都不含聊天正文。
     *
     * 默认值分两种：开发版**关**（自己调代码时不该往外发），分发版**开**
     * （分发方要在面板上看到设备，这是它存在的意义），而且 distribution.json 里
     * 可以写 `reportOn: false` 关掉。分发版开着的理由不是"默认全开更省事"，
     * 而是"没有心跳这台设备在面板上就不存在"，那样推下去等于没做后台。
     */
    var reportOn: Boolean
        get() = if (distributionEnabled) {
            dist!!.optBoolean("reportOn", true)
        } else {
            sp.getBoolean(KEY_REPORT_ON, false)
        }
        set(value) = sp.edit().putBoolean(KEY_REPORT_ON, value).apply()

    /**
     * 上报地址。分发版强制内置，开发版读设置页（留空 = 关闭）。
     *
     * 没写 `reportUrl` 就从中转地址推：relayUrl 形如 `https://xxx/v1`，
     * 上报口在同一台机器的 `/v1/beat`。这样分发方只需要维护一个地址，
     * 少一个"漏填了就收不到数据"的坑。
     */
    val reportUrl: String
        get() {
            if (distributionEnabled) {
                val explicit = dist!!.optString("reportUrl").trim()
                if (explicit.isNotEmpty()) return explicit
                val relay = activeRelayUrl.trimEnd('/')
                val root = if (relay.endsWith("/v1")) relay.dropLast(3) else relay
                return "$root/v1/beat"
            }
            return reportUrlOverride
        }

    /**
     * 现场包地址。**从 [reportUrl] 推，不多维护一个配置**。
     *
     * 上报口和心跳永远在同一台机器上：reportUrl 指向 `.../v1/beat`，
     * 现场包就是同目录下的 `.../v1/incident`。让分发方多填一个地址，
     * 结果必然是"心跳通了、现场包 404"——而出错时才用到现场包，
     * 等发现的时候已经在排查事故了。
     *
     * 地址不是以 `/v1/beat` 结尾（自定义过）时返回空串：宁可明确报"地址不对"，
     * 也不要凭猜测往一个可能是对话接口的地址 POST 一棵界面树上去。
     */
    val incidentUrl: String
        get() {
            val beat = reportUrl.trim()
            return if (beat.endsWith("/v1/beat")) beat.removeSuffix("beat") + "incident" else ""
        }

    var reportUrlOverride: String
        get() = sp.getString(KEY_REPORT_URL, "") ?: ""
        set(value) = sp.edit().putString(KEY_REPORT_URL, value.trim()).apply()

    // ------------------------------------------------------------ 应用内更新
    //
    // 为什么更新源走中转、而不是直连 GitHub Release：
    //   ① 手机能不能连 GitHub 是不确定的（国内网络 / 没挂代理），而中转本来就
    //      天天在连 —— 「能调模型」和「能拿到新版本」合成同一个前提，少一个变量。
    //      这一条是全部理由：更新功能一旦"有时候连不上"，用户就会回到手动装包；
    //   ② 只需要中转那台机器（Termux / 电脑）连上一次 GitHub，或者你手动把
    //      APK 丢进它的 apk 目录 —— 所有手机都不用连；
    //   ③ 顺带白拿一件事：/admin 面板上本来就有每台设备报上来的 version
    //      （`硬件-版本`那一列），谁还停在旧版一眼看出来，不用挨个问。
    //
    // 地址**不新增配置项**：和 [incidentUrl] 同一套推导 —— 上报口 `.../v1/beat`
    // 的邻居就是 `.../v1/update`。分发方每多填一个地址，就多一处
    // 「心跳通了、更新 404」的失败模式，而且只在升级那一刻才发现。
    //
    // 注意它不是「检查有没有新版」的唯一参数：分发版还要求 relayUrl 在
    // （[distributionEnabled] 已经保证），所以这里直接兜到 relayUrl。
    val updateUrl: String
        get() {
            // 开发版允许手填完整地址（本机联调 / 指向别的机器）；分发版忽略手填，
            // 和 [llmBaseUrl] 同一个道理：成员设备不该能把更新源改到别处。
            val explicit = updateUrlOverride.trim()
            if (!distributionEnabled && explicit.isNotEmpty()) return explicit
            val beat = reportUrl.trim()
            if (beat.endsWith("/v1/beat")) return beat.removeSuffix("beat") + "update"
            if (distributionEnabled) {
                val relay = activeRelayUrl.trimEnd('/')
                val root = if (relay.endsWith("/v1")) relay.dropLast(3) else relay
                return "$root/v1/update"
            }
            return ""
        }

    /** 开发版手填的更新地址（完整 URL，指向 `/v1/update`）。分发版忽略。 */
    var updateUrlOverride: String
        get() = sp.getString(KEY_UPDATE_URL, "") ?: ""
        set(value) = sp.edit().putString(KEY_UPDATE_URL, value.trim()).apply()

    // ------------------------------------------------------------ 地址发现（引导）
    //
    // 分发地址（cpolar 免费版）是随机子域名，隧道重新分配后会变；旧包里的
    // distribution.json 写死的是老域名，于是心跳/模型/更新一起 404。
    // 引导地址放在固定的 GitHub 仓库里（多路 CDN 兜底），内容只有当前 relayUrl；
    // 域名再变只改仓库里的 bootstrap.json，成员机失败时会自动拉新地址并缓存，不必重装。

    /** 引导地址列表：先读 distribution.json 的 bootstrap 数组，没配就用仓库默认三路。 */
    val bootstrapUrls: List<String>
        get() {
            if (!distributionEnabled) return emptyList()
            val arr = dist?.optJSONArray("bootstrap")
            val out = ArrayList<String>()
            if (arr != null) {
                for (i in 0 until arr.length()) {
                    val s = arr.optString(i).trim()
                    if (s.startsWith("https://")) out.add(s)
                }
            }
            return if (out.isEmpty()) DEFAULT_BOOTSTRAP else out
        }

    /** 地址发现拉到并缓存的中转根地址；空 = 还没发现过，用包内的。 */
    var discoveredRelayUrl: String
        get() = sp.getString(KEY_DISCOVERED_RELAY, "") ?: ""
        set(value) = sp.edit().putString(KEY_DISCOVERED_RELAY, value.trim()).apply()

    /** 上次尝试地址发现的墙上时间（毫秒），用来限频：失败后 3 分钟内不反复拉。 */
    var discoveryTryAt: Long
        get() = sp.getLong(KEY_DISCOVERY_TRY_AT, 0L)
        set(value) = sp.edit().putLong(KEY_DISCOVERY_TRY_AT, value).apply()

    /** 上次成功发现地址的墙上时间（毫秒）。 */
    var discoveryOkAt: Long
        get() = sp.getLong(KEY_DISCOVERY_OK_AT, 0L)
        set(value) = sp.edit().putLong(KEY_DISCOVERY_OK_AT, value).apply()

    /**
     * 自动检查更新。默认**开** —— 装完旧包就再没人会去点那个按钮，
     * 而"手动检查"正是这次要消掉的那一步。
     */
    var updateAutoCheck: Boolean
        get() = sp.getBoolean(KEY_UPDATE_AUTO, true)
        set(value) = sp.edit().putBoolean(KEY_UPDATE_AUTO, value).apply()

    /**
     * 下载完之后**自动点系统安装界面上的「安装」**。默认**关**。
     *
     * 这条路要靠读屏去点一个别的 App 的按钮（安装器），比"我们自己的界面"
     * 风险高一档：点错地方在别人的界面上，后果不由我们控制。所以默认关，
     * 由用户自己打开 —— 他关掉之后仍然可以手动点，功能不会因此不可用。
     */
    var updateAutoInstall: Boolean
        get() = sp.getBoolean(KEY_UPDATE_AUTO_INSTALL, false)
        set(value) = sp.edit().putBoolean(KEY_UPDATE_AUTO_INSTALL, value).apply()

    /**
     * 上次检查更新的墙上时间（毫秒）。0 = 从没检查过。
     *
     * 用 `System.currentTimeMillis` 而不是 `elapsedRealtime`：要跨重启 ——
     * 装完包手机会重启一次，用后者会变成"每次开机都查一遍"。
     */
    var updateLastCheckAt: Long
        get() = sp.getLong(KEY_UPDATE_CHECKED, 0L)
        set(value) = sp.edit().putLong(KEY_UPDATE_CHECKED, value).apply()

    /**
     * 已经提示过的版本号 —— 同一个版本只提示一次。
     *
     * 没有它的话，检查间隔一过就再弹一次「有新版本」，而用户可能**故意**不装
     * （新版本正在被观测、或者他想等这轮演示跑完）。反复弹会让人把提示当噪音。
     */
    var updateNotifiedCode: Int
        get() = sp.getInt(KEY_UPDATE_NOTIFIED, 0)
        set(value) = sp.edit().putInt(KEY_UPDATE_NOTIFIED, value).apply()

    /**
     * 中转分配的短号（#01 起）。0 = 还没上报成功过。
     *
     * **只能由服务端发**：`deviceId` 是客户端自己生成的，两台机都能自称 `#03`，
     * 历史、额度、报错就对不上人。这里只是把服务端回的号记住，用来显示和报给分发方。
     */
    var reportNo: Int
        get() = sp.getInt(KEY_REPORT_NO, 0)
        set(value) = sp.edit().putInt(KEY_REPORT_NO, value).apply()

    /**
     * 最后一次「确认发出」的墙上时间（毫秒）。0 = 从来没发出过。
     *
     * 为什么必须落盘：心跳报的 `idleSec` 是「多久没动」，而**面板要的正是这件事**。
     * 只在内存里记的话，手机重启 / 进程被回收之后这个值就丢了，心跳不再带字段，
     * 而 relay 账本里还留着上次的数 —— 面板上那台于是永远显示「34 分钟前」，
     * 十小时后还是 34 分钟。那不是"没动"，是"我读不到"，两者处置完全相反。
     *
     * 用 `System.currentTimeMillis` 而不是 `elapsedRealtime`：后者开机归零、不跨重启。
     * 代价是用户手动改系统时间时会跳，所以在 [CaptureService] 那边对负数和不合理的
     * 大值都做了丢弃（宁可显示"不知道"，也不显示一个假数）。
     */
    var reportLastSentAt: Long
        get() = sp.getLong(KEY_REPORT_LAST_SENT, 0L)
        set(value) = sp.edit().putLong(KEY_REPORT_LAST_SENT, value).apply()

    /**
     * 「问答助手」单独用的接口地址 / Key / 模型。
     *
     * 为什么要能分开：助手是**纯消耗**（问一次就是一次完整的正文 + 两三千字知识源），
     * 而生成回复是有产出的。混用一个 Key 时，助手多吃几口额度，回复就会开始报
     * 「被限流」，用户会以为是回复功能坏了 —— 这条链上隔了三层，很难查。
     * 留空则回退到上面那一套，不强迫任何人配两份。
     */
    var helpBaseUrl: String
        get() = sp.getString(KEY_HELP_URL, "") ?: ""
        set(value) = sp.edit().putString(KEY_HELP_URL, value.trim()).apply()

    var helpApiKey: String
        get() = sp.getString(KEY_HELP_KEY, "") ?: ""
        set(value) = sp.edit().putString(KEY_HELP_KEY, value.trim()).apply()

    var helpModel: String
        get() = sp.getString(KEY_HELP_MODEL, "") ?: ""
        set(value) = sp.edit().putString(KEY_HELP_MODEL, value.trim()).apply()

    /** 实际用哪个接口地址：设置页填了 > 出包时内置的默认值 > 主模型配置。 */
    val helpEffectiveBaseUrl: String
        get() = helpBaseUrl.ifBlank { BuildConfig.HELP_BASE_URL }.ifBlank { llmBaseUrl }

    val helpEffectiveKey: String
        get() = helpApiKey.ifBlank { BuildConfig.HELP_API_KEY }.ifBlank { llmApiKey }

    val helpEffectiveModel: String
        get() = helpModel.ifBlank { BuildConfig.HELP_MODEL }.ifBlank { llmModel }

    /**
     * 剪贴板交付模式：生成结果**只**放进剪贴板，绝不尝试写输入框。
     *
     * 用于输入框对无障碍/输入法都不可见的平台（爱聊这类）。用户多一步
     * 「长按粘贴 + 自己点发送」，换来的是不依赖任何写入通道 —— 抓不到输入框
     * 也能用。默认关；profiles.json 里标了 preferClipboard 的平台会单独生效。
     */
    var clipboardOnly: Boolean
        get() = sp.getBoolean(KEY_CLIPBOARD_ONLY, false)
        set(value) = sp.edit().putBoolean(KEY_CLIPBOARD_ONLY, value).apply()

    /**
     * 复制即触发：长按复制她的话 → 自动生成一条草稿并尝试填入。
     *
     * **默认关**。剪贴板是全局的，复制快递单号、地址也会经过这里，
     * 所以只对「含中文 + 当前前台是读降级平台 + 15 秒内没触发过」生效。
     */
    var clipboardAuto: Boolean
        get() = sp.getBoolean(KEY_CLIPBOARD_AUTO, false)
        set(value) = sp.edit().putBoolean(KEY_CLIPBOARD_AUTO, value).apply()

    /**
     * 早安文案（多行，一行一条）。空则用「早上好」。
     *
     * 只用于**填草稿**：第二天早上挑一条填进输入框，发送仍然是人点。
     * 不做定时群发 —— 那既是风控红线，也违背"永远不代发"这条原则。
     */
    var morningLines: String
        get() = sp.getString(KEY_MORNING_LINES, "早上好") ?: "早上好"
        set(value) = sp.edit().putString(KEY_MORNING_LINES, value).apply()

    /**
     * 是否把聊天记录落到本机（`filesDir/chatlog/日期.txt`）。
     *
     * **默认关**：聊天内容是明文，落盘就等于在手机上留了一份可被翻到的记录。
     * 需要复盘话术效果时再打开，用完可以关掉并清空。
     */
    var chatLogEnabled: Boolean
        get() = sp.getBoolean(KEY_CHAT_LOG, false)
        set(value) = sp.edit().putBoolean(KEY_CHAT_LOG, value).apply()

    /**
     * 上一次由我们写进剪贴板的草稿。
     *
     * 剪贴板模式下还要从剪贴板读「对方说了什么」当上下文。不记下自己刚写的
     * 那句，下一轮就会把它当成对方的新消息，自己回自己 —— 无限循环。
     */
    var lastClipboardDraft: String
        get() = sp.getString(KEY_LAST_CLIP_DRAFT, "") ?: ""
        set(value) = sp.edit().putString(KEY_LAST_CLIP_DRAFT, value).apply()

    /** 模型调用累计次数。只增不清 —— 用来回答"这么测下去要花多少钱"。 */
    val llmCalls: Int
        get() = sp.getInt(KEY_LLM_CALLS, 0)

    /** 累计输入 token（含重写那几次）。 */
    val llmTokensIn: Int
        get() = sp.getInt(KEY_LLM_TOKENS_IN, 0)

    /** 累计输出 token。 */
    val llmTokensOut: Int
        get() = sp.getInt(KEY_LLM_TOKENS_OUT, 0)

    /**
     * 记一次用量。
     *
     * 数值来自服务端返回的 usage，不是估算 —— 估算在"到底花多少"这件事上
     * 误差能有一倍，而免费额度/余额是实打实扣的。
     */
    fun recordUsage(inputTokens: Int, outputTokens: Int) {
        sp.edit()
            .putInt(KEY_LLM_CALLS, llmCalls + 1)
            .putInt(KEY_LLM_TOKENS_IN, llmTokensIn + inputTokens)
            .putInt(KEY_LLM_TOKENS_OUT, llmTokensOut + outputTokens)
            .apply()
    }

    var persona: String
        get() = sp.getString(KEY_PERSONA, DEFAULT_PERSONA) ?: DEFAULT_PERSONA
        set(value) = sp.edit().putString(KEY_PERSONA, value).apply()

    /**
     * 设置页粘贴的人设 JSON，**优先级高于 assets/persona.json**。
     *
     * 留空就用内置那份；填了就覆盖。这样调人设不用重新打包 ——
     * 调语气是个反复试的过程，改一次等一次 CI（6 分钟）谁都受不了。
     */
    var personaJson: String
        get() = sp.getString(KEY_PERSONA_JSON, "") ?: ""
        set(value) = sp.edit().putString(KEY_PERSONA_JSON, value.trim()).apply()

    /** 用户自定义的禁止词，一行一个，与内置词表合并。 */
    var bannedWords: String
        get() = sp.getString(KEY_BANNED, "") ?: ""
        set(value) = sp.edit().putString(KEY_BANNED, value).apply()

    /**
     * 回复长度上限（字）。太长不像人打的，也更容易被判定为机器生成。
     *
     * **默认 35 而不是 80。** 80 字会被断句切成 2~3 段，
     * 意味着每处理一个会话要点 2~3 次发送 —— 体感就是"连点不流畅、老得手动"。
     * 而真人聊天一条本来也就十几个字。演示模式之所以"顺"，
     * 是因为它回的都是三五个字的短句，一次就发完。
     *
     * 老版本存的是 80（当时的默认值），这里做一次性迁移 ——
     * 用户几乎不可能主动去动这个数字，80 基本都是没改过的。
     */
    var maxReplyChars: Int
        get() {
            val v = sp.getInt(KEY_MAX_CHARS, Int.MIN_VALUE)
            if (v == Int.MIN_VALUE) return 35
            if (v == 80 && !sp.getBoolean(KEY_MAX_CHARS_MIGRATED, false)) {
                sp.edit()
                    .putInt(KEY_MAX_CHARS, 35)
                    .putBoolean(KEY_MAX_CHARS_MIGRATED, true)
                    .apply()
                return 35
            }
            return v
        }
        set(value) = sp.edit()
            .putInt(KEY_MAX_CHARS, value.coerceIn(20, 300))
            .putBoolean(KEY_MAX_CHARS_MIGRATED, true)
            .apply()

    /**
     * 插件总闸。
     *
     * 为什么放在这里而不是各处直接调 [Features]：`ReplyEngine` 刻意不持有 Context
     * （为了让它能脱离 Android 单测），而 Features 要从 SharedPreferences 读。
     * 折进 AppConfig 之后，Engine 侧只多一句 `config.feature(Feature.ASK)`，
     * 那个"不依赖 Android"的设计不用破。
     *
     * 注意：**不要把插件状态并进对应的配置项 getter**（比如让 `greetingEnabled`
     * 顺带返回 false）。那样设置页的勾选框会显示"没勾"，用户以为自己的配置丢了，
     * 实际只是被插件闸门挡住 —— 两件事必须能分开看。
     */
    fun feature(f: Feature): Boolean = Features.isOn(appContext, f)

    /**
     * 平台作用域下的开关：**执行路径一律用这个**，别用上面那个单参的。
     *
     * 单参只回答"插件里这个勾有没有打"，不管现在停在哪。而 BOSS 那几项
     * （固定回复 / 主动换微信 / 同意交换请求）只在 BOSS 直聘里成立 ——
     * 同一句话术搬到交友平台就是骚扰，所以真正决定"这一下要不要做"的
     * 必须是"勾打了 **且** 当前平台在作用域内"。
     *
     * [pkg] 传当前会话的平台包名；读不到就传空 —— [Feature.appliesTo] 会把
     * 空串当成"不在作用域内"，失败方向是"不做"，不是"猜一个然后做"。
     *
     * 设置页/插件页显示状态仍然用单参那个：用户要看的是自己勾了什么，
     * 不是"这一刻在哪能生效"（那会随前台应用跳来跳去，看着像开关自己坏了）。
     */
    fun featureOn(f: Feature, pkg: String?): Boolean =
        Features.isOn(appContext, f) && f.appliesTo(pkg)

    companion object {
        const val LEVEL_FILL_ONLY = 0
        const val LEVEL_NOTIFY = 1
        const val LEVEL_POLL = 2

        const val DEFAULT_PERSONA = """你是一个真实的人在手机上聊天。

说话要求：
- 短句，一次只说一件事，不要分点罗列
- 不用书面语，不用"首先/其次/综上"这类词
- 不用连串感叹号，不卖萌，不用表情符号
- 不说客套话，不重复对方刚说过的话
- 不确定的事就说不知道，绝不编造
- 只输出对方会看到的那句话，不要任何解释、引号或前缀"""

        private const val KEY_LEVEL = "level"
        private const val KEY_HOURLY_CAP = "hourly_cap"
        private const val KEY_BURST = "burst"
        private const val KEY_COOLDOWN_MIN = "cooldown_min"
        private const val KEY_GAP_SEC = "gap_sec"
        private const val KEY_BATCH_SIZE = "batch_size"
        private const val KEY_DEMO_MAX_SENDS = "demo_max_sends"
        private const val KEY_DEMO_MAX_MINUTES = "demo_max_minutes"
        private const val KEY_DRILL = "drill_mode"
        private const val KEY_DRILL_NUDGE = "drill_nudge"
        private const val KEY_IME_EXPANDED = "ime_expanded"
        private const val KEY_IME_PAGE = "ime_page"
        private const val KEY_TALK_STYLE = "talk_style"
        private const val KEY_SCENE_MODE = "scene_mode"
        private const val KEY_GREETINGS = "greeting_lines"

        /** 常用短语（输入法面板一键插入）。 */
        private const val KEY_QUICK_PHRASES = "quick_phrases"
        private const val KEY_GREETING_ON = "greeting_enabled"
        private const val KEY_GREETING_CURSOR = "greeting_cursor"
        private const val KEY_GREETING_MULTI = "greeting_multi"
        private const val KEY_GREETING_M1 = "greeting_multi_1"
        private const val KEY_GREETING_M2 = "greeting_multi_2"
        private const val KEY_GREETING_M3 = "greeting_multi_3"
        private const val KEY_GREETING_M4 = "greeting_multi_4"
        private const val KEY_GREETING_M5 = "greeting_multi_5"

        /** 多发开场白的槽位数。**只此一份** —— UI 按它建框，getter 按它读。 */
        const val GREETING_MULTI_SLOTS = 5
        private const val KEY_REJOIN_GREETINGS = "rejoin_greeting_lines"
        private const val KEY_REJOIN_GREETING_CURSOR = "rejoin_greeting_cursor"

        /** 固定回复库：开了就轮换用库里的句子，**不调模型**（BOSS 这类"把人引到微信"的场景）。 */
        private const val KEY_FIXED_REPLY = "fixed_reply_lines"
        private const val KEY_FIXED_REPLY_CURSOR = "fixed_reply_cursor"
        private const val KEY_BOSS_SEARCH_KEYWORDS = "boss_search_keywords"
        private const val KEY_BURST_CHANCE = "burst_chance"
        private const val KEY_BURST_MAX = "burst_max"
        private const val KEY_BURST_GAP = "burst_gap_seconds"

        // 回完主动提问
        private const val KEY_ASK = "ask_after_reply"
        private const val KEY_ASK_CHANCE = "ask_chance"
        private const val KEY_ASK_GAP = "ask_gap_minutes"
        private const val KEY_ASK_AT = "ask_last_at"
        private const val KEY_ASK_LINES = "ask_lines"
        private const val KEY_ENERGY_LOCKED = "energy_locked"
        private const val KEY_TIME_OF_DAY = "time_of_day"
        private const val KEY_ENERGY_VALUE = "energy_locked_value"
        private const val KEY_TARGET_PKGS = "target_pkgs"
        private const val KEY_LLM_URL = "llm_url"
        private const val KEY_LLM_KEY = "llm_key"
        private const val KEY_LLM_MODEL = "llm_model"
        private const val KEY_LLM_PROXY = "llm_proxy"
        private const val KEY_REPORT_ON = "report_on"
        private const val KEY_REPORT_URL = "report_url"
        private const val KEY_REPORT_NO = "report_no"
        private const val KEY_REPORT_LAST_SENT = "report_last_sent_at"
        private const val KEY_HELP_URL = "help_url"
        private const val KEY_HELP_KEY = "help_key"
        private const val KEY_HELP_MODEL = "help_model"
        private const val KEY_DEVICE_ID = "device_id"
        private const val KEY_UPDATE_URL = "update_url"
        private const val KEY_DISCOVERED_RELAY = "discovered_relay_url"
        private const val KEY_DISCOVERY_TRY_AT = "discovery_try_at"
        private const val KEY_DISCOVERY_OK_AT = "discovery_ok_at"

        /**
         * 默认引导地址（GitHub 仓库为公开仓库）。
         * 第一路 jsDelivr 国内一般可达；第二路 fastly 是它的另一 POP；
         * 第三路 GitHub raw 直连兜底。只在 distribution.json 没配 bootstrap 时用。
         */
        val DEFAULT_BOOTSTRAP = listOf(
            "https://cdn.jsdelivr.net/gh/AshamedNight/FH.ideal-system@main/bootstrap.json",
            "https://fastly.jsdelivr.net/gh/AshamedNight/FH.ideal-system@main/bootstrap.json",
            "https://raw.githubusercontent.com/AshamedNight/FH.ideal-system/main/bootstrap.json",
        )
        private const val KEY_UPDATE_AUTO = "update_auto"
        private const val KEY_UPDATE_AUTO_INSTALL = "update_auto_install"
        private const val KEY_UPDATE_CHECKED = "update_checked_at"
        private const val KEY_UPDATE_NOTIFIED = "update_notified_code"
        private const val KEY_CLIPBOARD_ONLY = "clipboard_only"
        private const val KEY_CLIPBOARD_AUTO = "clipboard_auto"
        private const val KEY_MORNING_LINES = "morning_lines"
        private const val KEY_CHAT_LOG = "chat_log_enabled"
        private const val KEY_LAST_CLIP_DRAFT = "last_clip_draft"
        private const val KEY_LLM_CALLS = "llm_calls"
        private const val KEY_LLM_TOKENS_IN = "llm_tok_in"
        private const val KEY_LLM_TOKENS_OUT = "llm_tok_out"
        private const val KEY_PERSONA = "persona"
        private const val KEY_PERSONA_JSON = "persona_json"
        private const val KEY_BANNED = "banned"
        private const val KEY_MAX_CHARS = "max_chars"
        private const val KEY_MAX_CHARS_MIGRATED = "max_chars_migrated"
    }
}
