package com.autoreply.app.core.log

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import com.autoreply.app.core.AppConfig
import org.json.JSONObject
import java.io.File
import java.security.KeyStore
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * 本机聊天记录：把「程序实际读到的对话」和「生成过的草稿」追加成密文文件。
 *
 * ## 为什么记的是"读到的"，不是"真实的"
 *
 * 程序只在你打开会话、且它读了一次界面时才知道对话内容。所以：
 * - 没打开过的会话没有记录；
 * - 消息的**真实发送时间**拿不到（屏幕上只有"今天 11:02"这种节点，没有可用文本），
 *   记的是**首次读到它的时间**；
 * - 语音 / 图片 / 表情没有文字节点，记不到 —— 导出后可能看到"跳了一句"的错觉。
 *
 * 这三点都写在导出的文件头里，避免以后翻记录时误以为是完整聊天史。
 *
 * ## 存哪、留多久
 *
 * `filesDir/chatlog/YYYY-MM-DD.txt`，按天一个文件、追加写，**零权限**。
 * 超过 [KEEP_DAYS] 天自动删（在写入时顺手做，不需要后台任务）。
 * 导出走系统的"保存到文件"（SAF），由用户自己选位置。
 *
 * ## 2026-12-24（方案稿 P0 第 1 条）：为什么是密文
 *
 * 原来直接 appendText 明文行 —— 手机丢了、被 root、`adb backup` 拿到 filesDir，
 * 整份聊天史就是一份纯文本。现在每行落盘是 `enc:v1:<base64(iv||密文)>`：
 * AES-256-GCM，密钥在 Android Keystore 里（不可导出、进不在 APK 里）。
 * 导出时**在内存里**解回明文交给用户（导出文件本身仍由用户决定，所以仍是明文 txt）。
 *
 * 取舍：Keystore 密钥不可导出，清数据 / 换机后旧密文解不开 —— 那是本机记录，
 * 不是需要迁移的数据。以前的明文老行（没有 `enc:` 前缀）仍按原样读出，
 * 这样升级前写的记录不会变成乱码。
 */
object ChatLogStore {

    private const val DIR = "chatlog"
    private const val KEEP_DAYS = 30

    /** 一行落盘的密文标记；老明文行没有它，读取时按原样返。 */
    private const val ENC_PREFIX = "enc:v1:"

    /** Keystore 别名与算法参数。GCM 的 12 字节 IV 是 NIST 推荐值。 */
    private const val KEY_ALIAS = "autoreply.chatlog.aes"
    private const val TRANSFORM = "AES/GCM/NoPadding"
    private const val IV_BYTES = 12
    private const val GCM_TAG_BITS = 128

    /** 一条待记录的消息。刻意不依赖 platform 包的 ChatMessage —— core 不该反过来依赖 platform。 */
    data class Entry(val text: String, val fromOther: Boolean)

    /**
     * 进程内去重：同一条消息在一次运行里会被读到很多次（判定、填入、连点各读一次）。
     *
     * 用有界 LinkedHashSet 而不是覆写 `removeEldestEntry` —— 后者要覆写
     * Java 的 protected 方法，签名对不上就是编译错误，而这条路径每天只跑几百次，
     * 手动淘汰一点不麻烦。
     */
    private val seen = LinkedHashSet<String>()

    /** 记一笔；已经记过返回 false。超过 800 条淘汰最早的。 */
    private fun remember(fp: String): Boolean {
        if (!seen.add(fp)) return false
        if (seen.size > 800) {
            val it = seen.iterator()
            if (it.hasNext()) {
                it.next()
                it.remove()
            }
        }
        return true
    }

    private var lastCleanupDay = 0L

    /** 目录本身不创建 —— 没打开记录开关的人，不该在私有目录里多一个空文件夹。 */
    fun dir(context: Context): File = File(context.filesDir, DIR)

    fun files(context: Context): List<File> =
        dir(context).listFiles { f -> f.isFile && f.name.endsWith(".txt") }
            ?.sortedBy { it.name } ?: emptyList()

    fun sizeBytes(context: Context): Long = files(context).sumOf { it.length() }

