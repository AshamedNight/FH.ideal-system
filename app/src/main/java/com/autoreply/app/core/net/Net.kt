package com.autoreply.app.core.net

import java.net.HttpURLConnection
import java.net.InetSocketAddress
import java.net.Proxy
import java.net.URI
import java.net.URL

/**
 * 开连接的唯一入口。
 *
 * 从 [com.autoreply.app.core.llm.LlmClient] 里搬出来的：诊断上报也要走同一套代理规则。
 * 各写一份的后果是「模型能通、上报不通」—— 手机在局域网、电脑做中转时必现，
 * 而且两边的错误长得一模一样（都是 connect timeout），排查时会先怀疑中转。
 *
 * 地址写错时**退回直连**而不是直接失败：代理是可选项，配错了不该让整条链路瘫掉，
 * 只是这一次可能连不上上游，报错会落在网络层，仍然能看出是"连不上"而不是"配置崩了"。
 */
object Net {

    fun open(url: URL, proxyUrl: String): HttpURLConnection {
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
}
