#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Soul 用户主页「私聊」→ 进聊天页 → 填打招呼草稿 的判据（2026-12-19）。

依据：
  - 用户 2026-12-19 重新抓的广场页（Transfer Dock 14:14）：推荐流在无障碍树里
    **没有任何可见节点**（`#pager_square` 下 `#list_common` 空，只有顶部 tab 与底部导航），
    所以不能从广场自动挑帖子/头像，不盲点坐标；
  - 用户主页（截图）：对方主页底部有「关注」「私聊」，用户明确「只需要点击那个私聊即可」；
  - 进私聊后是空会话（0 条消息），由面板「打招呼」（greetOnly）填一句草稿，不发送。
"""

import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

fails = []
oks = []


def check(cond, msg):
    if cond:
        oks.append(msg)
        print("  ✓ " + msg)
    else:
        fails.append(msg)
        print("  ✗ " + msg)


def read(p):
    return open(os.path.join(ROOT, p), encoding="utf-8", errors="replace").read()


def fn_body(src, name, span=4000):
    i = src.find("private fun " + name + "(")
    if i < 0:
        i = src.find("fun " + name + "(")
    if i < 0:
        return ""
    m = re.search(r"\n    (?:private |internal |public )?(?:fun|val|var) ", src[i + 10:])
    end = i + 10 + m.start() if m else min(len(src), i + span)
    return src[i:min(end, i + span)]


profiles = json.loads(read("app/src/main/assets/profiles.json"))
soul = profiles["cn.soulapp.android"]
selector = read("app/src/main/java/com/autoreply/app/platform/Selector.kt")
pc = read("app/src/main/java/com/autoreply/app/platform/ProfileChat.kt")
ime = read("app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt")

print("【1】配置：Soul profileChat = 私聊（text / contentDesc），别的平台不配")
pcs = soul.get("profileChat") or []
check(any(s.get("by") == "text" and s.get("value") == "私聊" for s in pcs),
      "Soul profileChat 有 text「私聊」")
check(any(s.get("by") == "contentDesc" and s.get("value") == "私聊" for s in pcs),
      "Soul profileChat 有 contentDesc「私聊」（按钮只有描述时也认）")
others = [k for k, v in profiles.items()
          if k != "cn.soulapp.android" and isinstance(v, dict) and (v.get("profileChat") or [])]
check(not others, "只有 Soul 配了 profileChat（不误伤别的平台）")
check("val profileChat: List<Selector> = emptyList()" in selector, "PlatformProfile 声明 profileChat")
check('profileChat = o.selectors("profileChat")' in selector, "Selector.kt 解析 profileChat")

print("\n【2】广场页 dump：推荐流没有任何可见节点 → 不盲点、不自动挑人")
# dump 不入库（.gitignore 的 /dumps/）：CI 干净检出里没有这份样本 → 跳过并说清楚，
# 不要报红。样本在、却读不出「广场没有可读节点」→ 这才是回归，必须红。
if not os.path.exists(os.path.join(ROOT, "dumps/soul首页-广场.txt")):
    print("  skip dumps/soul首页-广场.txt 不在本机（dump 不入库，CI 上属正常）")
else:
    sq = read("dumps/soul首页-广场.txt") if os.path.exists(os.path.join(ROOT, "dumps/soul首页-广场.txt")) else ""
    check(sq != "", "soul首页-广场.txt 可读")


    def parse_dump(text):
        """按缩进还原父子；返回 [(depth, cls, vid, text, hidden, click)]。"""
        out = []
        stack = []
        for line in text.splitlines():
            s = line.rstrip()
            if not s.strip() or s.lstrip().startswith("#"):
                continue
            indent = len(s) - len(s.lstrip(" "))
            m = re.match(r"^([A-Za-z.]+)(?: #([A-Za-z0-9_]+))?(?: \"([^\"]*)\")?(.*)$", s.strip())
            if not m:
                continue
            cls, vid, txt, rest = m.group(1), m.group(2) or "", m.group(3) or "", m.group(4) or ""
            hidden = " hidden" in s
            click = " click" in rest
            while stack and stack[-1] >= indent:
                stack.pop()
            out.append((len(stack), cls, vid, txt, hidden, click, s.strip()))
            stack.append(indent)
        return out


    nodes = parse_dump(sq)
    # 找 #pager_square 子树里可见节点带文字的：只应有 tab（关注/推荐/同城）与底部导航文字
    vis_texts = [n[3] for n in nodes if not n[4] and n[3] and not n[6].startswith("#")]
    allowed = {"关注", "推荐", "同城", "星球", "广场", "聊天", "自己", "1"}
    unexpected = [t for t in vis_texts if t not in allowed and not t.isdigit()]
    check(not unexpected, "广场页可见文字只有 tab/底部导航，没有帖子/昵称/头像文字（实际：%s）" % vis_texts[:8])
    # #list_common 的可见部分下面没有任何可见条目
    in_list = False
    list_base = None
    visible_rows = 0
    for depth, cls, vid, txt, hidden, click, raw in nodes:
        if vid == "list_common" and not hidden:
            in_list = True
            list_base = depth
            continue
        if in_list:
            if depth <= list_base:
                in_list = False
            elif not hidden and click:
                visible_rows += 1
    check(visible_rows == 0, "广场推荐列表（可见 #list_common）下没有可点条目 → 不能自动挑人/不盲点")


print("\n【3】ProfileChat：只点一次「私聊」，等聊天页出现，不含发送/读消息/自动循环")
check("object ProfileChat" in pc, "新增 ProfileChat")
check("if (profile.profileChat.isEmpty()) return" in pc, "没配 profileChat 直接拒绝")
check("TextWriter.tapNode(service, btn)" in pc, "只点一次「私聊」（走 tapNode）")
check(pc.count("tapNode(") == 1, "整个 ProfileChat 只有一处点击（不会连点）")
check("WAIT_MS" in pc and "isChatPage(after, profile)" in pc and "while (SystemClock.uptimeMillis() < end)" in pc,
      "点完轮询等聊天页出现（有超时，不无限等）")
check('return "已进聊天页"' in pc and 'return "找不到「私聊」按钮' in pc
      and 'return "已点「私聊」，但没进聊天页' in pc,
      "成功/找不到按钮/没进页面三种结果都如实返回")
for bad in ["sendEdgeTap", "sendTapOffset", "findSendButton", "profile.send", "readMessages",
            "dispatchGesture", "performGlobalAction", "GLOBAL_ACTION_BACK", "ReplyRunner",
            "while (true)", "tapAt("]:
    check(bad not in pc, "ProfileChat 不含 %s（只点私聊、不发送/不读消息/不盲点坐标）" % bad)

print("\n【4】面板：仅 Soul 出现「私聊打招呼」，人点一次 → 进聊天 → 只填打招呼草稿")
check('profileChat.isNotEmpty()' in ime and 'panelCard("私聊打招呼") { profileChatGreet() }' in ime,
      "面板按 profileChat 出现「私聊打招呼」按钮")
check(ime.count("profileChatGreet(") == 2, "profileChatGreet 只出现在定义 + 按钮（没接进自动触发/演示/连点）")
pg = fn_body(ime, "profileChatGreet", 3000)
check("com.autoreply.app.platform.ProfileChat.open(svc, profile)" in pg, "按钮调用 ProfileChat.open")
check("Thread {" in pg and "mainHandler.post {" in pg, "后台线程点私聊、回主线程更新面板")
check('if (r.startsWith("已进"))' in pg and "generate(clearFirst = true, greetOnly = true)" in pg,
      "只有确认进了聊天页才调 greetOnly（打招呼草稿）")
check("setStatus(r.take(28))" in pg, "没进聊天页时把原因写回状态行")
# 其它 app 代码不能引用 profileChatGreet
hits = []
for dirpath, _, files in os.walk(os.path.join(ROOT, "app/src/main/java")):
    for f in files:
        if f.endswith(".kt"):
            fp = os.path.join(dirpath, f)
            if os.path.abspath(fp) == os.path.abspath(os.path.join(ROOT, "app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt")):
                continue
            if "profileChatGreet" in open(fp, encoding="utf-8", errors="replace").read():
                hits.append(f)
check(not hits, "其它代码不引用 profileChatGreet（不接自动触发/演示/连点）")

print("\n" + ("全部通过：Soul 主页私聊打招呼判据" if not fails else "未通过 %d 项" % len(fails)))
sys.exit(1 if fails else 0)