    /**
     * 记录一次读到的对话。
     *
     * 跨进程重启的去重靠"每个会话最后一条"游标（存 SharedPreferences）：
     * 在新列表里找到那条，只写它后面的。找不到（对话已滚走）就整段重写一次，
     * 进程内 [seen] 能挡住大部分重复。
     */
    fun record(
        context: Context,
        platform: String,
        peer: String,
        messages: List<Entry>,
        now: Long = System.currentTimeMillis(),
    ) {
        val list = messages.filter { it.text.isNotBlank() }
        if (list.isEmpty()) return

        val key = cursorKey(platform, peer)
        val sp = context.getSharedPreferences("chatlog_cursor", Context.MODE_PRIVATE)
        val cursor = sp.getString(key, "").orEmpty()
        val start = if (cursor.isEmpty()) {
            0
        } else {
            val at = list.indexOfLast { mark(it) == cursor }
            if (at >= 0) at + 1 else 0
        }
        if (start >= list.size) return

        val file = dayFile(context, now)
        markPersona(context, now)
        val tm = hhmm(now)
        val fresh = list.subList(start, list.size)
        // 游标失效（对话滚走了、找不到那条）时只能整段重写，
        // 这时才靠进程内 [seen] 去重；正常情况下按位置续写，
        // **不做**内容去重 —— 否则对方连发两个「哈哈」会被并成一条。
        val rewrite = start == 0 && cursor.isNotEmpty()
        for (e in fresh) {
            val fp = "$platform|$peer|${mark(e)}"
            if (rewrite) {
                if (!remember(fp)) continue
            } else {
                remember(fp)
            }
            append(file, "[$tm] ${peer.ifBlank { "未知会话" }} ${if (e.fromOther) "对方" else "我"}：${e.text}")
        }
        sp.edit().putString(key, mark(list.last())).apply()
        cleanup(context, now)
    }

    /**
     * 记录一条生成出来的草稿。
     *
     * 和"我：…"分开写，是为了复盘时能一眼看出哪句是 AI 写的、有没有真的发出去。
     * 是否发送以之后读到的「我：…」为准 —— 那才是真的发出去了。
     */
    fun draft(
        context: Context,
        platform: String,
        peer: String,
        text: String,
        delivery: String,
        now: Long = System.currentTimeMillis(),
    ) {
        if (text.isBlank()) return
        val fp = "$platform|$peer|D|${text.take(120)}"
        if (!remember(fp)) return
        markPersona(context, now)
        append(
            dayFile(context, now),
            "[${hhmm(now)}] ${peer.ifBlank { "未知会话" }} 草稿（$delivery）：$text",
        )
        cleanup(context, now)
    }

    /** 导出全文（已解密回明文）。没有记录时返回空串，调用方负责提示。 */
    fun exportText(context: Context): String {
        val list = files(context)
        if (list.isEmpty()) return ""
        val sb = StringBuilder()
        sb.append("# AutoReply 聊天记录（本机生成）\n")
        sb.append("# 落盘为本机 Keystore 密钥加密的密文；导出时在此解回明文，导出文件由你选保存位置。\n")
        sb.append("# 只包含程序实际读到过的对话，语音/图片/表情不在其中。\n")
        sb.append("# 时间戳是「程序首次读到」的时间，不是消息真实发送时间。\n")
        for (f in list) {
            sb.append("\n# ======== ").append(f.name.removeSuffix(".txt")).append(" ========\n")
            sb.append(runCatching { decodeText(f.readText(Charsets.UTF_8)) }.getOrDefault(""))
        }
        return sb.toString()
    }

    fun clear(context: Context) {
        files(context).forEach { runCatching { it.delete() } }
        seen.clear()
        context.getSharedPreferences("chatlog_cursor", Context.MODE_PRIVATE).edit().clear().apply()
    }

    // ---------------------------------------------------------------- 内部

    private fun mark(e: Entry) = (if (e.fromOther) "O|" else "M|") + e.text.take(80)

    /**
     * 人设换了，就在日志里划一道线。
     *
     * ## 为什么这条线值得单独写
     *
     * 真机测试里最难的不是"回复好不好"（那个不可测），是**归因**：改了人设之后，
     * 同一份导出文件里改前改后的句子混在一起，事后完全分不清哪句是哪一版生成的。
     * 没有这条线，"改完是不是变好了"就只能靠记忆，而记忆在有期待时从不诚实。
     *
     * ## 几个刻意的取舍
     *
     * - **只写一行，且只在 hash 变了时写**。成本是一次 SharedPreferences 读，
     *   和有消息时的其它开销比可以忽略；每轮都写会把文件撑爆。
     * - **版本用 length + hashCode，不是正经 SHA**。这里只需要"能区分"，不需要防碰撞 ——
     *   人设 JSON 是我们自己写的那几百行，不是不可信输入，也不是密码。
     *   冲突的后果只是两版被当成一版，不会让人算错数。
     * - **personaJson 为空时不标记**。那时跑的是 assets 里那份内置人设，
     *   而我们拿不到它的原文（PersonaLoader 解析完就丢了），标一个"内置"却分不清
     *   是哪次升级的内置，比不标更容易误导。真要测，人设一定已经贴进 personaJson。
     */
    private fun markPersona(context: Context, now: Long) {
        val json = AppConfig(context).personaJson
        if (json.isBlank()) return
        // 不用 toUInt().toString(16)：那是 Kotlin 1.5+ 的 API，而这个项目的
        // minSdk/编译链上没必要为一个十六进制字符串赌一次。Integer.toHexString 一定在。
        val ver = "${json.length}-${Integer.toHexString(json.hashCode())}"
        val sp = context.getSharedPreferences("chatlog_cursor", Context.MODE_PRIVATE)
        if (sp.getString("persona", "") == ver) return

        val name = runCatching { JSONObject(json).optString("name") }.getOrNull()
            ?.takeIf { it.isNotBlank() } ?: "未命名"
        sp.edit().putString("persona", ver).apply()
        append(dayFile(context, now), "# ---- 人设：$name #${ver}（此后的回复来自这一版）----")
    }

