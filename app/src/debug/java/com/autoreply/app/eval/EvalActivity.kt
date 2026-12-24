package com.autoreply.app.eval

import android.app.Activity
import android.os.Bundle
import android.util.Log
import android.view.Gravity
import android.view.WindowManager
import android.widget.TextView
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.llm.ReplyEngine
import com.autoreply.app.core.llm.Turn
import com.autoreply.app.core.persona.PersonaLoader
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * 离线评测入口：**只存在于 debug 包**，release 包不编这个文件、清单里也没有它。
 *
 * 做什么：读 `filesDir/eval_in.json`（由 `tools/run_style_eval_emu.py` 经 adb 推进来），
 * 对每道题用 App 真实的 [ReplyEngine]（同一份 buildSystem / 清洗 / 禁忌词重写 /
 * 分条逻辑）生成草稿，逐条追加到 `filesDir/eval_out.jsonl`，最后写一行 `_done`。
 *
 * 为什么不在电脑上用 Python 复刻提示词：`buildSystem` 有一百多行规则，复刻一份迟早
 * 和 App 分叉 —— 那时测的就不是 App 的回复了。这里直接跑真引擎，模型走真实 HTTP。
 *
 * 输入 JSON：
 * {
 *   "baseUrl": "...", "key": "...", "model": "deepseek-chat",
 *   "personas": {"小陈同学": "<人设 JSON 原文>"},
 *   "items": [{"id": "小陈同学#s02#t05", "persona": "小陈同学",
 *              "context": [{"role": "对方", "text": "..."}, ...]}]
 * }
 *
 * 安全边界：只调生成、不点发送、不写任何平台；本入口只把草稿写到自己的私有目录。
 */
class EvalActivity : Activity() {

