#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
两件事的接线检查：**回复别把平台的运营话当聊天** + **同一个会话别连发好几条**。

## 真机事实（2026-12-12，OPPO R15 / ColorOS 7.1 / 1080x2280）

用户截图里我方气泡是：

    在呢，缘分小助手是给你派对象的那种吗

同一个会话的上下文：`来自缘分小助手`（对方气泡）→ 系统提示「0.19金币礼物已被退回」
→ 卡片「消息发出还没回复？试试热聊话题吧～」→ 我方那句 → 「收到搭讪礼物 小皮鞭x1」。

也就是说：**模型在跟平台的运营话聊天**。它没在回一个真人。

同一台设备还有第二个症状：「这种的回复有时候会一次性重复很多条发在同一个会话」。

## 两条根因，各自都能编译过、CI 全绿

1. **平台的名字原样进了上下文。**
   `NodeQuery.assistantGreetingOf` 把「来自缘分小助手」当一条对方消息读出来
   （这个决定是对的：整条丢掉 = 新会话永远读空）。但 `ReplyEngine` 又把它
   **原样**摆进「# 最近的对话」（`对方：来自缘分小助手`）和「# 更早聊过」。
   只加一句提示词「别评论这句话本身」压不住 —— 模型要先读懂对方说了什么，
   读到的就是这几个字。现在这类 turn 在模型可见的每个位置都渲染成
   `（对方打了个招呼）`，平台的名字一次都不进上下文。

2. **「这个会话已经回过一条」的账清早了。**
   `batchStep` 点完「下一个未读」就把 `demoServedPeer` 清空，而"到底换没换会话"
   是 800 毫秒之后才验的。平台吞掉那一下（点了没反应）时，重试路径回到同一个会话，
   账已经是空的 → 再生成一句 → 再发一条。**同一句意思重复好几遍**就是这么来的。

## 为什么还要一道生成后的闸

