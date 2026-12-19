package com.autoreply.app.platform

import android.content.ClipboardManager
import com.autoreply.app.core.AppConfig
import com.autoreply.app.ime.AutoReplyImeService

/**
 * 从剪贴板读「用户复制的对方原话」，当生成上下文。
 *
 * 抽成独立工具是因为它有三个调用方：ReplyRunner（自动/输入法面板路径）、
 * MainActivity 的「生成并填入」按钮（首页手动路径），以及「复制即触发」监听。
 * 过滤规则共用一份，避免出现"首页能用、面板不能用"的漂移。
 *
 * Android 10+（尤其小米 MIUI/HyperOS）会限制后台无障碍服务读取剪贴板，
 * 但**当前激活的输入法**拥有合法的前台级剪贴板读取权，因此优先用传入 context 读，
 * 读空时自动回退到 [AutoReplyImeService.instance] 读取。
 *
 * 四类内容必须排除，否则会自己回自己或把无关文本喂给模型：
 *   1. 我们刚写进去的草稿（[AppConfig.lastClipboardDraft]）
 *   2. 抓取工具的 dump 文本（以 `# pkg=` 开头、带节点树）
 *   3. 网址、8 位以上纯数字（订单号/手机号/微信号数字串）或单字符无意义字母/数字
 *   4. 超过 300 字或超过 4 行的整段长文
 */
object ClipboardPeerText {

    private val PURE_LONG_DIGITS = Regex("^\\d{8,}$")
    private val SINGLE_ASCII_ALNUM = Regex("^[A-Za-z0-9]$")

    /**
     * 包名 / 类名 / 路径这类"代码串"：com.jiaoliuqu.fengyue、android.widget.EditText。
     *
     * 2026-12-19 觅友真机：剪贴板里是包名（或应用标识）时被当成对方原话喂给模型，
     * 回复变成「这啥，应用名啊？你是从哪儿看到这个的」。聊天原话不会长成
     * "带点的纯 ASCII 标识符"，这类内容必须挡在上下文之外。
     */
    private val PACKAGE_LIKE = Regex("^[A-Za-z][A-Za-z0-9_]*(\\.[A-Za-z0-9_]+)+$")

    /** 下划线标识串：cn_soulapp_android、activity_main、auto_reply。 */
    private val SNAKE_CODE = Regex("^[A-Za-z0-9]+(_[A-Za-z0-9]+)+$")

    /** 纯 ASCII 标识符/路径（没有空格和中文）：autoreply、BuildConfig、v1.2.3 等。 */
    private val ASCII_TOKEN = Regex("^[A-Za-z0-9_./:@#\\-]+$")

    /** 代码/自动化相关字样，出现即不当聊天原话。 */
    private val CODE_HINT = Regex("(?i)(autoreply|auto_reply|buildconfig|applicationid|pkg=|viewid|classname)")

    fun read(context: android.content.Context, config: AppConfig): String? {
        val raw = readRaw(context).ifEmpty {
            val ime = AutoReplyImeService.instance
            if (ime != null && ime !== context) readRaw(ime) else ""
        }
        return sanitize(raw, config)
    }

    /** 直接读系统剪贴板原始文本，供本类及简输入监听共用。 */
    fun readRaw(context: android.content.Context): String {
        val cm = try {
            context.getSystemService(ClipboardManager::class.java)
        } catch (_: Exception) {
            null
        } ?: return ""
        return try {
            cm.primaryClip
                ?.takeIf { it.itemCount > 0 }
                ?.getItemAt(0)
                ?.text
                ?.toString()
                ?.trim()
                .orEmpty()
        } catch (_: Exception) {
            ""
        }
    }

    /** 过滤掉自家草稿、dump、网址、订单号等非聊天原话。 */
    fun sanitize(raw: String?, config: AppConfig): String? {
        val text = raw?.trim().orEmpty()
        if (text.isEmpty() || text.length > 300) return null
        if (SINGLE_ASCII_ALNUM.matches(text)) return null
        // 包名 / 类名 / 下划线标识串 / 自动化字样：不是对方说的话
        if (PACKAGE_LIKE.matches(text)) return null
        if (SNAKE_CODE.matches(text)) return null
        if (CODE_HINT.containsMatchIn(text)) return null
        // 纯 ASCII 标识串（≥6 且没有空格/中文）：英文短词 "hello" 仍放行
        if (ASCII_TOKEN.matches(text) && text.length >= 6) return null
        // 平台自己的名字（复制了应用名/包名）也不该被当成对方消息
        if (isPlatformIdentity(text)) return null
        if (text == config.lastClipboardDraft.trim()) return null
        if (text.startsWith("# pkg=") || text.contains("当前窗口（排查用）")) return null
        if (text.startsWith("http://", ignoreCase = true) ||
            text.startsWith("https://", ignoreCase = true)
        ) return null
        if (PURE_LONG_DIGITS.matches(text)) return null
        // 节点树 dump 或长段复制（超过 4 行）不该进模型
        if (text.lines().size > 4) return null
        return text
    }

    /** 是不是某个已登记平台的名字 / 包名本身（如「觅友」「com.jiaoliuqu.fengyue」）。 */
    private fun isPlatformIdentity(text: String): Boolean {
        val keys = Profiles.supported()
        if (keys.isEmpty()) return false
        for (pkg in keys) {
            if (text == pkg) return true
            val label = Profiles.forPackage(pkg)?.label.orEmpty()
            if (label.isNotEmpty() && text == label) return true
        }
        return false
    }
}
