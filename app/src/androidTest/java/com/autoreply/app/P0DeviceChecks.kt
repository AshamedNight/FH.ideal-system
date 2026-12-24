package com.autoreply.app

import android.app.Activity
import android.app.Instrumentation
import android.content.Context
import android.content.Intent
import android.database.sqlite.SQLiteConstraintException
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.graphics.Rect
import android.view.View
import android.view.ViewGroup
import android.widget.ScrollView
import android.widget.TextView
import com.autoreply.app.core.memory.MemorySql
import com.autoreply.app.core.memory.SessionStore
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.llm.ReplyEngine
import com.autoreply.app.core.llm.Turn
import com.autoreply.app.core.persona.Persona
import com.autoreply.app.core.llm.LlmClient
import com.autoreply.app.core.llm.ReplyRequest
import com.autoreply.app.platform.ReadDelay
import com.autoreply.app.ui.PluginsActivity
import com.autoreply.app.ui.SettingsActivity
import java.net.ServerSocket
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread
import org.json.JSONObject

/** Runs with platform Instrumentation; no AndroidX dependency or real API key. */
class P0DeviceChecks : Instrumentation() {
    private var imeOnly = false
    override fun onCreate(arguments: Bundle?) {
        super.onCreate(arguments)
        imeOnly = arguments?.getString("ime") == "true"
        start()
    }

    override fun onStart() {
        val results = Bundle()
        var failures = 0
        val tests = if (imeOnly) listOf("ime" to { ImeScenario(this, results).run() }) else listOf(
            "scheduled_read" to ::scheduledRead,
            "sqlite_upgrade" to ::databaseUpgrade,
            "model_wire" to ::modelWire,
            "plugin_cards" to ::pluginCards,
            "settings_scroll" to ::settingsScroll,
        )
        for ((name, test) in tests) {
            try { test(); results.putString(name, "PASS") }
            catch (t: Throwable) { failures++; results.putString(name, "FAIL: ${t.stackTraceToString()}") }
        }
        results.putInt("failures", failures)
        finish(if (failures == 0) Activity.RESULT_OK else Activity.RESULT_CANCELED, results)
    }

    private fun scheduledRead() {
        val main = Handler(Looper.getMainLooper())
        val done = CountDownLatch(1)
        var result: Result<String?>? = null
        var stillCurrent = true
        var uiWorked = false
        runOnMainSync {
            val delay = ReadDelay { ms, task -> main.postDelayed({ task() }, ms) }
            delay.start({ result = it; done.countDown() }) {
                delay.after(120) { if (stillCurrent) "old chat" else null }
            }
            main.post { uiWorked = true; stillCurrent = false }
        }
        check(done.await(5, TimeUnit.SECONDS))
        check(uiWorked && result?.getOrThrow() == null) { "UI was blocked or old read resumed" }
    }

    private fun databaseUpgrade() {
        fun withDb(version: Int?, block: (android.database.sqlite.SQLiteDatabase) -> Unit) {
            val ctx = targetContext
            val name = "p0-${UUID.randomUUID()}.db"
            try {
                if (version != null) ctx.openOrCreateDatabase(name, Context.MODE_PRIVATE, null).use { db ->
                    db.execSQL("CREATE TABLE facts(pkg TEXT,peer TEXT,k TEXT,v TEXT,confidence REAL,updated_at INTEGER," +
                        "src TEXT,last_seen_at INTEGER${if (version >= 6) ",used_count INTEGER DEFAULT 0" else ""}, PRIMARY KEY(pkg,peer,k))")
                    db.execSQL("CREATE TABLE sessions(pkg TEXT,peer TEXT${if (version >= 7) ",first_seen INTEGER" else ""})")
                    if (version >= 5) {
                        db.execSQL("CREATE TABLE details(id INTEGER PRIMARY KEY,pkg TEXT NOT NULL,peer TEXT NOT NULL,text TEXT NOT NULL,created_at INTEGER,used_at INTEGER)")
                        db.execSQL("INSERT INTO details VALUES(1,'p','a','detail',1,120),(2,'p','a','detail',2,0)")
                    }
                    db.version = version
                }
                // SQLiteOpenHelper did not implement AutoCloseable on API 26.
                val helper = SessionStore.Helper(ctx, name)
                try { block(helper.writableDatabase) } finally { helper.close() }
            } finally { ctx.deleteDatabase(name) }
        }
        for (version in listOf(null, 4, 7, 8)) withDb(version) { db ->
            check(db.version == 9)
            if (version != null && version >= 5) db.rawQuery("SELECT id,used_at FROM details", null).use {
                check(it.moveToFirst() && it.getInt(0) == 2 && it.getInt(1) == 120 && !it.moveToNext())
            } else db.execSQL("INSERT INTO details(pkg,peer,text,created_at,used_at) VALUES('p','a','detail',1,120)")
            val duplicate = runCatching { db.execSQL("INSERT INTO details(pkg,peer,text,created_at,used_at) VALUES('p','a','detail',2,0)") }
            check(duplicate.exceptionOrNull() is SQLiteConstraintException) { "missing uniqueness on $version" }
            fun observe(key: String, value: String) {
                db.execSQL(MemorySql.INSERT_FACT_IF_MISSING, arrayOf("p", "a", key, value, .7, 2, "s", 2))
                db.execSQL(MemorySql.UPDATE_OBSERVED_FACT, arrayOf(value, .7, 2, "s", 2, "p", "a", key))
            }
            observe("auto", "before")
            db.execSQL("UPDATE facts SET used_count=7 WHERE k='auto'")
            db.execSQL("INSERT INTO facts(pkg,peer,k,v,confidence,updated_at,src,last_seen_at,used_count) VALUES('p','a','manual','edited',1,1,'x',1,4)")
            observe("auto", "after"); observe("manual", "ignored")
            db.rawQuery("SELECT v,used_count FROM facts ORDER BY k", null).use {
                check(it.moveToFirst() && it.getString(0) == "after" && it.getInt(1) == 7)
                check(it.moveToNext() && it.getString(0) == "edited" && it.getInt(1) == 4)
            }
        }
    }

