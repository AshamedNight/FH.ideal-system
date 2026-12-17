package com.autoreply.app.core.update

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import com.autoreply.app.BuildConfig
import com.autoreply.app.core.AddressDiscovery
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.diag.RunLog
import com.autoreply.app.core.net.Net
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

/**
 * 应用内更新：查、下、装。
 *
 * 为什么值得做：现在的发版路径是「改代码 → push → CI 出包 → 人在电脑上下载 →
 * 一台一台 adb 装」。第三次换设备之后，最贵的已经不是写代码，而是**把包送到
 * 那台手机上**。这条路要消掉的就是中间那个人。
 *
 * 三段各自失败的方式完全不同，所以分开写、分开报：
 *   · [check]    —— 网络/地址问题。失败不等于"没有新版"，必须能分清；
 *   · [download] —— 大小/校验/GitHub 那头换了文件。下到一半断了要能重来；
 *   · [install]  —— 权限问题（Android 8+ 装未知应用要用户先点一次授权）。
 *
 * 装包走系统安装界面，不尝试绕过：Android 没有给第三方 App 静默安装的通道，
 * 硬找"漏洞"这条路既不可靠也不该走。想少点一下的话，[AppConfig.updateAutoInstall]
 * 打开后由读屏在安装器界面上点「安装」—— 那是**用户自己开的**便利开关，
 * 不是绕过校验：签名、权限、系统校验一样都不少。
 */
object UpdateChecker {

    /** 服务端 `GET /v1/update` 的返回。 */
    data class Latest(
        val code: Int,
        val name: String,
        val size: Long,
        val sha256: String,
        val url: String,
        val notes: String,
    ) {
        fun isNewerThan(installed: Int): Boolean = code > installed
    }

    /** 下载目录。和日志、会话记忆分开放 —— 这里的东西随时可以整目录删掉。 */
    private fun dir(ctx: Context): File = File(ctx.filesDir, "update")

    /** 当前版本（给界面显示 / 给检查用）。 */
    val installedCode: Int get() = BuildConfig.VERSION_CODE
    val installedName: String get() = BuildConfig.VERSION_NAME

    // ------------------------------------------------------------------ 查

    /**
     * 查有没有新版。**不抛异常**：所有失败都包成 [Result.failure]，
     * 因为调用方多半是后台线程，一个没接住的异常会静默结束那次检查，
     * 表现就是"点了检查更新，什么也没发生"。
     */
    fun check(config: AppConfig, timeoutMs: Int = 12_000): Result<Latest> {
        val first = config.updateUrl.trim()
        if (first.isEmpty()) {
            return Result.failure(IllegalStateException("没有更新源（分发版要填 relayUrl，开发版可以手填更新地址）"))
        }
        val got = attempt(first, config, timeoutMs)
        // 分发版失败时先做一次「地址发现」再试一次：cpolar 随机域名变了以后，
        // 包内旧地址会 404，而引导配置里已经是新地址 —— 用户不必重装旧包。
        if (got.isFailure && config.distributionEnabled) {
            val discovered = runCatching { AddressDiscovery.refresh(config) }.getOrNull()
            val next = config.updateUrl.trim()
            if (!discovered.isNullOrEmpty() && next.isNotEmpty() && next != first) {
                return attempt(next, config, timeoutMs)
            }
        }
        return got
    }

