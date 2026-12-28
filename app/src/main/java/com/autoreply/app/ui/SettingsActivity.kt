package com.autoreply.app.ui

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.os.Bundle
import android.text.InputType
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.RadioButton
import android.widget.RadioGroup
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import com.autoreply.app.R
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.Feature
import com.autoreply.app.core.diag.Diag
import com.autoreply.app.core.diag.RunLog
import com.autoreply.app.core.llm.GreetingHooks
import com.autoreply.app.core.llm.SceneMode
import com.autoreply.app.core.llm.TalkStyle
import com.autoreply.app.core.log.ChatLogStore
import com.autoreply.app.core.persona.PersonaLoader
import com.autoreply.app.core.persona.PersonaPresets
import com.autoreply.app.core.update.UpdateChecker
import com.autoreply.app.platform.PlatformCatalog
import com.autoreply.app.platform.Profiles
import com.autoreply.app.platform.surface.ProfileFingerprintStore
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/** 导出聊天记录的系统「保存到文件」请求码。 */
private const val REQ_EXPORT_CHATLOG = 4001

/**
 * 导出**运行日志**的请求码（和聊天记录是两码事）。
 *
 * 面板上只画 4 行，真出问题时用户截下来的永远是最后 4 行 —— 而"卡在哪一步"
 * 要看的是 40 行。`files/log/run-*.log` 里一行不落全都有，但它在 App 私有目录里，
 * 没有这个按钮就只能靠排查者自己想办法把它掏出来（2026-12-12 就是这么卡住的）。
 */
private const val REQ_EXPORT_RUNLOG = 4002

/**
 * 设置页。
 *
 * 全部用代码搭 UI 而不是 XML：这些字段会随需求频繁增删，
 * 集中在一个文件里改比在 layout 和代码之间来回跳更快，也不会漏改 id。
 *
 * 视觉与首页共用同一套 token（[R.style.TextDisplay] / [R.style.TextNote] /
 * [R.style.PrimaryButton] / [R.style.OutlineButton] / [R.drawable.bg_input]）。
 * 想让两页不像两个 App，就必须共用同一组地基，而不是各写各的 setTextSize。
 */
class SettingsActivity : Activity() {

    private lateinit var config: AppConfig
    private val inputs = LinkedHashMap<String, EditText>()
    private lateinit var levelGroup: RadioGroup

    /**
     * 「目标应用」自动检测出的已装内置平台勾选框（包名 → CheckBox）。
     * 保存时以勾选框 + 手填框合并为准；取消勾选必须真的生效，不能只看手填框。
     */
    private val platformChecks = LinkedHashMap<String, CheckBox>()

    /** 导出时先把全文拿在手里，等系统对话框回来再写给用户选的 URI。 */
    private var pendingExport = ""