    private fun modelWire() {
        ServerSocket(0, 4, java.net.InetAddress.getByName("127.0.0.1")).use { server ->
            server.soTimeout = 5000
            val payloads = mutableListOf<JSONObject>()
            var fixtureFailure: Throwable? = null
            val fixture = thread(isDaemon = true) {
                try {
                    listOf("null" to "length", "\"回到正题\"" to "stop", "null" to "content_filter").forEach { (content, reason) ->
                        server.accept().use { socket ->
                            socket.soTimeout = 5000
                            val input = socket.getInputStream().buffered()
                            fun line(): String = buildString {
                                while (true) {
                                    val b = input.read()
                                    if (b < 0 || b == 10) break
                                    if (b != 13) append(b.toChar())
                                }
                            }
                            var len = 0
                            while (true) {
                                val header = line()
                                if (header.isEmpty()) break
                                if (header.startsWith("Content-Length:", true)) len = header.substringAfter(':').trim().toInt()
                            }
                            val body = ByteArray(len)
                            java.io.DataInputStream(input).readFully(body)
                            payloads += JSONObject(body.toString(Charsets.UTF_8))
                            val response = """{"choices":[{"message":{"content":$content},"finish_reason":"$reason"}],"usage":{"prompt_tokens":17,"completion_tokens":12}}""".toByteArray()
                            socket.getOutputStream().apply {
                                write("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: ${response.size}\r\nConnection: close\r\n\r\n".toByteArray())
                                write(response); flush()
                            }
                        }
                    }
                } catch (t: Throwable) { fixtureFailure = t }
            }
            val client = LlmClient("http://127.0.0.1:${server.localPort}/v1", "test-only", "fake")
            val engine = ReplyEngine(AppConfig(targetContext),
                Persona.fromJson("""{"name":"fixture","tone":{"catchphrases":["对呀"]}}""") ?: error("persona fixture"))
            val history = engine.buildHistory(listOf(Turn("earlier", true), Turn("answer", false),
                Turn("platform noise", true, fromAssistant = true), Turn("current bubble", true), Turn("second bubble", true)))
            check(!engine.isPerfunctoryReply("对呀", "今天工作做完我又去公园跑了五公里"))
            check(!engine.isPerfunctoryReply("对呀，跑了好远", "今天工作做完我又去公园跑了五公里"))
            check(engine.isPerfunctoryReply("嗯嗯", "今天工作做完我又去公园跑了五公里"))
            val messages = ReplyRequest.messages("system", history, "reply now")
            val budget = ReplyRequest.Budget()
            val first = budget.request(false) { client.chat(messages, it) }
            val rewrite = budget.request(true) { client.chat(messages, it) }
            fixture.join(6000)
            check(!fixture.isAlive); fixtureFailure?.let { throw it }
            check(first is LlmClient.Result.Ok && first.text == "回到正题")
            check(rewrite is LlmClient.Result.Err && rewrite.emptyContent && rewrite.finishReason == "content_filter")
            check(payloads.map { it.getInt("max_tokens") } == listOf(400, 800, 600))
            check(budget.inputTokens == 51 && budget.outputTokens == 36)
            for (payload in payloads) {
                val m = payload.getJSONArray("messages")
                check((0 until m.length()).map { m.getJSONObject(it).getString("role") } == listOf("system", "user", "assistant", "user"))
                check(m.getJSONObject(1).getString("content") == "earlier")
                check(m.getJSONObject(3).getString("content").contains("current bubble\nsecond bubble"))
                check(Regex("current bubble").findAll(m.toString()).count() == 1)
                check(!m.toString().contains("platform noise"))
            }
        }
    }

    private fun descendants(view: View): List<View> = listOf(view) +
        if (view is ViewGroup) (0 until view.childCount).flatMap { descendants(view.getChildAt(it)) } else emptyList()
    private fun launch(cls: Class<out Activity>, configure: Intent.() -> Unit = {}): Activity =
        startActivitySync(Intent(targetContext, cls).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK).apply(configure))
    private fun pluginCards() {
        val activity = launch(PluginsActivity::class.java)
        try { runOnMainSync {
            val labels = descendants(activity.window.decorView).filterIsInstance<TextView>().map { it.text.toString() }
            check(labels.count { it == "BOSS 直聘（整套开关）" } == 1)
            check(labels.count { it == "58同城（整套开关）" } == 1)
        } } finally { runOnMainSync { activity.finish() } }
    }
    private fun settingsScroll() {
        val activity = launch(SettingsActivity::class.java) { putExtra(SettingsActivity.EXTRA_FOCUS, "节奏护栏") }
        try {
            waitForIdleSync()
            runOnMainSync {
                val views = descendants(activity.window.decorView)
                val scroll = views.filterIsInstance<ScrollView>().first()
                val target = views.filterIsInstance<TextView>().single { it.text.toString() == "节奏护栏" }
                val rect = Rect()
                check(scroll.scrollY > 0 && target.getGlobalVisibleRect(rect)) { "anchor not visible after layout: scrollY=${scroll.scrollY}" }
            }
        } finally { runOnMainSync { activity.finish() } }
    }
}