    private fun cursorKey(platform: String, peer: String) = "c_" + (platform + "|" + peer).hashCode()

    private fun dayFile(context: Context, now: Long): File {
        val name = SimpleDateFormat("yyyy-MM-dd", Locale.US).format(Date(now)) + ".txt"
        val d = dir(context).apply { mkdirs() }
        val f = File(d, name)
        if (!f.exists()) {
            runCatching {
                // 文件头也加密：目录里光看名字看不出是聊天记录，内容更看不出。
                val head = "# 聊天记录 $name\n" +
                    "# 密文存放于本机，保留 $KEEP_DAYS 天后自动清理；导出由你决定。\n"
                // 换行不能省：不带的话第一条 append 会和文件头粘成同一行，
                // decodeLine 解不开整行，导出时原样吐出一串 enc:v1: 密文。
                f.writeText(encryptLine(head) + "\n")
            }
        }
        return f
    }

    /** 追加一行（加密后落盘）。 */
    private fun append(file: File, line: String) {
        runCatching { file.appendText(encryptLine(line) + "\n") }
    }

    // ---------------------------------------------------------------- 加解密

    /**
     * 取（首次则生成）Keystore 里的 AES 密钥。
     *
     * 密钥不可导出，只在这个进程里用 Cipher 引用；换个 App 签名/清数据就重新生成，
     * 旧密文解不开 —— 本机记录不接受跨机迁移。
     */
    private fun secretKey(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore")
        ks.load(null)
        val existing = ks.getEntry(KEY_ALIAS, null) as? KeyStore.SecretKeyEntry
        if (existing != null) return existing.secretKey
        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        gen.init(
            KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                // 不要求用户认证：读屏在后台跑，弹锁屏/指纹会让记录直接失效。
                .build()
        )
        return gen.generateKey()
    }

    /** 加密一整行（可能含换行，GCM 是字节流、不受影响），返回带 `enc:v1:` 前缀的单行串。 */
    private fun encryptLine(plain: String): String {
        val cipher = Cipher.getInstance(TRANSFORM)
        cipher.init(Cipher.ENCRYPT_MODE, secretKey())
        val iv = cipher.iv
        val ct = cipher.doFinal(plain.toByteArray(Charsets.UTF_8))
        val blob = iv + ct
        return ENC_PREFIX + Base64.encodeToString(blob, Base64.NO_WRAP)
    }

    /** 解密整块文件文本（逐行）。没有 `enc:v1:` 前缀的老明文行原样返回。 */
    private fun decodeText(raw: String): String {
        val out = StringBuilder()
        for (line in raw.split("\n")) {
            if (line.isEmpty()) continue
            out.append(decodeLine(line)).append('\n')
        }
        return out.toString()
    }

    private fun decodeLine(line: String): String {
        if (!line.startsWith(ENC_PREFIX)) return line
        return runCatching {
            val blob = Base64.decode(line.removePrefix(ENC_PREFIX), Base64.NO_WRAP)
            if (blob.size <= IV_BYTES) return line
            val iv = blob.copyOfRange(0, IV_BYTES)
            val ct = blob.copyOfRange(IV_BYTES, blob.size)
            val cipher = Cipher.getInstance(TRANSFORM)
            cipher.init(Cipher.DECRYPT_MODE, secretKey(), GCMParameterSpec(GCM_TAG_BITS, iv))
            String(cipher.doFinal(ct), Charsets.UTF_8)
        }.getOrDefault(line)
    }

    private fun hhmm(now: Long) = SimpleDateFormat("HH:mm", Locale.US).format(Date(now))

    /** 写入时顺手清理，一天最多一次 —— 不值得为它开后台任务。 */
    private fun cleanup(context: Context, now: Long) {
        val day = now / 86_400_000L
        if (day == lastCleanupDay) return
        lastCleanupDay = day
        val deadline = now - KEEP_DAYS * 86_400_000L
        files(context).forEach { f ->
            val t = runCatching {
                SimpleDateFormat("yyyy-MM-dd", Locale.US).parse(f.name.removeSuffix(".txt"))?.time
            }.getOrNull() ?: return@forEach
            if (t < deadline) runCatching { f.delete() }
        }
    }
}
