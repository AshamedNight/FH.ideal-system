package com.autoreply.app.core.diag

import android.content.Context
import android.util.Log
import com.autoreply.app.BuildConfig
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger

/**
 * 运行日志落盘（**取证用，不是功能**）。
 *
 * 存在的唯一理由：**内存里那几十行会被顶掉，而"出事之前"的那几行恰恰就是答案。**
 *
 * 2026-12-11 真机：720 那台发完一条后不再点下一个未读、也不再点发送，
 * 界面上四格日志全被"看不到目标界面 / 正在切到目标应用"刷满 ——
 * 用户截图能证明的只有"它现在在桌面"，至于"是谁把它顶到桌面的"、
 * "顶之前它最后在干什么"，一条都不剩。内存环（[CaptureService] 的 `autoLog`）
 * 只有 [CaptureService.LOG_RING] 条，演示一轮就能刷穿。
 *
 * 三条硬约束（和 [Diag] 一样）：
 *  1. **绝不在主线程写盘。** 单线程 IO 队列，`execute` 不阻塞。
 *  2. **积压就丢，不排长队。** 主线程卡住时日志会一次性涌进来；无上限排队
 *     只会把内存吃光，还可能反过来拖住主线程（写盘越慢越堵）。
 *  3. **单文件上限 + 按天分文件。** 不清空、不无限长：超过 [MAX_BYTES] 就
 *     转成 `.1.log`（只留一份备份），当天的正文不会被下一次启动抹掉。
 */
object RunLog {

    /** 单个文件上限：400KB ≈ 三四千行，够装一整天演示。 */
    private const val MAX_BYTES = 400_000L

    /** 允许排队的最大条数。超过就丢 —— 见类注释第 2 条。 */
    private const val MAX_PENDING = 400

    private val io = Executors.newSingleThreadExecutor { r ->
        Thread(r, "runlog").apply { isDaemon = true }
    }

    private val pending = AtomicInteger(0)

    /** 丢掉的条数（只用于日志里的自证，不影响判断）。 */
    @Volatile
    var dropped: Int = 0
        private set

    // 不用 ThreadLocal / withInitial（那是 API 26 起的 Java 8 API，minSdk 兜不住）。
    // 写盘只在 io 这一个线程里发生，每次 new 一个 SimpleDateFormat 足够了。
    private fun dayKey(): String = SimpleDateFormat("yyyyMMdd", Locale.US).format(Date())

    /**
     * 追加一行。**线路已经带好时间戳**（调用方 `logAuto` 造的那种），
     * 这里不再加，避免一行两个时间。
     */
    fun append(ctx: Context?, line: String) {
        if (ctx == null || line.isEmpty()) return
        if (pending.incrementAndGet() > MAX_PENDING) {
            pending.decrementAndGet()
            dropped++
            return
        }
        // **不能只抓 applicationContext。** Application.onCreate 极早期它是 null
        // （2026-12-11 崩溃处理器就是这么吞掉整条现场的），退化用传进来的 ctx。
        val app = ctx.applicationContext ?: ctx
        io.execute {
            try {
                val dir = File(app.filesDir, "log")
                if (!dir.isDirectory && !dir.mkdirs()) return@execute
                val day = dayKey()
                val f = File(dir, "run-$day.log")
                if (f.length() > MAX_BYTES) {
                    val bak = File(dir, "run-$day.1.log")
                    if (bak.exists()) bak.delete()
                    f.renameTo(bak)
                }
                f.appendText(line + "\n", Charsets.UTF_8)
            } catch (e: Throwable) {
                // 写日志失败绝不许反过来影响业务流程，更不许再写日志（会递归）。
                if (BuildConfig.DEBUG) Log.w("AutoReply", "runlog: ${e.javaClass.simpleName}")
            } finally {
                pending.decrementAndGet()
            }
        }
    }

    /** 当前有哪些日志文件（新 → 旧）。给"导出诊断"用。 */
    fun files(ctx: Context): List<File> {
        val dir = File((ctx.applicationContext ?: ctx).filesDir, "log")
        return dir.listFiles { f -> f.isFile && f.name.endsWith(".log") }
            ?.sortedByDescending { it.lastModified() }
            ?: emptyList()
    }

    /** 最近 [n] 行（跨天也取，最旧的在最前面）。读盘在调用线程 —— 只给后台用。 */
    fun tail(ctx: Context, n: Int = 200): List<String> {
        val out = ArrayDeque<String>()
        for (f in files(ctx).reversed()) {
            runCatching {
                f.useLines { seq ->
                    for (line in seq) {
                        out.addLast(line)
                        while (out.size > n) out.removeFirst()
                    }
                }
            }
        }
        return out.toList()
    }
}
