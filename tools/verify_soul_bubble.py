#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Soul 用户主页（没有输入框 → 面板打不开）的「私聊打招呼」浮签判据（2026-12-19）。

为什么需要：输入法面板只在输入框获得焦点时出现；Soul 用户主页没有输入框，
        所以之前的「私聊打招呼」面板按钮在主页根本点不到。
做法：无障碍服务盖 TYPE_ACCESSIBILITY_OVERLAY 小浮签（不需要悬浮窗权限），
      只在主页能看到「私聊」按钮、且不在聊天页时出现；人点一次才进私聊并填一句打招呼草稿。
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
fails, oks = [], []


def check(cond, msg):
    if cond:
        oks.append(msg)
        print("  ✓ " + msg)
    else:
        fails.append(msg)
        print("  ✗ " + msg)


def read(p):
    return open(os.path.join(ROOT, p), encoding="utf-8", errors="replace").read()


def block(src, marker, span=6000):
    i = src.find(marker)
    if i < 0:
        return ""
    m = re.search(r"\n    (?:private |internal |public )?(?:fun|val|var) ", src[i + 10:])
    end = i + 10 + m.start() if m else min(len(src), i + span)
    return src[i:min(end, i + span)]


bubble = read("app/src/main/java/com/autoreply/app/platform/ProfileGreetBubble.kt")
pc = read("app/src/main/java/com/autoreply/app/platform/ProfileChat.kt")
ime = read("app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt")
cap = read("app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
manifest = read("app/src/main/AndroidManifest.xml")

print("【1】浮签只在「有 profileChat 配置 + 主页看到『私聊』+ 不在聊天页」时显示")
check("object ProfileGreetBubble" in bubble, "新增 ProfileGreetBubble")
check("ProfileChat.hasEntry(root, profile)" in bubble, "用 ProfileChat.hasEntry 判断主页有私聊按钮")
check("profile.profileChat.isNotEmpty()" in bubble, "只对配了 profileChat 的平台出现")
check("!NodeQuery.hasComposer(root, profile)" in bubble and "!NodeQuery.isChatPage(root, profile)" in bubble,
      "聊天页（有输入框/已认识别为聊天页）不显示")
check("(activePkg.isEmpty() || activePkg == pkg)" in bubble,
      "只有目标 App 真在前台才显示（切走/回桌面不残留）")
check("if (!need) {" in bubble and "hide(service)" in bubble,
      "条件不满足就隐藏")
check("TYPE_ACCESSIBILITY_OVERLAY" in bubble and "FLAG_NOT_FOCUSABLE" in bubble,
      "用无障碍浮层窗口（TYPE_ACCESSIBILITY_OVERLAY + 不抢焦点）")
check("SYSTEM_ALERT_WINDOW" not in bubble and "SYSTEM_ALERT_WINDOW" not in manifest and
      "TYPE_APPLICATION_OVERLAY" not in bubble,
      "不申请 SYSTEM_ALERT_WINDOW、不用 TYPE_APPLICATION_OVERLAY")
check("addView(tv, lp)" in bubble and "removeView(v)" in bubble, "addView/removeView 成对")
check("if (pending != null) return" in bubble and "mainHandler.postDelayed(r, 250L)" in bubble,
      "wake 做 250ms 合并，不每个事件重扫")
check("Gravity.END or Gravity.CENTER_VERTICAL" in bubble, "浮签贴右侧中部，不挡主页底部按钮")
check("私聊打招呼" in bubble, "文案是「私聊打招呼」")

# Python 复算显示判据
def should_show(profile_chat, active_same, has_composer, is_chat, has_entry, busy):
    return bool(profile_chat and active_same and not has_composer and not is_chat and has_entry and not busy)


check(should_show(True, True, False, False, True, False) is True, "复算：Soul 主页 → 显示")
check(should_show(True, True, True, True, True, False) is False, "复算：Soul 聊天页 → 不显示")
check(should_show(False, True, False, False, True, False) is False, "复算：没配 profileChat → 不显示")
check(should_show(True, False, False, False, True, False) is False, "复算：切到别的 App → 不显示")
check(should_show(True, True, False, False, False, False) is False, "复算：主页没有『私聊』按钮 → 不显示")
check(should_show(True, True, False, False, True, True) is False, "复算：正在进私聊（busy）→ 不重复显示")

print("\n【2】ProfileChat.hasEntry 只读树、不点击；浮签本身只点一次 ProfileChat.open")
he = block(pc, "fun hasEntry(")
check("profile.profileChat.isNotEmpty()" in he and "findVisible(root, profile.profileChat) != null" in he,
      "hasEntry = 配了 profileChat 且当前页能看到该按钮")
check("tapNode" not in he and "dispatchGesture" not in he and "while (" not in he,
      "hasEntry 只读树（不点、不循环）")
tap = block(bubble, "private fun onTap(")
check("if (busy) return" in tap and "busy = true" in tap, "人点才触发；busy 防连点")
check("ProfileChat.open(service, profile)" in tap, "调 ProfileChat.open（只点一次 App 的『私聊』）")
check('if (r.startsWith("已进"))' in tap and "hide(service)" in tap and "ime.greetFromBubble()" in tap,
      "确认进了聊天页 → 收起浮签 → 交给输入法填打招呼草稿")
check("toast(service, r.take(36))" in tap, "没进聊天页如实提示并恢复浮签")
for bad in ["tapAt(", "sendEdgeTap", "sendTapOffset", "findSendButton", "dispatchGesture",
            "performGlobalAction", "ReplyRunner", "while (", "demo", "profile.send"]:
    check(bad not in bubble, "浮签不含 %s（不发送/不读消息/不自动循环/不连点）" % bad)
check(bubble.count("ProfileChat.open(") == 1, "整个浮签只有一处 ProfileChat.open")
check("setOnClickListener { onTap(" in bubble, "只有用户点击才走 onTap")
check("Thread {" in tap and "}.start()" in tap, "点击后后台线程点私聊，不卡主线程")

print("\n【3】输入法：greetFromBubble 只填草稿 + 生成并发守卫")
gf = block(ime, "fun greetFromBubble(")
check("generate(clearFirst = true, greetOnly = true, toast = true)" in gf,
      "greetFromBubble 走 greetOnly=true（只填不发）")
gen = block(ime, "private fun generate(")
check("generateBusy" in ime and "if (generateBusy)" in gen, "generate 有并发守卫（连点不并发两轮）")
ib, it = gen.find("if (generateBusy)"), gen.find("generateBusy = true")
ic_, ico = gen.find("clearOwnDraft(it)"), gen.find("runOnce(")
check(0 <= ib < it < ico < ico + 400, "顺序：先判 busy → 置 true → 才清草稿/调 runOnce")
check("generateBusy = false" in gen and gen.find("generateBusy = false") > ico,
      "回调里复位 generateBusy（不会永久卡住）")
check("已填入打招呼草稿（自己点发送）" in gen and "未发送" in gen,
      "浮签结果用 Toast 告知（无发送动作）")
# 其它地方不调 greetFromBubble
hits = []
for dp, _, fs in os.walk(os.path.join(ROOT, "app/src/main/java")):
    for f in fs:
        if f.endswith(".kt"):
            fp = os.path.join(dp, f)
            if f == "AutoReplyImeService.kt" or f == "ProfileGreetBubble.kt":
                continue
            if "greetFromBubble" in open(fp, encoding="utf-8", errors="replace").read():
                hits.append(f)
check(not hits, "只有浮签调 greetFromBubble（不接自动触发/演示/连点）")

print("\n【4】服务接线：事件驱动显隐、断开/销毁一定隐藏")
oe = block(cap, "override fun onAccessibilityEvent(")
check("ProfileGreetBubble.wake(this)" in oe, "无障碍事件里唤醒浮签重算")
check("TYPE_WINDOW_STATE_CHANGED" in oe and "TYPE_WINDOW_CONTENT_CHANGED" in oe,
      "窗口切换/内容变化都重算（切 App 能隐藏）")
check("TYPE_WINDOWS_CHANGED" not in oe,
      "不记 TYPE_WINDOWS_CHANGED（窗口列表变化太密；与窗口轨迹判据一致）")
check(oe.find("ProfileGreetBubble.wake") < oe.find("if (pkg == null) return"),
      "wake 在 pkg==null 提前返回之前（拿不到包名也要能隐藏）")
ub = block(cap, "override fun onUnbind(")
check("ProfileGreetBubble.hide(this)" in ub, "服务断开时隐藏浮签")
od = block(cap, "override fun onDestroy(")
check("ProfileGreetBubble.hide(this)" in od, "服务销毁时隐藏浮签")
hide_blk = block(bubble, "fun hide(")
check("mainHandler.removeCallbacks(it)" in hide_blk and "removeView(v)" in hide_blk and "pending = null" in hide_blk,
      "hide 会撤掉排着的 wake 回调并移除视图")

print("\n" + ("全部通过：Soul 主页浮签私聊打招呼判据" if not fails else "未通过 %d 项" % len(fails)))
sys.exit(1 if fails else 0)
