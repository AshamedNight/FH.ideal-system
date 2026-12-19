package com.autoreply.app.core

import android.content.Context

/**
 * 功能分组。页面上按这个顺序排版，"回复增强"在前是因为它最常被调。
 */
enum class FeatureGroup(val label: String, val note: String) {
    REPLY("回复增强", "决定这条回复长什么样"),
    INPUT("输入方式", "决定话用什么形式进到聊天框"),
    TOOL("工具", "平时偶尔翻一下的页面"),
    BOSS(
        "BOSS 直聘",
        "只对 `com.hpbr.bosszhipin` 生效的一整套；插件页收成**一个总开关**，" +
            "点开即整套启用，默认全关。换到别的平台一律不生效 —— 把它的包名填进「目标应用」也一样。",
    ),
    WUBA(
        "58同城",
        "只对 `com.wuba`（58同城）生效的一整套；插件页收成**一个总开关**，" +
            "默认全关。换到别的平台一律不生效 —— 把它的包名填进「目标应用」也一样。",
    ),
    DEBUG("调试", "出问题时才用"),
}

/**
 * 一个可开关的功能。
 *
 * 这里的每一项都满足三个条件，缺一个就不该放进来：
 *
 * 1. **关掉是安全的**。关掉之后行为退化，但不会坏 —— 比如「主动提问」关掉只是不追问，
 *    回复照旧生成。像「填进输入框」这种关掉就什么都不剩的，不在这里，它是核心。
 * 2. **用户能感知到差别**。这一项关掉后，首页或输入法面板上会少一个东西、或者
 *    语气会变。感知不到的开关只是给人添负担。
 * 3. **只影响自己**。它不改变"发送由你按"这个前提，也不绕过节奏护栏。
 *    唯一的例外是 [Feature.DEMO]：它就是为了"替人按发送"而存在的，
 *    所以它默认关、有独立确认、有写死的条数与时长上限。
 *    「演示」之外任何一项都不许碰发送 —— 新增功能时先看这一条。
 *
 * [needs] 用来表达"关了 A，B 就无从谈起"。界面上会把 B 一起灰掉，
 * 而不是留一个开着却没反应的开关 —— 后者比没有开关更让人困惑。
 *
 * [actsForYou] 标记"这一项会替你对外做一个动作"（发消息、发起/同意换微信）。
 * 这类项的**三档预设一律不打开它**：预设是"我要把所有能力打开"，
 * 不是"我同意让这个 App 替我说话、替我交微信号"。只能单独点开。
 */
