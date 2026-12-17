package com.autoreply.app.core.diag

import android.content.Context
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log
import com.autoreply.app.BuildConfig
import com.autoreply.app.core.AddressDiscovery
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.net.Net
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.URL
import java.security.MessageDigest
import java.util.concurrent.atomic.AtomicInteger
import java.util.zip.GZIPOutputStream

/**
 * 设备运行状况：**正常只发心跳，出错才上报现场**。
 *
 * 这一版（M1）心跳带上了业务状态（在跑哪个应用、演示开着没有、回过几条、多久没动）。
 * 原因很直接：**心跳只能证明进程活着，不能证明它还在干活**。卡在「等输入框」里的
 * 服务照样每分钟发心跳，面板会全绿，而实际早就停了 —— 720 那台当初就是这个形状。
 *
 * 三条硬约束：
 *  1. **绝不在主线程发请求。** 上报失败也不许影响通话/演示。
 *  2. **绝不让上报的错误写进 autoLog。** 否则断网时日志被自己刷爆，
 *     真正的原因被顶掉 —— 那正是用户唯一能看到的四个格。
 *  3. **地址只从配置读**，分发版强制用内置地址（和 llmBaseUrl 同一套逻辑）。
 */
object Diag {

    private val main = Handler(Looper.getMainLooper())

    /**
     * 累计上报失败次数（进程内，**上报成功一次就归零**）。
     *
     * 存在的理由：**报不上来的时候 relay 什么也收不到**，面板上那台就是"安静"，
     * 和"锁屏了"长得一样。所以失败次数只能在设备端攒着，等某一次通了随心跳带上去，
     * 面板才知道「它曾经连不上」。恢复后也要能清掉（显式带 0），否则「失败 N」
     * 会一直挂在面板上，人就学会忽略它了。
     */
    private val upFail = AtomicInteger(0)

    /**
     * 心跳的业务部分。
     *
     * 全部由调用方给 —— Diag 不该去猜"演示开着吗""发了几条"，那属于服务。
     * 字段可以缺：**缺了就不发**，relay 只更新这次真带了的那些。
     * 宁可缺，也不填 0 占位 —— 0 会被面板读成"发过 0 条""刚刚动过"，
     * 而真值是"不知道"。排查时假数据比没数据更坏。
     */
    data class Snap(
        val pkg: String = "",
        val demo: Boolean = false,
        val sent: Int = 0,
        val fail: Int = 0,
        /** null = 本次运行还没成功发出过一条。别报 0：0 会被读成"刚刚发过"。 */
        val idleSec: Long? = null,
    )

    /**
     * 机型指纹：判「同号双机」和「疑似重装」用。
     *
     * 只取机型/品牌/系统/屏幕/build 指纹，不取任何个人标识（没有 ANDROID_ID、没有 IMEI）。
     * 手机克隆会把 deviceId 一起搬走，两台物理机就顶同一个号；靠这个指纹才能看出来。
     */
    fun machineHash(ctx: Context): String {
        return try {
            val dm = ctx.resources.displayMetrics
            val raw = listOf(
                Build.MANUFACTURER, Build.BRAND, Build.MODEL, Build.DEVICE,
                Build.VERSION.SDK_INT.toString(), Build.VERSION.RELEASE,
                "${dm.widthPixels}x${dm.heightPixels}", Build.FINGERPRINT,
            ).joinToString("|")
            val dig = MessageDigest.getInstance("SHA-1").digest(raw.toByteArray())
            dig.take(6).joinToString("") { "%02x".format(it) }
        } catch (_: Exception) {
            ""
        }
    }

    /** 组装一条心跳。字段可以缺，relay 只更新这次真带了的那些。 */
    private fun payload(ctx: Context, cfg: AppConfig, snap: Snap?): JSONObject {
        val dm = ctx.resources.displayMetrics
        return JSONObject().apply {
            put("v", BuildConfig.VERSION_NAME)
            put("vc", BuildConfig.VERSION_CODE)
            put("model", "${Build.BRAND} ${Build.MODEL}".trim())
            put("sdk", Build.VERSION.SDK_INT)
            put("w", dm.widthPixels)
            put("h", dm.heightPixels)
            put("machineHash", machineHash(ctx))
            put("dev", cfg.deviceId)
            if (snap != null) {
                if (snap.pkg.isNotEmpty()) put("pkg", snap.pkg)
                put("demo", snap.demo)
                put("sent", snap.sent)
                put("fail", snap.fail)
                // **null 也要发出去**（JSON null，不是省略键）。
                // 省略键的话 relay 会保留上次的值：手机重启后「多久没动」就永远停在
                // 重启前那个数，看起来像"一直没动"，其实是"这个进程还没发过"。
                put("idleSec", snap.idleSec ?: JSONObject.NULL)
                // 「现在还有没有毛病」。同上：修好了要能**显式清掉**，
                // 否则一次故障会让那台永远红着，人就开始忽略红色。
                put("inc", curInc ?: JSONObject.NULL)
                // 队列里积压的现场包：面板上「积压 N」就是它。
                put("qlen", pendingCount(ctx))
            }
            // 「上次上报成功以来」的失败次数：成功上报一次就归零（2026-12-16）。
            // 必须**显式带 0**：原来只在 >0 时才带键，relay 的「带了才写」会一直留着旧值 ——
            // 设备早就恢复上报了，后台检测页那台还挂着「失败 N」。
            put("upFail", upFail.get())
        }
    }

