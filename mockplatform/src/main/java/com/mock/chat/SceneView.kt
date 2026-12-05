package com.mock.chat

import android.app.Activity
import android.content.Context
import android.graphics.Color
import android.view.View
import android.view.ViewGroup
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.TextView
import org.json.JSONArray
import org.json.JSONObject

/**
 * 按 `assets/scenes/` 下的 JSON 重建一屏界面。
 *
 * 这些 JSON 由 `tools/mock_from_dump.py` 从真平台 dump 生成，所以**层级、id 名、文案、
 * 坐标都是真的**（除了字体/颜色/圆角这些 dump 里没有的东西）。目的只有一个：
 * 让 `profiles.json` 里的选择器在一个「长得和真平台一样」的节点树上被真 Kotlin 代码命中，
 * 而不是只在 Python 的离线报告里命中。
 *
 * 三个刻意的取舍：
 *
 * 1. **绝对定位**（FrameLayout + leftMargin/topMargin）而不是流式布局。
 *    真平台的布局约束我们不知道，但每个节点在屏幕上的矩形是 dump 里的确数 ——
 *    按矩形摆回去，节点树和视觉都最接近原图。副作用是文字换行可能不同，不影响读屏。
 *
 * 2. **EditText 的 text 一律按 hint 处理**。空输入框在 dump 里显示的就是占位提示
 *    （「说点什么…」），把它 setText 会让主 App 以为框里已有草稿，于是"不覆盖"守卫
 *    会挡住一切填入 —— 这正是之前修过的那个 bug，重建时不能再造一次。
 *    已知代价：真的残留了草稿的场景还原不出来，那种场景要在控制台里手动造。
 *
 * 3. **id 名先当资源查，查不到就不设**。真平台的 id 名靠生成器写进 `ids_gen.xml`，
 *    假平台才有同名资源；没有这个文件时节点仍然能画出来，只是选择器命中不了 ——
 *    这种"画得出来但读不到"的失败会以命中率下降的形式暴露，而不是崩掉。
 */
object SceneView {

    private const val MAX_DEPTH = 48

    /** @return 一行给人看的报告（放进 Toast 和 logcat）。 */
    fun render(act: Activity, holder: FrameLayout, asset: String): String {
        val raw = try {
            act.assets.open("scenes/$asset.json").bufferedReader().use { it.readText() }
        } catch (e: Exception) {
            return "没有场景 $asset.json（先跑 tools/mock_from_dump.py --write）"
        }
        val root = JSONObject(raw)
        val nodes: JSONArray = root.getJSONArray("nodes")
        holder.removeAllViews()
        if (nodes.length() == 0) return "场景 $asset 是空的"

        // 坐标是屏幕绝对坐标，容器可能从屏幕中间开始 —— 以根节点左上角为原点平移。
        val rb = nodes.getJSONObject(0).getJSONArray("box")
        val ox = rb.getInt(0)
        val oy = rb.getInt(1)

        val stack = arrayOfNulls<Pair<ViewGroup, IntArray>>(MAX_DEPTH)
        var built = 0
        for (i in 0 until nodes.length()) {
            val o = nodes.getJSONObject(i)
            val d = o.optInt("d", 0)
            if (d >= MAX_DEPTH) continue
            val box = o.getJSONArray("box")
            val w = (box.getInt(2) - box.getInt(0)).coerceAtLeast(1)
            val h = (box.getInt(3) - box.getInt(1)).coerceAtLeast(1)
            val v = makeView(act, o)

            // 父节点靠深度栈找：dump 是前序遍历，深度 i 的节点落在深度 i-1 的最近祖先里。
            // 但 depth 可能跳号（中间那层被过滤掉了），所以往上一层层退到第一个建出来的祖先。
            var pd = d - 1
            var par: Pair<ViewGroup, IntArray>? = null
            while (pd >= 0) {
                val c = stack[pd]
                if (c != null) {
                    par = c
                    break
                }
                pd--
            }
            val parent = par?.first ?: holder

            // margin 是**相对父**的。这里如果用「减根原点」的绝对坐标，父自身的偏移会
            // 再叠加一遍 —— 每深一层就漂一段，最后整屏散开（第一版就是这么错的）。
            val lp = FrameLayout.LayoutParams(w, h)
            lp.leftMargin = box.getInt(0) - (par?.second?.get(0) ?: ox)
            lp.topMargin = box.getInt(1) - (par?.second?.get(1) ?: oy)
            parent.addView(v, lp)
            built++
            if (v is ViewGroup) {
                // 真平台的气泡会溢出容器（引用框撑高），子 View 不该被父裁掉。
                v.clipChildren = false
                v.clipToPadding = false
                stack[d] = Pair(v, intArrayOf(box.getInt(0), box.getInt(1)))
                for (k in d + 1 until MAX_DEPTH) stack[k] = null
            }
        }
        val msg = "场景 ${root.optString("label", asset)}：${nodes.length()} 个节点，重建 $built"
        android.util.Log.i("MockScene", msg)
        return msg
    }

    private fun makeView(ctx: Context, o: JSONObject): View {
        val cls = o.optString("cls", "View")
        val text = o.optString("text", "")
        val v: View = when {
            o.optBoolean("edit") || cls.contains("EditText") -> EditText(ctx)
            cls.contains("TextView") || cls.contains("Button") -> TextView(ctx)
            else -> FrameLayout(ctx)
        }
        val idName = o.optString("id", "")
        if (idName.isNotEmpty()) {
            // 按名字取**本包**的资源 id。真平台的 id 名由生成器写进 ids_gen.xml；
            // 拿不到就保持 0 —— 节点照样画得出，只是选择器命中不了。
            val rid = ctx.resources.getIdentifier(idName, "id", ctx.packageName)
            if (rid != 0) v.id = rid
        }
        if (v is EditText) {
            v.setHint(text)
            v.setTextSize(15f)
            v.setBackgroundColor(Color.WHITE)
            v.setPadding(dp(ctx, 12), dp(ctx, 6), dp(ctx, 12), dp(ctx, 6))
        } else if (v is TextView) {
            if (text.isNotEmpty()) v.text = text
            v.textSize = 16f
            v.setTextColor(Color.parseColor("#222222"))
        }
        val desc = o.optString("desc", "")
        if (desc.isNotEmpty()) v.contentDescription = desc
        v.isClickable = o.optBoolean("click")
        return v
    }

    private fun dp(ctx: Context, v: Int): Int =
        (v * ctx.resources.displayMetrics.density).toInt()
}
