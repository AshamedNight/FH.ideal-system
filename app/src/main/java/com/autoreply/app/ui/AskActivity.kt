package com.autoreply.app.ui

import android.app.Activity
import android.os.Bundle
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import com.autoreply.app.R
import com.autoreply.app.core.memory.DataQA

/**
 * 「问一句」：问自己的数据。
 *
 * ## 为什么单独一页，而不是塞在首页
 *
 * 首页每多一个东西，第一眼就更难懂一分。这一页是"偶尔用一次"的工具，
 * 放在首页一张全宽卡片上，等于让所有人每天都看到它 —— 但一周可能就用两次。
 * 首页只留一个 40dp 的小方块，点进来才是完整界面。
 *
 * ## 为什么答案都是 SQL 拼出来的
 *
 * 见 [DataQA] 的注释：统计类问题交给模型会编数字。
 * 这一页的价值是"每个数字都能追到一条 SQL"，所以宁可不答，也不猜。
 */
class AskActivity : Activity() {

    private lateinit var input: EditText
    private lateinit var result: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(22), dp(20), dp(36))
            setBackgroundColor(getColor(R.color.paper))
        }

        root.addView(mono("ASK · 问一句"))
        root.addView(View(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(1)
            ).apply { topMargin = dp(8) }
            setBackgroundColor(getColor(R.color.ink))
        })
        root.addView(TextView(this).apply {
            text = "问一句"
            setTextAppearance(R.style.TextDisplay)
            setPadding(0, dp(16), 0, 0)
        })
        root.addView(TextView(this).apply {
            text = "问的是本机攒下来的真实数据（发出/被回/回复率），不经过模型，也不会编数字。"
            setTextAppearance(R.style.TextNote)
            setPadding(0, dp(8), 0, 0)
        })

        // ---- 输入 ----
        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundResource(R.drawable.bg_input)
            setPadding(dp(14), dp(12), dp(14), dp(12))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            ).apply { topMargin = dp(16) }
        }
        input = EditText(this).apply {
            hint = "比如：哪句开场白回复率高"
            textSize = 13f
            setTextColor(getColor(R.color.ink))
            setHintTextColor(getColor(R.color.ink_faint))
            setBackgroundResource(0)
            setPadding(0, 0, 0, dp(6))
            setSingleLine(true)
        }
        card.addView(input)
        card.addView(Button(this, null, 0, R.style.OutlineButton).apply {
            text = "问"
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, dp(36)
            )
            setOnClickListener { ask() }
        })
        root.addView(card)

        // ---- 示例：点一下直接问，省得打 ----
        root.addView(mono("试试这些").apply { setPadding(0, dp(20), 0, dp(6)) })
        DataQA.EXAMPLES.forEach { q ->
            root.addView(TextView(this).apply {
                text = "· $q"
                textSize = 13f
                setTextColor(getColor(R.color.ink_soft))
                setPadding(0, dp(7), 0, dp(7))
                setOnClickListener {
                    input.setText(q)
                    ask()
                }
            })
        }

        // ---- 结果 ----
        root.addView(mono("答案").apply { setPadding(0, dp(22), 0, dp(6)) })
        result = TextView(this).apply {
            text = "还没有提问。"
            textSize = 13f
            // 用 setLineSpacing 而不是 `lineSpacingExtra = …`：后者在 CI 上
            // 报 "Val cannot be reassigned"。项目里其余五处（Memory/Persona/Plugins/
            // Settings）也都是这个方法，保持一致。
            setLineSpacing(dp(4).toFloat(), 1f)
            setTextColor(getColor(R.color.ink))
            setBackgroundResource(R.drawable.bg_panel)
            setPadding(dp(14), dp(12), dp(14), dp(12))
            setTextIsSelectable(true)
        }
        root.addView(result)

        setContentView(ScrollView(this).apply {
            setBackgroundColor(getColor(R.color.paper))
            addView(root)
        })
    }

    /** 问一次。空输入不打扰人，直接忽略。 */
    private fun ask() {
        val q = input.text.toString().trim()
        if (q.isEmpty()) return
        result.text = DataQA.answer(this, q)
    }

    private fun mono(t: String) = TextView(this).apply {
        text = t
        setTextAppearance(R.style.TextMono)
        setTextColor(getColor(R.color.ink_faint))
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()
}
