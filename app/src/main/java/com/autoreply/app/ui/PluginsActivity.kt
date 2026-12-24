package com.autoreply.app.ui

import android.app.Activity
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import com.autoreply.app.R
import com.autoreply.app.core.Feature
import com.autoreply.app.core.FeatureGroup
import com.autoreply.app.core.Features

/**
 * 插件页：把功能做成开关。
 *
 * 这个页面的存在理由不是"功能太多要藏起来"，而是**同一个 App 要服务两种人**：
 * 只想回个话的人，和要把每个参数都调一遍的人。前者的首页不该摆着「连点」「抓取调试」
 * 这些词；后者也不该为了用它们去改代码。
 *
 * 三条设计约束：
 *
 * 1. **关掉不是删除**。关掉只影响"这一处流不流"，已经存下来的东西（开场白、人设、
 *    记忆、聊天记录）一个字都不动。页面上必须把这句话写出来，否则没人敢点。
 * 2. **不留"开着却没反应"的开关**。依赖被关掉时，依赖方跟着灰掉并说明原因 ——
 *    点一个没有效果的开关，比没有开关更让人困惑。
 * 3. **默认值等于现状**。每个 [Feature.onByDefault] 都对齐它上线时的真实默认，
 *    老用户升级后行为不变。想精简是他主动点「基础」那一档，不是我们替他决定。
 */
class PluginsActivity : Activity() {

