package com.autoreply.app.core

import android.util.Log
import com.autoreply.app.core.net.Net
import org.json.JSONObject
import java.net.URL

/**
 * 地址发现（引导配置）。
 *
 * 为什么需要：分发地址是 cpolar 免费版的随机子域名，隧道重新分配后会变；
 * 旧 APK 里 distribution.json 写死的是老域名 —— 心跳、模型调用、更新检查
 * 会一起 404。把「当前中转地址」放到固定的 GitHub 仓库里（bootstrap.json，
 * 多路 CDN 兜底），成员机在请求失败时拉一次并缓存，域名再变也不用重装包。
 *
 * 边界：
 *  - 只在分发模式下工作（开发版手填地址，别自作主张改用户的地址）；
 *  - 阻塞 IO：**只能在后台线程调用**（[refreshAsync] 或调用方自己的线程）；
 *  - 失败静默：绝不能因为引导地址拉不到而把主流程带崩；
 *  - 拉到的地址必须过 [normalizeRelay]（只认 https + 带 /v1），防止脏配置污染。
 */
object AddressDiscovery {

    /** 失败后的最小重试间隔：心跳一分钟一条，不能每条失败都去拉引导。 */
    const val RETRY_GAP_MS = 3 * 60 * 1000L

    private const val CONNECT_TIMEOUT_MS = 3_500
    private const val READ_TIMEOUT_MS = 3_500
    private const val MAX_BYTES = 8 * 1024

    /** 最近一次发现结果，排查用（"ok <地址>" / "fail"）。 */
    @Volatile
    var lastNote: String = ""
        private set

    /**
     * 拉被引用的引导配置并缓存 relayUrl。阻塞，只能在后台线程调用。
     * 返回生效的新地址；失败或限频跳过返回 null。
     *
     * @param force true = 无视 3 分钟限频（启动时或手动排查用）。
     */
    fun refresh(config: AppConfig, force: Boolean = false): String? {
        if (!config.distributionEnabled) return null
        val now = System.currentTimeMillis()
        synchronized(this) {
            val last = config.discoveryTryAt
            if (!force && last > 0L && now - last in 0L until RETRY_GAP_MS) return null
            config.discoveryTryAt = now
        }
        for (base in config.bootstrapUrls) {
            val url = withCacheBust(base, now)
            val text = runCatching { fetch(url, config.llmProxy) }.getOrNull() ?: continue
            val relay = parseRelay(text) ?: continue
            if (relay != config.discoveredRelayUrl) {
                Log.i("AutoReply", "地址发现：拿到新中转地址 $relay（来自 $base）")
            }
            config.discoveredRelayUrl = relay
            config.discoveryOkAt = now
            lastNote = "ok $relay"
            return relay
        }
        lastNote = "fail"
        Log.w("AutoReply", "地址发现：所有引导地址都没拿到有效 relayUrl")
        return null
    }

    /** 后台拉取（已限频）。[onDone] 在子线程回调。 */
    fun refreshAsync(config: AppConfig, force: Boolean = false, onDone: (String?) -> Unit = {}) {
        Thread {
            val got = runCatching { refresh(config, force) }.getOrNull()
            onDone(got)
        }.apply { name = "addr-discovery"; isDaemon = true }.start()
    }

    /** 解析 bootstrap.json 里的 relayUrl；不合法返回 null。 */
    fun parseRelay(text: String): String? {
        val o = try {
            JSONObject(text)
        } catch (_: Exception) {
            return null
        }
        return normalizeRelay(o.optString("relayUrl"))
    }

    /**
     * 校验并归一化中转根地址：必须 https、带 /v1、不带空白或多余路径。
     * 不是「越宽松越好」：这里拿到的地址会被模型/心跳/更新三处直接用，
     * 脏值（http、少了 /v1、带路径）会让三处一起坏且难看出原因。
     */
    fun normalizeRelay(raw: String): String? {
        val s = raw.trim().trimEnd('/')
        if (!s.startsWith("https://")) return null
        if (s.length > 200 || s.any { it.isWhitespace() }) return null
        if (!s.endsWith("/v1")) return null
        val host = s.substringAfter("https://").substringBefore("/")
        if (host.isBlank() || host.contains('/')) return null
        return s
    }

    /** 加 10 分钟时间桶的查询参数：让 CDN 缓存键随桶变化，改完引导文件最多 10 分钟生效。 */
    fun withCacheBust(base: String, now: Long): String {
        val sep = if (base.contains('?')) "&" else "?"
        return base + sep + "_=" + (now / 600_000L)
    }

    private fun fetch(url: String, proxy: String): String {
        val conn = Net.open(URL(url), proxy)
        return try {
            conn.requestMethod = "GET"
            conn.connectTimeout = CONNECT_TIMEOUT_MS
            conn.readTimeout = READ_TIMEOUT_MS
            conn.instanceFollowRedirects = true
            conn.setRequestProperty("Accept", "application/json")
            conn.setRequestProperty("Cache-Control", "no-cache")
            val code = conn.responseCode
            if (code !in 200..299) throw IllegalStateException("HTTP $code")
            conn.inputStream.use { input ->
                val buf = ByteArray(MAX_BYTES)
                var n = 0
                while (n < MAX_BYTES) {
                    val r = input.read(buf, n, MAX_BYTES - n)
                    if (r <= 0) break
                    n += r
                }
                String(buf, 0, n, Charsets.UTF_8)
            }
        } finally {
            runCatching { conn.disconnect() }
        }
    }
}