    /**
     * 发一条心跳。回调在主线程。
     *
     * [snap] 为 null 时只报身份（设置页「测试上报一次」、M3 的安装回执都走这条）。
     *
     * 回调里是**给人看的一句话**：成功时报本机短号，失败时报到能直接动手的程度
     * （连不上 / 401 令牌 / 400 编码），不写"网络异常"这种没有下一步的词。
     */
    fun beat(ctx: Context, cfg: AppConfig, snap: Snap?, onDone: (String) -> Unit = {}) {
        val url = cfg.reportUrl
        if (url.isBlank()) {
            onDone("没有上报地址：开发版在设置页填，分发版检查 distribution.json")
            return
        }
        if (!cfg.reportOn) {
            onDone("上报开关是关着的（设置 → 运行数据）")
            return
        }
        // 令牌统一走 reportToken —— 三处（心跳 / 现场包 / 补传）必须共用一份判据。
        val token = reportToken(cfg)
        if (token.isBlank()) {
            onDone("没有设备令牌：分发模式下应内置，检查 distribution.json 的 sharedKey")
            return
        }
        val body = try {
            payload(ctx, cfg, snap).toString()
        } catch (e: Exception) {
            onDone("心跳都拼不出来：${e.javaClass.simpleName}")
            return
        }

        Thread {
            var target = url
            var result = runCatching { send(target, token, body, cfg.llmProxy) }
            // 分发版连不上时做一次地址发现：cpolar 随机域名换了以后，包内旧地址
            // 会一直 404/超时；拿到新地址后立刻用同一份心跳体重试一次，不等下一轮。
            if (result.isFailure && cfg.distributionEnabled) {
                val fresh = runCatching { AddressDiscovery.refresh(cfg) }.getOrNull()
                val next = cfg.reportUrl
                if (!fresh.isNullOrEmpty() && next.isNotBlank() && next != target) {
                    target = next
                    result = runCatching { send(target, token, body, cfg.llmProxy) }
                }
            }
            val msg = result.fold(
                onSuccess = { got ->
                    // 这次真送到了：失败计数清零（下一拍心跳显式带 0，把面板上的旧值清掉）。
                    upFail.set(0)
                    if (got > 0) {
                        if (cfg.reportNo != got) cfg.reportNo = got
                        "已上报：本机 #%02d · %s".format(got, BuildConfig.VERSION_NAME)
                    } else {
                        // 200 但没号：服务端是老版本，或者发号逻辑坏了。
                        // 这不是网络问题，别记进 upFail —— 面板会以为"报不上来"。
                        "已上报（服务端没回短号，检查 relay 版本）"
                    }
                },
                onFailure = { e ->
                    upFail.incrementAndGet()
                    "连不上 $target（${e.message ?: e.javaClass.simpleName}）"
                },
            )
            main.post { onDone(msg) }
        }.apply { isDaemon = true }.start()
    }

    /** 设置页按钮用：只报身份，不关心业务状态。 */
    fun beatOnce(ctx: Context, cfg: AppConfig, onDone: (String) -> Unit) =
        beat(ctx, cfg, null, onDone)

    // --------------------------------------------------------- 现场包（incident）

    /**
     * 「这台**现在**还没恢复的问题」。
     *
     * [fail] 置位，业务侧确认动作成功时 [clearCurInc] 清空。心跳把它带给服务端，
     * 面板据此染红。
     *
     * 和 [Snap.idleSec] 同一个道理：清空信号必须是**显式 null**。
     * 只在有值时才发的话，一次故障会让那台永远红着 —— 人很快就会学会
     * 「反正它一直红」，那比不显示更坏。
     */
    @Volatile
    private var curInc: JSONObject? = null

