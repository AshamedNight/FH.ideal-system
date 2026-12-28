package com.autoreply.app.platform.surface

import com.autoreply.app.platform.PlatformProfile
import com.autoreply.app.platform.Selector
import java.util.Locale

/**
 * 版本指纹 + 安全模式（方案稿 4.3，审稿 P1 #3）。
 *
 * ## 为什么要有这一层
 *
 * 读屏配置（`assets/profiles.json` 里的 selector 列表）是**对着某个平台版本的
 * 界面 dump 写出来的**。平台一升级，viewId 改个名 / 布局挪一格，同一套选择器
 * 就会从「命中 8 条消息」变成「0 条」甚至「误命中别的节点」。
 * 受影响的不是「回复好不好」，是**往错的地方写**：
 * 输入框找不到 + 发送键按边缘兜底 → 可能点在别处；或者把一句话填进一个
 * 根本不是输入框的 EditText。
 *
 * 所以这里在「写」之前加一道闸：
 *
 *  1. **配置指纹** [configFingerprint]：一份平台配置的稳定摘要（只看影响
 *     读写的字段：message/input/send/… 的 selector）；配置一改就变。
 *  2. **运行时指纹** [SurfaceFacts.signature]：设备上该平台 App 的
 *     `versionName + versionCode`（§4.3「版本指纹」）。没安装/拿不到 = 空。
 *  3. **安全模式** [SurfaceFacts.mode]：
 *       - [Mode.WRITE]  正常：允许写（填框/点发送键）
 *       - [Mode.READ_ONLY] 配置与运行时对不上 → **只读不写**：读消息、
 *         生成草稿、显示给人看都可以；**不自动填框、不点发送、不点任何兜底按钮**。
 *       - [Mode.UNKNOWN] 没有可校验的指纹（配置缺、设备读不到版本、首次没基线）
 *         → 不盲写：等同「只读」，但文案说明是*没基线*而不是*对不上*。
 *
 * ## 「对不上」和「没基线」为什么分开
 *
 * 对不上 = 之前记过这台设备上这个平台的版本，现在变了 —— 平台升级了，
 * 配置必须重新适配，用户该看到「需要重新适配」的**明确提示**。
 * 没基线 = 新设备 / 新平台 / 清过数据 —— 还没记过版本，谈不上「变了」，
 * 但也不能假设当前版本和配置匹配：写侧仍然只读（保守），
 * 等一次「适配确认」（用户在设置里确认当前版本）才放开写。
 *
 * ## 为什么不直接按 versionName 比
 *
 * 「同版本号不同包」和「包名一样但换了签名/重打包」都常见（渠道包、内测包）。
 * 但 versionCode 在各渠道常一致，签名又不好比。这里用 `versionName|versionCode`
 * 一起算，**只做一代记录**（每平台一个 last-good），不比签名：
 * 真出现「包名版本号一样、内容却变了」是罕见的，宁可少拦一次也不要误拦一堆。
 */
object ProfileFingerprint {

    /** 安全模式。 */
    enum class Mode {
        /** 指纹一致：允许写。 */
        WRITE,
        /** 指纹不一致：只读不写，UI 明示「需要重新适配」。 */
        READ_ONLY,
        /** 没基线：写侧先按只读处理（保守），等用户确认。 */
        UNKNOWN;

        /** 安全模式是否允许写（填框 / 点发送键 / 写剪贴板）。成员方法，调用处无需 import。 */
        fun canWrite(): Boolean = this == WRITE
    }

    data class Verdict(
        val mode: Mode,
        /** 给人看的一句话（下面「为什么」那一行直接展示）。 */
        val hint: String,
        /** 配置指纹（改 profiles.json 会变）。 */
        val config: String,
        /** 运行时指纹 `versionName|versionCode`；没装/读不到为空。 */
        val runtime: String,
        /** 之前记下的基线（没有为空）。 */
        val baseline: String,
    )

