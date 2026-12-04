package com.autoreply.app.ui

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.view.ViewGroup
import android.webkit.JavascriptInterface
import android.webkit.JsResult
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import com.autoreply.app.core.AppConfig
import com.autoreply.app.core.llm.LlmClient
import org.json.JSONObject

/**
 * 人设工坊（网页版）的容器。
 *
 * ## 为什么要有这一页
 *
 * `tools/persona_studio.html` 是单文件网页，本来只打算在电脑上用。实际情况是
 * 它打不开：把 html 传到手机后，国产 ROM 的文件管理器点它多半报「无法打开」
 * （系统没给 html 注册处理程序），在浏览器地址栏敲 `file:///sdcard/...` 也经常
 * 落到「文件不存在」——用户传的是 Android/data 下的路径，分区存储读不到。
 *
 * 所以把它打进 APK。构建时由 `syncStudioHtml` 从 tools/ 复制进 assets，
 * 只有一份真源，不会出现"网页改了、App 里还是旧的判据"。
 *
 * ## 三处必须自己接管的地方
 *
 * WebView 不是浏览器，下面三件事默认是**静默失效**的，表现出来都像"点了没反应"：
 * - `alert / confirm`：不设 WebChromeClient 就完全不弹 —— 网页里「这个文件读不出来」
 *   这类提示会凭空消失，用户以为导入成功了。
 * - `<input type="file">`：不实现 onShowFileChooser，点「导入 JSON」永远没反应。
 * - `a.download` + blob：WebView 不会触发任何下载。所以网页的导出改成调
 *   [Bridge.saveText]，走系统「保存到文件」。
 */
class StudioActivity : Activity() {

    private lateinit var web: WebView

    /** 待保存的内容。网页调的 saveText 只能把参数递过来，选位置是异步的。 */
    private var pendingName = "persona.json"
    private var pendingBody = ""

    /** file input 的回调，必须留着，选择结果要原路返回。 */
    private var fileCb: ValueCallback<Array<Uri>>? = null

    private val reqSave = 7101
    private val reqPick = 7102

    /** 防止重复点击「用已配模型深度提炼」并发起多个请求。 */
    @Volatile
    private var extracting = false

