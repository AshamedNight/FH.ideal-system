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
                    val i = Intent(Intent.ACTION_GET_CONTENT).apply {
                        addCategory(Intent.CATEGORY_OPENABLE)
                        type = "*/*"
                    }
                    startActivityForResult(Intent.createChooser(i, "选择人设 JSON"), reqPick)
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
            pendingName = (name ?: "").substringAfterLast('/').substringAfterLast('\\')
                .ifBlank { "persona.json" }
            pendingBody = body.orEmpty()
            // 这个方法跑在 WebView 的 JS 线程上，起 Activity 要回主线程。
            runOnUiThread { startSave() }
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
            "if(window.importPersona)importPersona(d);" +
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
                val uri = data?.data
                // 取消时必须回 null，否则网页的 file input 会一直"卡在等待"
                fileCb?.onReceiveValue(if (resultCode == RESULT_OK && uri != null) arrayOf(uri) else null)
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