enum class Feature(
    /** 存在 SharedPreferences 里的 key。**一旦发布就不能改**，改了等于所有用户的设置被重置。 */
    val id: String,
    val group: FeatureGroup,
    val title: String,
    /** 它做什么。写"什么时候会用到它"，不写"它是什么"。 */
    val desc: String,
    /** 关掉之后会怎样。这句必须具体，否则用户不敢关。 */
    val offNote: String,
    val onByDefault: Boolean = true,
    val needs: Feature? = null,
    /** 会替用户对外做一个动作。见类头的说明。 */
    val actsForYou: Boolean = false,
) {
    // ---- 回复增强 ----

    GREETING(
        "greeting", FeatureGroup.REPLY,
        "开场白库",
        "对方刚开聊、还没说什么时，用库里存好的那几句起头。不花 token。",
        "开场也交给模型写，同一批人会收到各不相同的一句。二次招呼话术不受影响。",
    ),
    ASK(
        "ask", FeatureGroup.REPLY,
        "主动提问",
        "回完顺口问一句，把话头递回去。对方喊累或难受时会自动关掉。",
        "只接话不追问。聊得下去，但每轮都得靠对方起头。",
    ),
    BURST(
        "burst_split", FeatureGroup.REPLY,
        "分段连发",
        "偶尔把一句话拆成两三条发（真人常这样）。按概率触发；下一句多久出现可在设置里调（默认 8 秒）。",
        "永远一句话一条。更干净，也更像在念稿。",
    ),
    REENGAGE(
        "reengage", FeatureGroup.REPLY,
        "破冰回访",
        "面板上的「破冰」按钮：最后一句是我说的、对方没回时，手动换一句新话头。",
        "面板上不显示「破冰」。对方不接，这个会话就停在那儿。",
    ),
    FOLLOWUP(
        "followup", FeatureGroup.REPLY,
        "跟进提醒",
        "记住「明天面试」这类事，第二天主动问结果。",
        "不记事。说过的事不会再被提起。",
        needs = ASK,
    ),

    // ---- 输入方式 ----

    VOICE_BAR(
        "voice_bar", FeatureGroup.INPUT,
        "语音条",
        "按「按住说话」发语音。靠长时间按住模拟，不需要真的说话。",
        "只有文字。有些平台语音的回复率高得多。",
    ),
    VOICE_TEXT(
        "voice_text", FeatureGroup.INPUT,
        "语音转文字",
        "对着手机说，转成文字填进输入框。识别在你的手机上做，不上传。",
        "面板上的麦克风按钮会消失，只能手打。",
    ),
    /**
     * 模拟打字：一句话分成 1~3 个字一小段，隔几十到几百毫秒写一段进输入框。
     *
     * 为什么默认开：整句 `commitText` 一次上屏对平台是"瞬间出现一整段"，
     * 和人打字时的逐段出现差别很大；金币付费聊天平台的风控最容易抓这种形态。
     * 关掉就退回一次写完整句（快，但看起来更像脚本）。
     * 只影响**输入法通道**（输入框不在无障碍树里的平台）；写完仍由你点发送。
     */
    TYPING_SIM(
        "typing_sim", FeatureGroup.INPUT,
        "模拟打字",
        "一句话分几段写进输入框：有快有慢、带标点停顿，像人在打字。写完仍由你点发送。",
        "整句一次写进输入框（更快，但平台看到的是瞬间整段上屏）。",
    ),
    // 「复制即触发」不在这里：设置页「剪贴板」已经有一个开关，两处各一个就是
    // 两个开关管一件事 —— 用户永远搞不清哪个生效。插件页只收**原本没有开关**的功能。
    MORNING(
        "morning", FeatureGroup.INPUT,
        "早安",
        "昨天聊过、今天还没说话的人，点一下填一句早安进草稿。",
        "话题页不显示早安入口。",
    ),

    // ---- 工具 ----

    DATA_QA(
        "data_qa", FeatureGroup.TOOL,
        "问一句",
        "用本机数据回答「这周回了多少条」「哪个平台回复率高」。答案来自 SQL，不是模型编的。",
        "首页不显示这个入口。",
    ),
    MEMORY(
        "memory", FeatureGroup.TOOL,
        "记忆",
        "看她提过什么、哪些话被用过。可以逐条删。",
        "设置页不显示记忆入口。数据还在，只是没有界面看。",
    ),
    PERSONA(
        "persona_page", FeatureGroup.TOOL,
        "人设",
        "多份人设之间切换、导入导出。",
        "设置页不显示人设入口。当前生效的那份照常工作。",
    ),

    // ---- BOSS 直聘 ----
    //
    // 这一组在插件页合并成一个总开关（点开整套一起启动），底下各项仍保留独立 id：
    // 限制开关决定"BOSS 里让不让模型插手"，固定回复库决定"说什么"，
    // 后两项决定"替你把微信号换过来"，最后一项「搜索并打招呼」走的是另一条路
    //（搜岗位 → 点「立即沟通」）。
    //
    // 为什么整组出厂全关：它们的后果都比"填一句草稿"重一档 ——
    // 固定回复意味着从此不看对方说了什么，换微信意味着把微信号给出去。
    // 默认关，用户自己决定什么时候打开；开也别指望"三档预设"顺手带上（见 [actsForYou]）。
    //
    // 「限制模型调用」也属于这一整套：它只在整套打开时才有意义，所以默认关（不再默认开）。

    BOSS_NO_MODEL(
        "boss_no_model", FeatureGroup.BOSS,
        "限制模型调用",
        "开着时 BOSS 里一次也不调模型：回复只从「固定回复库」那几句里轮换" +
            "（开场白 / 二次招呼库照旧）。库空着，或者「固定回复库」没开，" +
            "这一轮就不生成 —— 绝不偷偷退回聊天模型。",
        "BOSS 里也允许调模型写聊天回复 —— 当前的模型是陪聊风格，放在招聘场景里并不合适。",
        onByDefault = false,
    ),
    FIXED_REPLY(
        "fixed_reply", FeatureGroup.BOSS,
        "固定回复库",
        "回复只从设置里填好那几句轮换取，一次也不问模型 —— 模型地址空着也能跑。",
        "回复交给模型写。库里的句子还在，只是不用。",
        onByDefault = false,
    ),
    EXCHANGE_ASK(
        "exchange_ask", FeatureGroup.BOSS,
        "主动换微信",
        "**演示**发完一条后，点聊天页顶部「换微信」，再在弹窗里点「确认」。对方先发过请求时不点它。",
        "不替你发起。要换微信你自己点，或者用下面那项同意对方的请求。",
        onByDefault = false,
        actsForYou = true,
    ),
    EXCHANGE_ACCEPT(
        "exchange_accept", FeatureGroup.BOSS,
        "同意交换请求",
        "**演示**看到对方发来的「交换微信」卡片时点「同意」。只点同意，永远不点拒绝。",
        "卡片留给你自己处理。拒绝和同意都只能你自己点。",
        onByDefault = false,
        actsForYou = true,
    ),
    BOSS_SEARCH(
        "boss_search", FeatureGroup.BOSS,
        "搜索并打招呼",
        "**演示**开始后先到 BOSS 的搜索框里搜设置好的关键词，再在结果列表里挨个点开岗位、" +
            "对「立即沟通」的岗位打招呼。一个词翻到底就换下一个词。",
        "不碰 BOSS 的搜索。演示照旧只处理已有的未读会话。",
        // 和上面三项同一条硬规则：会替你对外出手（点「立即沟通」= 给招聘方发招呼），
        // 所以必须显式出厂关，三档预设也不会顺手打开它。
        onByDefault = false,
        actsForYou = true,
    ),

    // ---- 58 同城 ----
    //
    // 和 BOSS 那组只共用「岗位搜索关键词」这一份设置；会话回复、固定回复库、换微信
    // 都是 BOSS 专用的话术，不适用于 58。58 点「申请职位」不会进入对话框，
    // 只弹「投递成功」+ 推荐岗位 —— 所以这里只有「搜索并投递」这一项。
    WUBA_SEARCH(
        "wuba_search", FeatureGroup.WUBA,
        "搜索并投递",
        "**演示**开始后先到 58 同城的搜索框里搜设置好的关键词，再在结果列表里挨个点开岗位、" +
            "点详情页底部「申请职位」。投递成功会弹「投递成功」提示页，关掉后换个词继续。",
        "不碰 58 同城的搜索。演示照旧只处理已有的未读会话。",
        // 和 BOSS 搜索同一条硬规则：点「申请职位」= 把简历投给招聘方（对外出手），
        // 所以必须显式出厂关，三档预设也不会顺手打开它。
        onByDefault = false,
        actsForYou = true,
    ),

    // ---- 调试 ----

    DRILL(
        "drill", FeatureGroup.DEBUG,
        "演练模式",
        "不联网、不花额度，用固定几句假话走完整条链路。只看管道通不通。",
        "面板上不显示演练开关。",
    ),
    BATCH(
        "batch", FeatureGroup.DEBUG,
        "连点",
        "一轮处理多个会话。每轮之间仍要你回来看一眼。",
        "首页不显示连点按钮。",
    ),
    DEMO(
        "demo", FeatureGroup.DEBUG,
        "全自动演示",
        "首页多一个「演示」按钮：连着跑多个会话，替你点发送，" +
            "这个平台没有未读了就自动切到下一个平台。只在演示、录像时开。",
        "按钮消失，行为回到连点：只写草稿，发送仍然由你按。",
        // **必须显式写 false。** [onByDefault] 的默认值是 true，
        // 漏掉这一行等于"装完就是开着的" —— 一个会替你发消息的开关，
        // 出厂默认开，这比没有这个功能糟糕得多。
        onByDefault = false,
        actsForYou = true,
    ),
    DUMP(
        "dump", FeatureGroup.DEBUG,
        "抓取调试",
        "把当前界面导成文本，用来调选择器。",
        "「更多」里的调试按钮隐藏。",
    ),
    ;

    /** 显示在开关旁边的分组标题用的短名。 */
    val groupLabel: String get() = group.label

    /**
     * 这一项只在哪些平台包名下算"开着"。`null` = 不限平台。
     *
     * 目前只有 [FeatureGroup.BOSS] 与 [FeatureGroup.WUBA] 受限：BOSS 组做的是"把人引到微信"、
     * 58 组做的是"把简历投给招聘方"，换到交友平台上直接用同一批话术/动作就是骚扰。
     * 所以它们**绑死在各自平台**：不是"默认只对某个平台开"，是"别的平台一律不开"。
     *
     * 判断一律走 [appliesTo]，不要在调用点自己写 `pkg == "com.hpbr.bosszhipin"` ——
     * 那种写法散在四处，改一次要全局搜。见 [Features.BOSS_PKGS] / [Features.WUBA_PKGS]。
     */
    val scopePkgs: Set<String>?
        get() = when (group) {
            FeatureGroup.BOSS -> Features.BOSS_PKGS
            FeatureGroup.WUBA -> Features.WUBA_PKGS
            else -> null
        }

    /**
     * 当前平台算不算这一项的作用域内。
     *
     * **包名读不到（空串）时返回 false**，这是故意的：读不到就说明我们不知道
     * 现在停在哪，那时候"猜它是 BOSS"比"什么都不做"危险得多。
     */
    fun appliesTo(pkg: String?): Boolean {
        val scope = scopePkgs ?: return true
        if (pkg.isNullOrBlank()) return false
        return pkg in scope
    }
}