    /**
     * 日志尾巴的来源。由 CaptureService 接线。
     *
     * 不直接引用 CaptureService 的原因：core 依赖 capture 会变成循环依赖，
     * 而且设置页/启动回执这些场景根本不需要它。
     */
    @Volatile
    var logProvider: (() -> List<String>)? = null

    fun clearCurInc() {
        curInc = null
    }

    /** 队列里还有几条没送出去（心跳的 `qlen`、面板上的「积压」）。 */
    fun pendingCount(ctx: Context): Int = try {
        pendingDir(ctx).listFiles()?.count { it.isFile } ?: 0
    } catch (_: Exception) {
        0
    }

    private fun pendingDir(ctx: Context): File = File(ctx.filesDir, "diag/pending")

    /**
     * 脱敏：**绝不把聊天正文带出去**。
     *
     * 引号里的内容一律换成 `[文本]`。宁可把「发送」这种词也误伤 ——
     * 排查时少看一个词，和把一个陌生人的私聊发到自己服务器上，
     * 不是一个量级的事。
     */
    fun scrub(s: String): String {
        if (s.isEmpty()) return s
        return s
            .replace(Regex("[「“\"'][^」”\"']{1,200}[」”\"']"), "[文本]")
            // 11 位以上连续数字（手机号 / 证件号）不进日志
            .replace(Regex("\\d{11,}"), "[数字]")
    }

    /**
     * 记一次失败：**先落盘，再上传**。
     *
     * 顺序不能反：进程可能在下一秒被系统杀掉（崩溃尤甚）。先上传就等于
     * "为了汇报错误而丢掉错误现场"；落盘之后哪怕当场死掉，下次启动
     * [flushPending] 还能补上。
     *
     * [urgent] = 崩溃路径：只落盘，不等网络（进程马上就没了，等也白等）。
     */
    fun fail(
        ctx: Context,
        cfg: AppConfig,
        code: String,
        msg: String,
        extra: JSONObject? = null,
        stack: String? = null,
        urgent: Boolean = false,
    ) {
        val clean = scrub(msg).take(300)
        curInc = try {
            JSONObject().put("code", code).put("msg", clean).put("at", System.currentTimeMillis())
        } catch (_: Exception) {
            null
        }
        if (BuildConfig.DEBUG) Log.i("AutoReply", "fail code=$code urgent=$urgent：$clean")
        val pack = try {
            buildPack(ctx, code, clean, extra, stack)
        } catch (e: Exception) {
            Log.e("AutoReply", "现场包组不起来（仍会落一条最小包）：" + e.message)
            // 抓现场本身也会抛（读 metrics、序列化）。**绝不许把主流程带崩** ——
            // 为了报告一个错误再制造一个新错误，是最坏的一种。
            JSONObject()
                .put("code", code)
                .put("msg", clean + "（现场抓取失败：${e.javaClass.simpleName}）")
        }
        val file = try {
            writePending(ctx, code, pack)
        } catch (e: Exception) {
            Log.e("AutoReply", "现场包落盘失败：" + e.message)
            null
        }
        if (urgent || file == null) return
        val url = cfg.incidentUrl
        if (url.isBlank() || !cfg.reportOn) return
        val token = reportToken(cfg)
        if (token.isBlank()) return
        val body = pack.toString()
        Thread {
            when (sendIncident(url, token, body, cfg.llmProxy)) {
                UP_OK, UP_DROP -> try {
                    file.delete()
                } catch (_: Exception) {
                }
                else -> upFail.incrementAndGet()
            }
        }.apply { isDaemon = true }.start()
    }

    /** 把上一轮没送出去的现场包补传（启动时 / 每次心跳前）。 */
    fun flushPending(ctx: Context, cfg: AppConfig, limit: Int = 5) {
        val url = cfg.incidentUrl
        if (url.isBlank() || !cfg.reportOn) return
        val token = reportToken(cfg)
        if (token.isBlank()) return
        Thread {
            val files = try {
                pendingDir(ctx).listFiles()?.filter { it.isFile }
                    ?.sortedBy { it.name }?.take(limit).orEmpty()
            } catch (e: Exception) {
                Log.e("AutoReply", "读待传目录失败：" + e.message)
                emptyList()
            }
            if (BuildConfig.DEBUG) Log.i("AutoReply", "flushPending：${files.size} 条待传")
            files.forEach { f ->
                val body = try {
                    f.readText()
                } catch (_: Exception) {
                    return@forEach
                }
                val r = sendIncident(url, token, body, cfg.llmProxy)
                if (BuildConfig.DEBUG) Log.i("AutoReply", "上传 ${f.name} → $r")
                when (r) {
                    UP_OK, UP_DROP -> try {
                        f.delete()
                    } catch (e: Exception) {
                        Log.e("AutoReply", "传上去了但删不掉：" + e.message)
                    }
                    else -> return@forEach
                }
            }
        }.apply { isDaemon = true }.start()
    }

