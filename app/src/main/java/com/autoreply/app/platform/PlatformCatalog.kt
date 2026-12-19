package com.autoreply.app.platform

import android.content.Context

/**
 * 内置平台目录：哪些平台已经适配好、本机装了哪些、该运行哪一个或哪几个。
 *
 * 为什么要有它：profiles.json 里已经内置了全部适配平台，但设置页的「目标应用」
 * 之前还要求用户自己背包名、一行行手填 —— 填错一个字母就变成「一个都没装」，
 * 想换平台/多选只能靠删行。现在统一从 profiles.json 读平台清单（唯一真相：
 * 新增平台只改 json，不用改 Kotlin），用 PackageManager 判断本机装了哪些
 * （Android 11+ 依赖 AndroidManifest 的 `<queries>` 声明，见 verify_manifest_queries），
 * 再让用户在「运行一个 / 运行多个」之间选。
 */
object PlatformCatalog {

    /** 一个内置平台的本机检测结果。 */
    data class Entry(val pkg: String, val label: String, val installed: Boolean)

    /** 联调沙盒假平台：只在 debug 清单里，不能出现在真机的自动检测结果里。 */
    private const val MOCK_PREFIX = "com.mock."

    /** profiles.json 里登记过的真实平台（排除沙盒假平台）。 */
    fun isReal(pkg: String): Boolean =
        pkg.isNotEmpty() && !pkg.startsWith(MOCK_PREFIX) && Profiles.forPackage(pkg) != null

    /**
     * 平台显示名：优先 profiles.json 的 label，其次系统里该 App 的应用名，最后回落包名。
     * 收在一处是为了设置页 / 首页 / 提示里的叫法一致，不出现「一个叫 Soul、一个叫包名」。
     */
    fun labelOf(context: Context, pkg: String): String {
        Profiles.load(context)
        val fromProfile = Profiles.forPackage(pkg)?.label?.trim().orEmpty()
        if (fromProfile.isNotEmpty()) return fromProfile
        val fromPm = runCatching {
            val pm = context.packageManager
            pm.getApplicationLabel(pm.getApplicationInfo(pkg, 0)).toString()
        }.getOrDefault("")
        return fromPm.ifBlank { pkg }
    }

    /** 内置平台清单（来自 profiles.json，不含沙盒假平台）。 */
    fun builtIn(context: Context): List<Pair<String, String>> {
        Profiles.load(context)
        return Profiles.supported()
            .filter { isReal(it) }
            .map { it to labelOf(context, it) }
    }

    /** 内置平台在本机装没装（能否被拉起来）。 */
    fun entries(context: Context): List<Entry> =
        builtIn(context).map { (pkg, label) ->
            Entry(pkg, label, canLaunch(context, pkg))
        }

    /** 本机已安装的内置平台（自动检测的结果）。 */
    fun installed(context: Context): List<Entry> = entries(context).filter { it.installed }

    /**
     * 能否被拉起来：getLaunchIntentForPackage 非空。
     * 不用 getPackageInfo：被停用的 App 也「装了」，但打开必然失败；这里和
     * ProfileGreetBubble / 演示预检「能启动才算可用」保持同一判据。
     */
    fun canLaunch(context: Context, pkg: String): Boolean =
        pkg.isNotEmpty() && runCatching {
            context.packageManager.getLaunchIntentForPackage(pkg) != null
        }.getOrDefault(false)

    /** 配置里当前还能用的目标（过滤空行 / 重复 / 已卸载 / 无法启动的）。 */
    fun usableTargets(context: Context, configured: List<String>): List<String> =
        configured.map { it.trim() }.filter { it.isNotEmpty() }.distinct()
            .filter { canLaunch(context, it) }

    /**
     * 合并设置页的勾选与手填包名：勾选（已装内置平台）在前、手填（其他包名）在后，
     * 去空去重。纯函数，判据脚本可以独立复算。
     */
    fun mergeSelection(checked: List<String>, manual: List<String>): List<String> =
        (checked + manual)
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .distinct()
}
