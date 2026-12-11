package com.autoreply.app.core.diag

import android.content.Context
import android.os.Build
import android.os.Handler
import android.os.Looper
import com.autoreply.app.BuildConfig
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.net.Net
import org.json.JSONObject
import java.net.URL
import java.security.MessageDigest
import java.util.concurrent.atomic.AtomicInteger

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
     * 累计上报失败次数（进程内）。
     *
     * 存在的理由：**报不上来的时候 relay 什么也收不到**，面板上那台就是"安静"，
     * 和"锁屏了"长得一样。所以失败次数只能在设备端攒着，等某一次通了随心跳带上去，
     * 面板才知道「它曾经连不上」。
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
            }
            val uf = upFail.get()
            if (uf > 0) put("upFail", uf)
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
        // 令牌：分发版用 `<deviceId>.<sharedKey>`（relay 的 pinned 格式）；
        // 开发版用裸 deviceId（relay 的 open 模式认它）。
        // **不能**在开发版拿 llmApiKey 当令牌 —— 那是真的上游 Key，
        // 往自己搭的上报口发一遍就等于把它写进了对方日志。
        val token = if (cfg.distributionEnabled) cfg.llmApiKey else cfg.deviceId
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
            val result = runCatching { send(url, token, body, cfg.llmProxy) }
            val msg = result.fold(
                onSuccess = { got ->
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
                    "连不上 $url（${e.message ?: e.javaClass.simpleName}）"
                },
            )
            main.post { onDone(msg) }
        }.apply { isDaemon = true }.start()
    }

    /** 设置页按钮用：只报身份，不关心业务状态。 */
    fun beatOnce(ctx: Context, cfg: AppConfig, onDone: (String) -> Unit) =
        beat(ctx, cfg, null, onDone)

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
                401 -> throw IllegalStateException("令牌不对：deviceId 与 relay 的 SHARED_KEY 不匹配")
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
