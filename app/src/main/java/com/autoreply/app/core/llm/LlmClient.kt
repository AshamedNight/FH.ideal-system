package com.autoreply.app.core.llm

import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.InetSocketAddress
import java.net.Proxy
import java.net.URI
import java.net.URL

/**
 * 极简的 OpenAI 兼容客户端。
 *
 * 为什么手写而不用 OkHttp：这个项目刻意零第三方依赖（见 app/build.gradle.kts），
 * 而一次 chat/completions 请求就是"拼 JSON → POST → 读 JSON"，用系统自带的
 * HttpURLConnection 几十行就够。多引一个库就多一处 CI 首次构建失败的可能。
 *
 * **这个类不管理线程**：网络请求不能在主线程跑（NetworkOnMainThreadException），
 * 调用方必须放到后台线程。故意不在内部起线程 —— 同步接口更容易在调用处
 * 看清"这一下会阻塞"。
 */
class LlmClient(
    private val baseUrl: String,
    private val apiKey: String,
    private val model: String,
    /**
     * 只给这次请求用的代理，如 `http://127.0.0.1:7890` / `socks5://127.0.0.1:1080`。
     * 留空直连。
     *
     * 这是"手机不挂系统级 VPN"的关键：系统级 VPN 会让所有 App 都从境外出口出去
     * （目标平台看到境外 IP），而这里只影响我们发往模型接口的这一次请求。
     */
    private val proxyUrl: String = "",
    private val timeoutMs: Int = 30_000,
) {

    sealed class Result {
        /**
         * [inputTokens]/[outputTokens] 来自服务端返回的 usage，网关不返回时为 0。
         *
         * [finishReason] 是服务端的 `finish_reason`，`length` 表示**撞上 max_tokens
         * 被截断**。这个字段存在的唯一理由是让调用方能分清"模型不听话"和
         * "我给的额度不够"——两者的修法完全相反，而原来这两种情况在
         * 上层看到的都是"内容不完整"，只能靠猜。
         */
        data class Ok(
            val text: String,
            val inputTokens: Int = 0,
            val outputTokens: Int = 0,
            val finishReason: String = "",
        ) : Result() {
            /** 输出撞上 max_tokens 被截断（内容不完整，不是模型写错）。 */
            val truncated: Boolean get() = finishReason.equals("length", true)
        }

        data class Err(val reason: String) : Result()
    }

    /** 地址填 mock 时走本地假回复：不联网、不花钱，用来验证管道。 */
    val isMock: Boolean get() = baseUrl.trim().equals(MOCK, ignoreCase = true)

    /**
     * 拼请求用的 base。
     *
     * 用户很可能把**完整接口**贴进来（Termux 日志里常直接打印
     * `http://127.0.0.1:8080/v1/chat/completions`），再拼一次就成了
     * `/v1/chat/completions/chat/completions`，报 404 还很难看出来。
     * 这里统一剥掉，两种写法都能用。
     *
     * 另外把 `0.0.0.0` 换成 `127.0.0.1`：服务端启动日志打的是
     * "listening on 0.0.0.0:8021"，那个地址的意思是"监听所有网卡"，
     * **不能当客户端目标**。抄进设置里就会得到
     * `Failed to connect to /0.0.0.0:8021` —— 报错看起来像服务没起，
     * 实际上服务好好的，只是目标地址写错了。
     */
    private val endpointBase: String = baseUrl.trim()
        .trimEnd('/')
        .removeSuffix("/chat/completions")
        .replace("://0.0.0.0", "://127.0.0.1")

    /** 一条对话消息。role ∈ system / user / assistant。 */
    data class Message(val role: String, val content: String)

    /** 兼容旧调用：等价于 system + 单条 user。 */
    fun chat(system: String, user: String, maxTokens: Int = 400): Result =
        chat(listOf(Message("system", system), Message("user", user)), maxTokens)

    /**
     * 原生多轮。**这是真正让模型"接着自己刚才的话说"的入口**。
     *
     * 为什么值得改：原来把整段对话拼成一条 user 文本，模型看到的是"别人转述的聊天记录"，
     * 于是它只能模仿语气，不能延续立场 —— 上一句说过"我在淄博读书"，
     * 下一句仍可能编出别的地方。改成 assistant 角色后，那是它**自己说过的话**。
     *
     * @param temperature 人设级采样温度（0.1~1.2），越高越飘。
     * @param frequencyPenalty >0 才传：降低复读（同一句里重复用词、连续几条同一个开头）。
     *   为 0 时**不传这个字段** —— 有些轻量中转不认它会直接 400。
     */
    fun chat(
        messages: List<Message>,
        maxTokens: Int = 400,
        temperature: Double = 0.75,
        frequencyPenalty: Double = 0.0,
    ): Result {
        // mock 必须排在"未配置"检查之前 —— 假模型本来就不需要 Key
        if (isMock) {
            val lastUser = messages.lastOrNull { it.role == "user" }?.content.orEmpty()
            return Result.Ok(mockReply(lastUser))
        }

        if (baseUrl.isBlank() || apiKey.isBlank()) {
            return Result.Err("模型接口未配置：设置里填接口地址和 API Key")
        }

        var conn: HttpURLConnection? = null
        return try {
            val payload = JSONObject().apply {
                put("model", model)
                put("messages", JSONArray().apply {
                    messages.forEach {
                        put(JSONObject().put("role", it.role).put("content", it.content))
                    }
                })
                put("max_tokens", maxTokens)
                // 默认 0.75：1.0 会出现莫名其妙的用词，0.5 以下每条一个腔调
                put("temperature", temperature.coerceIn(0.1, 1.2))
                if (frequencyPenalty > 0.0) {
                    put("frequency_penalty", frequencyPenalty.coerceIn(0.0, 1.0))
                }
            }.toString()

            val url = URL(endpointBase + "/chat/completions")
            conn = openConnection(url).apply {
                requestMethod = "POST"
                connectTimeout = timeoutMs
                readTimeout = timeoutMs
                doOutput = true
                setRequestProperty("Content-Type", "application/json; charset=utf-8")
                setRequestProperty("Authorization", "Bearer $apiKey")
            }

            conn.outputStream.use { it.write(payload.toByteArray(Charsets.UTF_8)) }

            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val raw = stream?.bufferedReader()?.use { it.readText() }.orEmpty()

            if (code !in 200..299) {
                // 服务端一般在 detail / error.message 里写的是人话，
                // 直接甩整段 JSON 用户看不出"该改什么"。
                // 实测收到过：「这个模型不在 Pro 名单里，Free 用不了：deepseek-v3.2」——
                // 那句话就是全部信息量，但它埋在一坨 JSON 里。
                val hint = try {
                    val o = JSONObject(raw)
                    o.optString("detail").ifEmpty {
                        o.optJSONObject("error")?.optString("message").orEmpty()
                    }
                } catch (_: Exception) {
                    ""
                }

                val advice = when (code) {
                    401, 403 -> "（Key 不对或没权限）"
                    404 -> "（接口地址不对 —— 检查设置里是否少写/多写了 /v1）"
                    429 -> "（被限流或额度用完了）"
                    503 -> "（服务端说这个模型/账号现在不可用 —— 换个模型名试试）"
                    else -> ""
                }
                return Result.Err(
                    "HTTP $code$advice" + if (hint.isNotEmpty()) "：$hint" else "（请求了 $url）"
                )
            }

            val json = JSONObject(raw)
            val choice = json.optJSONArray("choices")?.optJSONObject(0)
            val text = choice
                ?.optJSONObject("message")
                ?.optString("content")
                ?.trim()
                .orEmpty()
            // stop / length / content_filter。取不到就是空串，不编。
            val finish = choice?.optString("finish_reason").orEmpty()

            // 用量。OpenAI 兼容接口都会带 usage，带上它才能回答
            // "这么测下去要花多少钱" —— 靠估算永远不如看真实数字。
            // 部分自建网关不返回 usage，那就记 0，不编造。
            val usage = json.optJSONObject("usage")
            val inTok = usage?.optInt("prompt_tokens", 0) ?: 0
            val outTok = usage?.optInt("completion_tokens", 0) ?: 0

            if (text.isEmpty()) Result.Err("返回里没有 content") else Result.Ok(text, inTok, outTok, finish)
        } catch (e: Exception) {
            Result.Err("请求失败：${explain(e)}")
        } finally {
            conn?.disconnect()
        }
    }

    /**
     * 把网络异常翻译成"该去查什么"。
     *
     * 原始的 `ConnectException: Failed to connect to /0.0.0.0:8021` 对用户
     * 几乎没有信息量 —— 它看起来像"服务挂了"，而最常见的原因其实是
     * 地址抄错了（比如把服务端日志里的 `0.0.0.0` 当成连接地址）。
     */
    private fun explain(e: Exception): String = when (e) {
        is java.net.ConnectException ->
            "连不上 $endpointBase —— 服务没在跑，或地址/端口写错了"
        is java.net.UnknownHostException ->
            "解析不了域名：$endpointBase（检查拼写，或当前网络能不能解析它）"
        is java.net.SocketTimeoutException ->
            "连上了但 ${timeoutMs / 1000} 秒没响应 —— 网络太慢，或代理没通"
        is javax.net.ssl.SSLException ->
            "TLS 握手失败 —— 地址是 https 但服务其实是 http？"
        else -> "${e.javaClass.simpleName} ${e.message.orEmpty().take(120)}"
    }

    /**
     * 按 [proxyUrl] 建连接。地址写错时**退回直连**而不是直接失败 ——
     * 代理是可选项，配错了不该让整条链路瘫掉，只是这一次可能连不上上游，
     * 报错会落在网络层，仍然能看出是"连不上"而不是"配置崩了"。
     */
    private fun openConnection(url: URL): HttpURLConnection {
        val raw = proxyUrl.trim()
        if (raw.isEmpty()) return url.openConnection() as HttpURLConnection

        return try {
            val uri = URI(if (raw.contains("://")) raw else "http://$raw")
            val host = uri.host
            if (host.isNullOrEmpty()) {
                url.openConnection() as HttpURLConnection
            } else {
                val port = when {
                    uri.port > 0 -> uri.port
                    uri.scheme.equals("socks5", true) || uri.scheme.equals("socks", true) -> 1080
                    uri.scheme.equals("https", true) -> 443
                    else -> 80
                }
                val type = if (uri.scheme?.startsWith("socks", ignoreCase = true) == true) {
                    Proxy.Type.SOCKS
                } else {
                    Proxy.Type.HTTP
                }
                url.openConnection(Proxy(type, InetSocketAddress(host, port))) as HttpURLConnection
            }
        } catch (_: Exception) {
            url.openConnection() as HttpURLConnection
        }
    }

    /**
     * 本地假回复。刻意写得**不像**真人 —— 目的是验证管道，
     * 如果它伪装得太像，就没法一眼分清"这是模型写的"还是"这是假模型写的"。
     *
     * 从提示词里取最后一条「对方：...」，按几种粗糙规则选一句。
     * 能验证的东西：prompt 里的对话是否完整、清洗是否生效、
     * 禁忌词检查是否会被触发、能不能填进输入框。
     * 不能验证的：生成质量（这本来就只有真模型能给）。
     */
    private fun mockReply(user: String): String {
        val last = Regex("对方：(.+)").findAll(user).lastOrNull()
            ?.groupValues?.get(1)?.trim().orEmpty()
        if (last.isEmpty()) return "嗯"

        // 按对话轮次轮换而不是固定几句。
        // 固定回复在实测里很难看出"到底有没有走通"——连着四条都是「哈哈 是」，
        // 分不清是流程正常还是卡住重复了。
        val turns = Regex("对方：").findAll(user).count()
        val pool = if (last.length <= 2) {
            listOf("咋了", "嗯？", "在", "你说")
        } else if (last.endsWith("？") || last.endsWith("?")) {
            listOf("让我想想", "你猜", "这个不好说", "怎么了")
        } else {
            listOf("哈哈 是", "也是", "行啊", "差不多吧", "嗯 对", "不知道啊")
        }
        return pool[turns % pool.size]
    }

    private companion object {
        const val MOCK = "mock"
    }
}