    /**
     * 装崩溃兜底。
     *
     * **不吞异常**：落盘之后必须交还给原来的 handler，让系统照常弹崩溃框、
     * 照常杀进程。吞掉的话进程会变成"活着但假死"，用户看到的是
     * 「刚才还好好的，现在点了没反应」—— 那比崩了难查十倍。
     */
    fun installCrashHandler(ctx: Context) {
        // **不要用 ctx.applicationContext**：在 Application.onCreate 里它可能还是 null，
        // 拿到 null 之后 AppConfig(null) 会在崩溃处理器里 NPE，被下面的 catch 吞掉 ——
        // 表现就是"崩了，但盘里什么都没有"，而且一点痕迹都不留（实测踩过）。
        val app = ctx
        val prev = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { t, e ->
            try {
                fail(
                    app,
                    AppConfig(app),
                    "CRASH",
                    (e.message ?: e.javaClass.name).take(200),
                    JSONObject().put("thread", t.name).put("type", e.javaClass.name),
                    Log.getStackTraceString(e),
                    urgent = true,
                )
            } catch (t2: Throwable) {
                // 绝不能在崩溃处理器里再抛，但**必须留一行痕**：
                // 完全静默的话，"崩了却没现场"就无从查起（这一条就是踩坑换来的）。
                runCatching { Log.e("AutoReply", "崩溃现场没写下来：" + t2.message) }
            }
            if (prev != null) {
                prev.uncaughtException(t, e)
            } else {
                android.os.Process.killProcess(android.os.Process.myPid())
            }
        }
    }

    private fun buildPack(
        ctx: Context,
        code: String,
        msg: String,
        extra: JSONObject?,
        stack: String?,
    ): JSONObject {
        val dm = ctx.resources.displayMetrics
        val pack = JSONObject()
        pack.put("v", BuildConfig.VERSION_NAME)
        pack.put("code", code)
        pack.put("msg", msg)
        pack.put("at", System.currentTimeMillis())
        pack.put("model", "${Build.BRAND} ${Build.MODEL}".trim())
        pack.put("sdk", Build.VERSION.SDK_INT)
        pack.put("w", dm.widthPixels)
        pack.put("h", dm.heightPixels)
        pack.put("machineHash", machineHash(ctx))
        if (extra != null) pack.put("state", extra)
        if (!stack.isNullOrBlank()) pack.put("stack", scrub(stack).take(8000))
        // 日志尾是「比用户自己看日志更详细」的来源：首页只显示 4 行，
        // 这里带 60 行 —— 用户说"我不知道点的时候发生了什么"，靠的就是这一段。
        val logs = try {
            logProvider?.invoke() ?: emptyList()
        } catch (_: Exception) {
            emptyList()
        }
        pack.put("log", JSONArray(logs.map { scrub(it).take(300) }))
        return pack
    }

    private fun writePending(ctx: Context, code: String, pack: JSONObject): File {
        val dir = pendingDir(ctx)
        if (!dir.exists()) dir.mkdirs()
        val safe = code.replace(Regex("[^A-Za-z0-9_]"), "").take(24).ifEmpty { "INC" }
        val f = File(dir, "${System.currentTimeMillis()}-$safe.json")
        f.writeText(pack.toString(), Charsets.UTF_8)
        return f
    }

    private const val UP_OK = 0
    private const val UP_RETRY = 1

    /**
     * 上报用的设备令牌。心跳 / 现场包 / 补传三处**只能有这一份判据**。
     *
     * 2026-12-13：原来开发版一律发裸 `deviceId`（`d`+15 位随机），注释说
     * 「relay 的 open 模式认它」。但分发时中转填的是 `AUTH_MODE=pinned`，
     * pinned 只认「点后面 = SHARED_KEY」，裸 id 一律 401 —— 现场表现是
     * "上报地址明明填对了、就是发不上去、本机编号一直是『还没上报成功过』"，
     * 而错误文案只说「令牌不对」，看不出是形状不对。
     *
     * 开发版手填的 Key 其实**本来就是**中转令牌（连自己中转就那么填：
     * `phone720.<SHARED_KEY>`），所以形状对就直接用它；不对（真上游 Key、
     * 8787 那套的 `sk-...`）才回退裸 deviceId。**绝不会把上游真 Key 发到上报口** ——
     * 那等于把它写进对方日志，这正是当初不敢用 llmApiKey 的原因。
     */
    private fun reportToken(cfg: AppConfig): String {
        if (cfg.distributionEnabled) return cfg.llmApiKey
        val typed = cfg.llmApiKey.trim()
        return if (looksLikeRelayToken(typed)) typed else cfg.deviceId
    }

