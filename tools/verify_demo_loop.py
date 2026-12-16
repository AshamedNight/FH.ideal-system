#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全自动演示：把「替你点发送」这条闭环钉住。

## 这个功能为什么需要单独的校验

它是全项目**唯一会点「发送」**的地方。别的地方错了，最坏是没生成、没填进去；
这里错了，是**一条不该发的话真的发给了对方**，撤回不了。所以三件事必须有据可查：

  1. 发送按钮找得准 —— 文案判据不能把气泡里的「你发送一下试试」当成按钮；
  2. 点之前必须确认输入框里有字 —— 空框点发送，有的平台真会发一个空气泡；
  3. 闭环必须能被收住 —— 条数、时长、失败即停，任何一个失效，
     它就会在没人看的时候一直说下去。

## 为什么用 Python 而不是 Kotlin 单测

本机没有 JDK（见项目约定），JUnit 跑不了。判据本身是字符串比较，
可以一比一复刻；并且规则**从 .kt 源码里读**，不手抄 ——
Kotlin 改了、这里没跟上，会当场报错，而不是两边一起悄悄错。

**边界要说清**：语义用例只覆盖「规则集」（长度、排除词、白名单），
复刻的是 Python 里的控制流。如果 Kotlin 那边改的是控制流本身
（比如把"以发送开头"改回"包含发送"），复刻不会跟着变 ——
所以第 8 节另有两条文本级接缝专门盯控制流。这两层缺一不可。

## 判定