    private lateinit var view: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        view = TextView(this).apply {
            gravity = Gravity.START
            textSize = 12f
            setPadding(24, 24, 24, 24)
            text = "评测启动…"
        }
        setContentView(view)
        Thread {
            try {
                runEval()
            } catch (e: Throwable) {
                Log.e(TAG, "fatal", e)
                show("FAILED: ${e.javaClass.simpleName}: ${e.message}")
            }
        }.start()
    }

    /** 日志与界面都更新：adb 看 logcat 的 Eval 行，截图看界面。 */
    private fun show(msg: String) {
        Log.i(TAG, msg)
        runOnUiThread { view.text = msg }
    }

    private fun runEval() {
        val input = File(filesDir, "eval_in.json")
        if (!input.exists()) {
            show("缺 files/eval_in.json")
            return
        }
        val root = JSONObject(input.readText())
        val cfg = AppConfig(this)
        // 分发模式下地址/Key 被包内 blob 锁死，这里的赋值不会生效 —— 宁可报错也别
        // 静默走成「用分发中转跑评测」。
        if (cfg.distributionEnabled) {
            show("FAILED: 分发模式开着，本地评测拿不到自定义接口（先确认 debug 包的 distribution.json 是关的）")
            return
        }
        cfg.llmBaseUrl = root.optString("baseUrl")
        cfg.llmApiKey = root.optString("key")
        cfg.llmModel = root.optString("model")
        cfg.drillMode = false
        // 全局场景模式（允许为空 = 每题自己用 defaultScene）。每题也可带自己的 scene，
        // 用于「同一题在 normal / lian / yue 之间对比」——这是这一层唯一的目的，不碰别的。
        cfg.sceneMode = root.optString("sceneMode", "normal").ifBlank { "normal" }
        val defaultScene = cfg.sceneMode

        val personas = root.optJSONObject("personas") ?: JSONObject()
        val items = root.optJSONArray("items") ?: JSONArray()
        val out = File(filesDir, "eval_out.jsonl")
        out.writeText("")

        var ok = 0
        var fail = 0
        for (i in 0 until items.length()) {
            val item = items.optJSONObject(i) ?: continue
            val id = item.optString("id")
            val pname = item.optString("persona")
            val t0 = System.currentTimeMillis()
            var result: JSONObject
            var sceneUsed = defaultScene
            try {
                val pj = personas.optString(pname, "")
                if (pj.isEmpty()) throw IllegalStateException("没有该人设 JSON：$pname")
                cfg.personaJson = pj
                // 每题可带自己的 scene（覆盖全局）；空则沿用 defaultScene。
                // 只认 SceneMode.byId 认识的 id，错字一律当默认 —— 免得评测里悄悄跑错场景。
                val scene = item.optString("scene", "").ifBlank { defaultScene }
                cfg.sceneMode = scene
                sceneUsed = scene
                val persona = PersonaLoader.load(this, cfg)
                // 只校验「加载出来的就是这份 JSON 里写的人设」：题集里的 key 是文件名（小张-淄博），
                // 人设里的 name 可能是显示名（小张（淄博）），两者不必相同。
                val wantName = runCatching { JSONObject(pj).optString("name") }.getOrDefault("")
                if (wantName.isNotEmpty() && persona.name != wantName) {
                    throw IllegalStateException("加载到的人设是「${persona.name}」不是「$wantName」")
                }
                val turns = ArrayList<Turn>()
                val ctx = item.optJSONArray("context") ?: JSONArray()
                for (j in 0 until ctx.length()) {
                    val o = ctx.optJSONObject(j) ?: continue
                    val text = o.optString("text")
                    if (text.isBlank()) continue
                    turns.add(Turn(text, o.optString("role") == "对方"))
                }
                val engine = ReplyEngine(cfg, persona)
                // 每题新建引擎 + peer 用题 id：ReplyEngine 的 lastAskByPeer 是 companion 的
                // 静态表（跨实例共享），固定同一个 peer 会让上一题的「刚问过」把下一题
                // 的提问压住 3 分钟 —— 每题当成独立会话，peer 必须各不相同。
                // 网关/上游会限流（429，「模型繁忙，retry_after 30」）或偶尔抽风：
                // 只在「失败且可重试」时退避重来，最多 6 次。这只是评测夹具的容错，
                // 不改 ReplyEngine 的行为；成功后照常记 attempts。
                var r: ReplyEngine.Result = ReplyEngine.Result.Failed("未执行")
                for (tryNo in 1..6) {
                    r = engine.generate(turns, peer = id)
                    val failed = r as? ReplyEngine.Result.Failed ?: break
                    val retryable = failed.reason.contains("429") ||
                        failed.reason.contains("请求失败") || failed.reason.contains("HTTP 5")
                    if (!retryable || tryNo == 6) break
                    val waitMs = if (failed.reason.contains("429")) 30_000L else 8_000L * tryNo
                    show("$id 失败（第 $tryNo 次：${failed.reason.take(30)}），等 ${waitMs / 1000}s 重试")
                    Thread.sleep(waitMs)
                }
                val ms = System.currentTimeMillis() - t0
                result = when (r) {
                    is ReplyEngine.Result.Draft -> {
                        ok++
                        JSONObject()
                            .put("id", id)
                            .put("baseId", item.optString("_baseId", id))
                            .put("persona", pname)
                            .put("scene", sceneUsed)
                            .put("ok", true)
                            .put("draft", r.text)
                            .put("parts", JSONArray(r.parts))
                            .put("source", r.source)
                            .put("attempts", r.attempts)
                            .put("tokensIn", r.inputTokens)
                            .put("tokensOut", r.outputTokens)
                            .put("askNote", engine.lastAskNote)
                            .put("ms", ms)
                    }
                    is ReplyEngine.Result.Blocked -> {
                        fail++
                        JSONObject().put("id", id).put("baseId", item.optString("_baseId", id))
                            .put("scene", sceneUsed).put("ok", false)
                            .put("error", "Blocked: ${r.reason}").put("ms", ms)
                    }
                    is ReplyEngine.Result.Failed -> {
                        fail++
                        JSONObject().put("id", id).put("baseId", item.optString("_baseId", id))
                            .put("scene", sceneUsed).put("ok", false)
                            .put("error", "Failed: ${r.reason}").put("ms", ms)
                    }
                }
            } catch (e: Throwable) {
                fail++
                result = JSONObject().put("id", id).put("ok", false)
                    .put("error", "${e.javaClass.simpleName}: ${e.message}")
                    .put("ms", System.currentTimeMillis() - t0)
            }
            out.appendText(result.toString() + "\n")
            show("${i + 1}/${items.length()} ${if (result.optBoolean("ok")) "ok" else "FAIL"} $id")
            // 两题之间停一下：既接近真人聊天的节奏，也让上游账号池缓一口气。
            if (i + 1 < items.length()) Thread.sleep(1500L)
        }
        out.appendText(
            JSONObject().put("_done", true).put("ok", ok).put("fail", fail)
                .put("total", items.length()).toString() + "\n"
        )
        show("完成：$ok / ${items.length()} 成功，失败 $fail")
    }

    companion object {
        private const val TAG = "Eval"
    }
}