    /**
     * 配置指纹：只看「读写相关」的字段的稳定摘要。
     *
     * 为什么不直接对整段 profiles.json 取 hash：改一个平台的 `label`、
     * 注释、或者别的平台加了一段，指纹都会变 —— 那就变成「配置一动就走只读」，
     * 每次加平台都要重新确认所有平台，提示会被点成肌肉记忆。
     * 所以只取这个平台自己会影响读写的那些字段（选择器文本 + 关键开关）。
     *
     * 这里用一份**稳定序列化**（字段按固定顺序拼，不含对象 hashCode，
     * 跨进程一致）。算法只用 FNV-1a 32 位两段拼成 16 位十六进制 ——
     * 只要「变没变」，不需要防碰撞（不是密码用途）。
     */
    fun configFingerprint(profile: PlatformProfile): String {
        val sb = StringBuilder()
        fun sec(name: String, sels: List<Selector>) {
            sb.append(name).append('=')
            for (s in sels) sb.append(s.by).append(':').append(s.value).append(';')
            sb.append('|')
        }
        sb.append("pkg=").append(profile.pkg).append('|')
        sec("ml", profile.messageList)
        sec("msg", profile.message)
        sec("in", profile.input)
        sec("ph", profile.pageHint)
        sec("send", profile.send)
        sec("listItem", profile.listItem)
        sec("next", profile.nextUnread)
        sec("notice", profile.notice)
        sb.append("ex=").append(profile.exclude.joinToString(",")).append('|')
        sb.append("ph2=").append(profile.inputPlaceholder.joinToString(",")).append('|')
        sb.append("edge=").append(profile.sendEdgeTap).append('|')
        sb.append("off=").append(profile.sendTapOffset).append('|')
        // 写侧降级开关也进指纹：改了它，草稿从「填框」变「只进剪贴板」——
        // 对用户是交付方式变了，不能当「配置没动」。
        sb.append("clip=").append(profile.clipboardPreferred).append('|')
        // 读侧降级（readFallback）不进指纹：它只影响读，不影响写；
        // 但为了「平台配置动过就该重新确认」，它和 label 一样保守地留在外面
        // （改它不会导致写错东西，所以不触发只读）。
        val h1 = fnv1a32(sb.toString(), 0x811C9DC5L)
        val h2 = fnv1a32(sb.toString(), 0x1234ABCDL)
        // 24 位十六进制 = h1 的 8 位 + h2 的 16 位（h2 的 32 位拆成两个 %08x）。
        return String.format(Locale.ROOT, "%08x%08x%08x", h1, h2, h2)
    }

    /** 弹窗打开期间平台可能被更新，不能替用户确认另一个版本。 */
    fun canConfirm(pkg: String, shown: String, profile: PlatformProfile?, current: String): Boolean =
        pkg.isNotBlank() && profile?.pkg == pkg && shown.isNotBlank() && shown == current

    /** 无基线的跳过/撤销持续静默；已确认平台的升级提醒只跳过当次版本。 */
    fun needsPrompt(version: String, baseline: String, dismissed: String?): Boolean =
        version.isNotBlank() && version != baseline &&
            (dismissed == null || (baseline.isNotBlank() && dismissed != version))

    /** 运行目标只影响预选，不参与检测。旧版无法区分跳过与未展示，迁移时不预选。 */
    fun preselect(pkg: String, targets: Set<String>, legacy: Boolean): Boolean =
        !legacy && (targets.isEmpty() || pkg in targets)

    fun matchesSelection(selected: Map<String, String>, current: Map<String, String>): Boolean =
        selected.isNotEmpty() && selected.all { (pkg, version) ->
            version.isNotBlank() && current[pkg] == version
        }

    /** 生成期间撤销或升级要拦截；刚确认的版本也不能给旧任务补授权。 */
    fun forDelivery(start: Verdict, current: Verdict): Verdict = when {
        !start.mode.canWrite() -> start
        !current.mode.canWrite() -> current
        start.runtime != current.runtime || start.config != current.config ->
            current.copy(mode = Mode.READ_ONLY, hint = "生成期间平台发生变化，请重新生成")
        else -> current
    }

    private fun fnv1a32(s: String, seed: Long): Long {
        var h = seed and 0xFFFFFFFFL
        for (b in s.toByteArray(Charsets.UTF_8)) {
            h = h xor (b.toLong() and 0xFFL)
            h = (h * 0x01000193L) and 0xFFFFFFFFL
        }
        return h
    }

    /**
     * 运行时指纹：`versionName|versionCode`。没安装 / 读不到 → 空串。
     * 调用方负责传（Android 需要 PackageManager，纯 JVM 单测传空即可）。
     */
    fun runtimeFingerprint(versionName: String?, versionCode: Long?): String =
        if (versionName.isNullOrEmpty() && versionCode == null) ""
        else "${versionName ?: "?"}|${versionCode ?: "?"}"

    /**
     * 判定安全模式。
     *
     * @param baseline 之前记下的 [runtime] 基线（SharedPreferences / 单测）。
     *   第一次见到这个平台时传 null / 空 → [Mode.UNKNOWN]（不盲写）。
     */
    fun verdict(profile: PlatformProfile, runtime: String, baseline: String?): Verdict {
        val cfg = configFingerprint(profile)
        val base = baseline.orEmpty()
        return when {
            runtime.isBlank() -> Verdict(
                Mode.UNKNOWN, "读不到平台版本，先只读不写", cfg, runtime, base,
            )
            base.isBlank() -> Verdict(
                Mode.UNKNOWN,
                "请到设置 → 目标应用确认平台版本，确认前只读不写",
                cfg, runtime, base,
            )
            base == runtime -> Verdict(Mode.WRITE, "", cfg, runtime, base)
            else -> Verdict(
                Mode.READ_ONLY,
                "平台版本变了（$base → $runtime），只读不写，请到设置 → 目标应用重新确认",
                cfg, runtime, base,
            )
        }
    }
}
