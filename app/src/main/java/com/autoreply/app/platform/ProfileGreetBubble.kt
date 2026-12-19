package com.autoreply.app.platform

import android.content.Context
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.WindowManager
import android.widget.TextView
import android.widget.Toast
import com.autoreply.app.capture.CaptureService
import com.autoreply.app.ime.AutoReplyImeService

/**
 * 用户主页没有输入框 → 输入法面板不会弹出来，「私聊打招呼」在主页点不到。
 *
 * 所以由无障碍服务在主页盖一个小浮签（`TYPE_ACCESSIBILITY_OVERLAY`，不需要悬浮窗权限）：
 *   - 只在配了 `profileChat` 的平台、且当前页能看到「私聊」按钮、且不是聊天页时出现；
 *   - 只由人点一下：点一次 App 自己的「私聊」→ 等进聊天页 → 生成一句打招呼草稿（不发送）；
 *   - 不自动挑人、不轮转、不连点、不发送。
 */
object ProfileGreetBubble {

    private val mainHandler = Handler(Looper.getMainLooper())
    private var view: TextView? = null
    private var wm: WindowManager? = null
    private var pending: Runnable? = null
    private var shownPkg: String = ""
    @Volatile
    private var busy: Boolean = false

    /** 事件来了就排一次（250ms 合并），不每个事件都去扫树。 */
    fun wake(service: CaptureService) {
        if (Looper.myLooper() != Looper.getMainLooper()) {
            mainHandler.post { wake(service) }
            return
        }
        if (pending != null) return
        val r = Runnable {
            pending = null
            sync(service)
        }
        pending = r
        mainHandler.postDelayed(r, 250L)
    }

    /** 按当前前台页面决定浮签显示/隐藏。调用在主线程。 */
    fun sync(service: CaptureService) {
        if (Looper.myLooper() != Looper.getMainLooper()) {
            mainHandler.post { sync(service) }
            return
        }
        val root = service.targetRoot()
        if (root == null) {
            hide(service)
            return
        }
        val pkg = root.packageName?.toString().orEmpty()
        val activePkg = service.rootInActiveWindow?.packageName?.toString().orEmpty()
        val profile = if (pkg.isEmpty()) null else Profiles.forPackage(pkg)
        val need = profile != null && profile.profileChat.isNotEmpty() &&
            (activePkg.isEmpty() || activePkg == pkg) &&
            !NodeQuery.hasComposer(root, profile) &&
            !NodeQuery.isChatPage(root, profile) &&
            ProfileChat.hasEntry(root, profile)
        if (!need) {
            hide(service)
            return
        }
        if (busy) return
        if (view == null) show(service, profile!!, pkg, activePkg.ifEmpty { pkg })
        shownPkg = pkg
    }

    /** 撤掉浮签（切走 / 进聊天页 / 服务断开）。可以在任意线程调。 */
    fun hide(service: CaptureService) {
        if (Looper.myLooper() != Looper.getMainLooper()) {
            mainHandler.post { hide(service) }
            return
        }
        pending?.let { mainHandler.removeCallbacks(it) }
        pending = null
        val v = view ?: return
        runCatching { wm?.removeView(v) }
        view = null
        wm = null
        shownPkg = ""
    }

    private fun show(service: CaptureService, profile: PlatformProfile, pkg: String, ownerPkg: String) {
        val win = service.getSystemService(Context.WINDOW_SERVICE) as? WindowManager ?: return
        val tv = TextView(service).apply {
            text = "私聊打招呼"
            textSize = 13f
            setTextColor(Color.WHITE)
            setPadding(dp(service, 14), dp(service, 9), dp(service, 14), dp(service, 9))
            background = GradientDrawable().apply {
                shape = GradientDrawable.RECTANGLE
                cornerRadius = dp(service, 22).toFloat()
                setColor(0xE61D9E75.toInt())
            }
            elevation = dp(service, 4).toFloat()
            setOnClickListener { onTap(service, profile, pkg, ownerPkg) }
        }
        val lp = WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL or
                WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.END or Gravity.CENTER_VERTICAL
            x = dp(service, 12)
        }
        runCatching { win.addView(tv, lp) }.onSuccess {
            view = tv
            wm = win
            shownPkg = pkg
        }
    }

    private fun onTap(service: CaptureService, profile: PlatformProfile, pkg: String, ownerPkg: String) {
        if (busy) return
        busy = true
        val tv = view
        tv?.text = "进私聊…"
        tv?.isEnabled = false
        Thread {
            val r = try {
                ProfileChat.open(service, profile)
            } catch (e: Throwable) {
                "进私聊出错：${e.message?.take(24) ?: e.javaClass.simpleName}"
            }
            mainHandler.post {
                busy = false
                if (r.startsWith("已进")) {
                    hide(service)
                    val ime = AutoReplyImeService.instance
                    if (ime == null) {
                        toast(service, "已进私聊，但输入法服务没运行 —— 点一下输入框，面板出来后点「打招呼」")
                    } else {
                        toast(service, "已进私聊，正在填打招呼草稿（未发送）")
                        ime.greetFromBubble()
                    }
                } else {
                    tv?.text = "私聊打招呼"
                    tv?.isEnabled = true
                    toast(service, r.take(36))
                }
            }
        }.start()
    }

    private fun toast(service: CaptureService, msg: String) {
        runCatching { Toast.makeText(service, msg.take(60), Toast.LENGTH_SHORT).show() }
    }

    private fun dp(c: Context, v: Int): Int = (v * c.resources.displayMetrics.density).toInt()
}