    /** 对单个更新地址发起一次检查（拆出来是为了失败后换发现到的新地址重试）。 */
    private fun attempt(url: String, config: AppConfig, timeoutMs: Int): Result<Latest> {
        var conn: HttpURLConnection? = null
        return try {
            conn = Net.open(URL(url), config.llmProxy).apply {
                requestMethod = "GET"
                connectTimeout = timeoutMs
                readTimeout = timeoutMs
                setRequestProperty("Accept", "application/json")
                // 中转有时会先回 302（例如它自己从别处拿），交给 HttpURLConnection 跟。
                instanceFollowRedirects = true
            }
            val httpCode = conn.responseCode
            if (httpCode !in 200..299) {
                val body = runCatching {
                    conn.errorStream?.bufferedReader()?.use { it.readText() }.orEmpty()
                }.getOrDefault("")
                return Result.failure(IOException("更新接口返回 $httpCode ${body.take(120)}".trim()))
            }
            val text = conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() }
            val o = JSONObject(text)
            val code = o.optInt("code", 0)
            if (code <= 0) {
                return Result.failure(IOException("更新接口没有 code 字段（拿到的不是更新信息？）"))
            }
            Result.success(
                Latest(
                    code = code,
                    name = o.optString("name", "").ifBlank { "code $code" },
                    size = o.optLong("size", 0L),
                    sha256 = o.optString("sha256", "").trim().lowercase(),
                    // 允许服务端只给相对路径（`/v1/update/apk`）：这样同一个 update.json
                    // 在穿透域名、局域网 IP、localhost 三种访问方式下都能用。
                    url = resolveApkUrl(url, o.optString("url", "")),
                    notes = o.optString("notes", "").trim(),
                )
            )
        } catch (e: Exception) {
            Result.failure(e)
        } finally {
            runCatching { conn?.disconnect() }
        }
    }

    /**
     * 把服务端给的 `url` 补成绝对地址。
     *
     * `url` 留空 = 用约定好的 `/v1/update/apk`（relay 就那么提供服务），
     * 这样 `update.json` 里的绝大多数内容都是可选的 —— 少写一个字段，
     * 就少一处"手写 json 写错了"的机会。
     */
    private fun resolveApkUrl(updateUrl: String, given: String): String {
        val raw = given.trim()
        if (raw.startsWith("http://") || raw.startsWith("https://")) return raw
        // 服务端给的是根路径（relay 的 `/v1/update/apk`）：要拼在**主机**上。
        // 拼在 updateUrl 的父目录后面会得到 /v1/v1/update/apk —— 门户的路径纠偏
        // 会把它救回来，中转直连（局域网 / 本机调试）就没有那层，直接 404。
        if (raw.startsWith("/")) {
            val host = Regex("^(https?://[^/]+)").find(updateUrl)?.groupValues?.get(1)
            if (host != null) return host + raw
        }
        val base = if (raw.isEmpty()) "apk" else raw
        // updateUrl 形如 https://host/v1/update → 同目录下的 apk
        val dir = updateUrl.substringBeforeLast('/')
        return "$dir/$base"
    }

    // ------------------------------------------------------------------ 下

    /**
     * 下载并校验。**先写 `.part`、校验通过才改名** ——
     * 半包留在正式文件名上，下一次安装就会报「解析包时出现问题」，
     * 而那个报错完全不提"这个文件是残缺的"。
     *
     * [onProgress] 会在后台线程被调用（0~100）；界面自己要切回主线程。
     */
    fun download(
        ctx: Context,
        config: AppConfig,
        latest: Latest,
        timeoutMs: Int = 60_000,
        onProgress: ((Int) -> Unit)? = null,
    ): Result<File> {
        val target = dir(ctx)
        if (!target.isDirectory && !target.mkdirs()) {
            return Result.failure(IOException("建不了目录 ${target.absolutePath}"))
        }
        val apk = File(target, "app-${latest.code}.apk")
        // 已经下过、且校验通过 → 不再重复下（用户可能点了两次、或者装失败要重试）
        if (apk.isFile && latest.sha256.isNotEmpty() && sha256Of(apk) == latest.sha256) {
            onProgress?.invoke(100)
            return Result.success(apk)
        }
        val part = File(target, "app-${latest.code}.apk.part")
        var conn: HttpURLConnection? = null
        return try {
            conn = Net.open(URL(latest.url), config.llmProxy).apply {
                requestMethod = "GET"
                connectTimeout = timeoutMs
                // 读超时不跟着总时长走：包小（1.7MB），但穿透链路一卡就是十几秒
                readTimeout = timeoutMs
                instanceFollowRedirects = true
            }
            val httpCode = conn.responseCode
            if (httpCode !in 200..299) {
                return Result.failure(IOException("下载返回 $httpCode"))
            }
            val total = conn.contentLengthLong.takeIf { it > 0 } ?: latest.size
            val md = MessageDigest.getInstance("SHA-256")
            var written = 0L
            var lastPct = -1
            conn.inputStream.use { input ->
                part.outputStream().use { out ->
                    val buf = ByteArray(64 * 1024)
                    while (true) {
                        val n = input.read(buf)
                        if (n < 0) break
                        out.write(buf, 0, n)
                        md.update(buf, 0, n)
                        written += n
                        if (total > 0) {
                            val pct = ((written * 100) / total).toInt().coerceIn(0, 100)
                            if (pct != lastPct) {
                                lastPct = pct
                                onProgress?.invoke(pct)
                            }
                        }
                    }
                    out.flush()
                }
            }
            if (written <= 0L) {
                runCatching { part.delete() }
                return Result.failure(IOException("下载到 0 字节（中转那头可能没有 APK）"))
            }
            // 服务端给了大小就核一遍：截断的包在安装时才报错，那时已经"下载成功"了
            if (latest.size > 0 && written != latest.size) {
                runCatching { part.delete() }
                return Result.failure(IOException("下载不完整：$written / ${latest.size} 字节"))
            }
            val digest = md.digest().joinToString("") { "%02x".format(it) }
            if (latest.sha256.isNotEmpty() && digest.lowercase() != latest.sha256) {
                runCatching { part.delete() }
                return Result.failure(
                    IOException("校验不一致：文件 $digest，服务端说 ${latest.sha256}")
                )
            }
            if (apk.isFile) runCatching { apk.delete() }
            if (!part.renameTo(apk)) {
                runCatching { part.delete() }
                return Result.failure(IOException("改不了名（${apk.absolutePath}）"))
            }
            onProgress?.invoke(100)
            Result.success(apk)
        } catch (e: Exception) {
            runCatching { part.delete() }
            Result.failure(e)
        } finally {
            runCatching { conn?.disconnect() }
        }
    }

    fun sha256Of(file: File): String = try {
        val md = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buf = ByteArray(64 * 1024)
            while (true) {
                val n = input.read(buf)
                if (n < 0) break
                md.update(buf, 0, n)
            }
        }
        md.digest().joinToString("") { "%02x".format(it) }
    } catch (_: Exception) {
        ""
    }

    // ------------------------------------------------------------------ 装

    /**
     * 能不能装包。Android 8 起每个 App 单独授权「安装未知应用」，
     * 没授权时 startActivity(ACTION_VIEW) 会**静默什么都不发生**（MIUI 会弹一个
     * 很远的二级确认），所以要先问，再引导。
     */
    fun canInstall(ctx: Context): Boolean = try {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            ctx.packageManager.canRequestPackageInstalls()
        } else {
            true
        }
    } catch (_: Exception) {
        true
    }

    /** 跳到「允许安装未知应用」那一页（只对分发版有意义，开发机一般已授权）。 */
    fun openInstallPermission(ctx: Context): Boolean = try {
        ctx.startActivity(
            Intent(
                Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:${ctx.packageName}"),
            ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        )
        true
    } catch (_: Exception) {
        false
    }

    /**
     * 交出安装 Intent 的时刻（elapsedRealtime）。0 = 从没发起过。
     *
     * 读屏那边的「自动点安装」靠它判定"现在这个安装界面是不是我们要的"。
     * 没有这个时间窗，任何一次系统弹框都会被当成安装界面去点 ——
     * 点错地方比不点危险得多。
     */
    @Volatile
    var installStartedAt: Long = 0L
        private set

    /** 这一次安装里已经点过「安装」了。这件事只该发生一次。 */
    @Volatile
    var installTapped: Boolean = false
        private set

    /** 自动点安装的时间窗：安装器从起来到出按钮，几秒到十几秒。3 分钟足够宽。 */
    private const val INSTALL_TAP_WINDOW_MS = 3 * 60 * 1000L

    /** 现在该不该由读屏去点安装界面的按钮。 */
    fun shouldTapInstaller(nowElapsed: Long): Boolean {
        if (installTapped) return false
        val at = installStartedAt
        if (at <= 0L) return false
        return nowElapsed - at in 0..INSTALL_TAP_WINDOW_MS
    }

    fun markInstallerTapped() {
        installTapped = true
    }

    /**
     * 各家 ROM 的「安装器」包名。
     *
     * 靠包名认人而不是靠界面上的字样：用户自己点开某个 APK、或者系统弹卸载框时，
     * 界面长得也差不多，但那不是我们要处理的。包名 + [shouldTapInstaller] 的
     * 时间窗两层一起才动手。
     *
     * 三星那个 `packaginstaller` 少一个 e 不是我敲错的 —— 它的包名就这样。
     * 写"对的"反而认不出来。
     */
    private val INSTALLER_PACKAGES = listOf(
        "com.android.packageinstaller",
        "com.google.android.packageinstaller",
        "com.miui.packageinstaller",
        "com.oplus.packageinstaller",
        "com.coloros.packageinstaller",
        "com.vivo.packageinstaller",
        "com.huawei.packageinstaller",
        "com.hihonor.packageinstaller",
        "com.sec.android.app.packaginstaller",
    )

    fun isInstallerPackage(pkg: String): Boolean {
        if (pkg.isEmpty()) return false
        return INSTALLER_PACKAGES.any { pkg == it || pkg.startsWith("$it.") }
    }

    /**
     * 安装界面上那个按钮的字。
     *
     * **只放"往前走"的词，绝不放「取消」**：万一认错了窗口，点「安装」最多是
     * 装了个已经下好的包，点「取消」等于把用户刚点的那次安装整个作废。
     * 「完成」放在最后：有的 ROM 装完停在"打开/完成"页，不在这个流程里处理。
     */
    val INSTALL_BUTTON_TEXTS = listOf("安装", "继续安装", "更新", "确定", "继续", "下一步")

    /**
     * 交给系统安装器。返回的说明会被写进日志/面板 ——
     * 这个环节的失败（没权限、文件没了、系统拦了）外观都一样：什么都没发生。
     */
    fun install(ctx: Context, apk: File): Result<String> {
        if (!apk.isFile) return Result.failure(IOException("安装包不在了：${apk.name}"))
        if (!canInstall(ctx)) {
            return Result.failure(IOException("还没允许「安装未知应用」（去设置里给本应用开一下）"))
        }
        return try {
            // 必须走 content:// —— Android 7 起 file:// 一律 FileUriExposedException。
            // ApkProvider 只肯把 filesDir/update 下的 .apk 递出去，别的路径一律 null。
            val uri = Uri.parse("content://${ctx.packageName}.apk/update/${apk.name}")
            val intent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            ctx.startActivity(intent)
            // **先设时间窗再返回**：安装器窗口起来的那一刻事件就到了，
            // 晚一步设等于第一次机会被吞掉（用户看到的就是"要等一下才自动点"）。
            installTapped = false
            installStartedAt = android.os.SystemClock.elapsedRealtime()
            Result.success("已交给系统安装器（${apk.name}，${apk.length() / 1024} KB）")
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    // ------------------------------------------------------------------ 串起来

    /**
     * 后台跑一遍「查 → 下 → 装」，每一步都写日志。
     *
     * 为什么合成一个方法：这条链路上任何一步失败都要让**下一台设备**能看出来，
     * 而日志分散在三处时，最常出现的记录是「开始检查更新」然后是空白。
     * 每一步进来先写一行，失败也写一行 —— 用户导出日志发过来就能定位到哪一步。
     *
     * @param autoInstall 下载完直接弹安装（不一定要真的自动点「安装」，
     *        那一步由 [AppConfig.updateAutoInstall] 决定）。
     */
    fun runOnce(ctx: Context, config: AppConfig, autoInstall: Boolean) {
        val app = ctx.applicationContext ?: ctx
        Thread {
            val installed = installedCode
            val step = { msg: String -> RunLog.append(app, "[更新] $msg") }
            step("开始检查（本机 code=$installed name=$installedName 源=${config.updateUrl.ifBlank { "（空）" }}）")
            config.updateLastCheckAt = System.currentTimeMillis()

            val checked = check(config)
            checked.onFailure { e ->
                step("检查失败：${e.message.orEmpty().ifBlank { e.javaClass.simpleName }}")
            }
            val latest = checked.getOrNull() ?: return@Thread

            if (!latest.isNewerThan(installed)) {
                step("已是最新（服务端 ${latest.code} / ${latest.name}）")
                return@Thread
            }
            step("有新版本 ${latest.name}（code ${latest.code}），开始下载")

            val got = download(app, config, latest) { pct ->
                // 进度只写整十位，不然 1.7MB 能刷出上百行日志
                if (pct % 20 == 0) step("下载 $pct%（${latest.size / 1024} KB）")
            }
            got.onFailure { e ->
                step("下载失败：${e.message.orEmpty().ifBlank { e.javaClass.simpleName }}")
            }
            val apk = got.getOrNull() ?: return@Thread
            step("下载完成 ${apk.name}（${apk.length() / 1024} KB）")

            if (!autoInstall) {
                step("等你点「安装」——设置页「立即安装」或首页提示")
                return@Thread
            }
            install(app, apk).onSuccess { step("$it") }
                .onFailure {
                    step("安装没起来：${it.message.orEmpty().ifBlank { it.javaClass.simpleName }}")
                }
        }.apply { name = "update"; isDaemon = true }.start()
    }

    /**
     * 自动检查的时机闸：默认每 6 小时最多一次，且**同一个版本只提示一次**。
     *
     * 6 小时而不是"每次启动"：检查本身很便宜，但"每次启动都弹一下更新"
     * 会让用户以为 App 一直在找他麻烦。而一天两次足够 —— 出包本来就不快。
     */
    fun shouldAutoCheck(config: AppConfig, now: Long = System.currentTimeMillis()): Boolean {
        if (!config.updateAutoCheck) return false
        if (config.updateUrl.isBlank()) return false
        val last = config.updateLastCheckAt
        if (last <= 0L) return true
        if (last > now) return true // 系统时间被改回去了，当作没查过
        return now - last >= AUTO_CHECK_GAP_MS
    }

    /** 已经下载好、等着装的那个包（`filesDir/update` 里最大 code 的那个）。 */
    fun pendingApk(ctx: Context): File? = try {
        dir(ctx).listFiles { f -> f.isFile && f.name.endsWith(".apk") }
            ?.filter { it.length() > 0 }
            ?.maxByOrNull { it.lastModified() }
    } catch (_: Exception) {
        null
    }

    /** 清掉下载目录里除 [keep] 之外的旧包（一次检查只留一个，别把存储塞满）。 */
    fun prune(ctx: Context, keep: File? = null) {
        runCatching {
            dir(ctx).listFiles()?.forEach { f ->
                if (keep == null || f.name != keep.name) f.delete()
            }
        }
    }

    const val AUTO_CHECK_GAP_MS = 6 * 60 * 60 * 1000L
}