- 语义用例全过 + 接缝齐全 → 0
- 任何一条不符 → 1
"""

import io
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JAVA = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply")
FEATURES = os.path.join(JAVA, "app", "core", "Features.kt")
APPCONFIG = os.path.join(JAVA, "app", "core", "AppConfig.kt")
SELECTOR = os.path.join(JAVA, "app", "platform", "Selector.kt")
NODE_QUERY = os.path.join(JAVA, "app", "platform", "NodeQuery.kt")
CAPTURE = os.path.join(JAVA, "app", "capture", "CaptureService.kt")
MAIN = os.path.join(JAVA, "app", "ui", "MainActivity.kt")
SETTINGS = os.path.join(JAVA, "app", "ui", "SettingsActivity.kt")
TEXT_WRITER = os.path.join(JAVA, "app", "platform", "TextWriter.kt")
MANIFEST = os.path.join(ROOT, "app", "src", "main", "AndroidManifest.xml")
LAYOUT = os.path.join(ROOT, "app", "src", "main", "res", "layout", "activity_main.xml")
STRINGS = os.path.join(ROOT, "app", "src", "main", "res", "values", "strings.xml")
PROFILES = os.path.join(ROOT, "app", "src", "main", "assets", "profiles.json")


def read(path):
    with io.open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def strip_comments(src):
    """去掉 // 与 /* */（字符串里的不动）。

    这一步不是洁癖：这个仓库里已经两次因为"判据读到了注释里的示例"而假绿 ——
    注释里写着 `childTexts.first()` 说明"这是老写法"，校验就以为代码还在用它。

    **必须连 char 字面量一起跳过**（2026-12-05 踩的）：
    CaptureService 里有 `.append('"')` —— 单引号里那个双引号会让状态机
    从这里进入"字符串"再也不出来，于是后面 67 个块注释一个都没剥掉。
    症状是判据报"findSendButton 出现 2 次"，可其中一处明明在注释里。
    Kotlin 没有单引号字符串，非字符串状态下的 ' 一定是 char 字面量。
    """
    out = []
    i, n = 0, len(src)
    in_str = False
    while i < n:
        c = src[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            i += 1
            continue
        if c == "'":
            # char 字面量：'a' / '\n' / '\'' / '"' —— 整段跳过
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == "'":
                    j += 1
                    break
                j += 1
            out.append(src[i:j])
            i = j
            continue
        if src[i:i + 2] == "//":
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if src[i:i + 2] == "/*":
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def between(src, start, end, what):
    """取 start 到 end 之间那段。找不到就抛 —— 函数改名比静悄悄通过好。"""
    a = src.find(start)
    if a < 0:
        raise AssertionError("找不到「%s」（改名了？这条判据要跟着改）" % what)
    b = src.find(end, a + len(start))
    if b < 0:
        raise AssertionError("找不到「%s」后面的锚点「%s」" % (what, end))
    return src[a:b]


# ---------------------------------------------------------------------------
# 一、发送按钮的文案判据（Python 等价实现，规则从 NodeQuery.kt 读）
# ---------------------------------------------------------------------------

def load_send_rule(src):
    """从 looksLikeSendButton 里把四条规则读出来。

    任何一条抽不到就抛 —— 这说明 Kotlin 那边的写法变了，
    这里继续用旧规则"通过"，比红着更糟。
    """
    body = between(src, "private fun looksLikeSendButton", "fun sendCandidatesDump",
                   "looksLikeSendButton")

    m = re.search(r"if \(packed\.length > (\d+)\) return false", body)
    if not m:
        raise AssertionError("找不到长度上限（if (packed.length > N)）")
    max_len = int(m.group(1))

    m = re.search(r"val negatives = listOf\(([^)]*)\)", body)
    if not m:
        raise AssertionError("找不到排除词列表 negatives")
    negatives = re.findall(r'"([^"]*)"', m.group(1))

    m = re.search(r"if \(lower in setOf\(([^)]*)\)\) return true", body)
    if not m:
        raise AssertionError("找不到英文/整体匹配的 setOf(...)")
    exact = re.findall(r'"([^"]*)"', m.group(1))

    m = re.search(r'if \(rest == "([^"]*)" \|\| rest == "([^"]*)"\) return true', body)
    if not m:
        raise AssertionError("找不到「发送+消息/信息」那一条")
    tail_words = list(m.groups())

    if 'removePrefix("发送")' not in body:
        raise AssertionError("找不到 rest = packed.removePrefix(\"发送\")")
    return {
        "max_len": max_len,
        "negatives": negatives,
        "exact": set(exact),
        "tail_words": set(tail_words),
    }


class SendJudge:
    """等价于 looksLikeSendButton。位置约束（sameRow）不在这里 —— 那要真实矩形。"""

    def __init__(self, rule):
        self.r = rule

    def match(self, label):
        label = (label or "").strip()
        if not label:
            return False
        packed = label.replace(" ", "").replace("\u00a0", "")
        if len(packed) > self.r["max_len"]:
            return False
        lower = packed.lower()
        if any(x in lower for x in self.r["negatives"]):
            return False
        if lower in self.r["exact"]:
            return True
        if not packed.startswith("发送"):
            return False
        rest = packed[len("发送"):]
        if rest == "":
            return True
        if rest in self.r["tail_words"]:
            return True
        return bool(rest) and all(
            ch.isdigit() or ch in "()（）" for ch in rest
        )


CASES = [
    # (文案, 期望, 为什么)
    ("发送", True, "最标准的按钮"),
    ("发送(1)", True, "带角标的发送键"),
    ("发送（2）", True, "全角括号角标"),
    ("发送消息", True, "长一点的写法"),
    ("发送信息", True, "另一种长写法"),
    ("送出", True, "少数平台用「送出」"),
    ("Send", True, "英文全等"),
    ("send message", True, "英文两词（去掉空格后是 sendmessage）"),
    ("SEND NOW", True, "大小写不敏感"),
    ("发送中", False, "不可点的进行态 —— 点它会把上一条再发一遍"),
    ("发送失败", False, "失败提示是文案，不是按钮"),
    ("重新发送", False, "重试入口，点下去对方收到两条一样的"),
    ("重发", False, "同上"),
    ("你发送一下试试", False,
     "气泡里的话。原来用 contains(\"发送\") 会命中，点下去是点气泡（打开图片/播放语音）"),
    ("发送一下试试", False, "同上，没有「你」也不能放过"),
    ("发送文件", False, "发送的是文件不是消息"),
    ("sender", False, "英文必须整体匹配，不认前缀"),
    ("", False, "空文案"),
    ("表情", False, "输入框右边那个按钮"),
]


def check_semantics(src):
    bad = 0
    rule = load_send_rule(src)
    judge = SendJudge(rule)
    print("== 1. 发送按钮文案判据（%d 条，规则从 .kt 读） ==" % len(CASES))
    for label, want, why in CASES:
        got = judge.match(label)
        if got == want:
            print("  ✓ %s「%s」" % ("认得" if want else "不认", label))
        else:
            bad += 1
            print("  ✗ 「%s」期望 %s，实际 %s —— %s"
                  % (label, "认得" if want else "不认", "认得" if got else "不认", why))
    return bad


# ---------------------------------------------------------------------------
# 二、闭环接缝（改坏任何一条，闭环就不成立）
# ---------------------------------------------------------------------------

def check_seams():
    bad = 0

    def need(cond, msg):
        nonlocal bad
        if cond:
            print("  ✓ " + msg)
        else:
            bad += 1
            print("  ✗ " + msg)

    feats = strip_comments(read(FEATURES))
    cap = strip_comments(read(CAPTURE))
    nq = strip_comments(read(NODE_QUERY))
    sel = strip_comments(read(SELECTOR))
    cfg = strip_comments(read(APPCONFIG))
    main = strip_comments(read(MAIN))
    layout = read(LAYOUT)
    strings = read(STRINGS)

    print("\n== 2. 出厂默认必须是关的 ==")
    demo_enum = feats[feats.find('"demo", FeatureGroup.DEBUG'):]
    demo_enum = demo_enum[:demo_enum.find("),")]
    need('"demo", FeatureGroup.DEBUG' in feats, "Feature 里注册了 demo（DEBUG 组）")
    need("onByDefault = false" in demo_enum,
         "全自动演示显式写了 onByDefault = false"
         "（默认值是 true，漏了就等于装完就是开的）")
    # 两种写法都算对（2026-12-14）：点名排除 DEMO，或按 actsForYou 把
    # 「会替你做动作的项」整类豁免（演示、换微信都属于这一类）。
    # 第二种写法多一条要求：DEMO 自己必须标了 actsForYou = true，
    # 否则条件对它是假的 —— 那等于「全开」真的会打开演示。
    if "Preset.ALL -> !f.actsForYou" in feats:
        need("actsForYou = true" in demo_enum,
             "DEMO 标了 actsForYou = true（「全开」按这一类豁免，漏标就等于全开会打开演示）")
        need(True, "「全部开启」按 actsForYou 豁免（演示、换微信都不会被顺手打开）")
    else:
        need("Preset.ALL -> f != Feature.DEMO" in feats,
             "「全部开启」把演示排除在外 —— 点一次预设不该顺手打开一个会替你发消息的开关")

    print("\n== 3. 演示的两道闸 ==")
    need("demoMaxSends" in cfg and "demoMaxMinutes" in cfg,
         "AppConfig 有 demoMaxSends / demoMaxMinutes")
    guard = between(cap, "private fun demoGuardOk", "private fun armDemoSend", "demoGuardOk")
    need("demoSent >= demoLimit" in guard, "闸门一：发出条数到达上限就停")
    need("demoDeadline" in guard and "demoMaxMinutes" in guard,
         "闸门二：到时停（卡住时条数永远不涨，只有它能收场）")

    print("\n== 4. 点发送之前必须确认输入框有字 ==")
    body = between(cap, "private fun demoDoSend", "private fun demoAfterTap", "demoDoSend")
    i_input = body.find("NodeQuery.inputText")
    i_find = body.find("NodeQuery.findSendButton")
    i_tap = body.find("TextWriter.tapNode")
    need(i_input >= 0, "读了输入框内容（inputText）")
    need(i_find > i_input, "先确认输入框，再找发送按钮（顺序）")
    need(i_tap > i_find, "找到按钮之后才点（顺序）")
    need("draft.isEmpty()" in body and "stopDemo(" in body,
         "输入框是空的 → 停下来说明，不是硬点")
    need("sendCandidatesDump" in body,
         "找不到按钮时把候选节点打出来（否则用户没法补 profiles.json 的 send）")
    need(body.count("stopDemo(") >= 3,
         "三条失败路径都是 stopDemo（空框 / 找不到按钮 / 手势没派发）")
    need("armDemoSend(attempt + 1)" in body, "点空了允许重试一次（动画会吃掉第一下）")

    print("\n== 5. 发送确认：只认「消息区出现了刚写的那句」，只算一次 ==")
    after = between(cap, "private fun demoAfterTap", "private fun demoConfirmSent", "demoAfterTap")
    need("draft.isEmpty()" in after, "输入框清空是最快的确认信号（读得到输入框的平台）")
    # 读不到输入框的平台（同城把整棵输入框摘掉）：原来靠"我方消息条数 +1"。
    # 2026-12-06 真机证明它会假绿 —— 点到了表情键，消息区重排多读出一条，
    # 条数 +1 就报「已发出」，而输入框里那句还在、对方一条没收到。
    # 改成拿**刚写进去的原文**去消息区找：条数是"读到几条"，文本才是"是不是我写的那句"。
    # 判据抽到 demoSeenOwnDraft 之后（重放前也要先看这一眼，两处共用一份），
    # 这里查的是**调用点 + helper 里的实现**，不是把判据弄丢。
    seen = between(cap, "private fun demoSeenOwnDraft", "private fun demoReplayDraft",
                   "demoSeenOwnDraft")
    need("demoSeenOwnDraft(" in after, "读不到输入框时调 demoSeenOwnDraft 确认")
    need("similar(demoDraftText, lastOwn)" in seen,
         "读不到输入框时按「消息区出现了刚写的那句」确认（数条数会被重排骗过）")
    need("demoOwnBefore" not in cap,
         "不许再留「我方消息条数」那套基线：两条判据并存时，假绿那条会先到")
    need("demoDraftText = result.filledText" in cap,
         "填入时要把「**实际填进去的那一段**」记下来（分条时是 parts.first()，不是整段原文——"
         "拿整段去比对，平台清空后的回调会被判成「不是当前这条」，第一段就丢了）")
    need(cap.count('demoDraftText = ""') >= 2, "开始 / 清理两处各复位一次")
    confirm = between(cap, "private fun demoConfirmSent", "private fun demoRotatePlatform",
                      "demoConfirmSent")
    need("demoPendingSend" in confirm, "确认前先看 demoPendingSend（防两条判据重复计数）")
    need("demoSent++" in confirm, "唯一计数点就是这里")
    need(cap.count("demoSent++") == 1, "全文件只允许一处 demoSent++")
    # 分条：发完第 1 段就去点「下一个未读」的话，切会话会清空 DraftQueue，
    # 剩下的分段永远发不出去 —— 表现是"演示里每条回复只说半句"。
    i_q = confirm.find("DraftQueue.size() > 0")
    i_next = confirm.find("mainHandler.postDelayed(rest, gap)")
    need(i_q > 0 and i_next > i_q,
         "发完先看分条队列：还有下一段就先填，别急着切会话")
    # 2026-12-13：这一拍走 DEMO_SEGMENT_AFTER_SEND_MS —— 走到「确认发出」的唯一
    # 判据就是"框已经空了"，再花一整个轮询间隔（默认 8 秒）去等一个已知事实，
    # 就是三条开场白要 30 秒的原因。
    need("scheduleNextSegment(DEMO_SEGMENT_AFTER_SEND_MS)" in confirm,
         "分条续填要走既有那套轮询，但第一拍用「刚确认发出」的短间隔")
    need("if (batchActive && !demoActive) return" in cap,
         "scheduleNextSegment 对演示放行（原来 batchActive 就直接 return，演示里分段全丢）")

    print("\n== 6. 会话与平台轮转 ==")
    step = between(cap, "private fun batchStep", "private fun afterBatchFill", "batchStep")
    need("peerSpokeAgain" in step and "demoSkip" in step and "peer == demoServedPeer" in step,
         "当前会话对方最后一条是新消息（peerSpokeAgain）时留在当前会话再回一句；"
         "没有新消息才按「一个会话只回一条」跳过（2026-12-16）")
    need("pendingHere && !demoSkip" in step, "上面的跳过真的用在了判断里")
    # 标记必须早于 runAuto：等"发送确认"再标的话，填入到确认之间
    # 任何一次界面变化都会再走一遍 batchStep，于是同一个人被回第二条。
    i_mark = step.find("demoServedPeer = peer")
    i_run = step.find("runAuto(null, manual = true)")
    need(i_mark > 0 and i_run > i_mark,
         "生成前就标记「本会话已服务」（等发送确认再标，中间会重复回一条）")
    need("demoServedAt = SystemClock.elapsedRealtime()" in step,
         "读不到昵称的平台要把「刚回过」的时刻记下来")
    # 只查「赋值存在」是不够的：赋值留着、demoSkip 却只看昵称，脚本照样绿
    # （实测过）。所以直接盯 demoSkip 这段表达式里有没有用上时间兜底。
    skip_expr = between(step, "val demoSkip", "if (pendingHere", "demoSkip")
    need("DEMO_SAME_PEER_GUARD_MS" in skip_expr,
         "demoSkip 里真的用了时间兜底（不是只把时间记下来没用）")
    need("!peerSpokeAgain" in skip_expr,
         "demoSkip 排在「对方说了新话」之后：有新消息绝不跳过当前会话")
    rot = between(cap, "private fun demoRotatePlatform", "fun startBatch", "demoRotatePlatform")
    need("demoServedAt = 0L" in rot and 'demoServedPeer = ""' in rot,
         "切平台要清「已服务」记录（两个都没配 peerName 的平台会互相拖累）")
    need("demoTriedPkgs.clear()" in step, "换了会话就重置「本轮看过哪些平台」")
    # 「没未读就切平台」必须排在 3 次重试之后
    i_miss = step.find("nextMiss = 0")
    i_rot = step.find("demoRotatePlatform(")
    need(i_rot > i_miss,
         "切平台排在 3 次重试之后 —— 刚发完按钮还没渲染出来，立刻切就是白切一趟")

    rotate = between(cap, "private fun demoRotatePlatform", "fun startBatch", "demoRotatePlatform")
    need("all.all { demoTriedPkgs.contains(it) }" in rotate,
         "所有平台都看过 → 休息，不是立刻再转一圈")
    need("postDelayed(task, waitMs)" in rotate, "休息是真的等（不是空转）")
    need("45_000L" in rotate and "nextLong(45_000L)" in rotate,
         "休息 45~90 秒随机（固定间隔本身就是特征）")
    need("demoTriedPkgs.add(next)" in rotate, "起不来的平台记下来跳过，不卡死")

    print("\n== 6b. 第一次点演示也要能起来 ==")
    # lastTargetPkg 只在「服务见过目标界面」之后才有值。刚装完、刚开读屏就点演示时
    # 它一定是空的 —— 原来 batchActive 分支里 `lastTargetPkg ?: return "连点中但不知道
    # 在哪个平台"` 直接失败，表现是空转 16 秒然后「演示停下」，看起来像包名填错了。
    # 判据：那个 ?: return 必须没了，且 here 为空时要能落到下面的候选列表。
    bring = between(cap, "private fun bringTargetToFront", "private fun ", "bringTargetToFront")
    need("lastTargetPkg ?: return" not in bring,
         "batch 分支不再在 lastTargetPkg 为空时直接失败（第一次点演示必定是空）")
    need("val here = lastTargetPkg" in bring and "if (here != null)" in bring,
         "here 为空时继续往下走候选列表，而不是 return 一句「不知道在哪个平台」")

    print("\n== 6c. 空输入框要读成空 ==")
    # 输入框空着时，有的 App 的 text 会读到 hint（「说点什么…」）。
    # 上层拿这个值判断"是否已有草稿""是否已经发出去"，读成占位符会连锁两次误判：
    # 没填就点发送、点完还是"有字"于是判定按钮认错并停下。
    ipt = between(nq, "fun inputText", "fun unmatchedMessageTexts", "inputText")
    # 只查 "hintText" 出现过是不够的：把比较那一行删掉、只留 val hint = node.hintText
    # 照样绿（实测过）。要盯的是**比较**本身。
    need("raw == hint" in ipt, "inputText 拿 text 跟 hint 比过（空框必须返回 \"\"）")

    print("\n== 6d. 没写进去就不许点发送 ==")
    # 演示里"填完就点发送"是默认路径，但没写进去的原因常常是"这条不用回"
    # （最后一句是我方 / 已经回过 / 只剩引用框）。对着空框点发送会被自己的
    # 保护逻辑判成"按钮可能不是发送键"并整场停下 —— 把"不用回"错报成"按钮坏了"。
    abf = between(cap, "private fun afterBatchFill", "private fun armBatchWatchdog", "afterBatchFill")
    need("if (result.filled)" in abf,
         "afterBatchFill 只在真的填进去了才 armDemoSend（copied 不算：复制时输入框是空的）")
    need("batchStep()" in abf,
         "没写进去时往下走（下一个未读 / 切平台），而不是停下")

    print("\n== 7. 停止一定要停得住 ==")
    stop = between(cap, "fun stopBatch(", "private fun batchStep", "stopBatch")
    need("if (demoActive) clearDemoState()" in stop,
         "面板「停止」走的是 stopBatch —— 不在这里清，点了停止它还会继续跑")
    start = between(cap, "fun startBatch(", "fun switchToNextPlatform", "startBatch")
    i_stop = start.find("if (demoActive) stopDemo(")
    i_ret = start.find("if (batchActive) return")
    need(i_stop >= 0, "开连点之前先停演示")
    need(i_stop < i_ret,
         "停演示必须排在「batchActive 判空」之前 —— 演示期间 batchActive 也是 true，"
         "放后面会被直接 return，危险的那个还在跑")
    need("clearDemoState()" in cap, "演示状态有统一的清理函数")
    clear = between(cap, "private fun clearDemoState", "private fun stopWork", "clearDemoState")
    need("demoServedAt = 0L" in clear,
         "清理时连「已服务」时间一起清（残留会让下一场演示开头就跳过人）")
    need(cap.count("demoServedAt = 0L") >= 3,
         "三处都要复位：开始 / 清理 / 切平台（漏一处就是一场演示跑歪）")

    print("\n== 8. 读屏层：只在这一处点发送 ==")
    need("fun findSendButton(" in nq, "NodeQuery.findSendButton 存在")
    need("fun sameRow(" in nq, "有「同一行」位置约束（挡气泡）")
    need(nq.count("looksLikeSendButton(") >= 2,
         "文案判据被用上了（定义 + 调用）")
    # 上面 19 条语义用例是 Python 复刻，**只管规则集**（长度、排除词、白名单）。
    # Kotlin 那边如果改的是控制流（比如把"以发送开头"改回"包含发送"），
    # 复刻的脚本不会有任何反应 —— 那是最典型的假绿。这两条盯的就是控制流本身。
    send_fn = between(nq, "private fun looksLikeSendButton", "fun sendCandidatesDump",
                      "looksLikeSendButton")
    need('removePrefix("发送")' in send_fn,
         "中文判据是「以发送开头」而不是「包含发送」（气泡里一句话就能骗过包含）")
    need('if (rest.isEmpty()) return true' in send_fn,
         "「发送」本身必须被认出来 —— 把这里改成 false，最常见的按钮就没了")
    need("findSendButton" in cap, "CaptureService 用了它")
    need(cap.count("findSendButton") == 1,
         "全项目只有 demoDoSend 一处找发送按钮（有第二处就说明有第二个代发入口）")
    need("send = o.selectors(\"send\")" in sel, "Profiles 解析了 profiles.json 的 send 字段")
    need("val send: List<Selector>" in sel, "PlatformProfile 有 send")

    try:
        with io.open(PROFILES, "r", encoding="utf-8") as f:
            prof = json.load(f)
        readme = prof.get("_README", "")
        need("send" in readme, "profiles.json 的说明里写了 send 怎么填")
    except Exception as e:                                   # noqa: BLE001
        need(False, "profiles.json 读不了：%s" % e)

    print("\n== 9. 界面：默认藏起来 + 二次确认 ==")
    need('android:id="@+id/btn_demo"' in layout, "布局里有 btn_demo")
    need('android:visibility="gone"' in layout[layout.find('android:id="@+id/btn_demo"'):][:400],
         "btn_demo 初始是 gone（插件关着时不该露面）")
    need("findViewById<Button>(R.id.btn_demo).setOnClickListener" in main, "按钮接了点击")
    need("gate(R.id.btn_demo, com.autoreply.app.core.Feature.DEMO)" in main,
         "按钮受「全自动演示」开关控制")
    toggle = between(main, "private fun toggleDemo", "private fun toggleBatch", "toggleDemo")
    need("AlertDialog.Builder" in toggle,
         "开启前弹确认 —— 用户点「演示」不等于同意让 App 替他说话")
    need("setPositiveButton" in toggle and "setNegativeButton" in toggle,
         "确认框有明确的「开始 / 取消」")
    need("service.startDemo(" in toggle, "确认之后才真的开始")
    need("demoActive" in toggle and "stopDemo(" in toggle, "再点一次是停止")
    need('name="btn_demo"' in strings and 'name="demo_confirm_title"' in strings,
         "strings 里有按钮与确认框标题")
    body_s = strings[strings.find('name="demo_confirm_body"'):]
    body_s = body_s[:body_s.find("</string>")]
    need("%1$d" in body_s and "%2$d" in body_s,
         "确认框正文带两个上限数字（不写数字，用户不知道会发多少条）")
    need('getString(R.string.demo_confirm_body, maxSends, maxMinutes)' in toggle,
         "两个数字真的传进去了")

    print("\n== 10. 上限能调 ==")
    sets = strip_comments(read(SETTINGS))
    need('field("demoMaxSends"' in sets and 'field("demoMaxMinutes"' in sets,
         "设置页有这两个输入框")
    need('config.demoMaxSends = intOf("demoMaxSends"' in sets, "保存时写回 demoMaxSends")
    need('config.demoMaxMinutes = intOf("demoMaxMinutes"' in sets, "保存时写回 demoMaxMinutes")

    # ---- 11. 真机上能不能真的跑起来 ----
    #
    # 沙盒里跑通不等于真机能跑。真机多出来四件事，每一件都是"跑起来必死"：
    #   屏幕会自己灭（手势落在锁屏上）、节奏是 5 秒一条（给平台递证据）、
    #   发送键没有 id（同城是自绘 View）、平台报警了还在继续发。
    print("\n== 11. 真机可跑：亮屏 / 节奏 / 发送键兜底 / 熔断 ==")

    # 11.1 屏幕：两条判据缺一不可，盯着比较本身而不是名字
    screen_fn = between(cap, "private fun screenBlockedReason", "private fun typingDelayMs",
                        "screenBlockedReason")
    need("!pm.isInteractive" in screen_fn,
         "查了息屏（isInteractive）—— 黑屏时手势会被系统直接丢弃")
    need("km.isKeyguardLocked" in screen_fn,
         "查了锁屏（isKeyguardLocked）—— 锁屏但屏幕还亮时 isInteractive 仍是 true")
    guard_fn = between(cap, "private fun demoGuardOk", "private fun armDemoSend", "demoGuardOk")
    need("screenBlockedReason()?.let" in guard_fn,
         "每一步的闸门里查屏幕 —— 只查开场那一次，跑到一半锁屏就没人管了")

    # 11.2 常亮锁：拿了必须放，且两个出口都要放
    need("acquireDemoWakeLock(cfg.demoMaxMinutes)" in between(
        cap, "fun startDemo(", "fun stopDemo(", "startDemo"),
         "开启演示时拿常亮锁（不拿就是跑到一半被息屏打断）")
    clear_fn = between(cap, "private fun clearDemoState", "private fun stopWork", "clearDemoState")
    need("releaseDemoWakeLock()" in clear_fn,
         "停止时放掉常亮锁（漏了就是屏幕永远不灭）")
    need("releaseDemoWakeLock()" in between(cap, "override fun onDestroy", "private fun onNotification",
                                            "onDestroy"),
         "服务被回收时也要放（否则用户关了演示、屏幕还亮着）")
    need("WAKE_LOCK" in read(MANIFEST), "Manifest 声明了 WAKE_LOCK（普通权限，装上就有）")

    # 11.3 节奏：跨会话间隔 = [MIN, MAX] 闭区间随机，MAX 不许超过 10 秒
    #
    # 这一节原来钉的是**相反的东西**：间隔必须接 PacerGuard 的「设置里最短间隔」
    # ×[0.7,1.8]（31.5~81 秒），理由是 5 秒一条等于给平台递证据。2026-12-09
    # 用户实测后要求「最高十秒、十秒内随机」—— 要求变了，判据必须跟着反过来，
    # 否则改完代码这里会红，而红的是判据不是代码。
    gap_fn = between(cap, "private fun demoGapMs", "private fun demoPreflight", "demoGapMs")

    def const_ms(name):
        m = re.search(r"const val %s\s*=\s*([0-9_]+)L" % name, cap)
        return int(m.group(1).replace("_", "")) if m else None

    gap_max = const_ms("DEMO_GAP_MAX_MS")
    gap_min = const_ms("DEMO_GAP_MIN_MS")
    need(gap_max is not None and gap_max <= 10_000,
         "DEMO_GAP_MAX_MS=%s 必须 ≤ 10000：用户要的是「最高十秒」" % gap_max)
    need(gap_min is not None and gap_max is not None and 0 < gap_min < gap_max,
         "DEMO_GAP_MIN_MS=%s 要在 (0, MAX) 之间：低于 1 秒时「扫列表 → 切过去」"
         "来不及做完，日志上会表现为切过去了还停在原会话" % gap_min)
    need("PacerGuard(this, cfg).randomizedGapMs()" not in gap_fn,
         "跨会话间隔不许再接 PacerGuard —— 那是设置里「最短间隔」×[0.7,1.8] 的 "
         "31.5~81 秒，切一个人要等一分多钟（用户报的就是这个）")
    gap_code = re.sub(r"\s+", " ", gap_fn)
    need("DEMO_GAP_MIN_MS + kotlin.random.Random.nextLong(DEMO_GAP_MAX_MS - DEMO_GAP_MIN_MS + 1)"
         in gap_code,
         "区间必须写成 [MIN, MAX] 闭区间：nextLong(MAX) 永远取不到 MAX，"
         "而写死毫秒值等于改常量时这里静默不变")
    need("cfg.drillMode" in gap_fn, "沙盒（演练模式）走短间隔，跑回归不用等")
    confirm_fn = between(cap, "private fun demoConfirmSent", "private fun demoRotatePlatform",
                         "demoConfirmSent")
    need("val gap = demoGapMs()" in confirm_fn and "mainHandler.postDelayed(rest, gap)" in confirm_fn,
         "确认发出之后等的是这个间隔（不是 600ms 往下冲）")
    need("DEMO_GAP_MIN_MS / 1000" in confirm_fn and "DEMO_GAP_MAX_MS / 1000" in confirm_fn,
         "日志那句「几~几秒内随机」要按常量算：写死「10 秒」的话，改了常量"
         "日志就开始撒谎，而用户正是拿这行判断有没有卡住")
    need("demoRestTask = rest" in confirm_fn and "demoRestTask = null" in confirm_fn,
         "这段间隔要登记在 demoRestTask 上：不登记，点「停止」撤不掉它、"
         "心跳还会把「排着下一条」误报成「30 秒没动静」")
    typing_fn = between(cap, "private fun typingDelayMs", "private fun demoGapMs", "typingDelayMs")
    need("draft?.trim()?.length" in typing_fn,
         "填完到发送按字数算（固定 1.2 秒、每条一样，一眼就是脚本）")
    need("coerceIn(1_800L, 6_500L)" in typing_fn,
         "有上下限：太长用户以为卡死，太短等于没算")
    arm_fn = between(cap, "private fun armDemoSend", "private fun demoDoSend", "armDemoSend")
    need("typingDelayMs(draft)" in arm_fn, "armDemoSend 真的用了它（定义了不调用等于没做）")

    # 11.4 发送键兜底：语义判据找不到时，按**树里那个方块**点，比例只作最后退路
    nq_fn = between(nq, "fun sendTapPoint", "fun riskBanner", "sendTapPoint")
    need("profile.sendTapOffset ?: return null" in nq_fn,
         "没配 sendTapOffset 就明确返回 null（不许瞎猜一个坐标）")
    need("inputBox(root, profile)" in nq_fn,
         "基准必须是输入框本体（inputBox）：整行容器 [0,1895,1080,2045] 的右缘就是屏幕边，"
         "按它算出来的点会被夹到屏幕边缘，落进输入框和按钮之间的空隙 —— 2026-12-06 真机"
         "「日志说已点发送、框里那句还在」就是这么来的")
    need("coerceIn(1f, maxX)" in nq_fn, "坐标夹到窗口内（越界时 dispatchGesture 静默失败）")
    anchor_fn = between(nq, "fun sendAnchor", "fun sendTarget", "sendAnchor")
    need("cursor.parent" in anchor_fn,
         "sendAnchor 要往上找兄弟：输入框被套两层容器，只在第一层找永远找不到那个 FrameLayout")
    sel = strip_comments(read(SELECTOR))
    need('o.optJSONObject("sendTapOffset")' in sel, "profiles.json 的 sendTapOffset 被解析了")
    need("val sendTapOffset: TapOffset? = null" in sel, "PlatformProfile 有这个字段")
    tw = strip_comments(read(TEXT_WRITER))
    need("fun tapAt(" in tw and "moveTo(x, y)" in tw, "TextWriter 有坐标点击")
    send_fn = between(cap, "private fun demoDoSend", "private fun demoAfterTap", "demoDoSend")
    need("NodeQuery.sendTarget(root, profile)" in send_fn,
         "找不到按钮时才用它兜底")
    need("TextWriter.tapAt(this, target.x, target.y)" in send_fn,
         "兜底走坐标点击（不是把 null 当按钮点）")
    # 日志必须同时带"落点"和"那个位置压着什么"：只写"已点发送"的话，
    # 2026-12-06 两次真机都没法判断它到底点在了表情键、广告位还是空处。
    need('logAuto(\n                "点发送：${target.label}"' in send_fn
         or '"点发送：${target.label}"' in send_fn,
         "兜底时必须把落点写进日志 —— 否则事后没人知道它怎么发的")
    need("NodeQuery.describeAt(root, target.x, target.y)" in send_fn,
         "日志里还要写「那个位置压着什么」：点歪了才能一眼看出落在谁身上")

    # 11.5 熔断：平台报警了必须停，而且落盘
    risk_fn = between(nq, "fun riskBanner", "fun sendCandidatesDump", "riskBanner")
    need("packed in exact" in risk_fn,
         "风险提示用整句匹配（包含匹配会被同城那条 60 字反诈提示骗到）")
    need("t.length > 24" in risk_fn, "限长度：长句是说明，不是告警")
    halt_fn = between(cap, "private fun haltIfRiskBanner", "private fun demoGuardOk", "haltIfRiskBanner")
    need("PacerGuard(this, cfg).trip(" in halt_fn,
         "命中要熔断落盘（只停不熔断，用户随手再点一次又接着发）")
    need("stopWork(" in halt_fn, "命中还要立刻停掉当前这轮")
    step_fn = between(cap, "private fun batchStep", "private fun afterBatchFill", "batchStep")
    need("haltIfRiskBanner(root, cfg)" in step_fn, "主循环每一步都查")
    need("haltIfRiskBanner(root, cfg)" in between(cap, "private fun demoAfterTap", "private fun demoConfirmSent",
                                                  "demoAfterTap"),
         "点完发送后也查（告警最常在这一下冒出来）")

    # 熔断必须有"看得到 + 能解除"两个出口，否则它就是一个把人锁死的黑盒
    need("pacer.status().haltedUntil" in between(cap, "private fun demoGuardOk", "private fun armDemoSend",
                                                 "demoGuardOk"),
         "每一步的闸门也查熔断（刚被 trip 的那次不能再点下一个未读 / 切平台）")
    need("haltLine" in main and "已熔断 · 还剩约" in main,
         "首页状态行显示熔断剩余时间（不写，用户点演示没反应会以为按钮坏了）")
    need("clearHalt()" in sets,
         "设置页有解除熔断的出口（clearHalt 定义了却没人调，熔断就只能等到期）")

    # 11.6 启动前自检：缺东西就别让它跑起来再死
    pf_fn = between(cap, "private fun demoPreflight", "fun startDemo(", "demoPreflight")
    need("screenBlockedReason()?.let" in pf_fn, "自检查屏幕（锁着就别开跑）")
    need("pacer.status().haltedUntil" in pf_fn, "启动自检也查熔断（知道平台在报警还开跑＝接着点）")
    need("it.send.isEmpty() && it.sendTapOffset == null && !it.sendEdgeTap" in pf_fn,
         "自检查发送键：三样（send / sendEdgeTap / sendTapOffset）都没有的平台，"
         "演示必然停在第一步")
    start_fn = between(cap, "fun startDemo(", "fun stopDemo(", "startDemo")
    need("demoPreflight(cfg)" in start_fn, "startDemo 真的调了自检")
    need(start_fn.find("demoPreflight(cfg)") < start_fn.find("demoActive = true"),
         "自检必须在动状态之前（先开跑再检查，只能靠超时收场）")
    need("fun startDemo(" in start_fn and "): String? {" in start_fn,
         "startDemo 要返回「没开始的原因」（否则界面只能无条件写「演示开始」）")
    need("val err = service.startDemo(" in toggle and "if (err != null)" in toggle,
         "确认框之后的文案跟着结果走（自检没过还写「演示开始」，用户会一直等）")

    # 11.7 同城必须按"有字那一份 dump"配置
    #
    # 这些值不再走 sendTapOffset：框里有字时输入行多出个表情键，输入框右缘
    # 从 915 缩到 756，旧比例算出来的点 (825,1985) 正是表情键中心。
    # **数值判据只有一份**，在 verify_send_anchor.py 第 2 节（拿两份真机 dump
    # 复刻落点、还要反证旧配点空）—— 这里只查"配置确实换了",不重复算一遍。
    prof = json.loads(io.open(PROFILES, encoding="utf-8").read())["com.huwei.fox"]
    need(prof.get("sendEdgeTap") is True,
         "同城要打开 sendEdgeTap：框里有字时发送键退化成 0×0，树里没有坐标")
    need("sendTapOffset" not in prof,
         "同城不能留着 sendTapOffset：框里有字时输入框变窄，它算出来的点落在表情键上"
         "（2026-12-06 真机「填了不发送」就是这一下）")

    # 11.9 主循环不许有"静默死路"
    #
    # 2026-12-05 真机：点「开始」后首页只多了一行「演示开始」，草稿躺在输入框里
    # 等用户自己点发送，界面上再无动静。原因是 batchStep 撞上 autoRunning
    # （L1 刚收到消息、正在生成）后**只 return 不重排** —— 连点靠"你点发送"叫醒、
    # 演示靠自己的 postDelayed，两条链都没有下一个人，于是永久停摆、零日志。
    # 这类 bug 没有任何症状，只能靠"这不许出现"的判据挡住。
    step = between(cap, "private fun batchStep", "private fun afterBatchFill", "batchStep")
    guard = step.find("if (autoRunning) {")
    need(guard >= 0, "batchStep 认 autoRunning（L1 生成中不能重入）")
    if guard >= 0:
        seg = step[guard:guard + 1200]
        need("postDelayed({ batchStep() }, STEP_RETRY_MS)" in seg,
             "撞上 autoRunning 时必须重新排队 —— 只 return 等于把两条驱动链一起掐断，"
             "演示从第一秒起就是死的，而且一行日志都不会多")
        need("noteStepWait(" in seg, "等上一步要留一行「在等什么」（静默等待是最坏的失败形态）")
    need("private fun noteStepWait" in cap, "有 noteStepWait（等什么要能看见）")

    hb = between(cap, "private fun armDemoHeartbeat", "fun demoDoSend", "armDemoHeartbeat")
    need("DEMO_STALL_RECOVER_MS" in hb and "!batchActive" in hb,
         "心跳两件事：谁都没排下一步就接上（每 20 秒）+ 主循环不在就拉起来")
    need("nextSegmentTask != null" in hb,
         "分条的那个轮询也算「排着」—— 它最长盯 5 分钟，三个定时器字段全是 null，"
         "不算进去会让兜底把上一句还没发出的分段丢掉")
    need("demoRestTask != null" in hb,
         "计划内的间隔不算卡住（两条之间本来就要静 4~10 秒，否则每次误报）")
    need("armDemoHeartbeat()" in start_fn, "演示启动时挂上心跳")
    need(cap.count("demoBeat?.let { mainHandler.removeCallbacks(it) }") >= 2,
         "停止（clearDemoState）和服务销毁两处都要撤掉心跳，否则它会在后台一直转")
    need("demoRestTask = rest" in cap and "mainHandler.postDelayed(rest, gap)" in cap,
         "两条之间的定时器登记在 demoRestTask 上（停止才撤得掉、心跳才不误报）")

    # 11.10 界面必须自己跟着动
    #
    # 「开了全自动好像什么都没变」有一半是**界面不刷新**：面板只在 onResume
    # 和点按钮那一刻重画，而后台一直在写日志。用户盯着的是定格画面。
    need("notesSeq++" in cap, "logAuto 里推进日志版本号（否则界面永远不知道有新日志）")
    need("fun notesVersion()" in cap, "服务暴露 notesVersion()")
    need("notesVersion()" in main, "首页按版本号决定要不要重画")
    # 只查"文件里有 removeCallbacks(notesTick)"是不够的 —— onResume 里也有一句，
    # 删掉 onStop 那句照样绿。必须盯住 onStop 的函数体本身。
    stop_fn = between(main, "override fun onStop()", "override fun onDestroy", "onStop")
    need("removeCallbacks(notesTick)" in stop_fn,
         "onStop 里撤掉刷新定时器（别在后台每秒重画整页）")

    # 11.11 一条消息都没读到时，不许直接切下一个会话
    #
    # 2026-12-10 真机（同城夜聊）：点「全自动」之后会话被一个接一个点过去，
    # 草稿一条都没有 —— 用户的原话「不等待输入框粘贴进回复之后就会切换到下一条」。
    # 形状是「点箭头 → 读消息 → 读到 0 条 → 判『这个会话不用回』→ 又点箭头」。
    #
    # **读空 ≠ 没有消息**（刚换会话时消息区还在渲染），所以空读必须先重读；
    # 重读到上限才允许往下走，而且**必须写一行原因** —— 这是整个循环里
    # 唯一不留痕迹的出口，删掉它，这种故障就只能靠猜。
    need("DEMO_EMPTY_RETRY_MAX" in cap,
         "有「刚换会话读空 → 重读几次」的上限常量")
    empty_at = step.find("demoEmptyRetry < DEMO_EMPTY_RETRY_MAX")
    need(empty_at >= 0,
         "batchStep 在消息读空时先重读，不是立刻判「这条不用回」去点下一个未读")
    if empty_at >= 0:
        seg_empty = step[empty_at:empty_at + 900]
        need("postDelayed" in seg_empty and "batchStep()" in seg_empty,
             "空读之后必须重新排队 —— 只 return 就又成了静默死路")
        need("return" in seg_empty, "重读这一轮不许继续往下点「下一个未读」")
    need(cap.count("demoEmptyRetry = 0") >= 3,
         "重读额度要在「开新一场 / 换会话 / 读到了」三处清零 —— "
         "不清的话第一个空读就把额度烧光，症状从第二个会话起照样复发")
    # 光数出现次数不够（三处删成一处照样数得到）：三处必须在各自的函数/分支里。
    need("demoEmptyRetry = 0" in start_fn,
         "startDemo 要清零（上一次跑剩的额度不许带进新一场）")
    enter_fn = between(cap, "private fun enterChatFromList", "private fun demoDoSend",
                       "enterChatFromList")
    need("demoEmptyRetry = 0" in enter_fn,
         "从列表点进会话之后要清零（那是真的换了一个会话）")
    clear_at = step.find("demoTriedPkgs.clear()")
    need(clear_at >= 0 and "demoEmptyRetry = 0" in step[clear_at:clear_at + 400],
         "点箭头成功换会话之后要清零（和 demoTriedPkgs.clear() 同一处）")
    need("这个会话不生成" in step,
         "跳过某个会话时必须写一行原因（唯一不留痕迹的出口："
         "「没读到消息 / 最后一句是我方说的 / 刚回过」三种处置完全不同）")

    return bad


def main():
    src = read(NODE_QUERY)
    bad = check_semantics(src)
    bad += check_seams()
    print()
    if bad:
        print("✗ 全自动演示：%d 处不符合 —— 这是会真的发出消息的功能，别凑合" % bad)
        return 1
    print("✓ 全自动演示闭环：按钮认得准、点前确认有字、条数时长双闸、"
          "会话与平台都能轮转、停止停得住；真机上先自检、亮屏、按设置间隔、报警即熔断")
    return 0


if __name__ == "__main__":
    sys.exit(main())
