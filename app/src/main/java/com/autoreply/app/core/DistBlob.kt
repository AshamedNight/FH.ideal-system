package com.autoreply.app.core

/**
 * 分发配置的解码：assets/distribution.json 里只放一段 `blob`，没有明文地址和令牌。
 *
 * **它不是加密，别把它当加密用。** APK 里的任何常量，只要对方愿意反编译就一定能
 * 拿到；这里只做两件成本极低、收益明确的事：
 *   ① `strings` / grep / 爬虫扫不出「一个能直接 curl 的地址 + key」——
 *      绝大多数扫包都是这种批量正则，不是逐个反编译；
 *   ② 把 APK 转发给别人，对方拿到的也是一段看不懂的十六进制，不会顺手就用自己的
 *      脚本调起来。
 *
 * 代价要写在这里，免得以后有人以为它安全：解出来的是**假 key**，只能在我们的中转
 * 上领一份额度；上游真 Key 只在服务端，换不出来。真要被刷额度，处置手段是换
 * sharedKey + 换服务端 SHARED_KEY 重新出包（旧包立刻 401），不是指望这层混淆。
 *
 * 为什么是十六进制而不是 base64：解码只用 Character.digit，不碰
 * `android.util.Base64`（跟 JVM 单元测试、Python 复刻都是两套行为），
 * 判据能拿同一份算法逐字节对齐。
 */
internal object DistBlob {

    /** 掩码。改它等于作废旧包，编码器 tools/encode_dist.py 从这个字符串里读，不另抄一份。 */
    private const val MASK = "autoreply.dist.v1"

    private val MASK_BYTES = MASK.toByteArray(Charsets.UTF_8)

    /**
     * 解出一段 JSON 文本；格式不对返回空串（调用方按「没有 blob」处理，
     * 于是分发模式退回开发版：字段可见可改 —— 比 App 起不来好）。
     */
    fun decode(blob: String): String {
        val hex = blob.trim().replace(" ", "").replace("\n", "")
        if (hex.isEmpty() || hex.length % 2 != 0) return ""
        val raw = ByteArray(hex.length / 2)
        for (i in raw.indices) {
            val hi = Character.digit(hex[i * 2], 16)
            val lo = Character.digit(hex[i * 2 + 1], 16)
            if (hi < 0 || lo < 0) return ""
            raw[i] = ((hi shl 4) or lo).toByte()
        }
        val out = ByteArray(raw.size)
        for (i in raw.indices) {
            out[i] = (raw[i].toInt() xor MASK_BYTES[i % MASK_BYTES.size].toInt()).toByte()
        }
        return String(out, Charsets.UTF_8)
    }
}
