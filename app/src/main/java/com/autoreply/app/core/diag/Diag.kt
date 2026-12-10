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

/**
 * 设备运行状况：**正常只发心跳，出错才上报现场**。
 *
 * 这一版（M0）只有心跳，没有现场。原因很简单：先把「手机 → relay → 面板」这条线
 * 走通，再往里填内容。线没通就写业务，出问题时你分不清是"没抓到"还是"没传上去"。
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
    private fun payload(ctx: Context, cfg: AppConfig): JSONObject {
        val dm = ctx.resources.displayMetrics
        return JSONObject().apply {
            put("v", BuildConfig.VERSION_NAME)
            put("vc", BuildConfig.VERSION_CODE)
            put("model", "${Build.BRAND} ${Build.MODEL}".trim())
            put("sdk", Build.VERSION.SDK_INT)
            put("w", dm.widthPixels)
            put("h", dm.heightPixels)
            put("machineHash", machineHash(ctx))
            // 下面这几项 M1 才真正有值，现在先不填 —— 填 0 会被面板当成"发过 0 条"
            // （那和"还没开始"看起来一样，但含义完全不同）
            put("dev", cfg.deviceId)
        }
    }

    /**
     * 发一条心跳。回调在主线程。
     *
     * 返回值是**给人看的一句话**：成功时报本机短号，失败时报到能直接动手的程度
     * （连不上 / 401 令牌 / 400 编码），不写"网络异常"这种没有下一步的词。
     */
    fun beatOnce(ctx: Context, cfg: AppConfig, onDone: (String) -> Unit) {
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
            payload(ctx, cfg).toString()
        } catch (e: Exception) {
            onDone("心跳都拼不出来：${e.javaClass.simpleName}")
            return
        }

        Thread {
            val msg = try {
                send(url, token, body, cfg.llmProxy)
            } catch (e: Exception) {
                "连不上 $url（${e.javaClass.simpleName}）"
            }
            main.post { onDone(msg) }
        }.apply { isDaemon = true }.start()
    }

    private fun send(url: String, token: String, body: String, proxy: String): String {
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
            return when (code) {
                in 200..299 -> {
                    val no = try {
                        JSONObject(text).optInt("no", 0)
                    } catch (_: Exception) {
                        0
                    }
                    if (no > 0) "已上报：本机 #%02d · %s".format(no, BuildConfig.VERSION_NAME)
                    else "已上报（服务端没回短号，检查 relay 版本）"
                }
                401 -> "401 令牌不对：本机 deviceId 与 relay 的 SHARED_KEY 不匹配"
                400 -> "400 请求不是合法 JSON（这边拼错了，看 logcat）"
                403 -> "403 被拒：检查 ADMIN_TOKEN / 地址是否指向了管理接口"
                else -> "HTTP $code：${text.take(80)}"
            }
        } finally {
            try {
                conn.disconnect()
            } catch (_: Exception) {
            }
        }
    }
}