上下文清干净了，模型仍会自己联想出「金币」「热聊话题」这类词（人设/历史里都有）。
提示词不是判据 —— 生成后必须真的看一眼文本，命中就重写一次、再命中就不发。
"""
import os
import re

# 反向验证（tools/_rev_platform_noise.py）要在临时镜像树里跑同一份判据。
ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")
RE = os.path.join(J, "core", "llm", "ReplyEngine.kt")
CS = os.path.join(J, "capture", "CaptureService.kt")

fail = 0


def bad(msg):
    global fail
    fail += 1
    print("  FAIL " + msg)


def ok(msg):
    print("  ok   " + msg)


def read(p):
    if not os.path.exists(p):
        bad("文件不存在：" + os.path.relpath(p, ROOT))
        return ""
    with open(p, encoding="utf-8") as f:
        return f.read()


def strip_comments(s):
    """去掉注释 —— 注释里写着函数名也算命中，判据就会永远绿。"""
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    out = []
    for line in s.splitlines():
        i = line.find("//")
        if i > 0 and line[i - 1] == ":":
            i = -1
        out.append(line if i < 0 else line[:i])
    return "\n".join(out)


def body_of(src, header, max_len=6000):
    i = src.find(header)
    if i < 0:
        return ""
    j = src.find("{", i)
    if j < 0:
        return ""
    depth = 0
    k = j
    while k < len(src) and k - j < max_len:
        if src[k] == "{":
            depth += 1
        elif src[k] == "}":
            depth -= 1
            if depth == 0:
                return src[i:k + 1]
        k += 1
    return src[i:j + max_len]


re_src = strip_comments(read(RE))
cs_src = strip_comments(read(CS))

# ---- 1. 平台的名字不进模型上下文 ----
print("== 1. 代发招呼在模型眼里只是一句招呼，不是「缘分小助手」这几个字 ==")
m = re.search(r'val ASSISTANT_TURN_TEXT\s*=\s*"([^"]*)"', re_src)
if not m:
    bad("ReplyEngine 里没有 ASSISTANT_TURN_TEXT —— 平台代发招呼仍会原样进上下文")
else:
    val = m.group(1)
    if any(w in val for w in ("小助手", "缘分", "天使", "丘比特")):
        bad("替身文本里还带着平台的名字：%r —— 那等于没换" % val)
    else:
        ok("替身文本不含平台名字：%r" % val)

ctx = body_of(re_src, "private fun ctxText(")
if not ctx:
    bad("没有 ctxText —— 渲染入口不唯一，三处迟早各写一份")
else:
    if "t.fromAssistant" in ctx:
        ok("ctxText 按 Turn.fromAssistant 判（与文本无关，换平台不用改）")
    else:
        bad("ctxText 没看 fromAssistant —— 改成按文本判会把真人的话也换掉")

# buildHistory：历史里那半边
hb = body_of(re_src, "internal fun buildHistory(")
if "ctxText(t)" not in hb:
    bad("buildHistory 没用 ctxText —— user 角色那条仍带着平台的名字")
else:
    ok("buildHistory 走 ctxText")

# 2026-12-23 审阅 0-5：user 里的「# 最近的对话」「# 更早聊过」两段已删（历史只走
# messages 原生多轮）。原来那两条断言改为「这两段不许再回来」—— 回来了就又重复发一遍
# 历史（token 翻倍），而且 ctxText 的兜底必须仍然挂在 buildHistory 上（它在上面已经断言）。
if 'appendLine("# 最近的对话")' in re_src:
    bad("buildUser 又渲染「# 最近的对话」了 —— 历史只该走 messages 那条通道")
else:
    ok("buildUser 不再渲染「# 最近的对话」（历史只在 messages）")
if 'appendLine("# 更早聊过' in re_src:
    bad("buildUser 又渲染「# 更早聊过」了")
else:
    ok("buildUser 不再渲染「# 更早聊过」")

# 两段「注意」不许再把原文引用回去（那就是把名字又递了一遍）
if re.search(r"lastOther\.text\.take\(", re_src):
    bad("「# 注意」里仍引用 lastOther.text —— 平台名字又从提示词那头进来了")
else:
    ok("「# 注意」不再引用代发招呼原文")

# ---- 2. 生成后的平台用语闸 ----
print()
print("== 2. 生成后验文本：提到平台的事就重写，再提到就不发 ==")
fn = body_of(re_src, "private fun platformJargonOf(")
if not fn:
    bad("没有 platformJargonOf —— 提示词不是判据，生成后没人看过这句话")
else:
    if "!peerSaid.contains(w)" in fn:
        ok("对方自己说过的词放行（真人在聊「亲密度」时不会误杀）")
    else:
        bad("没有「对方说过就放行」—— 真人在聊红包/积分时会连正常回复一起判死")
    if "firstOrNull" in fn:
        ok("只报第一个命中的词（日志里能直接看出是哪句）")
    else:
        bad("没有 firstOrNull —— 命中词无法定位")

jl = re.search(r"val PLATFORM_JARGON\s*=\s*listOf\((.*?)\)", re_src, flags=re.S)
if not jl:
    bad("没有 PLATFORM_JARGON 词表")
else:
    body = jl.group(1)
    words = re.findall(r'"([^"]+)"', body)
    must = ["金币", "热聊", "小助手", "收益加成", "亲密度", "回赠"]
    miss = [w for w in must if not any(w in x for x in words)]
    if miss:
        bad("词表少了这些平台专有词：%s" % "、".join(miss))
    else:
        ok("词表覆盖：金币 / 热聊 / 小助手 / 收益加成 / 亲密度 / 回赠（共 %d 项）" % len(words))
    # 真人也会说的词不能进表 —— 进了就会把好句子打回去重写
    for w in ("礼物", "红包", "上班", "对象"):
        if w in words:
            bad("词表收了「%s」—— 真人天天说这个词，收了就是误杀" % w)
    if not any(w in words for w in ("礼物", "红包")):
        ok("没收「礼物」「红包」这类真人也会说的词")

# 重写条件里必须有 jargon；重写文案要说出"平台"两个字（否则模型不知道在改什么）
# 2026-12-21：合并条件里又加了超长（overlong > 0），这里只要求 jargon 在三项之内，不再钉死右括号
if re.search(r"\(needAsk \|\| slop != null \|\| jargon != null(?: \|\| overlong > 0)?\)", re_src):
    ok("jargon 进了那道「重写一次」的合并条件")
else:
    bad("jargon 没进重写条件 —— 命中后既不重写也不拦，等于白算")
if re.search(r"jargon != null", re_src) and "平台" in re_src:
    ok("重写指令说明了「这是平台的东西」")
else:
    bad("重写指令没提平台，模型只会换个说法继续聊金币")

# 重写后仍命中 → lastHit + continue（不 return Draft = 不发）
seg = re_src[re_src.find("val peerSaid") if "val peerSaid" in re_src else 0:]
# 找的是**第二个** `if (jargon != null)`（第一个在重写条件的括号里，不是分支）
branches = list(re.finditer(r"if \(jargon != null\) \{", seg))
hit_exit = False
for b in branches:
    chunk = seg[b.end():b.end() + 400]
    if re.search(r"lastHit\s*=", chunk) and "continue" in chunk:
        hit_exit = True
        break
if hit_exit:
    ok("第二次仍命中 → lastHit + continue（走失败出口，不发出去）")
else:
    bad("第二次仍命中时没有失败出口 —— 那句「缘分小助手」照样会发出去")

# 代发招呼不算「对方说过」（它的文本是平台写的，正是要拦的那类）
if re.search(r"last != null && !last\.fromAssistant", re_src):
    ok("peerSaid 排除代发招呼（否则自己刚删掉的标签又变成放行理由）")
else:
    bad("peerSaid 没排除 fromAssistant —— 代发招呼的标签会被当成人话放行")

# ---- 3. 演示：账要等"真换过去了"再清 ----
print()
print("== 3. 一个会话只回一条：账不能提前清 ==")
i_click = cs_src.find("val beforePrint = NodeQuery.sessionPrint")
i_same = cs_src.find("val sameSession = when {")
i_fill = cs_src.find("runAuto(null, manual = true) { r -> afterBatchFill(r) }", i_same) if i_same > 0 else -1
if i_click < 0 or i_same < 0 or i_fill < 0:
    bad("找不到「点箭头 → 验会话 → 生成」这三段（i_click=%d i_same=%d i_fill=%d）" % (i_click, i_same, i_fill))
else:
    early = cs_src[i_click:i_same]
    late = cs_src[i_same:i_fill]
    if 'demoServedPeer = ""' in early:
        bad("点箭头之后、「验证之前」就把账清了 —— 平台吞掉那一下时同一个会话会被再回一条"
            "（用户看到的「一次性重复很多条」）")
    else:
        ok("点箭头到验证之间不再清账")
    if 'demoServedPeer = ""' in late:
        ok("账在确认切换成功之后才清")
    else:
        bad("验证成功后没有清账 —— 下一个会话会被当成「已经回过」跳过")

if re.search(r"peer == demoServedPeer", cs_src) and "pendingHere && !demoSkip" in cs_src:
    ok("demoSkip 仍是生成前的那道闸（账没清时它挡得住）")
else:
    bad("demoSkip / 生成闸没接上 —— 账留着也拦不住第二次生成")

print()
if fail == 0:
    print("全部通过")
else:
    print("%d 项未通过" % fail)
raise SystemExit(1 if fail else 0)