    /**
     * 人设页递过来的当前人设（预设原文）。
     *
     * 没有它，工坊在手机上只是个「改示例」的玩具 —— 用户打开看到的是内置示例，
     * 想改自己那份得先导出再导入，多两步而且容易选错文件。
     */
    private val prefill: String by lazy { intent?.getStringExtra(EXTRA_PERSONA).orEmpty() }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        web = WebView(this)
        setContentView(
            web,
            ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT,
            ),
        )

        web.settings.apply {
            javaScriptEnabled = true
            // localStorage 存的是"改到一半的内容"。不开这个，退出一次全丢 ——
            // 而这正是网页在电脑上最值钱的地方（改一半可以关掉再回来）。
            domStorageEnabled = true
            // 加载的是 file:///android_asset/…，Android 10+ 默认关掉了 file 协议访问。
            allowFileAccess = true
            // 下面两条保持 false：页面本身不需要读任何其他本地文件，
            // 开了只是给注入留一条路。写明是为了以后不被人"顺手打开"。
            allowFileAccessFromFileURLs = false
            allowUniversalAccessFromFileURLs = false
            setSupportZoom(false)
            builtInZoomControls = false
            displayZoomControls = false
        }

        web.addJavascriptInterface(Bridge(), "AndroidStudio")

        // 页面里没有外链，但万一有人贴了一个：必须留在站内，不能把用户甩进浏览器
        // （那样网页里的 localStorage 就换了 origin，改的东西看起来全没了）。
        web.webViewClient = object : WebViewClient() {
            override fun onPageFinished(view: WebView?, url: String?) {
                injectPrefill()
            }
        }

        web.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                view: WebView?,
                cb: ValueCallback<Array<Uri>>?,
                params: WebChromeClient.FileChooserParams?,
            ): Boolean {
                fileCb?.onReceiveValue(null)
                fileCb = cb
                return runCatching {
                    // 不用 application/json 过滤：不少 ROM 把 .json 报成
                    // application/octet-stream，一过滤文件就灰着选不了。
                    val allowMulti = params?.mode == WebChromeClient.FileChooserParams.MODE_OPEN_MULTIPLE
                    val i = Intent(Intent.ACTION_GET_CONTENT).apply {
                        addCategory(Intent.CATEGORY_OPENABLE)
                        type = "*/*"
                        if (allowMulti) putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
                    }
                    val title = if (allowMulti) "选择聊天记录（可多选 .txt）" else "选择人设 JSON"
                    startActivityForResult(Intent.createChooser(i, title), reqPick)
                    true
                }.getOrElse {
                    fileCb = null
                    false
                }
            }

            // 下面三个不实现的话，网页里所有 alert / confirm 都是"点了没反应"。
            override fun onJsAlert(
                view: WebView?, url: String?, message: String?, result: JsResult?,
            ): Boolean {
                AlertDialog.Builder(this@StudioActivity)
                    .setMessage(message)
                    .setPositiveButton("好") { _, _ -> result?.confirm() }
                    .setOnCancelListener { result?.cancel() }
                    .show()
                return true
            }

            override fun onJsConfirm(
                view: WebView?, url: String?, message: String?, result: JsResult?,
            ): Boolean {
                AlertDialog.Builder(this@StudioActivity)
                    .setMessage(message)
                    .setPositiveButton("确定") { _, _ -> result?.confirm() }
                    .setNegativeButton("取消") { _, _ -> result?.cancel() }
                    .setOnCancelListener { result?.cancel() }
                    .show()
                return true
            }
        }

        web.loadUrl("file:///android_asset/persona_studio.html")
    }

    /**
     * 网页调的原生保存。
     *
     * 方法名和网页里 `AndroidStudio.saveText(...)` 一一对应 —— 改一边必须改另一边，
     * 而且**改了这里网页不会报错**：`window.AndroidStudio` 是个对象，方法名对不上
     * 只会抛 TypeError 被 try 吞掉，表现为"点了保存没反应"。所以网页那边用
     * `typeof AndroidStudio.saveText === "function"` 判过再调。
     */
    private inner class Bridge {
        @JavascriptInterface
        fun saveText(name: String?, body: String?) {
            val safeName = (name ?: "").substringAfterLast('/').substringAfterLast('\\')
                .ifBlank { "persona.json" }
            val safeBody = body.orEmpty()
            // 这个方法跑在 WebView 的 JS 线程上，改状态和起 Activity 都回主线程。
            runOnUiThread {
                pendingName = safeName
                pendingBody = safeBody
                startSave()
            }
        }

        /**
         * 网页上「载入 App 里正在用的那份」按钮。
         *
         * 只在用户明确点了之后才覆盖 —— 工坊里可能存着他改到一半的东西，
         * 自动覆盖和"打开就重置"没有区别。
         */
        @JavascriptInterface
        fun loadCurrent() {
            runOnUiThread {
                if (prefill.isBlank()) {
                    toast("没有可载入的人设（当前预设是空的）")
                } else {
                    injectPrefill(force = true)
                }
            }
        }

        /**
         * 按需调用 App 已配置的模型，从清洗后的聊天记录深度反推人设 JSON。
         *
         * 只在用户明确点了「用已配模型深度提炼」时触发，不自动消耗 token。
         */
        @JavascriptInterface
        fun extractFromChat(payload: String?) {
            val raw = payload.orEmpty()
            runOnUiThread { runChatExtract(raw) }
        }
    }

    private fun runChatExtract(payloadJson: String) {
        if (extracting) {
            postExtractResult(false, "上一次提炼还在进行中，请稍候")
            return
        }
        val parsed = runCatching { JSONObject(payloadJson) }.getOrNull()
        val transcript = parsed?.optString("transcript", "").orEmpty().trim()
        val stats = parsed?.optString("stats", "").orEmpty().trim()
        if (transcript.isEmpty()) {
            postExtractResult(false, "聊天记录为空，无法提炼")
            return
        }
        val cfg = AppConfig(this)
        val baseUrl = cfg.llmBaseUrl.trim()
        val apiKey = cfg.llmApiKey.trim()
        if (baseUrl.equals("mock", ignoreCase = true)) {
            postExtractResult(false, "当前模型地址是 mock（演练模式），请先在「设置」里填真实模型地址，或点「纯本地填入工坊」")
            return
        }
        if (baseUrl.isEmpty() || apiKey.isEmpty()) {
            postExtractResult(false, "请先在「设置」里填好模型地址和 API Key，或先点「纯本地填入工坊」")
            return
        }

        extracting = true
        val systemPrompt = """
            你是人设提炼助手。用户会给你多份真实聊天记录，里面标注为「我」的是目标人物，标注为「对方/她/他」的是聊天对象。
            请只根据「我」的真实发言，反推一份用于人设工坊的 JSON，严格遵守以下规则：
            1. 绝不编造聊天记录里没提过的事实（年龄、城市、职业、宠物、经历）。没有提到就留空数组 [] 或不写该锚点。
            2. 严禁写「开朗、温柔、松弛、自然、接地气、幽默风趣」这类空泛形容词；每条都必须是具体事实、具体态度或「遇到 X 就 Y」的行为守则。
            3. few_shot 里的回答必须保留「我」原本的口语习惯、字数和标点，不要改写成书面语或客服话术，挑 8~14 组覆盖不同情绪和场景的代表性问答（别贪多，太多了 JSON 会写不完被截断）。
            4. 每一条都要短：stories / opinions / humor / rules 各不超过 8 条，每条不超过 40 字。宁可少而准，不要为了填满字段凑字数。
            5. 严格只输出一个合法 JSON 对象，不要附加任何解释或 Markdown 标题，字段结构如下：
            {
              "anchors": [{"k": "称呼", "v": "..."}, {"k": "常驻", "v": "..."}],
              "stories": ["具体生活碎片..."],
              "opinions": ["明确好恶或态度..."],
              "humor": ["怎么开玩笑/调侃的手法..."],
              "never_say": ["明显回避或绝不用的表达..."],
              "rules": ["遇到某类情况时的具体应对方式..."],
              "knowledge": [{"topic": "话题名", "answer": "可说的真实情况"}],
              "few_shot": [{"q": "对方原话", "a": "我方原话"}],
              "tone": {"formal": 20, "emoji": 15, "emotion": 65, "catchphrases": ["口头禅1"]}
            }
        """.trimIndent()

        val userPrompt = buildString {
            if (stats.isNotEmpty()) {
                appendLine(stats)
                appendLine()
            }
            appendLine("以下是聊天记录（只分析「我」这个人）：")
            append(transcript.take(16_000))
        }

        Thread {
            try {
                val client = LlmClient(
                    baseUrl = baseUrl,
                    apiKey = apiKey,
                    model = cfg.llmModel,
                    proxyUrl = cfg.llmProxy,
                    timeoutMs = 60_000,
                )
                val messages = listOf(
                    LlmClient.Message("system", systemPrompt),
                    LlmClient.Message("user", userPrompt),
                )
                // 3200 是一份「8~14 组问答 + 各段若干条」的中文 JSON 大概需要的量。
                // 之前 2200 经常不够 —— 表现就是"模型没有返回合法 JSON"，其实是写不完。
                var maxTokens = 3200
                var res = client.chat(messages = messages, maxTokens = maxTokens, temperature = 0.35)
                // 有些中转/小模型 max_tokens 上限只有 2048，超了直接 400 而不是截断。
                // 这种情况不该让用户去猜设置 —— 降一档再试一次。
                if (res is LlmClient.Result.Err && looksLikeTokenLimit(res.reason)) {
                    maxTokens = 1600
                    res = client.chat(messages = messages, maxTokens = maxTokens, temperature = 0.35)
                }
                when (res) {
                    is LlmClient.Result.Err -> postExtractResult(false, res.reason)
                    is LlmClient.Result.Ok -> {
                        if (!client.isMock) {
                            cfg.recordUsage(res.inputTokens, res.outputTokens)
                        }
                        val jsonStr = extractJsonObject(res.text)
                        if (jsonStr == null) {
                            postExtractResult(false, explainExtractFailure(res, maxTokens))
                        } else {
                            postExtractResult(true, jsonStr)
                        }
                    }
                }
            } catch (e: Throwable) {
                postExtractResult(false, e.message ?: e.javaClass.simpleName)
            } finally {
                extracting = false
            }
        }.start()
    }

    /** 服务端因为 max_tokens 太大而拒了这次请求（而不是因为 Key / 地址）。 */
    private fun looksLikeTokenLimit(reason: String): Boolean {
        val r = reason.lowercase()
        return r.contains("max_tokens") ||
            r.contains("too many tokens") ||
            r.contains("maximum context")
    }

    /**
     * 把「抠不出 JSON」翻译成能动手改的话。
     *
     * 原来只有一句「模型没有返回合法 JSON（片段：前 60 字）」。那句话里的片段
     * **永远是 JSON 的开头**，看一百遍也看不出是"字数用完了"。而三种原因的
     * 修法完全相反，必须分清。
     */
    private fun explainExtractFailure(res: LlmClient.Result.Ok, maxTokens: Int): String {
        val n = res.text.length
        val tail = res.text.takeLast(36).replace('\n', ' ').trim()
        return when {
            res.truncated ->
                "模型写到 $maxTokens tokens 的上限就断了（只写了 $n 字），JSON 没写完。" +
                    "换一段更短的聊天记录再试，或换一个输出更长的模型 —— 这一点不是设置里能调的。"
            n < 120 ->
                "模型只回了 $n 字：「${res.text.replace('\n', ' ')}」。" +
                    "它多半不肯按这个格式答。先点「纯本地填入工坊」拿到规则版，再决定要不要换模型。"
            else ->
                "模型写了 $n 字，但不是合法 JSON（末尾：「$tail」）。" +
                    "先点「纯本地填入工坊」拿基础结果，再手工补几条，通常比反复重试划算。"
        }
    }

    /**
     * 从模型输出里抠出最外层 JSON 对象。**被截断也要能救回来**。
     *
     * 三件事按顺序做：
     * 1. 去掉 Markdown 围栏和前后废话，从第一个 `{` 开始；
     * 2. 直接解析（顺手清掉全角引号）—— 大多数情况到这就成功；
     * 3. 失败就当它被截断：从后往前找**元素边界**（字符串外的 `}` `]` `,`），
     *    截到那里再补全括号。丢掉的是最后半条不完整内容，前面都留着，
     *    而不是整份作废。
     *
     * 为什么值得这么费劲：提炼一次要等十几秒、还要花钱。只因为最后一个
     * 数组没闭合就把整份扔掉，等于白花 —— 而且用户完全不知道发生了什么。
     */
    private fun extractJsonObject(raw: String): String? {
        val s = raw.trim()
        val start = s.indexOf('{')
        if (start < 0) return null
        val body = s.substring(start)
            .replace("```json", "")
            .replace("```JSON", "")
            .replace("```", "")
            // 模型偶尔把键值里的引号写成全角，JSONObject 会直接抛
            .replace('\u201c', '"')
            .replace('\u201d', '"')

        normalizeJson(body)?.let { return it }
        normalizeJson(body.trimEnd().trimEnd(','))?.let { return it }

        // 按 cutPoints 给的顺序试：元素边界优先，同组内从后往前（保留尽可能多的内容）。
        for (cut in cutPoints(body)) {
            val fixed = closeJson(body.substring(0, cut)) ?: continue
            normalizeJson(fixed)?.let { return it }
        }
        return null
    }

    /** 解析成功且至少有一个字段才算数（`{}` 语法合法但没意义）。 */
    private fun normalizeJson(text: String): String? {
        val o = runCatching { JSONObject(text) }.getOrNull() ?: return null
        if (o.length() == 0) return null
        return o.toString()
    }

    /**
     * 可以安全截断的位置，**元素边界优先**。
     *
     * 先给 `}` `]` 之后（那之前的内容是完整的），再给 `,` 之后。两组各自
     * 从后往前 —— 尽量多留内容。
     *
     * 为什么不混在一起按位置排：`{"k":"年龄","v":"2` 这类截断，位置最靠后的
     * 候选是"年龄"后面那个逗号，混排会先命中它，于是救出一条**只有 key
     * 没有值**的锚点。JSON 是合法的，数据是脏的 —— 这种比直接失败更难发现。
     *
     * 只认字符串外部的位置：`"a,b"` 里的逗号不能当截断点，所以要先跟一遍
     * 引号状态，不能直接 `indexOf`。
     */
    private fun cutPoints(s: String): List<Int> {
        val boundary = ArrayList<Int>()
        val comma = ArrayList<Int>()
        var inStr = false
        var esc = false
        for (i in s.indices) {
            val c = s[i]
            if (inStr) {
                when {
                    esc -> esc = false
                    c == '\\' -> esc = true
                    c == '"' -> inStr = false
                }
            } else {
                when (c) {
                    '"' -> inStr = true
                    '}', ']' -> boundary.add(i + 1)
                    ',' -> comma.add(i + 1)
                }
            }
        }
        return boundary.asReversed() + comma.asReversed()
    }

    /**
     * 给一段被截断的 JSON 补齐闭合符。
     *
     * 扫一遍就知道缺什么：`{` `[` 入栈，`}` `]` 出栈，最后把栈里的反向补上。
     * 括号对不上（比如多了一个 `}`）就返回 null，交给下一个候选点 —— 硬补
     * 出来的东西解析会失败，白算。
     */
    private fun closeJson(prefix: String): String? {
        val stack = ArrayDeque<Char>()
        var inStr = false
        var esc = false
        for (c in prefix) {
            if (inStr) {
                when {
                    esc -> esc = false
                    c == '\\' -> esc = true
                    c == '"' -> inStr = false
                }
                continue
            }
            when (c) {
                '"' -> inStr = true
                '{' -> stack.addLast('}')
                '[' -> stack.addLast(']')
                '}', ']' -> {
                    if (stack.isEmpty()) return null
                    if (stack.removeLast() != c) return null
                }
            }
        }
        val sb = StringBuilder(prefix)
        if (inStr) sb.append('"')
        while (stack.isNotEmpty()) {
            val close = stack.removeLast()
            // 补之前先吃掉结尾的逗号：`[1,2,` 要补成 `[1,2]`，
            // 补成 `[1,2,]` 是非法 JSON —— 这一条是最容易漏的。
            while (sb.isNotEmpty() && (sb.last() == ',' || sb.last().isWhitespace())) {
                sb.deleteCharAt(sb.length - 1)
            }
            sb.append(close)
        }
        return sb.toString()
    }

    private fun postExtractResult(ok: Boolean, payload: String) {
        runOnUiThread {
            if (isFinishing || isDestroyed) return@runOnUiThread
            val arg = org.json.JSONObject.quote(payload)
            val okFlag = if (ok) "true" else "false"
            val js = "(function(){try{if(window.onChatExtractResult)window.onChatExtractResult($okFlag,$arg);}catch(e){}})();"
            web.evaluateJavascript(js, null)
        }
    }

    /**
     * 把「当前人设」灌进网页，**只在工坊里还没有内容时**。
     *
     * 为什么不无条件覆盖：用户可能上次在工坊里改到一半就退出了（内容在
     * localStorage 里）。每次打开都拿人设原文盖上去，等于把他改的东西扔掉，
     * 而且没有任何提示 —— 这类静默丢数据最难发现。
     *
     * 判断"有没有内容"读的是网页自己的 STORE_KEY。这个名字两边必须一致，
     * 改了一边就会变成"每次都覆盖"或"永远不预填"，两种都不报错。
     * `tools/verify_studio_app.py` 会比对这两个字符串。
     *
     * 用 [org.json.JSONObject.quote] 转义而不是直接拼：人设里的引号、换行、
     * 中文书名号都可能把拼出来的 JS 弄断，断了就被外层 try 吞掉、静默不预填。
     */
    private fun injectPrefill(force: Boolean = false) {
        if (prefill.isBlank()) return
        val arg = org.json.JSONObject.quote(prefill)
        // force = 用户点了「载入 App 里正在用的那份」，明确要覆盖，不再看有没有草稿
        val skip = if (force) "" else "if(had)return;"
        val js = "(function(){try{" +
            "var had=false;try{had=!!localStorage.getItem(\"persona_studio_v2\");}catch(e){}" +
            skip +
            "var d=JSON.parse(${arg});" +
            "if(window.importPersona){importPersona(d);var bn=document.getElementById(\"banner\");if(bn)bn.style.display=\"none\";}" +
            "}catch(e){/* 预填失败就停在原内容上，不要在打开的第一秒弹窗 */}})();"
        web.evaluateJavascript(js, null)
    }

    private fun startSave() {
        runCatching {
            val mime = if (pendingName.endsWith(".json", true)) {
                "application/json"
            } else {
                "text/plain"
            }
            val i = Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
                addCategory(Intent.CATEGORY_OPENABLE)
                type = mime
                putExtra(Intent.EXTRA_TITLE, pendingName)
            }
            startActivityForResult(i, reqSave)
        }.onFailure { toast("没有可用的文件保存界面：${it.message}") }
    }

    // 老接口：零依赖项目没有 androidx 的 ActivityResult，只能用这个。
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        when (requestCode) {
            reqPick -> {
                // 取消时必须回 null，否则网页的 file input 会一直"卡在等待"；
                // 支持多选（导入多份聊天记录 .txt）时从 clipData 取全部 Uri。
                val uris: Array<Uri>? = if (resultCode == RESULT_OK && data != null) {
                    val clip = data.clipData
                    if (clip != null && clip.itemCount > 0) {
                        (0 until clip.itemCount)
                            .mapNotNull { idx -> clip.getItemAt(idx).uri }
                            .toTypedArray()
                            .takeIf { it.isNotEmpty() }
                    } else {
                        data.data?.let { arrayOf(it) }
                    }
                } else {
                    null
                }
                fileCb?.onReceiveValue(uris)
                fileCb = null
            }
            reqSave -> {
                if (resultCode != RESULT_OK) return
                val uri = data?.data ?: return
                runCatching {
                    contentResolver.openOutputStream(uri)?.use {
                        it.write(pendingBody.toByteArray(Charsets.UTF_8))
                    } ?: error("打不开目标文件")
                }.onSuccess {
                    // 只说「已保存」不够 —— 用户下一步要回人设页导入，
                    // 不说的话九成会以为这里改完就直接生效了。
                    toast("已保存 ${pendingName}。回到上一页点「从文件导入 JSON」才会生效")
                }.onFailure {
                    toast("保存失败：${it.message}")
                }
            }
        }
    }

    /** 返回键先退网页历史；没有历史再退出这一页。 */
    override fun onBackPressed() {
        if (web.canGoBack()) web.goBack() else finish()
    }

    override fun onDestroy() {
        // 不 destroy 会漏整个 WebView（它持有 Activity 的 context 和自己的渲染进程）。
        runCatching {
            web.removeJavascriptInterface("AndroidStudio")
            web.loadUrl("about:blank")
            web.destroy()
        }
        super.onDestroy()
    }

    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_SHORT).show()

    companion object {
        /** 人设页递过来的当前人设 JSON（预设原文）。 */
        const val EXTRA_PERSONA = "persona_json"
    }
}