    private lateinit var scroll: ScrollView
    private lateinit var root: LinearLayout

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(22), dp(20), dp(36))
        }
        scroll = ScrollView(this).apply {
            isFillViewport = true
            setBackgroundColor(getColor(R.color.paper))
            addView(root)
        }
        setContentView(scroll)

        render()
    }

    /**
     * 整页重画。
     *
     * 没有做"只更新那一个开关"的增量刷新：这一页一共十几个控件，
     * 全量重画不到一帧，而增量刷新要维护一堆 view 引用、还容易和状态分叉。
     * 代价是要手动记住滚动位置 —— 不记的话点一下开关页面就跳回顶部，很难用。
     */
    private fun render() {
        val keepY = scroll.scrollY
        root.removeAllViews()

        // ---- 顶栏 ----
        root.addView(mono("PLUGINS · 插件"))
        root.addView(View(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(1)
            ).apply { topMargin = dp(8) }
            setBackgroundColor(getColor(R.color.ink))
        })
        root.addView(TextView(this).apply {
            text = "插件"
            setTextAppearance(R.style.TextDisplay)
            setPadding(0, dp(16), 0, 0)
        })
        root.addView(TextView(this).apply {
            text = "关掉只是不再出现、不再生效，已经存的东西一样都不会删。"
            setTextAppearance(R.style.TextNote)
            setPadding(0, dp(8), 0, 0)
        })
        // 这两页各管一半：这里管"用不用"，设置页管"用什么"。
        // 不把这句话写出来，用户会在两页之间对着同一个词反复确认 ——
        // 「关了开场白库，设置里为什么还显示启用开场白」就是这么来的。
        root.addView(TextView(this).apply {
            text = "这里只决定「用不用」。具体内容（开场白句子、提问概率、早安话术…）仍在「设置」页，" +
                "那边每一段都会写着现在实际走哪条路。"
            setTextAppearance(R.style.TextNote)
            setTextColor(getColor(R.color.ink_faint))
            setLineSpacing(dp(3).toFloat(), 1f)
            setPadding(0, dp(6), 0, 0)
        })

        // ---- 三档方案 ----
        //
        // 放在最上面，因为绝大多数人不需要逐个点：他们要的是"少一点"或"全一点"。
        // 逐项开关留给调完还想再动一格的人。
        root.addView(mono("一键切换").apply { setPadding(0, dp(22), 0, dp(6)) })
        val presetRow = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        val nowOn = Features.countOn(this)
        val total = Feature.values().size
        Features.Preset.values().forEach { p ->
            // 「这一档正好就是现在的配置」→ 高亮。不写"当前"两个字：
            // 三个 chip 里最多一个亮，亮着本身就是说明。
            // 「全开」不碰 already-on 的 actsForYou 项，所以用 presetMatches 判。
            val same = Features.presetMatches(this, p)
            presetRow.addView(chip(
                p.label,
                same,
                if (same) getColor(R.color.chip_on_text) else getColor(R.color.ink_soft),
            ) {
                Features.applyPreset(this, p)
                // 「全开」不打开会替你出手的项（BOSS / 58 整套开关、全自动演示）——
                // 2026-12-17 真机用户点完全开仍跑去 58/BOSS 演示，预检报「缺 message 选择器 /
                // 发送键定位不了」。toast 里把这条直接说出来，别只靠上面那段说明。
                val extra = if (p == Features.Preset.ALL) {
                    "；BOSS 直聘 / 58 同城 整套开关与全自动演示保持原样，要用请在下面单独点开"
                } else ""
                toast("已切到「${p.label}」：${Features.countOn(this)} 项开启$extra")
                render()
            }.apply {
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                ).apply { marginEnd = dp(8) }
            })
        }
        root.addView(presetRow)
        root.addView(TextView(this).apply {
            text = Features.Preset.values().firstOrNull { p ->
                Features.presetMatches(this@PluginsActivity, p)
            }?.note ?: "现在是一份自己调过的配置（不对应任何预设）。"
            setTextAppearance(R.style.TextNote)
            setPadding(0, dp(10), 0, 0)
        })

        root.addView(TextView(this).apply {
            text = "当前开启 $nowOn / $total"
            textSize = 12f
            typeface = android.graphics.Typeface.MONOSPACE
            setTextColor(getColor(R.color.ink))
            setPadding(0, dp(14), 0, 0)
        })

        // ---- 分组 ----
        sectionIndex = 0
        FeatureGroup.values().forEach { g ->
            val items = Feature.values().filter { it.group == g }
            if (items.isEmpty()) return@forEach

            root.addView(section(g.label))
            root.addView(TextView(this).apply {
                text = g.note
                setTextAppearance(R.style.TextNote)
                setTextColor(getColor(R.color.ink_faint))
                setPadding(0, 0, 0, dp(2))
            })
            // BOSS / 58 组是整套：插件页只画一个总开关，点开就全部启动（不再挨个点）。
            // **必须放在 forEach 外面**：原来写在 forEach 里面，BOSS 组有 5 个子项
            // 就画 5 张一模一样的卡（2026-12-23 审阅 0-3；58 组只有 1 项才侥幸没露馅）。
            when (g) {
                FeatureGroup.BOSS, FeatureGroup.WUBA -> root.addView(groupCard(g, items))
                else -> items.forEach { root.addView(featureCard(it)) }
            }
        }

        // ---- 核心（不可关）----
        //
        // 列出来是因为"为什么这几个不能关"本身是个说明：它们不是功能，
        // 是这个工具成立的前提。不写出来，用户会一直找它们的开关。
        root.addView(section("没有开关的部分"))
        root.addView(TextView(this).apply {
            text = "读屏、把话填进输入框、打开目标应用 —— 这三样没有开关。" +
                "关掉任何一个，这个 App 就不做它该做的事了。\n\n" +
                "「发送由你按」是默认行为，不是开关：所有回复都只是草稿。" +
                "只有上面「全自动演示」这一项会替你点发送 —— 它默认关、" +
                "开的时候要确认一次，而且有条数和时长上限。"
            setTextAppearance(R.style.TextNote)
            setPadding(0, dp(2), 0, 0)
        })

        // ---- 恢复 ----
        root.addView(TextView(this).apply {
            text = "恢复默认"
            textSize = 12f
            setTextColor(getColor(R.color.ink_soft))
            setBackgroundResource(R.drawable.bg_input)
            setPadding(dp(12), dp(10), dp(12), dp(10))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ).apply { topMargin = dp(24) }
            setOnClickListener {
                Features.reset(this@PluginsActivity)
                toast("已回到每项出厂默认（${Features.countOn(this@PluginsActivity)} 项开启）")
                render()
            }
        })

        scroll.post { scroll.scrollTo(0, keepY) }
    }

    /**
     * 一整组共用一个开关（目前只有 BOSS 直聘）。
     *
     * 组内各项仍保留独立枚举/id（运行时的闸门一项都少不得），但界面上不再让人
     * 逐个点：点一下整组开，再点一下整组关。部分开着时也按"没全开"处理，
     * 点一下补齐成整套开。
     */
    private fun groupCard(g: FeatureGroup, items: List<Feature>): View {
        val onCount = items.count { Features.isOn(this, it) }
        val allOn = onCount == items.size
        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(12), 0, dp(12))
            isClickable = true
            setOnClickListener {
                val target = !allOn
                Features.setGroup(this@PluginsActivity, g, target)
                toast(
                    if (target) "已开启「${g.label}」整套：${items.size} 项全部启动"
                    else "已关闭「${g.label}」整套：${items.size} 项全部关闭"
                )
                render()
            }
        }

        val head = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        head.addView(TextView(this).apply {
            text = "${g.label}（整套开关）"
            textSize = 15f
            setTextColor(getColor(if (allOn) R.color.ink else R.color.ink_faint))
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        })
        head.addView(chip(
            when {
                allOn -> "已开"
                onCount > 0 -> "部分开"
                else -> "关掉"
            },
            allOn,
            when {
                allOn -> getColor(R.color.chip_on_text)
                onCount > 0 -> getColor(R.color.warn)
                else -> getColor(R.color.ink_soft)
            },
        ) { /* 整行已经处理点击，这里只是视觉 */ }.apply {
            setOnClickListener(null)
            isClickable = false
        })
        card.addView(head)

        card.addView(TextView(this).apply {
            text = "点一下整套一起启动：${items.joinToString("、") { it.title }}（共 ${items.size} 项）。"
            textSize = 12f
            setTextColor(getColor(R.color.ink_soft))
            setLineSpacing(dp(3).toFloat(), 1f)
            setPadding(0, dp(6), 0, 0)
        })
        if (!allOn) {
            card.addView(TextView(this).apply {
                text = if (onCount > 0) {
                    "现在只开着 $onCount/${items.size} 项；再点一下会把剩下的也全部打开。"
                } else {
                    "关掉后：" + g.note
                }
                textSize = 11f
                setTextColor(
                    if (onCount > 0) getColor(R.color.warn) else getColor(R.color.ink_faint)
                )
                setLineSpacing(dp(3).toFloat(), 1f)
                setPadding(0, dp(4), 0, 0)
            })
        }
        card.addView(View(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(1)
            ).apply { topMargin = dp(12) }
            setBackgroundColor(getColor(R.color.rule))
        })
        return card
    }

    /**
     * 一项插件。
     *
     * 三行结构：标题 + 开关 / 它做什么 / 关掉之后会怎样。
     * 第三行是这个页面能不能用起来的关键 —— 只说"它是什么"的话，
     * 用户不知道自己关掉之后会失去什么，只能全部开着不敢动。
     */
    private fun featureCard(f: Feature): View {
        val on = Features.isOn(this, f)
        val usable = Features.available(this, f)

        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(12), 0, dp(12))
            // 整行可点：开关按钮本身只有两三个字宽，指头没那么准
            isClickable = true
            setOnClickListener {
                if (!usable) {
                    val need = f.needs
                    if (need != null) toast("「${need.title}」关着，这一项用不上")
                    return@setOnClickListener
                }
                Features.set(this@PluginsActivity, f, !on)
                render()
            }
        }

        val head = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        head.addView(TextView(this).apply {
            text = f.title
            textSize = 15f
            setTextColor(getColor(if (on && usable) R.color.ink else R.color.ink_faint))
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        })
        head.addView(chip(
            when {
                !usable -> "依赖"
                on -> "已开"
                else -> "关掉"
            },
            usable && on,
            when {
                !usable -> getColor(R.color.ink_faint)
                on -> getColor(R.color.chip_on_text)
                else -> getColor(R.color.ink_soft)
            },
        ) { /* 整行已经处理点击，这里只是视觉 */ }.apply {
            // 必须把点击监听置空：TextView 默认 clickable，会**吃掉**点击事件，
            // 整行的监听就收不到了 —— 用户点「已开」两个字没反应，
            // 还以为开关坏了。它只是状态显示，不参与交互。
            setOnClickListener(null)
            isClickable = false
        })
        card.addView(head)

        card.addView(TextView(this).apply {
            text = f.desc
            textSize = 12f
            setTextColor(getColor(R.color.ink_soft))
            setLineSpacing(dp(3).toFloat(), 1f)
            setPadding(0, dp(6), 0, 0)
        })

        // 关着的时候才显示"关掉后会怎样"：开着的时候这句话是噪声，
        // 而关掉的一刻正是要判断"我要不要开回来"的时刻。
        if (!on) {
            card.addView(TextView(this).apply {
                text = "关掉后：" + f.offNote
                textSize = 11f
                setTextColor(getColor(R.color.ink_faint))
                setLineSpacing(dp(3).toFloat(), 1f)
                setPadding(0, dp(4), 0, 0)
            })
        }
        if (!usable) {
            card.addView(TextView(this).apply {
                text = "要开「${f.needs?.title}」才能用这一项。"
                textSize = 11f
                setTextColor(getColor(R.color.warn))
                setPadding(0, dp(4), 0, 0)
            })
        }

        card.addView(View(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(1)
            ).apply { topMargin = dp(12) }
            setBackgroundColor(getColor(R.color.rule))
        })
        return card
    }

    // ---------------- 小工具 ----------------

    private var sectionIndex = 0

    private fun section(title: String): ViewGroup {
        sectionIndex++
        return LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(28), 0, dp(8))
            addView(mono("%02d".format(sectionIndex)).apply { setTextColor(getColor(R.color.ink)) })
            addView(View(this@PluginsActivity).apply {
                layoutParams = LinearLayout.LayoutParams(0, dp(1), 1f).apply {
                    marginStart = dp(10)
                    marginEnd = dp(10)
                }
                setBackgroundColor(getColor(R.color.rule))
            })
            addView(mono(title))
        }
    }

    private fun mono(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 11f
        typeface = android.graphics.Typeface.MONOSPACE
        letterSpacing = 0.12f
        setTextColor(getColor(R.color.ink_faint))
        includeFontPadding = false
    }

    private fun chip(
        text: String,
        on: Boolean,
        color: Int,
        onClick: () -> Unit,
    ): TextView = TextView(this).apply {
        this.text = text
        textSize = 12f
        setTextColor(color)
        setBackgroundResource(if (on) R.drawable.bg_chip_on else R.drawable.bg_chip_off)
        setPadding(dp(12), dp(7), dp(12), dp(7))
        setOnClickListener { onClick() }
    }

    private fun toast(msg: String) {
        Toast.makeText(this, msg, Toast.LENGTH_SHORT).show()
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()
}