/**
 * 插件开关的读写。
 *
 * 单独一个 SharedPreferences 文件而不是塞进 [AppConfig]：
 * 一是这里的默认值是"按功能定"的，混进 AppConfig 会写成一串 `getBoolean(KEY_X, true/false)`，
 * 加一项要改三处；二是卸载重装时这一份可以单独清掉而不影响模型配置。
 *
 * **不做版本迁移**：新增功能时 [onByDefault] 就是它的初始值，老用户升级后
 * 拿到的也是这个默认值 —— 不存在"新功能悄悄关掉"或"新功能强行打开"的问题。
 * 这也意味着以后改某项的 onByDefault 对已升级的用户无效，那是对的：
 * 用户点过的开关不该被升级覆盖。
 */
object Features {

    /** 见 [Feature.scopePkgs]。放在这里而不是散在调用点，改一处全局生效。 */
    val BOSS_PKGS = setOf("com.hpbr.bosszhipin")
    val WUBA_PKGS = setOf("com.wuba")

    private const val SP_NAME = "features"

    /**
     * 内存缓存：一局回复里会问十几次"这个开没开"，
     * 每次都走 SharedPreferences 虽然不慢，但没必要。
     *
     * 缓存的失效点只有一个 —— [set] 自己。**别在别处直接改这个 SP 文件**，
     * 否则缓存会和磁盘分叉，表现是"开关点了没反应，重启才生效"。
     */
    private var cache: BooleanArray? = null