    /**
     * 是不是 `<id>.<secret>` 这个形状。
     *
     * 用形状判断而不是加一个「这个 Key 也是令牌」的勾选框：设置页已经很长，
     * 多一个开关只会多一种填错的方式，而中转令牌的形状是确定的（relay 的
     * `deviceFromToken` 就是这么切的）。
     *
     * **secret 的 16 位门槛不能放宽**：有些第三方网关的 key 也带点
     * （`sk-xxx.yyy`），点后只有三五位，放过去就会把真 Key 发出去。
     * keygen 出来是 32 位 base64url，signed 模式是 32 位 hex，都远高于这个门槛。
     */
    private fun looksLikeRelayToken(s: String): Boolean {
        val i = s.indexOf('.')
        if (i <= 0 || i >= s.length - 1) return false
        val id = s.substring(0, i)
        val secret = s.substring(i + 1)
        return id.matches(TOKEN_ID) && secret.length >= 16 && secret.matches(TOKEN_SECRET)
    }

    /** relay 那边 `[A-Za-z0-9_-]{6,32}`，两边必须一致，否则发过去也是 401。 */
    private val TOKEN_ID = Regex("^[A-Za-z0-9_-]{6,32}$")
    private val TOKEN_SECRET = Regex("^[A-Za-z0-9_-]+$")

    /** 4xx 是「这条永远不会被接受」（令牌错、字段不对），留着只会无限重试。 */
    private const val UP_DROP = 2

    /**
     * 发一条现场包。用 GZIP：现场带界面树，几百 KB 很常见。
     *
     * 返回三态而不是 Boolean：**4xx 要丢掉，5xx 要留着**。混成 false 的话，
     * 一个令牌配错的设备会把队列永远攒着，`qlen` 一直涨，面板上看着像"断网"。
     */
    private fun sendIncident(url: String, token: String, body: String, proxy: String): Int {
        return try {
            val conn = Net.open(URL(url), proxy)
            try {
                conn.requestMethod = "POST"
                conn.connectTimeout = 8_000
                conn.readTimeout = 12_000
                conn.doOutput = true
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                conn.setRequestProperty("Content-Encoding", "gzip")
                conn.setRequestProperty("Authorization", "Bearer $token")
                conn.outputStream.use { os ->
                    GZIPOutputStream(os).use { gz -> gz.write(body.toByteArray(Charsets.UTF_8)) }
                }
                val code = conn.responseCode
                when {
                    code in 200..299 -> UP_OK
                    code in 400..499 -> UP_DROP
                    else -> UP_RETRY
                }
            } finally {
                try {
                    conn.disconnect()
                } catch (_: Exception) {
                }
            }
        } catch (e: Exception) {
            if (BuildConfig.DEBUG) Log.i("AutoReply", "现场包没传上去：" + e.javaClass.simpleName + " " + e.message)
            UP_RETRY
        }
    }

    /** @return 服务端回的短号；0 = 回了 200 但没有号（旧版 relay）。 */
    private fun send(url: String, token: String, body: String, proxy: String): Int {
        val u = URL(url)
        val conn = Net.open(u, proxy)
        try {
            conn.requestMethod = "POST"
            conn.connectTimeout = 5_000
            conn.readTimeout = 8_000
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            conn.setRequestProperty("Authorization", "Bearer $token")
            val bytes = body.toByteArray(Charsets.UTF_8)
            conn.setFixedLengthStreamingMode(bytes.size)
            conn.outputStream.use { it.write(bytes) }

            val code = conn.responseCode
            val text = (if (code in 200..299) conn.inputStream else conn.errorStream)
                ?.bufferedReader()?.use { it.readText() }.orEmpty()
            when (code) {
                in 200..299 -> return try {
                    JSONObject(text).optInt("no", 0)
                } catch (_: Exception) {
                    0
                }
                400 -> throw IllegalStateException("请求不是合法 JSON（这边拼错了，看 logcat）")
                401 -> throw IllegalStateException(
                    "令牌不对：开发版把接口 Key 填成「设备ID.中转假KEY」（如 phone720.xxxxxxxx），" +
                        "或中转的 AUTH_MODE 改 open"
                )
                403 -> throw IllegalStateException("被拒：地址是否指向了管理接口")
                else -> throw IllegalStateException("HTTP $code：${text.take(80)}")
            }
        } finally {
            try {
                conn.disconnect()
            } catch (_: Exception) {
            }
        }
    }
}