    /**
     * 段落编号。这一页有十几段，编号比加粗更能让人知道"读到哪儿了"，
     * 也是这套纸感设计里唯一的序号系统 —— 不用在调用处手写 01/02。
     */
    private var sectionIndex = 0

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        config = AppConfig(this)

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(22), dp(20), dp(36))
        }

        // 顶栏：和首页同一套骨架（等宽小标签 + 一条深线 + 27sp 标题）
        root.addView(mono("SETTINGS · 设置"))
        root.addView(View(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(1)
            ).apply { topMargin = dp(8) }
            setBackgroundColor(getColor(R.color.ink))
        })
        root.addView(TextView(this).apply {
            text = "设置"
            setTextAppearance(R.style.TextDisplay)
            setPadding(0, dp(16), 0, 0)
        })
        root.addView(TextView(this).apply {
            text = "改完点最下面的「保存」。只存在本机，不上传。"
            setTextAppearance(R.style.TextNote)
            setPadding(0, dp(8), 0, 0)
        })

        // ---- 顶部摘要 ----
        //
        // 这页有十几段，改完常常忘了"现在生效的到底是哪一套"。把最常查的四项摊在最上面：
        // 模型、几个平台、哪份人设、开场白几条。只读，不跳转 —— 它是"体检结果"，不是入口。
        val summary = summaryCard()
        root.addView(summary)

        // ---- 高级调参容器（默认收起，最后才挂到页面上）----
        //
        // 时段 / 说话风格 / 精力 / 节奏护栏都是"一年调两次"的东西。
        // 常驻在上面会把每天要用的（开场白、人设、禁止词）挤到屏幕外。
        val adv = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            visibility = View.GONE
        }

        // 模型挪到最上面（2026-11-27）：装完第一步就是填它，原来在第 5 段，
        // 前面隔着风险档位/目标应用/节奏护栏/演练模式四段，很多人以为"没有填模型的地方"。
        root.addView(section("模型"))
        // 分发版：接口与凭据由 assets/distribution.json 内置，界面上不给看、不给改、不给复制。
        // 只显示一个只读的设备编号 —— master 调额时要靠它认领这台机器。
        if (config.distributionEnabled) {
            root.addView(note("这一版已内置接口地址和授权，无需填写，也不能查看或修改。\n真实 Key 在中转服务器上，本机没有。"))
            root.addView(note("本机编号（给分发方调每日额度用）：\n${config.deviceId}"))
            root.addView(note("分发版不开代理：成员手机不挂任何 VPN 或代理，直接连公网中转。"))
        } else {
            root.addView(field("llmBaseUrl", "接口地址", config.llmBaseUrl, InputType.TYPE_TEXT_VARIATION_URI))
            root.addView(field("llmApiKey", "API Key", config.llmApiKey, InputType.TYPE_TEXT_VARIATION_PASSWORD))
            root.addView(field("llmProxy", "代理（可选）", config.llmProxy, InputType.TYPE_TEXT_VARIATION_URI))
            root.addView(note("代理只作用于「发往模型接口」的请求，目标 App 的流量不经过它 —— 所以不必为此打开手机的系统级 VPN。\n例：http://127.0.0.1:7890 或 socks5://127.0.0.1:1080（Termux 里跑的代理填这里）。走电脑中转时留空。"))
            root.addView(note("接口地址填 mock = 本地假模型，不联网、不用 Key，只能验证管道。\n若要连需要翻墙的模型，也可改成电脑中转：http://电脑内网IP:8787/v1 （见 tools/model-relay.py）"))
            // 模型名也只给开发版改：分发包里成员改成一个上游不认的名字，
            // 报错是「模型不存在」，看着像中转坏了。固定值在 distribution.json 的 model。
            root.addView(field("llmModel", "模型名", config.llmModel, InputType.TYPE_CLASS_TEXT))
        }

        // 问答助手单独配（可选）。放在模型段后面而不是页尾：用户是从助手的
        // "还没配模型"那句话被引过来的，他会在这一带找，不会滑到底。
        if (!config.distributionEnabled) {
            root.addView(section("问答助手（可选）"))
            root.addView(note(
                "首页「问助手」用的模型。三项都留空 = 先用这个安装包里内置的（自己出包时才有），" +
                    "没有内置值就复用上面那一套 —— 什么都不填也能用。\n" +
                    "为什么值得单独配一个 Key：助手每问一次都会带上几千字说明书和最近的操作记录，是真的吃额度；" +
                    "和生成回复共用一个 Key 时，问多了会先让回复那边报「被限流」，" +
                    "而这条链隔着三层，很难想到是助手吃掉的。"
            ))
            root.addView(field("helpBaseUrl", "接口地址（留空=内置/复用）", config.helpBaseUrl, InputType.TYPE_TEXT_VARIATION_URI))
            root.addView(field("helpApiKey", "API Key（留空=内置/复用）", config.helpApiKey, InputType.TYPE_TEXT_VARIATION_PASSWORD))
            root.addView(field("helpModel", "模型名（留空=内置/复用）", config.helpModel, InputType.TYPE_CLASS_TEXT))
        }

        root.addView(section("运行数据（可选）"))
        root.addView(
            check("上报运行状况（正常只发心跳，出错才发现场）", config.reportOn) {
                config.reportOn = it
            }
        )
        // 短号必须显示出来，否则分发时"这个号是谁"永远对不上人。
        // 号是服务端发的：客户端自己生成的 deviceId 两台机可以重名，
        // 而短号一旦分配就不再变、也不复用。
        val reportNo = config.reportNo
        root.addView(note(
            if (reportNo > 0) {
                "本机编号 #%02d —— 让用户把这行报给你，就能在面板上对到这台机".format(reportNo)
            } else {
                "本机编号：还没上报成功过（点下面的「测试上报一次」就会分配）"
            }
        ))
        root.addView(note(
            "心跳每 60 秒一条、几十字节：只说「还活着、在跑什么、回过多少条」，不发聊天内容。\n" +
                "出错时才发一份现场：当时的输入框位置、发送落点、卡在哪一步、" +
                "无障碍树摘要（消息正文换成字数）。\n\n" +
                "为什么需要它：这类故障（卡住、点了没发出去）在手机上只留四行日志，滚掉就没了，" +
                "而失败现场只在那一刻存在 —— 事后翻日志永远拼不回来。\n" +
                "关掉之后分发方看不到这台设备，出问题只能靠你描述。"
        ))
        if (!config.distributionEnabled) {
            root.addView(
                field(
                    "reportUrl",
                    "上报地址（留空=关闭）",
                    config.reportUrlOverride,
                    InputType.TYPE_TEXT_VARIATION_URI,
                )
            )
        }
        root.addView(action("测试上报一次") {
            // 先把框里的地址落进配置再发 —— 不然「填了地址、没点保存、点测试」
            // 会报"没有上报地址"，看起来像功能坏了，其实只是没保存
            if (!config.distributionEnabled) config.reportUrlOverride = textOf("reportUrl")
            val url = config.reportUrl
            Toast.makeText(
                this@SettingsActivity,
                "正在上报：${url.ifBlank { "（没配地址）" }}",
                Toast.LENGTH_SHORT,
            ).show()
            Diag.beatOnce(this@SettingsActivity, config) { msg ->
                Toast.makeText(this@SettingsActivity, msg, Toast.LENGTH_LONG).show()
                android.util.Log.i("AutoReply", "测试上报：$msg")
            }
        })

        root.addView(section("风险档位"))
        root.addView(note("档位决定程序能自动做到哪一步。发送永远由你点，任何档位都不会替你发。"))

        levelGroup = RadioGroup(this).apply { orientation = RadioGroup.VERTICAL }
        addLevel(AppConfig.LEVEL_FILL_ONLY, "L0 只填不发",
            "你自己停在聊天页，程序把草稿填进输入框。零自动点击。")
        addLevel(AppConfig.LEVEL_NOTIFY, "L1 通知驱动（推荐）",
            "收到新消息通知时才点开那一个会话，填好草稿等你发送。每条 1 次自动点击。")
        addLevel(AppConfig.LEVEL_POLL, "L2 列表轮询（不建议）",
            "主动扫会话列表找未读，每条 3~5 次点击。自动化特征最明显，风险显著更高。")
        root.addView(levelGroup)

        root.addView(section("目标应用"))
        // 自动检测本机已装的内置平台（profiles.json 里的真实平台，沙盒假平台不算）。
        // 不用再一个一个背包名：勾一个 = 只运行这一个；勾多个 = 一起运行。
        val installedPlatforms = PlatformCatalog.installed(this)
        val chosenNow = config.targetPackages.toSet()
        if (installedPlatforms.isEmpty()) {
            root.addView(note("没检测到本机已装的内置平台（确认目标 App 已安装；也可以在下面手填包名）。"))
        } else {
            root.addView(note("自动检测到本机已装 ${installedPlatforms.size} 个内置平台：勾一个 = 只运行这一个；勾多个 = 这些平台一起运行（哪个在前台/来通知就处理哪个）。"))
            installedPlatforms.forEach { e ->
                val cb = check("${e.label}（${e.pkg}）", e.pkg in chosenNow) {}
                platformChecks[e.pkg] = cb
            }
        }
        root.addView(note("运行目标勾选后需保存；全部不勾且手填为空时，所有内置平台都是目标。版本确认与撤销立即生效，不改变运行目标。"))
        val versions = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        root.addView(versions)
        refreshers.add { refreshVersions(versions) }
        // 手填框只留「已装内置平台之外」的包名：否则取消勾选的平台还留在框里，
        // 保存时又被合并回去，勾选框形同虚设。
        val installedPkgSet = installedPlatforms.map { it.pkg }.toSet()
        val manualTargets = config.targetPackages.filter { it !in installedPkgSet }
        root.addView(mono("其他包名（可选，一行一个；上面已装的内置平台不用再填）").apply {
            setPadding(0, dp(10), 0, dp(4))
        })
        root.addView(multi("targetPackages", manualTargets.joinToString("\n"), 2))
        root.addView(note("内置平台来自安装包里的 profiles.json；清单外 / 分身的包名才需要手填。一个都不勾且手填为空 = 所有内置平台都算目标。"))

        adv.addView(section("节奏护栏"))
        adv.addView(field("hourlyCap", "每小时最多处理（条）", config.hourlyCap.toString(), InputType.TYPE_CLASS_NUMBER))
        adv.addView(field("burstLimit", "连续处理多少条后长冷却", config.burstLimit.toString(), InputType.TYPE_CLASS_NUMBER))
        adv.addView(field("cooldownMinutes", "长冷却时长（分钟，≥3）", config.cooldownMinutes.toString(), InputType.TYPE_CLASS_NUMBER))
        adv.addView(field("minGapSeconds", "两条之间最短间隔（秒，≥30；演示不受它约束）", config.minGapSeconds.toString(), InputType.TYPE_CLASS_NUMBER))
        adv.addView(field("batchSize", "连点一次处理几个（≤20）", config.batchSize.toString(), InputType.TYPE_CLASS_NUMBER))
        adv.addView(field("demoMaxSends", "演示最多发几条（≤200）", config.demoMaxSends.toString(), InputType.TYPE_CLASS_NUMBER))
        adv.addView(field("demoMaxMinutes", "演示最长跑几分钟（≤480）", config.demoMaxMinutes.toString(), InputType.TYPE_CLASS_NUMBER))
        adv.addView(note("「演示」会替你点发送，所以有这两道闸。按发出去了几条算，不是按填了几次草稿 —— 失败几次不会把额度耗光。\n条数管「发了多少」，时长管「卡住了多久」：卡住时条数永远不涨，只有时长能收场。\n任何一步做不到（找不到发送按钮、输入框是空的、填不进去）都会立刻停下，原因写在首页的日志里。"))
        adv.addView(note("实际间隔会在最短值上乘 0.7~1.8 的随机系数，不要设成整齐数字。\n这几个值只在「自动触发」时起作用；手动操作只受每小时上限约束，不会被冷却或精力拦住。\n平台报警后的熔断（30 分钟）任何时候都生效，那才是真正需要等的东西。"))
        root.addView(section("演练模式"))
        // 插件「演练模式」只决定输入法面板上有没有那个 chip，**不决定这里生不生效**。
        // 于是有一个很坑的组合：插件关掉后，面板上看不到"演练中"，而这里还勾着，
        // 回复一直是假的。这种"关了一个开关，另一处的行为没跟着停"必须当面说。
        root.addView(
            liveStatus {
                when {
                    // 插件开着时这一行没有存在意义（面板上本来就有开关）。
                    // 每次重算都重新读开关 —— 缓存成 val 的话，从插件页回来还是旧值。
                    config.feature(Feature.DRILL) -> null
                    config.drillMode -> ("插件里「演练模式」关着，但这里还勾着 —— 回复仍然是假的。" +
                        "要么在这儿取消勾，要么去插件页打开它。") to true
                    else -> "插件里「演练模式」关着：输入法面板上没有这个开关，但在这里勾选依然生效。" to false
                }
            }
        )
        root.addView(
            check("演练模式：不调模型、不限速（只测流程）", config.drillMode) { config.drillMode = it }
        )
        root.addView(
            note(
                "开着它：回复按你在「话术管理」里配的问答样例拼出来，不联网、不花 Key 的钱；\n" +
                    "对方说什么，就从样例里找最接近的那条答 —— 不同的话得到不同的回复，\n" +
                    "所以能看出续聊到底有没有接上（固定几句话是测不出来的）。\n" +
                    "每小时上限、连续上限、冷却、精力全部不生效，连点一次最多可设 999 个。\n" +
                    "熔断仍然生效 —— 那是平台真的报警了。\n\n" +
                    "注意：这些内容是真的会发出去的（发送永远由你点），只能用于测试，测完记得关掉。"
            )
        )

        root.addView(action("清除冷却（程序自己歇的那段）") {
            com.autoreply.app.core.guard.PacerGuard(this@SettingsActivity, config).clearCooldown()
            Toast.makeText(this@SettingsActivity, "冷却已清除，可以继续了", Toast.LENGTH_SHORT).show()
        })

        // 熔断是"平台已经报警了"，和冷却（程序自己歇一会儿）性质完全不同。
        // 没有这个出口的话，熔断一落盘就只剩等时间 —— 用户会以为程序坏了，
        // 或者去清 App 数据（那会连带清掉人设、会话记忆）。
        // 所以按钮要有，但必须写清"确认平台恢复正常再用"。
        root.addView(
            note(
                "「熔断」是页面上真的出现了「操作频繁 / 发送失败 / 请完成验证」，" +
                    "程序自己停 30 分钟。不要急着解除 —— 平台还在报警的时候继续发，" +
                    "换来的通常不是恢复，而是更长的限制。"
            )
        )
        root.addView(action("解除熔断（确认平台已恢复正常）") {
            com.autoreply.app.core.guard.PacerGuard(this@SettingsActivity, config).clearHalt()
            Toast.makeText(this@SettingsActivity, "熔断已解除", Toast.LENGTH_SHORT).show()
        })

        root.addView(section("剪贴板交付（抓不到输入框时用）"))
        root.addView(
            check("只生成到剪贴板，不写输入框", config.clipboardOnly) { config.clipboardOnly = it }
        )
        // 复制即触发：把"长按复制"本身变成触发器，省掉回来点面板那一步。
        // 默认关 —— 剪贴板是全局的，不能默认劫持。
        root.addView(
            check("复制她的话就自动生成（读不到消息的平台用）", config.clipboardAuto) {
                config.clipboardAuto = it
            }
        )
        root.addView(note(
            "开着时：在聊天页长按她的消息 → 复制，2 秒内可连续复制多条合并，随后自动生成草稿并尝试填进输入框。\n" +
                "只对读不到消息的平台（他趣、觅友）生效，并由简输入兜底读剪贴板（适配小米等高版本系统）；" +
                "自动过滤网址/长数字订单号/自家草稿，同一句 15 秒内不重复触发。\n" +
                "同时自动记下我方刚写入的话，下一轮模型不再失忆；发送仍然是你自己点。"
        ))
        root.addView(note(
            "通用兜底：读上下文 → 生成 → 放进剪贴板，你回聊天页长按粘贴、再自己点发送。" +
                "比自动填入多一步，但完全不依赖输入框对无障碍/输入法是否可见 —— " +
                "爱聊、他趣这类抓不到输入框或整棵树被摘掉的平台靠它也能用。\n\n" +
                "上下文按顺序取：① 聊天页节点 ② 新消息通知 ③ 剪贴板里你刚复制的对方原话。" +
                "三者都读不到时不会瞎编，会明确告诉你缺什么。\n" +
                "开着它时不会切输入法、不会连点换会话；发送永远是你自己点。"
        ))

        root.addView(section("本机记录"))
        root.addView(
            check("把读到的对话记在本机", config.chatLogEnabled) {
                config.chatLogEnabled = it
            }
        )
        root.addView(body(
            "只记程序真正读到过的内容：你打开过、并触发过读取的会话。"
        ))
        root.addView(body(
            "语音、图片、表情没有文字，记不到；时间戳是程序第一次读到的时间，不是你发出消息的时间。"
        ))
        val logFiles = ChatLogStore.files(this)
        val logSize = ChatLogStore.sizeBytes(this)
        if (logFiles.isEmpty()) {
            root.addView(note("本机还没有记录。"))
        } else {
            // 用户真正关心的只有"有多少、占多大"。filesDir 路径、文件名这些是实现细节，
            // 已经在上一段的说明和导出对话框里，放在这里只会挤掉这一行结论。
            root.addView(note(
                "本机已存 ${logFiles.size} 个文件，约 ${logSize / 1024} KB · 30 天后自动清理"
            ))
            root.addView(action("导出为 txt（选择保存位置）") { exportChatLog() })
            // 14dp 隔开：导出和清空原来紧挨着、长得又一样，误触一次就没了。
            root.addView(View(this).apply {
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, dp(14)
                )
            })
            root.addView(actionGhost("清空本机记录", danger = true) {
                // 原来点了直接清 + Toast，没有回头路。数据在本机、没备份，
                // 这一步必须多问一句 —— 确认框里连"会删几个文件"一起说清。
                AlertDialog.Builder(this)
                    .setTitle("清空本机记录？")
                    .setMessage(
                        "本机存的 ${logFiles.size} 个文件（约 ${logSize / 1024} KB）会全部删除，删了找不回来。\n" +
                            "会话记忆、人设、配置都不受影响。"
                    )
                    .setNegativeButton("不清", null)
                    .setPositiveButton("清空") { _, _ ->
                        ChatLogStore.clear(this)
                        Toast.makeText(this, "已清空聊天记录", Toast.LENGTH_SHORT).show()
                        recreate()
                    }
                    .show()
            })
            root.addView(hint("清空前会让你再确认一次。"))
        }

        // ---- 版本更新（应用内更新）----
        //
        // 2026-12-13：发版一直是「push → CI 出包 → 电脑上下载 → 一台一台 adb 装」。
        // 换到第三台设备之后，最贵的已经不是写代码，是**把包送到那台手机上**。
        // 这一段补的就是最后那一环：设备自己去中转问、自己下、自己弹安装。
        //
        // 为什么更新源是中转而不是 GitHub：手机能不能连 GitHub 不确定（国内网络、
        // 没挂代理），而中转本来就天天在连 —— 「能生成回复」和「能拿到新版本」
        // 合成同一个前提，少一个变量。中转那台机器（Termux / 电脑）连一次就够，
        // 或者你手动把 APK 丢进它的 apk 目录。
        val updateStatus = status(
            if (config.updateUrl.isNotBlank()) {
                "当前版本 ${UpdateChecker.installedName}（#${UpdateChecker.installedCode}）"
            } else {
                // 原来这里写的是「分发版要填 relayUrl，开发版在下面填…」——
                // 那是给写代码的人看的。拿到手机上的人既不知道 relayUrl 是什么，
                // 也没有那个框，他唯一能做的事就是"找给他装 App 的人"。
                "暂时没有可用的更新地址。\n请联系给你装这个 App 的人。"
            },
            config.updateUrl.isBlank(),
        )
        root.addView(section("版本更新"))
        root.addView(updateStatus)

        fun showUpdate(text: String, warn: Boolean) {
            updateStatus.text = text
            updateStatus.setTextColor(getColor(if (warn) R.color.warn else R.color.ink))
        }

        // 查 + 下（后台线程），进度回主线程刷上面那一行。
        // 装包单独一步：它要跳到系统界面上，前两步都成立才走。
        fun fetchThenInstall(autoInstall: Boolean) {
            // 开发版：先把框里刚填的地址落进配置再查。
            // 不这么做的话「填了地址、没点保存、点检查」会拿旧地址去问，
            // 报出来的错跟地址无关（404/连不上），排查方向直接跑偏。
            if (!config.distributionEnabled) {
                val typed = textOf("updateUrl")
                if (typed.isNotEmpty()) config.updateUrlOverride = typed
            }
            if (config.updateUrl.isBlank()) {
                showUpdate("暂时没有可用的更新地址 —— 请让给你装这个 App 的人处理。", true)
                return
            }
            if (!UpdateChecker.canInstall(this)) {
                showUpdate("还差一步：系统还没允许「安装未知应用」。点下面的「去授权」，开完再回来。", true)
            } else {
                showUpdate("正在问服务器有没有新版本…", false)
            }
            val ctx = this
            Thread {
                val latest = UpdateChecker.check(config)
                val failMsg = latest.exceptionOrNull()?.let {
                    "检查失败：${it.message.orEmpty().ifBlank { it.javaClass.simpleName }}"
                }
                runOnUiThread {
                    if (failMsg != null) showUpdate(failMsg, true)
                }
                val l = latest.getOrNull() ?: return@Thread
                if (!l.isNewerThan(UpdateChecker.installedCode)) {
                    runOnUiThread {
                        showUpdate("已是最新（服务器上是 ${l.name} · #${l.code}）", false)
                    }
                    return@Thread
                }
                runOnUiThread {
                    showUpdate("有新版本 ${l.name}（#${l.code} · ${l.size / 1024} KB），正在下载…", true)
                }
                val got = UpdateChecker.download(ctx, config, l) { pct ->
                    // 每 10% 刷一次：太密会在主线程排队，反而看着像卡住
                    if (pct % 10 == 0) {
                        runOnUiThread {
                            showUpdate(
                                "正在下载 ${l.name}（#${l.code}）：$pct%（${l.size / 1024} KB）",
                                true,
                            )
                        }
                    }
                }
                val apk = got.getOrNull()
                if (apk == null) {
                    val e = got.exceptionOrNull()
                    runOnUiThread {
                        showUpdate(
                            "下载失败：${e?.message.orEmpty().ifBlank { e?.javaClass?.simpleName ?: "未知" }}",
                            true,
                        )
                    }
                    return@Thread
                }
                config.updateNotifiedCode = l.code
                runOnUiThread {
                    showUpdate("已下载 ${apk.name}（${apk.length() / 1024} KB）。", false)
                }
                if (!autoInstall) return@Thread
                val ins = UpdateChecker.install(ctx, apk)
                runOnUiThread {
                    ins.onSuccess { msg -> showUpdate("$msg —— 在系统界面上点「安装」", false) }
                        .onFailure { e ->
                            showUpdate(
                                "安装没起来：${e.message.orEmpty().ifBlank { e.javaClass.simpleName }}",
                                true,
                            )
                        }
                }
            }.apply { name = "update-ui"; isDaemon = true }.start()
        }

        // 主操作：一条路就够。原来「检查并下载」和「检查、下载并让系统安装」
        // 并排放在一起且长得一样 —— 用户每次都要先想"这俩差在哪"。
        // 顺序：主操作 → 没授权就先给授权入口 → 其它安装方式（折叠）。
        // 之前折叠块夹在按钮和授权提示中间，读起来像「授权提示属于更多安装方式」。
        root.addView(actionPrimary("检查并下载新版本") {
            fetchThenInstall(autoInstall = false)
        })

        if (!UpdateChecker.canInstall(this)) {
            root.addView(body("系统还没允许「安装未知应用」"))
            root.addView(action("去授权「安装未知应用」") {
                if (!UpdateChecker.openInstallPermission(this)) {
                    Toast.makeText(
                        this,
                        "打不开那一页，请手动去：设置 → 应用 → 本应用 → 安装未知应用",
                        Toast.LENGTH_LONG,
                    ).show()
                }
            })
            root.addView(hint("这是 Android 8 起的硬要求，没有它连安装界面都打不开。开完回来再点上面的「检查并下载」。"))
        }

        root.addView(fold("更多安装方式") {
            LinearLayout(this@SettingsActivity).apply {
                orientation = LinearLayout.VERTICAL
                addView(action("检查、下载并让系统安装") {
                    fetchThenInstall(autoInstall = true)
                })
                addView(hint("由读屏替你点系统安装界面那一下，签名校验和权限列表照旧。"))

                // 已经下好但没装成的包：重启/杀进程之后还留在 filesDir/update 里。
                // 没有这个入口的话，用户只能再走一遍"检查（人家已经是最新）→ 没有新版本"，
                // 然后陷入「明明下过了，装不了」。
                UpdateChecker.pendingApk(this@SettingsActivity)?.let { apk ->
                    addView(note("本机已有一个下载好的包：${apk.name}（${apk.length() / 1024} KB）。"))
                    addView(action("装上这个已经下好的包") {
                        val r = UpdateChecker.install(this@SettingsActivity, apk)
                        Toast.makeText(
                            this@SettingsActivity,
                            r.getOrElse { "装不了：${it.message.orEmpty()}" },
                            Toast.LENGTH_LONG,
                        ).show()
                    })
                }
            }
        })

        root.addView(
            check("自动检查更新（每 6 小时最多一次）", config.updateAutoCheck) {
                config.updateAutoCheck = it
            }
        )
        // 默认关：那毕竟是别人的界面，点错地方我们控制不了。这句要留在按钮旁边。
        root.addView(
            check("装的时候自动点「安装」（读屏代点系统界面）", config.updateAutoInstall) {
                config.updateAutoInstall = it
            }
        )
        root.addView(
            hint("自动检查只查不下：查到新版会在首页/日志里说一句，什么时候装仍由你决定 —— 正在跑演示的时候被顶掉是最烦的。")
        )

        if (!config.distributionEnabled) {
            // 更新地址是给"发这个包的人"填的，普通使用者不该在第一层看到它。
            // 但输入框必须**建好再藏**：save() 从 inputs 读，没建过就会被写成空。
            root.addView(fold("高级设置（分发者填写）") {
                LinearLayout(this@SettingsActivity).apply {
                    orientation = LinearLayout.VERTICAL
                    addView(field(
                        "updateUrl",
                        "更新地址（留空则从「上报地址」推）",
                        config.updateUrlOverride,
                        InputType.TYPE_TEXT_VARIATION_URI,
                    ))
                    addView(hint("完整 URL，指向 /v1/update。分发版忽略这个框 —— 成员设备不该能把更新源改到别处。"))
                    addView(note("现在实际用的是：${config.updateUrl.ifBlank { "（没有）" }}"))
                }
            })
        }

        // ---- 排查：运行日志 ----
        //
        // 面板只画 4 行（多了会把界面挤乱），可真出问题时这 4 行几乎从不够 ——
        // 「44 秒没有任何动作」到底是代码卡住还是进程被系统限速，要看它前面那 40 行。
        // 每行其实都落在 `files/log/run-*.log` 里，但那是 App 私有目录，
        // 没有这个按钮，用户只能截图 4 行，排查全靠猜（2026-12-12 真机）。
        val runLogs = RunLog.files(this)
        val runSize = runLogs.sumOf { it.length() }
        root.addView(section("排查：运行日志"))
        root.addView(body("完整日志按天存在本机，保留最近几天。"))
        root.addView(body(
            "演示或连点出问题时，把导出的 txt 发过来 —— 里面有每一步的点发送坐标、" +
                "那个位置压着什么、心跳间隔，比截图 4 行能说明的事多得多。"
        ))
        if (runLogs.isEmpty()) {
            root.addView(note("本机还没有运行日志（读过屏或用过演示才会写）。"))
        } else {
            root.addView(note("本机有 ${runLogs.size} 个日志文件，共 ${runSize / 1024} KB。"))
            root.addView(actionGhost("导出运行日志") { exportRunLog() })
            root.addView(hint("导出前看一眼：日志里有你发给对方的话。"))
        }

        // ---- 会话记忆（谁是谁）----
        //
        // 和上面的「聊天记录」是两件事：那个存的是逐字对话（默认关），
        // 这个存的是从对话里抽出来的事实（年龄/城市/职业…），只为让模型
        // 换会话、重启之后仍然记得对方是谁。不存原文。
        val memCount = com.autoreply.app.core.memory.SessionStore.sessionCount(this)
        root.addView(section("会话记忆（记住对方是谁）"))
        root.addView(
            note(
                "从对话里抽出的事实：年龄、城市、职业、婚育、诉求、雷区。\n" +
                    "它解决的是「从会话 A 切到 B、再切回 A，消息还在但模型像没见过」——" +
                    "事实不随窗口滚动消失，也不随重启丢失。\n" +
                    "「只存事实，不存聊天原文」；读不到昵称的平台不记（宁可不记，不能串人）。"
            )
        )
        root.addView(note(if (memCount == 0) "目前还没有记录。" else "目前记了 $memCount 个会话。"))
        // 插件关掉时只留说明、不给入口：数据照常在记，只是没有界面看。
        // 不能连记载一起停 —— 用户关的是"这一阵不想翻"，不是"以后别记了"。
        //
        // 这里不用 if/else 各建一套，而是把两样都建出来、让 onResume 决定显隐：
        // 用户从插件页把「记忆」打开后退回来，入口必须立刻出现，
        // 否则他看到的还是"关着"那一句，会以为开关没生效。
        root.addView(
            liveStatus {
                if (config.feature(Feature.MEMORY)) null
                else "插件里「记忆」关着：这一页暂不显示入口。记录仍在后台进行。" to true
            }
        )
        if (memCount > 0) {
            // 抽错是必然会发生的（「我妹今年28」会被当成"她 28"），
            // 所以必须有一个能看见、能改的地方，否则只能靠"清空全部"来修正。
            val memBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
            memBox.addView(action("查看 / 修改记着的人") {
                startActivity(Intent(this@SettingsActivity, MemoryActivity::class.java))
            })
            memBox.addView(action("清空所有会话记忆") {
                com.autoreply.app.core.memory.SessionStore.clear(this)
                Toast.makeText(this, "已清空会话记忆", Toast.LENGTH_SHORT).show()
                recreate()
            })
            root.addView(memBox)
            // 这里是**藏起来**而不是变灰：这一项原来的承诺是"不显示入口"，
            // 灰着的按钮仍然算一个入口，只是点不动，反而多一层困惑。
            refreshers.add {
                memBox.visibility = if (config.feature(Feature.MEMORY)) View.VISIBLE else View.GONE
            }
        }

        adv.addView(section("时段"))
        adv.addView(
            note(
                "告诉模型「现在几点」，它会据此调整说话方式 —— 比如上午就不会说「刚下班」。\n" +
                    "留「自动」就跟系统时钟；也可以手动指定，方便测不同时段的效果。"
            )
        )
        val timeGroup = RadioGroup(this).apply { orientation = RadioGroup.VERTICAL }
        val timeOptions = listOf(
            "" to "自动（跟系统时钟）",
            "morning" to "上午",
            "afternoon" to "下午",
            "evening" to "晚上",
            "night" to "深夜",
        )
        timeOptions.forEach { (value, label) ->
            val rb = RadioButton(this).apply {
                text = label
                textSize = 13f
                setTextColor(getColor(R.color.ink))
                setPadding(0, dp(6), 0, dp(6))
                id = View.generateViewId()
                tag = value
                isChecked = config.timeOfDay == value
            }
            timeGroup.addView(rb)
        }
        timeGroup.setOnCheckedChangeListener { group, checkedId ->
            val rb = group.findViewById<RadioButton>(checkedId)
            config.timeOfDay = (rb?.tag as? String).orEmpty()
        }
        // 没选中任何一个（首次进来且值为空）时，把"自动"选上
        if (timeGroup.checkedRadioButtonId == -1 && timeGroup.childCount > 0) {
            (timeGroup.getChildAt(0) as? RadioButton)?.isChecked = true
        }
        adv.addView(timeGroup)

        // ---- 场景模式（D1：2026-12-22 从高级区「说话风格」旁边提出来，单独成段）----
        //
        // 它管的是「这一轮想把对话推到哪」，和语气（说话风格）是两件事，
        // 天天要用、且容易和风格混；所以放在常驻区、紧挨在说话风格之前，
        // 不再要求先点开「高级」才找得到。
        root.addView(section("场景模式"))
        root.addView(
            note(
                "管「这一轮想让对话走到哪」，和说话风格（管语气）是两件事，可以叠着用。\n" +
                    "选项来自一张表（SceneMode），加场景不用改这里；「日常」等于不加任何指令。\n" +
                    "只改这一轮的收尾方式，不改人设事实、长度和底线；演练模式下不生效。"
            )
        )
        val sceneGroup = RadioGroup(this).apply { orientation = RadioGroup.HORIZONTAL }
        SceneMode.ALL.forEach { item ->
            val rb = RadioButton(this).apply {
                text = item.label
                textSize = 11f
                setTextColor(getColor(R.color.ink))
                setPadding(0, dp(6), dp(6), dp(6))
                id = View.generateViewId()
                tag = item.id
                isChecked = config.sceneMode == item.id
            }
            sceneGroup.addView(rb)
        }
        sceneGroup.setOnCheckedChangeListener { group, checkedId ->
            val rb = group.findViewById<RadioButton>(checkedId)
            (rb?.tag as? String)?.let { config.sceneMode = it }
        }
        // 值认不出来（手改过配置）时，把默认场景选上，让界面和实际生效的一致
        if (sceneGroup.checkedRadioButtonId == -1 && sceneGroup.childCount > 0) {
            (sceneGroup.getChildAt(0) as? RadioButton)?.isChecked = true
        }
        root.addView(sceneGroup)

        adv.addView(section("说话风格"))
        adv.addView(
            note(
                "只改语气，不改长度和底线。选项来自一张表（TalkStyle），加风格不用改这里。\n" +
                    "「自然」等于不加任何指令 —— 和你之前的表现完全一致。\n" +
                    "演练模式下不生效：那个模式的假模型按样例拼句，不读提示词。"
            )
        )
        val styleGroup = RadioGroup(this).apply { orientation = RadioGroup.HORIZONTAL }
        TalkStyle.ALL.forEach { item ->
            val rb = RadioButton(this).apply {
                text = item.label
                textSize = 11f
                setTextColor(getColor(R.color.ink))
                setPadding(0, dp(6), dp(6), dp(6))
                id = View.generateViewId()
                tag = item.id
                isChecked = config.talkStyle == item.id
            }
            styleGroup.addView(rb)
        }
        styleGroup.setOnCheckedChangeListener { group, checkedId ->
            val rb = group.findViewById<RadioButton>(checkedId)
            (rb?.tag as? String)?.let { config.talkStyle = it }
        }
        // 值认不出来（手改过配置）时，把默认风格选上，让界面和实际生效的一致
        if (styleGroup.checkedRadioButtonId == -1 && styleGroup.childCount > 0) {
            (styleGroup.getChildAt(0) as? RadioButton)?.isChecked = true
        }
        adv.addView(styleGroup)


        adv.addView(section("精力"))
        adv.addView(
            check("锁定精力（测试时用）", config.energyLocked) { config.energyLocked = it }
        )
        adv.addView(
            note(
                "开启后精力不再消耗、也不随时间恢复，永远等于下面这个值；\n" +
                    "判定链也不会因为\"累了\"压住你。关掉就恢复程序自己的疲劳曲线 ——\n" +
                    "已经设好的值不会丢，开关只决定用不用。"
            )
        )
        adv.addView(
            field(
                "energyValue", "锁定值（0~1，如 0.85）",
                config.energyLockedValue.toString(),
                InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL,
            )
        )

        // ---- 开场白 ----
        //
        // 这一段有两道闸，而且都叫"开关"：
        //   插件页「开场白库」= 这个功能装没装；
        //   下面的勾           = 这一阵用不用。
        // ReplyEngine 里是两者的 AND。页面原来只画第二道，于是插件关着时用户看到的
        // 仍是「☑ 启用开场白」，而实际走的是模型 —— 设了没生效，界面却处处显示生效。
        // 所以这一段开头永远先写一句实话：现在走哪条路、是被谁关掉的。
        root.addView(section("开场白（钩子库）"))
        root.addView(
            liveStatus {
                // 三条填了几条要在**外面**算：when 的分支里再嵌 lambda 会读不清
                val multiFilled = config.greetingMultiLines.count { it.isNotBlank() }
                when {
                    !config.feature(Feature.GREETING) ->
                        "不用库：插件里「开场白库」关着，开场交给模型写。" to true
                    !config.greetingEnabled -> "不用库：「启用开场白」没勾，开场交给模型写。" to true
                    config.greetingMulti && multiFilled > 0 ->
                        "用库：多发（已填 $multiFilled/${AppConfig.GREETING_MULTI_SLOTS} 条），" +
                            "填几条发几条，按顺序一条一条填。" to false
                    // 勾了「多发」但全空：ReplyEngine 会退回库，库也空才走模型。
                    // 不写这一条的话，页面会说"用库：多发三条（已填 0 条）"—— 等于没说。
                    config.greetingMulti ->
                        "多发的 ${AppConfig.GREETING_MULTI_SLOTS} 条都空着：退回上面的库轮换；库也空就交给模型写。" to false
                    config.greetingLines.isEmpty() -> "库是空的：开场交给模型写。填了下一条就直接生效。" to false
                    else -> "用库：${config.greetingLines.size} 条轮换，按会话依次取。" to false
                }
            }
        )
        // 说明条只在插件关着时出现：打开之后回来，它要自己消失。
        root.addView(liveGate(Feature.GREETING, "开场交给模型写，库里的句子一句都不会发出去"))

        // 整块装进一个容器：插件关着时统一变灰、点不动，但内容一个字都不删。
        // 不这么做的话「载入 20 条」按下去仍会立刻写配置，看起来像生效了。
        val greetBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        greetBox.addView(
            note(
                "一行 = 一条要发出去的消息。轮换着用：第 1 个会话用第 1 条，第 2 个用第 2 条，走到底再绕回来。\n" +
                    "填了就不调模型、不花 token；留空则交给模型写。\n\n" +
                    "支持三个槽位，填不上就自动跳过那一条（不会把花括号发出去）：\n" +
                    "　{昵称}　对方昵称，读不到就不发这条\n" +
                    "　{原话}　对方刚说的那句话\n" +
                    "　{时段}　凌晨 / 早上 / 上午 / 中午 / 下午 / 晚上 / 深夜\n\n" +
                    "写钩子的标准：具体、不奉承、留一个能接的话头。\n" +
                    "「你好漂亮」「在吗」这类不占坑位 —— 它们不产生任何信息，对方没有理由回。\n" +
                    "每句尽量 15 字以内，长了像小作文，跟真人打字节奏不符。"
            )
        )
        greetBox.addView(
            check("启用开场白", config.greetingEnabled) { config.greetingEnabled = it }
        )
        greetBox.addView(
            field(
                "greetingLines", "开场白库（一行一条，可留空）",
                config.greetingLines.joinToString("\n"),
                InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE,
                singleLine = false,
            )
        )
        // 卡片里再高也只够看 8 行；十几条以上就别在卡片里改了。
        greetBox.addView(action("全屏编辑（条数多的时候用）") {
            fullScreenEdit("greetingLines", "开场白库 · 一行一条")
        })

        // ---- 多发开场白：勾了就用下面三条顶掉库，按顺序一条一条填 ----
        val multiOn = config.greetingMulti
        val multiLines = config.greetingMultiLines
        greetBox.addView(
            check("开场白发多条（用下面五条代替上方的库）", multiOn) {
                config.greetingMulti = it
            }
        )
        greetBox.addView(note(
            "五条是**上限**，填几条发几条 —— 只填两条就发两条，空行跳过、不占位。\n" +
                "按顺序发：第一条填进输入框，**你发出去了才会填第二条** —— 不会自己连发。" +
                "对方还没回就一条接一条，是整套行为里最像脚本的一种。\n" +
                "五条都支持 {昵称} {原话} {时段}；某条填不上（比如只写了 {昵称} 而昵称没读到）就跳过它。" +
                "留空的行不发，且**保留位置** —— 只填第三条就只发那一条，不会顶到第一条去。\n\n" +
                "什么时候**不会**用这几条（这时交给模型写）：\n" +
                "　· 对方第一句不是招呼（「你多大了」「哪的人」）—— 拿模板糊过去等于答非所问\n" +
                "　· 五条全空，或全填不上（整条只有 {昵称}、而昵称没读到）\n\n" +
                "**中途退出 App 也接得上。** 第一条发出去、没等第二条就退出了，" +
                "下次回到这个会话会自动补第 2 条，但要同时满足三条：\n" +
                "　· 你确实发出去了（读屏能看到那条；改成自己的一句话也算）\n" +
                "　· 对方还没回（回了就转入正常聊天，这套到此结束）\n" +
                "　· 离上次至少 8 分钟、且是同一天 —— 这几分钟是留给对方回话的，\n" +
                "　　 太近就补等于连发，跨天则该由「破冰」接管，不该由开场白库补第二句。"
        ))
        // 五条是**上限**，不是"必须发五条"：填几条发几条，留空的直接跳过（见 AppConfig 注释）。
        // 槽位数只从 AppConfig.GREETING_MULTI_SLOTS 来：这里写死 5、getter 写死 5、
        // 保存时再写死 5，改一处漏两处就是"多出来的那一行永远存不上"。
        val slotNames = listOf("第一条", "第二条（可留空）", "第三条（可留空）",
            "第四条（可留空）", "第五条（可留空）")
        for (i in 1..AppConfig.GREETING_MULTI_SLOTS) {
            greetBox.addView(
                field(
                    "greetingM$i",
                    slotNames.getOrElse(i - 1) { "第 $i 条（可留空）" },
                    multiLines.getOrElse(i - 1) { "" },
                    InputType.TYPE_CLASS_TEXT,
                )
            )
        }
        // 20 条手打进手机太难受。内置库直接灌进来，改哪句再手动改。
        greetBox.addView(action("载入内置 20 条钩子模板") {
            inputs["greetingLines"]?.setText(GreetingHooks.DEFAULT.joinToString("\n"))
            // **立刻落盘**，不等下面的「保存」。
            //
            // 这个按钮的语义是"改用内置库"，本身就是一次明确的决定，不是"改个草稿"。
            // 之前只填输入框，而「保存」在这一页最底部（13 段之后，要滚很久），
            // 用户载入完就退回去了 —— config 里还是老话术，
            // 表现就是"载入了新库，发出去的还是旧的那几句"。
            config.greetingLines = GreetingHooks.DEFAULT
            Toast.makeText(
                this@SettingsActivity,
                "已载入 20 条并写入配置（是否启用看上面那一行）",
                Toast.LENGTH_SHORT,
            ).show()
        })
        root.addView(greetBox)
        // 关着的时候只变灰、点不动 —— **输入框不会被移除**，所以保存时读到的还是原文，
        // 不存在"关一次就清空"。（save() 是从 inputs 里读的，不是从界面上读的。）
        liveDim(greetBox, Feature.GREETING)

        // ---- 二次招呼话术：已打过招呼或聊过后，对方/系统（含缘分小助手）再次打招呼 ----
        //
        // 它**不属于上面那道闸**：ReplyEngine 里这条分支没判 Feature.GREETING，
        // 走的是自己的库和自己的游标。关掉「开场白库」的人多半会以为这里也停了，
        // 所以关着的时候必须点明，否则又是一处"以为关了其实还在跑"。
        val rejoinNote = note("下面这段「二次招呼」不受「开场白库」开关影响：它有自己的库和轮换，仍然生效。")
        root.addView(rejoinNote)
        refreshers.add {
            rejoinNote.visibility = if (config.feature(Feature.GREETING)) View.GONE else View.VISIBLE
        }
        root.addView(
            note(
                "二次招呼（已聊过/已打过招呼，对方或缘分小助手等系统再次打招呼）：\n" +
                    "填了就生效，按顺序轮换发 1 条（区别于首次开场白，不走上面的多发三条、不花 token）；" +
                    "留空则交给模型接着聊。同样支持 {昵称} {原话} {时段}。"
            )
        )
        root.addView(
            field(
                "rejoinGreetingLines", "二次招呼话术（一行一条，留空走模型）",
                config.rejoinGreetingLines.joinToString("\n"),
                InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE,
                singleLine = false,
            )
        )
        root.addView(action("全屏编辑二次招呼") {
            fullScreenEdit("rejoinGreetingLines", "二次招呼话术 · 一行一条")
        })
        root.addView(action("载入 8 条二次招呼示例") {
            inputs["rejoinGreetingLines"]?.setText(GreetingHooks.REJOIN_DEFAULT.joinToString("\n"))
            config.rejoinGreetingLines = GreetingHooks.REJOIN_DEFAULT
            Toast.makeText(
                this@SettingsActivity,
                "已载入 8 条二次招呼示例并立即生效（清空保存即恢复走模型）",
                Toast.LENGTH_SHORT,
            ).show()
        })

        // ---- 固定回复（不调模型）----
        //
        // 和上面两个库不是一类：开场白管"第一句"、二次招呼管"又打招呼"，
        // 这个管的是**已经聊起来之后的每一句回复**。BOSS 上「打招呼 → 引到微信」
        // 就靠它。
        //
        // **这一页没有开关**（2026-12-14 收口）：开不开在插件页的「固定回复库」，
        // 出厂关。两处各一个开关管同一件事，用户永远搞不清哪个生效 ——
        // 项目里为这个吃过亏，所以这里只放内容 + 一句指路。
        //
        // 没在插件页开 BOSS 那组的「固定回复库」时，**整段不出现**：
        // 那组出厂全关，不给一个填了也不生效的格子占屏。
        val fixedBox = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            tag = "skipWhenGone"
        }
        fixedBox.addView(section("固定回复（不调模型）"))
        fixedBox.addView(
            note(
                "插件页开启「固定回复库」后，下面填了话，回复就只从这一格里取，" +
                    "一次也不问模型 —— 模型地址空着也能跑。\n" +
                    "按顺序轮换，一句一条；留空则退回模型。同样支持 {昵称} {原话} {时段}。\n" +
                    "只对 BOSS 直聘（com.hpbr.bosszhipin）生效：在其他平台上，" +
                    "开关开着、这里也填满了，回复仍然交给模型 —— " +
                    "同一批话术搬到别的平台就是群发广告。\n" +
                    "插件页 BOSS 组的「限制模型调用」默认开着：BOSS 里模型一次都不调；" +
                    "这里没填 / 没开固定回复库时，这一轮直接不回，不会偷偷走模型。"
            )
        )
        fixedBox.addView(
            liveStatus {
                if (config.fixedReplyLines.isEmpty()) {
                    if (config.feature(Feature.BOSS_NO_MODEL)) {
                        "「固定回复库」开着，但下面一条话都没填 —— " +
                            "「限制模型调用」也开着，BOSS 里这一轮直接不回（不会走模型）。" to true
                    } else {
                        "「固定回复库」开着，但下面一条话都没填 —— 仍走模型。" to true
                    }
                } else {
                    null
                }
            }
        )
        fixedBox.addView(
            field(
                "fixedReplyLines", "固定回复库（一行一条，留空走模型）",
                config.fixedReplyLines.joinToString("\n"),
                InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE,
                singleLine = false,
            )
        )
        fixedBox.addView(action("全屏编辑固定回复") {
            fullScreenEdit("fixedReplyLines", "固定回复库 · 一行一条")
        })
        root.addView(fixedBox)
        refreshers.add {
            fixedBox.visibility = if (config.feature(Feature.FIXED_REPLY)) View.VISIBLE else View.GONE
        }

        // ---- 招聘平台搜索（BOSS 直聘 / 58 同城）----
        //
        // 同固定回复那段的写法：**这一页没有开关**，开不开在插件页的「搜索并打招呼」/
        // 「搜索并投递」（各自出厂关、actsForYou，只对各自平台生效）。
        // 两平台共用同一份关键词；任一组开着就显示这一段，全关时整段不出现 ——
        // 不给一个填了也不生效的格子占屏。
        val bossSearchBox = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            tag = "skipWhenGone"
        }
        bossSearchBox.addView(section("BOSS / 58 搜索关键词"))
        bossSearchBox.addView(
            note(
                "插件页开启 BOSS 的「搜索并打招呼」和/或 58 同城的「搜索并投递」后，" +
                    "点首页「演示」会先逐词搜索，再在结果页把岗位挨个点开：\n" +
                    "· BOSS：底部是「立即沟通」就点它打招呼，「继续沟通」说明已打过、跳过；\n" +
                    "· 58 同城：底部点「申请职位」→ 弹出「投递成功」提示页 → 关掉回结果列表继续" +
                    "（58 不进入和招聘者的对话框）。\n" +
                    "一个词翻到底自动换下一个词。一行一个关键词（也认逗号分隔），按顺序搜；" +
                    "留空则演示照旧只回未读会话。\n" +
                    "只对 BOSS 直聘（com.hpbr.bosszhipin）与 58 同城（com.wuba）生效：" +
                    "其他平台开着也不会动搜索。\n" +
                    "节奏沿用手机端老项目：每个岗位间隔 60~150 秒随机，已打过招呼/已投递的岗位" +
                    "（按职位+公司记，两平台分开记账）以后不会再点。"
            )
        )
        bossSearchBox.addView(
            liveStatus {
                if (config.bossSearchKeywords.isEmpty()) {
                    val who = when {
                        config.feature(Feature.BOSS_SEARCH) && config.feature(Feature.WUBA_SEARCH) ->
                            "「搜索并打招呼」/「搜索并投递」"
                        config.feature(Feature.BOSS_SEARCH) -> "「搜索并打招呼」"
                        else -> "「搜索并投递」"
                    }
                    "$who 开着，但下面一个关键词都没填 —— 演示仍按普通模式跑。" to true
                } else {
                    null
                }
            }
        )
        bossSearchBox.addView(
            field(
                "bossSearchKeywords", "搜索关键词（BOSS / 58 共用；一行一个，留空则不搜索）",
                config.bossSearchKeywords.joinToString("\n"),
                InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE,
                singleLine = false,
            )
        )
        bossSearchBox.addView(action("全屏编辑搜索关键词") {
            fullScreenEdit("bossSearchKeywords", "招聘搜索关键词 · 一行一个")
        })
        root.addView(bossSearchBox)
        refreshers.add {
            bossSearchBox.visibility =
                if (config.feature(Feature.BOSS_SEARCH) || config.feature(Feature.WUBA_SEARCH)) View.VISIBLE
                else View.GONE
        }

        // 人设整份挪进「话术管理」了（2026-11-26）。
        //
        // 原来这里有两个大输入框：一段自由文本 + 一个 JSON 框。它们和话术管理页改的
        // 是同一份数据（identity / tone / 样例 / 准则），却被拆成两处 ——
        // 用户会有两个直觉错误：①以为这里才是"人设"，改完发现话术管理里没变；
        // ②以为切预设会换掉这里填的身份，实际不会（除非走预设那套）。
        // 现在只留一个入口，设置页省下大半屏。
        root.addView(section("人设与话术"))
        root.addView(
            liveStatus {
                if (config.feature(Feature.PERSONA)) null
                else "插件里「人设」关着：这一页和输入法面板都不显示切换入口。当前生效的那份照常工作。" to true
            }
        )
        // 入口固定建出来，显隐交给 onResume：从插件页打开后回来要立刻出现。
        val personaBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        personaBox.addView(action("话术管理（我是谁 / 情况 / 样例 / 准则 / 预设）") {
            startActivity(Intent(this@SettingsActivity, PersonaActivity::class.java))
        })
        personaBox.addView(note("身份、情况、样例、准则都在那一页；「人设预设」可以存多份，切换 = 整套换（身份 + 语气 + 话术）。"))
        root.addView(personaBox)
        refreshers.add {
            personaBox.visibility = if (config.feature(Feature.PERSONA)) View.VISIBLE else View.GONE
        }

        root.addView(section("常用短语（面板一键插入）"))
        root.addView(
            note(
                "输入法面板上排成一排，点一下就把那句**替换进**输入框 —— " +
                    "模型写得不对、但你自己有话的时候用，比切键盘打字快得多。\n" +
                    "一行一条，原样插入，不填 {昵称} 这类槽位。留空则面板不显示这一排。"
            )
        )
        root.addView(multi("quickPhrases", config.quickPhrases.joinToString("\n"), 5))
        // 空列表时这个功能等于不存在，给一份能直接用的起步内容 —— 改哪句都行。
        root.addView(action("载入 6 条示例（可以随便改）") {
            inputs["quickPhrases"]?.setText(
                listOf(
                    "先聊两句吧，我这边不急",
                    "这个先不加，聊得来再说",
                    "刚忙完，你呢",
                    "你平时都在忙什么",
                    "我这会儿不太方便，晚点回你",
                    "你哪的人啊",
                ).joinToString("\n")
            )
        })

        // ---- 早安 ----
        //
        // 同上：插件「早安」决定输入法面板上有没有那个入口，这里决定入口点了发什么。
        // 插件关着时入口根本不存在，所以这一段的句子写了也不会被用到。
        root.addView(section("早安（第二天主动开口）"))
        root.addView(
            liveStatus {
                if (config.feature(Feature.MORNING)) {
                    "入口在输入法「话题」页：昨天聊过、今天还没说话的人。" to false
                } else {
                    "没有入口：插件里「早安」关着，输入法面板上不会出现这一项。" to true
                }
            }
        )
        root.addView(liveGate(Feature.MORNING, "输入法「话题」页没有早安入口"))
        val morningBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        morningBox.addView(note(
            "「早安」入口：名单是**昨天聊过、今天还没说话**的人。\n" +
                "点一下，从下面这些句子里挑一条填进当前会话 —— 发送仍然是你自己点。\n" +
                "一行一条。空着就用「早上好」。同一个人同一天反复点，拿到的是同一句。"
        ))
        morningBox.addView(multi("morningLines", config.morningLines, 4))
        root.addView(morningBox)
        liveDim(morningBox, Feature.MORNING)

        root.addView(section("禁止出现的内容"))
        root.addView(multi("bannedWords", config.bannedWords, 5))
        root.addView(note("一行一个词或短语。命中的草稿会被丢弃并重新生成，两次仍命中的话只显示给你看，不填入。"))
        root.addView(field("maxReplyChars", "回复最长字数", config.maxReplyChars.toString(), InputType.TYPE_CLASS_NUMBER))

        // ---- 分条 ----
        //
        // 这一段原来裸着放一个"概率"，插件「分段连发」关掉后它就是个死数字：
        // 填 60 也不会分条。第三种"设了没生效"，同样用状态行说清楚。
        root.addView(
            liveStatus {
                when {
                    !config.feature(Feature.BURST) ->
                        "不分条：插件里「分段连发」关着，概率填什么都不生效。" to true
                    config.burstChance <= 0 -> "不分条：概率是 0。" to true
                    else -> "按概率分条：${config.burstChance}%，最多 ${config.burstMax} 条，每 ${config.burstGapSeconds} 秒查一次是否该填下一句。" to false
                }
            }
        )
        root.addView(liveGate(Feature.BURST, "永远一条一句话，不拆成 2~3 条"))
        val burstBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        burstBox.addView(field("burstChance", "偶尔分条：概率 %（0 = 关闭）", config.burstChance.toString(), InputType.TYPE_CLASS_NUMBER))
        burstBox.addView(field("burstMax", "最多分几条（2~3）", config.burstMax.toString(), InputType.TYPE_CLASS_NUMBER))
        burstBox.addView(field("burstGap", "发出上一句后，最快几秒填下一句（2~120）", config.burstGapSeconds.toString(), InputType.TYPE_CLASS_NUMBER))
        burstBox.addView(note(
            "真人不是每句一回合 —— 想到一句发一句、再补一句解释都很常见。" +
                "这里的概率决定「这次生成要不要拆成 2~3 条短消息」，默认 55%。\n" +
                "人设自带连发节奏时（内置人设都有）会再取两者较小的：小陈常连发、小张多数只发一条。\n" +
                "设成 0 就是不分条。\n" +
                "拆出来的仍然**一条一条填**：第一条进输入框，你发出去了才填下一条。\n\n" +
                "「最快几秒」管的是**下一句多久出现**：程序每这么多秒看一眼输入框 ——\n" +
                "　· 输入框还有字 → 你还没发，继续等（不会把没发出的第一句覆盖掉）\n" +
                "　· 输入框空了 → 上一句已经发出，立刻填下一句\n" +
                "所以这个数可以调小（比如 3 秒），只影响「多久发现你已发出」，\n" +
                "不会变成连发。默认 8 秒。\n" +
                "「全自动」里不用等这个数：发送是它自己点的、确认发出就等于框已经空了，\n" +
                "下一段在确认后约 1.5 秒就会填上 —— 这里的秒数只管「没法确认时多久看一眼」。\n" +
                "设成 0 关掉分条。"
        ))
        root.addView(burstBox)
        liveDim(burstBox, Feature.BURST)

        // ---- 回完主动提问 ----
        //
        // 动机：模型只会接话，不会往下推。对方说「在家待着」，它回「在家挺好的」，
        // 话就断了，接下来只能等对方再开口。真人这时候会顺手递个话头。
        //
        // 也是两道闸：插件「主动提问」+ 这个勾。输入法面板上的「提问」chip 改的是
        // 同一个 askAfterReply，所以两处显示的是同一件事，不是两个开关。
        root.addView(section("回完主动提一个问题"))
        root.addView(
            liveStatus {
                when {
                    !config.feature(Feature.ASK) ->
                        "不提问：插件里「主动提问」关着，回完只接话。" to true
                    !config.askAfterReply ->
                        "不提问：这个勾没勾（输入法面板上的「提问」是同一个开关）。" to true
                    config.askChance <= 0 -> "不提问：概率是 0。" to true
                    else -> "按概率提问：${config.askChance}%，两次之间至少隔 ${config.askGapMinutes} 分钟。" to false
                }
            }
        )
        root.addView(liveGate(Feature.ASK, "回完只接话，不再把话头递回去"))
        val askBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        askBox.addView(
            check("回完在末尾提一个具体的问题", config.askAfterReply) {
                config.askAfterReply = it
            }
        )
        askBox.addView(
            note(
                "模型原来只会接话：对方说「在家待着」→ 它回「在家挺好的」，然后就没了。\n" +
                    "现在会让它在回完之后**把话递回去**（「在家都干嘛」这种），一轮下来话题是往前走的。\n\n" +
                    "两个闸门，缺一不可：概率命中 **且** 距上次提问够久。" +
                    "只有概率的话，连着三轮命中就会连着追问三轮 —— 那从「会聊天」变成「查户口」。\n" +
                    "**概率填 100 就是「每次都问」**，这时不再受间隔限制（想在 100% 下也节流就填 99）。"
            )
        )
        askBox.addView(field("askChance", "这次生成带提问的概率 %（0 = 从不）", config.askChance.toString(), InputType.TYPE_CLASS_NUMBER))
        askBox.addView(field("askGapMinutes", "两次提问至少隔几分钟（0 = 不限）", config.askGapMinutes.toString(), InputType.TYPE_CLASS_NUMBER))
        askBox.addView(multi("askLines", config.askLines.joinToString("\n"), 5))
        askBox.addView(
            note(
                "自己准备的问题，一行一个。**留空就用内置话题库**（日常/工作/兴趣/感情/见面）。\n" +
                    "这些不会被原样拼到末尾 —— 它们是素材，模型自己组织成一句话。" +
                    "直接拼的话，「哈哈」后面突然来一句「你平时几点睡」会非常生硬。"
            )
        )
        askBox.addView(action("载入 8 条示例（可以随便改）") {
            inputs["askLines"]?.setText(
                listOf(
                    "你今天忙到几点了",
                    "你那边天气怎么样",
                    "你平时几点睡啊",
                    "周末一般都干嘛",
                    "你做什么工作的",
                    "平时刷手机都看啥",
                    "你会做饭吗",
                    "附近有什么好吃的推荐吗",
                ).joinToString("\n")
            )
        })
        root.addView(askBox)
        liveDim(askBox, Feature.ASK)

        root.addView(section("输入法（可选，但某些平台必须）"))
        root.addView(action("去切换默认输入法") {
            // 直接跳到系统输入法设置页。没有公开 API 能"自动切"，
            // 那是 WRITE_SECURE_SETTINGS 才能做的事，普通 App 做不到。
            runCatching {
                startActivity(Intent(android.provider.Settings.ACTION_INPUT_METHOD_SETTINGS))
            }.onFailure {
                Toast.makeText(
                    this@SettingsActivity,
                    "这台机器打不开输入法设置，手动去 设置 → 语言和输入法",
                    Toast.LENGTH_LONG,
                ).show()
            }
        })
        root.addView(note("只有「输入框对无障碍不可见」的平台才需要它（同城夜聊这类）。抖音、moyi 不需要。\n切过去之后，AutoReply 的草稿会通过输入法上屏 —— 和真键盘打字是同一条通道。\n平时想正常打字，用键盘上的地球图标即可切回你自己的输入法。"))
        // 语音输入排障：很多机型（尤其国产 ROM）根本没有系统的语音识别服务，
        // 而"键盘能语音"和"系统有识别服务"是两件事 —— 键盘多半自带一套。
        // 这里直接把结论摆出来，省得用户对着一句"没有语音识别服务"猜。
        root.addView(action("语音输入诊断（为什么点「说一句」没反应）") { showVoiceDiag() })

        root.addView(section("状态复位"))
        root.addView(action("重置精力（我休息好了）") {
            com.autoreply.app.core.guard.Energy(this@SettingsActivity).reset()
            Toast.makeText(this@SettingsActivity, "精力已回满", Toast.LENGTH_SHORT).show()
        })
        root.addView(note("精力只影响「自动」回复的节奏：越低越拖，低到 0.30 以下就完全不自动动。连续测几次会掉到 0.28，那时自动触发会被压住 —— 点这个按钮相当于「我休息好了」。\n手动操作不受精力影响。"))

        // 高级调参（时段 / 说话风格 / 精力 / 节奏护栏 都在这里面，默认收起）
        //
        // 按钮文字跟着开合变：只写"高级"的话，用户不知道点下去会展开还是收起。
        val advToggle = action("展开高级：时段 / 说话风格 / 精力 / 节奏护栏") {}
        advToggle.setOnClickListener {
            val open = adv.visibility != View.VISIBLE
            adv.visibility = if (open) View.VISIBLE else View.GONE
            advToggle.text = if (open) {
                "收起高级"
            } else {
                "展开高级：时段 / 说话风格 / 精力 / 节奏护栏"
            }
        }
        root.addView(advToggle)
        root.addView(adv)

        // 全页唯一的实心按钮：保存。上面那一堆都是改，只有这一步是"落盘"。
        root.addView(primary("保存") { save() })

        // 编号按屏幕顺序重排一次（高级区是最后挂上去的，否则会跳号）
        renumberSections(root)

        // ---- 分区导航 ----
        //
        // 这页十几段，找「提问概率」要滑很久。给最常用的五段一个跳转。
        // **不拆成多个页面**：那要动整段构建代码，而这一页改坏的代价是
        // "保存之后所有配置都变了"，风险远大于收益。
        root.addView(navRow(root), root.indexOfChild(summary) + 1)

        val scroll = ScrollView(this).apply {
            setBackgroundColor(getColor(R.color.paper))
            addView(root)
        }
        pageScroll = scroll
        setContentView(scroll)

        // 从问答助手点「看设置」跳过来时，滚到对应段落。
        //
        (intent.getStringExtra(EXTRA_FOCUS) ?: "").takeIf { it.isNotBlank() }?.let { want ->
            // 「节奏护栏」在默认收起的高级区里。不先展开，滚过去是一片空白。
            if (findSection(adv, want) != null) {
                adv.visibility = View.VISIBLE
                advToggle.text = "收起高级"
            }
            scrollToSection(root, want)
        }
    }

    /** 设置页的滚动容器，导航跳转要用。 */
    private var pageScroll: ScrollView? = null

    /**
     * onResume 时要重跑的一小段重算。
     *
     * 只为一件事：从插件页回来时，那几段的状态文字/灰化/说明条必须当场变。
     * 不重算的话，用户刚把「开场白库」打开、退回这一页，看到的还是"插件关着"，
     * 第一反应是"开了没用"—— 这恰好就是这次要修的那类错觉。
     */
    private val refreshers = ArrayList<() -> Unit>()

    override fun onResume() {
        super.onResume()
        refreshers.forEach { it() }
        // 按屏幕上真看得到的段重排编号：插件关着时 BOSS 那段整块隐藏，
        // 不重排就会从 11 直接跳到 13。
        (pageScroll?.getChildAt(0) as? ViewGroup)?.let { renumberSections(it) }
    }

    /** 顶部那排分区跳转。 */
    private fun navRow(root: ViewGroup): View {
        val targets = listOf(
            "模型",
            "目标应用",
            "场景模式",
            "开场白（钩子库）",
            "回完主动提一个问题",
            "会话记忆（记住对方是谁）",
        )
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(14), 0, dp(2))
        }
        targets.forEach { title ->
            row.addView(TextView(this).apply {
                text = title.substringBefore("（")
                textSize = 11f
                setTextColor(getColor(R.color.ink_soft))
                setBackgroundResource(R.drawable.bg_input)
                setPadding(dp(10), dp(6), dp(10), dp(6))
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                ).apply { marginEnd = dp(8) }
                setOnClickListener { scrollToSection(root, title) }
            })
        }
        return android.widget.HorizontalScrollView(this).apply {
            isHorizontalScrollBarEnabled = false
            addView(row)
        }
    }

    /** 找到标题为 [title] 的那一段并滚过去。 */
    private fun scrollToSection(root: ViewGroup, title: String) {
        val sv = pageScroll ?: return
        val target = findSection(root, title)
        if (target == null) {
            Toast.makeText(this, "这一页没有「$title」", Toast.LENGTH_SHORT).show()
            return
        }
        fun scrollAfterLayout() {
            if (isFinishing || isDestroyed || !target.isShown) return
            val rect = android.graphics.Rect(0, 0, target.width, target.height)
            root.offsetDescendantRectToMyCoords(target, rect)
            sv.scrollTo(0, (rect.top - dp(10)).coerceAtLeast(0))
        }
        if (root.isLaidOut && !root.isLayoutRequested) {
            scrollAfterLayout()
        } else {
            // GONE → VISIBLE must get one full layout before reading descendant coordinates.
            root.viewTreeObserver.addOnPreDrawListener(object : android.view.ViewTreeObserver.OnPreDrawListener {
                override fun onPreDraw(): Boolean {
                    root.viewTreeObserver.removeOnPreDrawListener(this)
                    scrollAfterLayout()
                    return true
                }
            })
        }
    }

    /**
     * 按标题找段落。
     *
     * 段落头是 `section()` 建的那行：tag = "sechead"，里面最后一个等宽 TextView 就是标题。
     * 用 tag 找而不是按文字全树搜 —— 页面上很多说明文字里也提到「模型」两个字。
     */
    private fun findSection(parent: ViewGroup, title: String): View? {
        for (i in 0 until parent.childCount) {
            val child = parent.getChildAt(i)
            if (child is ViewGroup) {
                if (child.tag == "sechead") {
                    val label = (child.getChildAt(child.childCount - 1) as? TextView)?.text?.toString()
                    if (label == title) return child
                }
                findSection(child, title)?.let { return it }
            }
        }
        return null
    }

    private fun refreshVersions(box: LinearLayout) {
        box.removeAllViews()
        val saved = config.targetPackages.toSet()
        val targets = saved.ifEmpty { PlatformCatalog.installed(this).map { it.pkg }.toSet() }
        // 取消勾选不等于撤销；保留旧授权的撤销入口。
        val known = Profiles.supported().filter { ProfileFingerprintStore.baseline(this, it).isNotBlank() }
        for (pkg in platformChecks.keys + targets + known) {
            platformChecks[pkg]?.let { box.addView(it) }
            val profile = Profiles.forPackage(pkg)
            if (profile == null) {
                box.addView(note("$pkg：没有平台配置，无法确认。"))
                continue
            }
            val label = profile.label.ifBlank { pkg }
            val v = ProfileFingerprintStore.verdictFor(this, profile)
            val target = if (pkg in targets) "当前运行目标" else "非运行目标"
            val status = when {
                v.runtime.isBlank() -> "无法读取版本"
                v.mode.canWrite() -> "已确认"
                v.baseline.isBlank() -> "未确认，只读"
                else -> "版本已变化，只读"
            }
            box.addView(note("${label} · ${target} · ${status}\n当前：${v.runtime.ifBlank { "无法读取" }}　已确认：${v.baseline.ifBlank { "无" }}"))
            if (v.runtime.isNotBlank() && !v.mode.canWrite()) {
                box.addView(action("确认 $label 当前版本") {
                    AlertDialog.Builder(this)
                        .setTitle("确认 $label 版本？")
                        .setMessage("${pkg}\n版本：${v.runtime}\n\n请先核对读到的消息和输入框。确认后允许填入草稿，不匹配可能写错位置。不会切换运行模式；如已开启自动发送，请先关闭。")
                        .setNegativeButton("取消", null)
                        .setPositiveButton("确认此版本") { _, _ ->
                            val ok = ProfileFingerprintStore.confirmBaseline(this, pkg, v.runtime)
                            Toast.makeText(this, if (ok) "已确认 $label 当前版本" else "平台状态已变化，未确认", Toast.LENGTH_SHORT).show()
                            refreshVersions(box)
                        }.show()
                })
            }
            if (v.baseline.isNotBlank()) {
                box.addView(action("撤销 $label 版本确认") {
                    ProfileFingerprintStore.clearBaseline(this, pkg)
                    refreshVersions(box)
                })
            }
        }
    }

    private fun save() {
        val level = when (levelGroup.checkedRadioButtonId) {
            R.id.rb_level_0 -> AppConfig.LEVEL_FILL_ONLY
            R.id.rb_level_2 -> AppConfig.LEVEL_POLL
            else -> AppConfig.LEVEL_NOTIFY
        }
        config.level = level
        // 已装内置平台以勾选框为准（手填框里只剩「其他包名」），两边合并去重。
        // 只读手填框不行：用户取消勾选后旧包名已经不在框里，取消就白取消了。
        val checkedPlatforms = platformChecks.filterValues { it.isChecked }.keys.toList()
        val manualPackages = textOf("targetPackages").split('\n', ',', '，')
        config.targetPackages = PlatformCatalog.mergeSelection(checkedPlatforms, manualPackages)
        config.hourlyCap = intOf("hourlyCap", config.hourlyCap)
        config.burstLimit = intOf("burstLimit", config.burstLimit).coerceAtLeast(1)
        config.cooldownMinutes = intOf("cooldownMinutes", config.cooldownMinutes)
        config.minGapSeconds = intOf("minGapSeconds", config.minGapSeconds)
        config.batchSize = intOf("batchSize", config.batchSize)
        config.demoMaxSends = intOf("demoMaxSends", config.demoMaxSends)
        config.demoMaxMinutes = intOf("demoMaxMinutes", config.demoMaxMinutes)
        inputs["energyValue"]?.text?.toString()?.trim()?.toFloatOrNull()?.let {
            config.energyLockedValue = it
        }
        config.greetingLines = inputs["greetingLines"]?.text?.toString().orEmpty()
            .split('\n').map { it.trim() }.filter { it.isNotEmpty() }
        // 五条按下标存，空串保留位置（"只填第三条"= 只发第三条，不能顶到前面去）
        // 循环也只认 SLOTS：少读一个槽位 = 用户填的第五条永远发不出去（静默丢）。
        config.greetingMultiLines =
            (1..AppConfig.GREETING_MULTI_SLOTS).map { textOf("greetingM$it") }
        config.rejoinGreetingLines = inputs["rejoinGreetingLines"]?.text?.toString().orEmpty()
            .split('\n').map { it.trim() }.filter { it.isNotEmpty() }
        config.fixedReplyLines = inputs["fixedReplyLines"]?.text?.toString().orEmpty()
            .split('\n').map { it.trim() }.filter { it.isNotEmpty() }
        config.bossSearchKeywords = inputs["bossSearchKeywords"]?.text?.toString().orEmpty()
            .split('\n', ',', '，').map { it.trim() }.filter { it.isNotEmpty() }
        // 分发模式下这三个 field 根本没建，textOf 会返回空串。
        // 写进去虽不影响 getter（它优先返回内置值），但会污染 sp ——
        // 万一哪天关掉分发模式，开发版就变成一套空配置。所以只在非分发版写。
        if (!config.distributionEnabled) {
            config.llmBaseUrl = textOf("llmBaseUrl")
            config.llmApiKey = textOf("llmApiKey")
            config.llmProxy = textOf("llmProxy")
            // 这三个输入框在分发模式下根本没建，textOf 会返回空串 ——
            // 无条件写回去等于把配置清空。所以整段一起跳过。
            config.llmModel = textOf("llmModel")
            // 同上：这三个框也只在非分发版里建
            config.helpBaseUrl = textOf("helpBaseUrl")
            config.helpApiKey = textOf("helpApiKey")
            config.helpModel = textOf("helpModel")
            // 上报地址同样只在开发版里有这个框
            config.reportUrlOverride = textOf("reportUrl")
            // 更新地址也只在开发版里有；分发版的更新源必须跟着中转走
            config.updateUrlOverride = textOf("updateUrl")
        }
        // 人设（persona / personaJson）不在这里写了：两个输入框已经挪进「话术管理」，
        // 页面里根本没有这两个 key。硬写会把配置清空 —— textOf 对不存在的输入框返回空串。
        config.bannedWords = textOf("bannedWords")
        config.morningLines = textOf("morningLines").ifBlank { "早上好" }
        // 常用短语：输入法面板那一排（一行一条，换行分隔）
        config.quickPhrases = textOf("quickPhrases").split('\n')
        config.maxReplyChars = intOf("maxReplyChars", config.maxReplyChars)
        config.burstChance = intOf("burstChance", config.burstChance)
        config.burstMax = intOf("burstMax", config.burstMax)
        config.burstGapSeconds = intOf("burstGap", config.burstGapSeconds)
        // 回完主动提问
        config.askChance = intOf("askChance", config.askChance)
        config.askGapMinutes = intOf("askGapMinutes", config.askGapMinutes)
        config.askLines = textOf("askLines").split('\n')

        Toast.makeText(this, "已保存", Toast.LENGTH_SHORT).show()
        finish()
    }

    private fun textOf(key: String): String = inputs[key]?.text?.toString().orEmpty()

    private fun intOf(key: String, fallback: Int): Int =
        inputs[key]?.text?.toString()?.trim()?.toIntOrNull() ?: fallback

    // ------------------------------------------------------- 聊天记录导出

    /**
     * 导出走系统的「保存到文件」（SAF）：用户自己选目录和文件名，
     * 我们只拿到一个一次性可写的 URI —— 不需要任何存储权限，也不需要
     * 把文件先拷到公共目录再让用户去找。
     */
    private fun exportChatLog() {
        val text = ChatLogStore.exportText(this)
        if (text.isBlank()) {
            Toast.makeText(this, "还没有可导出的记录", Toast.LENGTH_SHORT).show()
            return
        }
        pendingExport = text
        val stamp = SimpleDateFormat("yyyyMMdd-HHmm", Locale.US).format(Date())
        val intent = Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "text/plain"
            putExtra(Intent.EXTRA_TITLE, "AutoReply-chatlog-$stamp.txt")
        }
        runCatching { startActivityForResult(intent, REQ_EXPORT_CHATLOG) }
            .onFailure {
                pendingExport = ""
                Toast.makeText(this, "打不开保存对话框", Toast.LENGTH_SHORT).show()
            }
    }

    /** 导出运行日志：一次把最近 6000 行分天日志拼成一份 txt。 */
    private fun exportRunLog() {
        // 跨天也接上（RunLog.tail 自己按新→旧读，最旧的在最前面），
        // 这样"昨天出的事"今天导也还在；6000 行约几百 KB，txt 完全够存。
        val text = RunLog.tail(this, 6000).joinToString("\n")
        if (text.isBlank()) {
            Toast.makeText(this, "还没有运行日志", Toast.LENGTH_SHORT).show()
            return
        }
        pendingExport = text
        val stamp = SimpleDateFormat("yyyyMMdd-HHmm", Locale.US).format(Date())
        val intent = Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "text/plain"
            putExtra(Intent.EXTRA_TITLE, "AutoReply-runlog-$stamp.txt")
        }
        runCatching { startActivityForResult(intent, REQ_EXPORT_RUNLOG) }
            .onFailure {
                pendingExport = ""
                Toast.makeText(this, "打不开保存对话框", Toast.LENGTH_SHORT).show()
            }
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        // 两条导出走同一段落盘代码，只有提示文案不同（请求码决定是哪一条）。
        if (requestCode != REQ_EXPORT_CHATLOG && requestCode != REQ_EXPORT_RUNLOG) return
        val text = pendingExport
        pendingExport = ""
        val uri = data?.data
        if (resultCode != RESULT_OK || uri == null || text.isEmpty()) return
        val bytes = text.toByteArray(Charsets.UTF_8)
        // 刻意分步写，不用 `?.use { ... } != null` 这种一行流：
        // `}` 之后换行再接 `!=` 会被 Kotlin 当成两条语句的边界，
        // 编译报的是「Expecting an element」，而报错位置指在 `!=` 上（踩过）。
        val written = runCatching {
            val out = contentResolver.openOutputStream(uri)
            if (out == null) {
                false
            } else {
                out.use { it.write(bytes) }
                true
            }
        }.getOrDefault(false)
        val msg = if (!written) {
            "导出失败：那个位置写不进去"
        } else if (requestCode == REQ_EXPORT_RUNLOG) {
            // 说清"里面有什么"，用户才敢发：这一步是排查链上唯一的证据来源。
            "已导出运行日志（${text.length} 个字符）"
        } else {
            "已导出 ${text.length} 个字符"
        }
        Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
    }

    // ------------------------------------------------------------ UI 小工具

    private fun addLevel(value: Int, title: String, desc: String) {
        val rb = RadioButton(this).apply {
            id = when (value) {
                AppConfig.LEVEL_FILL_ONLY -> R.id.rb_level_0
                AppConfig.LEVEL_POLL -> R.id.rb_level_2
                else -> R.id.rb_level_1
            }
            text = title
            textSize = 13f
            setTextColor(getColor(R.color.ink))
            setPadding(0, dp(8), 0, 0)
            isChecked = config.level == value
        }
        levelGroup.addView(rb)
        levelGroup.addView(note("　$desc"))
    }

    private fun section(title: String): ViewGroup {
        sectionIndex++
        return LinearLayout(this).apply {
            // 标记一下，方便最后按**显示顺序**统一重排编号（高级区是后来才挂上去的）
            tag = "sechead"
            orientation = LinearLayout.HORIZONTAL
            gravity = android.view.Gravity.CENTER_VERTICAL
            setPadding(0, dp(28), 0, dp(10))
            addView(mono("%02d".format(sectionIndex)).apply {
                setTextColor(getColor(R.color.ink))
            })
            addView(View(this@SettingsActivity).apply {
                layoutParams = LinearLayout.LayoutParams(0, dp(1), 1f).apply {
                    marginStart = dp(10)
                    marginEnd = dp(10)
                }
                setBackgroundColor(getColor(R.color.rule))
            })
            addView(mono(title))
        }
    }

    /**
     * 按**屏幕上实际顺序**重排段落编号。
     *
     * 为什么需要：编号是"创建顺序"给的，而「高级」那一段是最后才挂到页面上的 ——
     * 不重排的话，用户会看到 01 02 04 05 … 11 12 13 14，然后在最底部突然冒出 03 08 09 10。
     * 那种跳号看起来就像页面坏了。
     */
    private fun renumberSections(container: ViewGroup) {
        var n = 0
        fun walk(g: ViewGroup) {
            for (i in 0 until g.childCount) {
                val c = g.getChildAt(i)
                if (c.tag == "sechead" && c is ViewGroup) {
                    n++
                    (c.getChildAt(0) as? TextView)?.text = "%02d".format(n)
                } else if (c is ViewGroup) {
                    // 只有标了 skipWhenGone 的收纳盒才按显隐跳过；高级区虽然默认
                    // 收起，编号仍要算上（展开后不能和别的段重号）。
                    if (c.tag == "skipWhenGone" && c.visibility != View.VISIBLE) continue
                    walk(c)
                }
            }
        }
        walk(container)
        sectionIndex = n
    }

    /** 等宽小标签：11sp + 0.12 字距。中文没有大小写，层级只能靠这两样做出来。 */
    private fun mono(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 11f
        typeface = android.graphics.Typeface.MONOSPACE
        letterSpacing = 0.12f
        setTextColor(getColor(R.color.ink_faint))
        includeFontPadding = false
    }

    private fun note(text: String): TextView = TextView(this).apply {
        this.text = text
        // 12sp 承担的是 80~150 字的整段说明，在 1080 的屏上读起来像法律条文。
        // 13sp + 1.6 倍行高，是「一段话能连读」的下限；再大就会让整页变得很散。
        textSize = 13f
        setTextColor(getColor(R.color.ink_soft))
        setLineSpacing(0f, 1.6f)
        setPadding(0, dp(2), 0, dp(12))
    }

    /**
     * 一段的**真实状态**：现在到底走哪条路、被谁关的。
     *
     * 这一页有六处配置同时受两道闸控制 —— 插件页"这个功能装没装"、本页"这一阵用不用"。
     * 之前只画本页那一道，于是插件关掉时用户看到的还是「☑ 启用开场白」，
     * 而实际走的是模型：设了没生效，界面却处处显示生效。这种错自己很难发现，
     * 因为每一次检查都只看同一个地方。
     *
     * 所以凡是双闸的段落，开头都必须有一行说人话的结论，而不是让用户去两页对照。
     */
    private fun status(text: String, warn: Boolean): TextView = TextView(this).apply {
        this.text = text
        textSize = 12f
        setTextColor(getColor(if (warn) R.color.warn else R.color.ink))
        setBackgroundResource(R.drawable.bg_input)
        setPadding(dp(12), dp(9), dp(12), dp(9))
        setLineSpacing(dp(3).toFloat(), 1f)
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT,
        ).apply {
            topMargin = dp(2)
            bottomMargin = dp(8)
        }
    }

    /**
     * 会自己更新的状态行：从插件页回来时重算一次。
     *
     * 不做整页 `recreate()` —— 这一页到处是未保存的输入，重画会把用户刚打进
     * 「禁止词」「回复字数」里的内容一起丢掉，那比状态晚一拍严重得多。
     * 这里只重算这几行字，几乎零成本。[build] 返回 null 表示这一行现在不该出现
     * （比如插件已经打开，"关着"那句话就没必要留着）。
     */
    private fun liveStatus(build: () -> Pair<String, Boolean>?): TextView {
        val tv = status("", false)
        refreshers.add {
            val r = build()
            if (r == null) {
                tv.visibility = View.GONE
            } else {
                tv.visibility = View.VISIBLE
                tv.text = r.first
                tv.setTextColor(getColor(if (r.second) R.color.warn else R.color.ink))
            }
        }
        return tv
    }

    /**
     * 插件关着时：说清"现在发生什么"，再给一个直达按钮。
     *
     * 指向插件页而不是让用户自己去找 —— 这一段之所以显示成这样，原因在另一个页面，
     * 只写文字等于把找路这件事又推回去了。
     */
    private fun gateBanner(f: Feature, now: String): ViewGroup = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        setBackgroundResource(R.drawable.bg_input)
        setPadding(dp(12), dp(10), dp(12), dp(10))
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT,
        ).apply { bottomMargin = dp(10) }
        addView(TextView(this@SettingsActivity).apply {
            text = "现在：$now。"
            textSize = 12f
            setTextColor(getColor(R.color.warn))
            setLineSpacing(dp(3).toFloat(), 1f)
        })
        addView(TextView(this@SettingsActivity).apply {
            text = "下面这些内容不会丢 —— 插件页重新打开「${f.title}」，就按原样接着用。"
            textSize = 12f
            setTextColor(getColor(R.color.ink_soft))
            setLineSpacing(dp(3).toFloat(), 1f)
            setPadding(0, dp(4), 0, 0)
        })
        addView(Button(this@SettingsActivity, null, 0, R.style.OutlineButton).apply {
            text = "去插件页打开「${f.title}」"
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(38)
            ).apply { topMargin = dp(8) }
            setOnClickListener {
                startActivity(Intent(this@SettingsActivity, PluginsActivity::class.java))
            }
        })
    }

    /** 说明条只在插件关着时出现；打开之后回来，它要自己消失。 */
    private fun liveGate(f: Feature, now: String): View {
        val v = gateBanner(f, now)
        refreshers.add {
            v.visibility = if (config.feature(f)) View.GONE else View.VISIBLE
        }
        return v
    }

    /**
     * 插件关着时把一整块设成"看得见、点不动"。
     *
     * 为什么不能只是隐藏：内容是用户自己写的，藏起来会让人以为被删了（关掉不是删除，
     * 这句承诺得能看见）。为什么不能只是变灰：ViewGroup 的 isEnabled 不往子 View 传，
     * 只设容器的话「载入 20 条」照样能点 —— 一点就写配置，看起来像生效了。
     *
     * **输入框不移除**：save() 是从 [inputs] 里读的，不是从界面上读的，
     * 所以这里动的是可见性和可操作性，不会把已存的句子写成空。
     */
    private fun liveDim(v: View, f: Feature) {
        refreshers.add {
            if (config.feature(f)) {
                setEnabledDeep(v, true)
                v.alpha = 1f
            } else {
                setEnabledDeep(v, false)
                v.alpha = 0.72f
            }
        }
    }

    private fun setEnabledDeep(v: View, on: Boolean) {
        v.isEnabled = on
        if (v is ViewGroup) {
            for (i in 0 until v.childCount) setEnabledDeep(v.getChildAt(i), on)
        }
    }

    /** 勾选框统一样式。原来直接 new CheckBox，字号颜色跟着系统主题走，和别处不搭。 */
    private fun check(text: String, checked: Boolean, onToggle: (Boolean) -> Unit): CheckBox =
        CheckBox(this).apply {
            this.text = text
            textSize = 13f
            setTextColor(getColor(R.color.ink))
            setPadding(0, dp(8), 0, dp(8))
            isChecked = checked
            setOnCheckedChangeListener { _, on -> onToggle(on) }
        }

    /** 描边按钮：次要操作（清除冷却、切输入法、重置精力、载入模板…）。 */
    private fun action(text: String, onClick: () -> Unit): Button =
        Button(this, null, 0, R.style.OutlineButton).apply {
            this.text = text
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(40)
            ).apply { topMargin = dp(10) }
            setOnClickListener { onClick() }
        }

    /**
     * 实心按钮（段内唯一的主操作）。
     *
     * 原来全页只有页脚的「保存」是实心，于是「检查并下载新版本」和「清空本机记录」
     * 长得一模一样 —— 一个是每天要点的，一个是删数据的。实心只给"这一段你该点的那一下"。
     */
    private fun actionPrimary(text: String, onClick: () -> Unit): Button =
        Button(this, null, 0, R.style.PrimaryButton).apply {
            this.text = text
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(44)
            ).apply { topMargin = dp(12) }
            setOnClickListener { onClick() }
        }

    /** 文字链：不该和日常操作抢注意力的（导出、清空、更多方式）都降到这一档。 */
    private fun actionGhost(text: String, danger: Boolean = false, onClick: () -> Unit): Button =
        Button(this, null, 0, R.style.GhostButton).apply {
            this.text = text
            if (danger) setTextColor(getColor(R.color.danger))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(40)
            ).apply { topMargin = dp(4) }
            setOnClickListener { onClick() }
        }

    /** 正文：13sp + 1.6 行高。说明段落用 12sp 会让手机上每行挤 30 个字。 */
    private fun body(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 13f
        setTextColor(getColor(R.color.ink))
        setLineSpacing(dp(5).toFloat(), 1f)
        setPadding(0, dp(4), 0, dp(4))
    }

    /** 脚注：11sp 淡色，一行就说完的提醒（"导出前看一眼"这一类）。 */
    private fun hint(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 11f
        setTextColor(getColor(R.color.ink_faint))
        setLineSpacing(dp(3).toFloat(), 1f)
        setPadding(0, dp(4), 0, 0)
    }

    /**
     * 折叠块：一行可点的标题 + 内容。
     *
     * 内容**建好再隐藏**，不是展开时才建 —— `save()` 是从 [inputs] 读的，
     * 没建过的输入框读不到值，保存一次就会把「更新地址」写成空。
     * 隐藏不影响取值，只是看不见。
     */
    private fun fold(title: String, content: () -> ViewGroup): ViewGroup {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(12) }
        }
        val label = TextView(this).apply {
            text = title
            textSize = 13f
            setTextColor(getColor(R.color.ink_soft))
        }
        // 不用「▸ / ▾」：这两个字形在部分中文系统字体里会缩成一个小点，
        // 用户看不出「这一行能点」。直接写「展开 / 收起」—— 任何字体都不会画错，
        // 也不用猜那个三角朝哪边。
        val state = TextView(this).apply {
            text = "展开"
            textSize = 12f
            setTextColor(getColor(R.color.ink_faint))
        }
        val head = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = android.view.Gravity.CENTER_VERTICAL
            setPadding(0, dp(10), 0, dp(10))
            isClickable = true
            addView(label)
            addView(View(this@SettingsActivity).apply {
                layoutParams = LinearLayout.LayoutParams(0, 1, 1f)
            })
            addView(state)
        }
        // 先取出来再塞进去：这个 lambda 参数如果直接内联在 addView 的括号里，
        // check_local_calls 会把它当成「本文件里没定义的私有构造函数」—— 那条判据
        // 必须保守（改了函数名漏改调用处是 CI 白跑的头号原因），为一个 lambda
        // 参数给它开白名单等于把判据废掉，所以在调用侧绕过。
        val inner = content()
        val host = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            visibility = View.GONE
            // 展开后紧贴下一个复选框的话，那几项会被读成「折叠里的内容」。
            setPadding(0, 0, 0, dp(6))
            addView(inner)
        }
        head.setOnClickListener {
            val open = host.visibility != View.VISIBLE
            host.visibility = if (open) View.VISIBLE else View.GONE
            state.text = if (open) "收起" else "展开"
        }
        box.addView(head)
        box.addView(host)
        return box
    }

    /**
     * 语音输入诊断。
     *
     * 用户看到的那句"没有语音识别服务"，真实原因有三种，外观完全一样：
     *   ① 系统里真的没装（国产 ROM 常见 —— 键盘的语音是键盘自己带的，不经过系统）
     *   ② 装了但被包可见性挡住（Android 11+；我们已在 manifest 里声明 queries）
     *   ③ 有服务但不可用（Google 语音服务在国内连不上）
     * 这个弹窗负责把 ①/②/③ 分开，否则用户只能猜。
     */
    private fun showVoiceDiag() {
        val pm = packageManager
        val probe = Intent("android.speech.RecognitionService")
        val svcs = runCatching { pm.queryIntentServices(probe, 0) }.getOrNull().orEmpty()
        val mic = checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) ==
            android.content.pm.PackageManager.PERMISSION_GRANTED
        val sys = android.speech.SpeechRecognizer.isRecognitionAvailable(this)

        val sb = StringBuilder()
        sb.append("系统识别服务：").append(if (sys) "可用" else "不可用").append('\n')
        sb.append("找到的识别服务：").append(svcs.size).append(" 个\n")
        svcs.take(5).forEach { ri ->
            val label = runCatching { ri.loadLabel(pm).toString() }
                .getOrDefault(ri.serviceInfo.packageName)
            sb.append("　· ").append(label)
                .append("（").append(ri.serviceInfo.packageName).append("）\n")
        }
        sb.append("麦克风权限：").append(if (mic) "已授权" else "未授权").append("\n\n")
        sb.append(
            when {
                svcs.isEmpty() -> "这台机器没装任何语音识别服务。\n" +
                    "零成本的办法：点面板「换键盘」→ 用你自己键盘上的语音输入 → 打完切回来，一样能发。"
                !sys -> "有识别服务，但对 App 不可见或不可用（常见于没装 Google 语音服务的机器）。\n" +
                    "同样建议先走「换键盘」那条路。"
                !mic -> "服务可用，只差麦克风权限 —— 回面板点「说一句」，按提示授权即可。"
                else -> "看起来一切正常。若点「说一句」仍没反应，多半是该服务需要联网，或只装了离线模型。"
            }
        )
        AlertDialog.Builder(this)
            .setTitle("语音输入诊断")
            .setMessage(sb.toString().trim())
            .setPositiveButton("知道了", null)
            .show()
    }

    /** 实心按钮：全页只留给「保存」。上面那一堆都是改，只有这一步是落盘。 */
    private fun primary(text: String, onClick: () -> Unit): Button =
        Button(this, null, 0, R.style.PrimaryButton).apply {
            this.text = text
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(48)
            ).apply { topMargin = dp(32) }
            setOnClickListener { onClick() }
        }

    /** 输入框底样式：白底 + 1px 描边，聚焦时描边转墨黑（选择器在 bg_input.xml）。 */
    private fun editBase(value: String, inputType: Int, lines: Int): EditText =
        EditText(this).apply {
            setText(value)
            this.inputType = inputType
            textSize = 13f
            setTextColor(getColor(R.color.ink))
            setHintTextColor(getColor(R.color.ink_faint))
            setBackgroundResource(R.drawable.bg_input)
            setPadding(dp(12), dp(10), dp(12), dp(10))
            gravity = android.view.Gravity.CENTER_VERTICAL or android.view.Gravity.START
            if (lines > 1) minLines = lines
        }

    /**
     * 顶部摘要：六项最常查的当前值。
     *
     * 只读、不跳转 —— 它是"体检结果"，不是入口。
     * 设置页十几段，改完常常忘了现在生效的是哪一套人设、模型是不是填对了；
     * 这几行省掉的是"翻五屏去确认"。数值取的是**当前生效**，不是输入框里的草稿。
     *
     * 行数固定、值在 onResume 重算：从插件页回来时「开场白」「插件」两行必须立刻改口，
     * 否则摘要会替一个已经不成立的结论作证 —— 那比没有摘要更糟。
     */
    private fun summaryCard(): ViewGroup {
        val values = ArrayList<TextView>()
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundResource(R.drawable.bg_input)
            setPadding(dp(14), dp(12), dp(14), dp(12))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ).apply { topMargin = dp(14) }
        }
        summaryRows().forEach { row ->
            box.addView(LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                addView(TextView(this@SettingsActivity).apply {
                    text = row.first
                    textSize = 11f
                    setTextColor(getColor(R.color.ink_faint))
                    width = dp(64)
                })
                val tv = TextView(this@SettingsActivity).apply {
                    text = row.second
                    textSize = 12f
                    setTextColor(getColor(R.color.ink))
                }
                values.add(tv)
                addView(tv, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
            })
        }
        refreshers.add {
            summaryRows().forEachIndexed { i, row ->
                values.getOrNull(i)?.text = row.second
            }
        }
        return box
    }

    /** 摘要每一行的「标签 to 值」。 */
    private fun summaryRows(): List<Pair<String, String>> {
        val p = PersonaLoader.resolve(this, config).persona
        val preset = PersonaPresets.list(this)
            .firstOrNull { it.id == PersonaPresets.activeId(this) }?.name.orEmpty()
            .ifEmpty { "默认" }
        val model = when {
            // 演练模式开着的时候，"模型"这一行必须最先说这件事：
            // 它一开就完全不调模型，回复是从样例里拼的。写在摘要里，
            // 才不会出现"明明填了 Key，回复却像模板"的困惑。
            config.drillMode -> "演练模式（不调模型）"
            config.distributionEnabled -> "内置接口（成员版）"
            else -> {
                val host = config.llmBaseUrl.substringAfter("://").substringBefore("/")
                config.llmModel.ifEmpty { "未填模型名" } +
                    if (host.isEmpty()) " · 地址未填" else " · $host"
            }
        }
        // 开场白这一行必须带上插件闸门：只写"未启用"的话，插件关着时这里显示
        // "3 条"，用户会以为在用库 —— 而实际走的是模型。摘要的作用就是说真话。
        // 「多发」也要看真的填了几条：五条全空时引擎会退回库，摘要不能停留在"五条"。
        val multiFilled = config.greetingMultiLines.count { it.isNotBlank() }
        val greet = when {
            !config.feature(Feature.GREETING) -> "插件关着（走模型）"
            !config.greetingEnabled -> "未启用"
            // 写「已填几条/共几条」而不是写死「五条」：用户填了两条时看到「五条」
            // 会以为程序还要再发三条 —— 实际是填几条发几条。
            config.greetingMulti && multiFilled > 0 ->
                "多发 · ${multiFilled}/${AppConfig.GREETING_MULTI_SLOTS} 条"
            config.greetingLines.isEmpty() -> "库空（走模型）"
            else -> "${config.greetingLines.size} 条"
        }
        val rejoinGreet = if (config.rejoinGreetingLines.isEmpty()) {
            "留空（走模型）"
        } else {
            "${config.rejoinGreetingLines.size} 条轮换"
        }
        // 这一行必须三态写清：开关关着 / 开着但库空 / 真的在用。
        // 只写「N 条」的话，开关关着时用户会以为在跑固定话术（同「开场白」那行的老毛病）。
        // 「限制模型调用」开着时，BOSS 里模型完全不调：库空/没开库就是这一轮不回。
        val bossNoModelOn = config.feature(Feature.BOSS_NO_MODEL)
        val fixedReply = when {
            !config.feature(Feature.FIXED_REPLY) ->
                if (bossNoModelOn) "插件里关着（BOSS 限制模型：不回，不调模型）"
                else "插件里关着（走模型）"
            config.fixedReplyLines.isEmpty() ->
                if (bossNoModelOn) "插件里开着但库空（BOSS 限制模型：不回）"
                else "插件里开着但库空（走模型）"
            else -> "${config.fixedReplyLines.size} 条轮换"
        }
        val modelGuard = if (bossNoModelOn) {
            "BOSS 里不调模型（只用固定话术）"
        } else {
            "关着（BOSS 里也允许调模型）"
        }
        // 同固定回复那行：三态写清（插件关着 / 开着但关键词空 / N 个词），
        // 只写「N 个」会让关着插件的人以为演示会去搜。
        val bossSearch = when {
            !config.feature(Feature.BOSS_SEARCH) -> "插件里关着"
            config.bossSearchKeywords.isEmpty() -> "插件里开着但关键词空"
            else -> "${config.bossSearchKeywords.size} 个关键词"
        }
        // 58 同城：同一份关键词；三态写清（插件关着 / 开着但关键词空 / N 个关键词）。
        val wubaSearch = when {
            !config.feature(Feature.WUBA_SEARCH) -> "插件里关着"
            config.bossSearchKeywords.isEmpty() -> "插件里开着但关键词空"
            else -> "${config.bossSearchKeywords.size} 个关键词"
        }
        // 插件这一行是"为什么某些设置看起来没生效"的索引：
        // 一次看到关着哪几项，不用两页对照。
        val offFeatures = Feature.values().filter { !config.feature(it) }
        val plugins = if (offFeatures.isEmpty()) {
            "全部开启（${Feature.values().size} 项）"
        } else {
            val names = offFeatures.take(3).joinToString("、") { it.title }
            val more = if (offFeatures.size > 3) " 等" else ""
            "关着 ${offFeatures.size} 项：${names}${more}"
        }
        return listOf(
            "模型" to model,
            "目标平台" to "${config.targetPackages.size} 个",
            "当前人设" to "$preset（${p.fewShot.size} 样例 / ${p.rules.size} 准则）",
            "开场白" to greet,
            "二次招呼" to rejoinGreet,
            "固定回复" to fixedReply,
            "BOSS 限制" to modelGuard,
            "BOSS 搜索" to bossSearch,
            "58 投递" to wubaSearch,
            "插件" to plugins,
        )
    }

    private fun field(
        key: String,
        label: String,
        value: String,
        inputType: Int,
        singleLine: Boolean = true,
    ): ViewGroup {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(6), 0, dp(6))
        }
        // 字段名做成等宽小标签，和段落头同一套语气；值才是 13sp 的正文
        box.addView(mono(label).apply { setPadding(0, 0, 0, dp(6)) })
        val edit = editBase(value, inputType, 1).apply {
            // 多行字段（开场白一行一句）必须放行换行，否则全被压成一行
            setSingleLine(singleLine)
            if (!singleLine) {
                minLines = 4
                maxLines = 8
                scrollableInside()
            }
        }
        inputs[key] = edit
        box.addView(edit)
        return box
    }

    private fun multi(key: String, value: String, lines: Int): EditText {
        val edit = editBase(
            value,
            InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE,
            lines,
        ).apply {
            // 多行块从顶部开始写，否则光标停在中间看着像坏了
            gravity = android.view.Gravity.TOP or android.view.Gravity.START
            scrollableInside()
        }
        inputs[key] = edit
        return edit
    }

    /**
     * 让多行输入框在 ScrollView 里**自己滚**。
     *
     * 不补这一下会怎样：手指一落在框上，外层 ScrollView 就把滑动事件抢走，
     * 框里内容超过可见高度时既看不全、也滚不动 ——
     * 「开场白填了十几条，改到后面根本够不着」就是这么来的。真机确认过。
     *
     * 只对**多行**框生效。单行框绝不能这么干：那样手指落在任何一行输入框上
     * 都划不动页面，整页会像被钉住。
     */
    private fun EditText.scrollableInside() = apply {
        isVerticalScrollBarEnabled = true
        scrollBarStyle = ScrollView.SCROLLBARS_INSIDE_INSET
        setOnTouchListener { view, e ->
            when (e.actionMasked) {
                android.view.MotionEvent.ACTION_DOWN ->
                    view.parent?.requestDisallowInterceptTouchEvent(true)
                android.view.MotionEvent.ACTION_UP,
                android.view.MotionEvent.ACTION_CANCEL ->
                    view.parent?.requestDisallowInterceptTouchEvent(false)
            }
            false
        }
    }

    /**
     * 全屏编辑一个长文本字段。
     *
     * 为什么要有：开场白这种"一行一条、几十行"的东西，卡片里给多高都不够 ——
     * 给 8 行照样得眯着眼找第 13 条。弹一个接近全屏的框，改完点确定回填，
     * 保存逻辑完全不变（还是走原输入框）。
     */
    private fun fullScreenEdit(key: String, title: String) {
        val src = inputs[key] ?: return
        val big = editBase(
            src.text.toString(),
            InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE,
            1,
        ).apply {
            gravity = android.view.Gravity.TOP or android.view.Gravity.START
            minLines = 14
            scrollableInside()
        }
        AlertDialog.Builder(this)
            .setTitle(title)
            .setView(
                ScrollView(this).apply {
                    setPadding(dp(16), dp(8), dp(16), 0)
                    addView(big)
                }
            )
            .setPositiveButton("确定") { _, _ -> src.setText(big.text.toString()) }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    companion object {
        /**
         * 「滚到哪一段」的 extra，值是 [section] 的标题原文（如 "节奏护栏"）。
         *
         * 用标题而不是新建一套 id：这一页的段是代码里现搭的，没有稳定的 view id，
         * 而 `findSection` 本来就按标题找（navRow 用的也是它）。多一套映射就多一处
         * 改段名时忘了同步 —— 那种错不会报错，只会"跳转点了没反应"。
         */
        const val EXTRA_FOCUS = "focus_section"
    }
}