    private fun load(ctx: Context): BooleanArray {
        val all = Feature.values()
        val sp = ctx.applicationContext.getSharedPreferences(SP_NAME, Context.MODE_PRIVATE)
        return BooleanArray(all.size) { i ->
            sp.getBoolean(all[i].id, all[i].onByDefault)
        }
    }

    fun isOn(ctx: Context, f: Feature): Boolean {
        val c = cache ?: load(ctx).also { cache = it }
        // 缓存是首次加载时按当时的 Feature 枚举长度建的；理论上不会错位
        // （枚举在编译期固定），但拿 ordinal 直接索引，越界会崩 —— 兜一层。
        return c.getOrNull(f.ordinal) ?: f.onByDefault
    }

    fun set(ctx: Context, f: Feature, on: Boolean) {
        val sp = ctx.applicationContext.getSharedPreferences(SP_NAME, Context.MODE_PRIVATE)
        val editor = sp.edit().putBoolean(f.id, on)
        // 关掉 A 时把依赖 A 的也一起关掉：留着"开着但没反应"的开关比没有更糟。
        // 必须同步落盘，不能只改内存缓存 —— 否则重启 App 后依赖项会悄悄变回开启。
        val next = (cache ?: load(ctx).also { cache = it }).copyOf()
        next[f.ordinal] = on
        if (!on) {
            Feature.values().forEach { other ->
                if (other.needs == f) {
                    next[other.ordinal] = false
                    editor.putBoolean(other.id, false)
                }
            }
        }
        // 反过来：要开 B 而它依赖的 A 关着，就把 A 一起打开。
        // 用户点的是"我要用这个"，不是"我要一份自相矛盾的配置"。
        // 先取到局部变量再判空：`f.needs` 是属性访问，靠 smart cast 虽然能过，
        // 但以后谁给它加个自定义 getter 就会静默变成编译错误。局部变量没有这个问题。
        val need = f.needs
        if (on && need != null && !next[need.ordinal]) {
            next[need.ordinal] = true
            editor.putBoolean(need.id, true)
        }
        editor.apply()
        cache = next
    }

    /** 界面用：这一项现在能不能点。依赖关着就灰掉。 */
    fun available(ctx: Context, f: Feature): Boolean =
        f.needs?.let { isOn(ctx, it) } ?: true

    fun countOn(ctx: Context): Int = Feature.values().count { isOn(ctx, it) }

    /**
     * 三档方案。
     *
     * 存在的理由很直接：16 个开关逐个点，没人愿意。而"我只是想回个话"
     * 和"我要全套"之间差的不是一两个开关，是一整个使用场景。
     */
    enum class Preset(val label: String, val note: String) {
        MINIMAL("基础", "只留三样：开场白、主动提问、语音转文字。够回话，不打扰。"),
        DAILY("日常", "默认那一套。工具、调试和「会替你做动作」的项都收起来。"),
        ALL(
            "全开",
            "调参、试新功能时用。**会替你做动作的那几项不会被一起打开** —— " +
                "它们替你发消息、替你交微信号，只能单独开；你已经单独开着的保持不动，" +
                "不会被「全开」顺手关掉。",
        ),
    }

    fun presetOn(p: Preset, f: Feature): Boolean = when (p) {
        Preset.MINIMAL -> f == Feature.GREETING || f == Feature.ASK || f == Feature.VOICE_TEXT
        // 「日常」= 出厂默认那一套。写成 `group != DEBUG` 会把 BOSS 那三项也打开：
        // 它们出厂是关的，用户点一次预设就多了一个替他交微信的开关。
        Preset.DAILY -> f.group != FeatureGroup.DEBUG && f.onByDefault && !f.actsForYou
        // 「全部开启」是"我要把所有能力打开"，不是"我同意让这个 App 替我说话"。
        // 把它一起开掉，用户点一次预设就多了一个会自己发消息的开关 ——
        // 这种"顺手打开的危险项"是所有事故里最常见的一种。
        Preset.ALL -> !f.actsForYou
    }

    /**
     * 「全开」专用：会替你出手的项（`actsForYou`）**保持用户当前的开或关**，不改。
     *
     * 为什么不能沿用 `presetOn` 直接写 false：用户已经单独打开的演示、搜索并打招呼、
     * 换微信，点一次「全开」就被顺手关掉 —— 按钮名字写着"全开"，实际做的却是"关掉
     * 我特意开的那几项"，既看不懂也容易误关掉正在跑的演示。
     *
     * 「全开」的底线仍是"绝不替用户打开危险项"：关着的保持关着，只保留已经开着的。
     * 其它两档（基础 / 日常）是"收起来"，照旧把 `actsForYou` 关掉。
     */
    fun presetKeeps(p: Preset, f: Feature): Boolean =
        p == Preset.ALL && (f.actsForYou || f.group == FeatureGroup.BOSS)

    /** 界面用：当前配置是否正好等于这一档（「全开」下已开着的危险项不算不一致）。 */
    fun presetMatches(ctx: Context, p: Preset): Boolean =
        Feature.values().all { f ->
            presetKeeps(p, f) || isOn(ctx, f) == presetOn(p, f)
        }

    fun applyPreset(ctx: Context, p: Preset) {
        val sp = ctx.applicationContext.getSharedPreferences(SP_NAME, Context.MODE_PRIVATE)
        val all = Feature.values()
        val before = cache ?: load(ctx).also { cache = it }
        val next = BooleanArray(all.size)
        val e = sp.edit()
        all.forEachIndexed { i, f ->
            // 会替你出手的项在「全开」下保持原样：不清掉已经打开的，也不打开关着的。
            val on = if (presetKeeps(p, f)) before[i] else presetOn(p, f)
            next[i] = on
            e.putBoolean(f.id, on)
        }
        e.apply()
        cache = next
    }

    /** 整套开关：一次把某一组的全部项设成开/关（插件页 BOSS 组的总开关走这里）。 */
    fun setGroup(ctx: Context, group: FeatureGroup, on: Boolean) {
        Feature.values().filter { it.group == group }.forEach { set(ctx, it, on) }
    }

    /** 测试与"恢复出厂"用：清掉所有开关，回到各项自带默认值。 */
    fun reset(ctx: Context) {
        ctx.applicationContext.getSharedPreferences(SP_NAME, Context.MODE_PRIVATE)
            .edit().clear().apply()
        cache = null
    }
}
