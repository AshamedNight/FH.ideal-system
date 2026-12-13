#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
「交出去之后没人接手」—— 分条轮询与「对方插话」这两条出口，清完队列就撒手。

## 真机事实（2026-12-13，新设备 / 1080x2280 / dev.185）

面板四条全是同一句：

    [11:09:07] 演示：已经 30 秒没有任何动作（这次没有在等发送确认，也没有排着下一条…）
    [11:08:37] 演示：已经 30 秒没有任何动作（…）
    [11:08:06] 演示：已经 38 秒没有任何动作（…）
    [11:07:28] 提问：不问：概率未命中（45%）

用户的原话：「跑到一些回复时候，就会停下卡住，反复报这个日志；有些时候如果打招呼
三条没有发完，对方就回复了，也会卡住」。两条症状同一个形状。

## 链条

演示的发条是 `batchStep`。它每一步都必须**把下一拍交给某个人**，否则整场停摆。
分条（开场白 2~3 条）走的是 `scheduleNextSegment` 的轮询，而那个轮询有四个出口
是裸 `return`：

    · 队列被清空（对方插话那条路清的）      → nextSegmentTask = null; return
    · 兜底 5 分钟超时                      → 同上
    · 读不到输入框、按固定时长兜底也填不进去  → 同上
    · 框空了、可下一段填不进去              → 同上

那一刻 `demoRestTask` / `demoSendTask` / `demoPendingSend` 全是空的 ——
谁都不会再来叫主循环。而「对方插话」那条路（`maybeAutoReplyOnChange`）清完队列
紧接着就是 `if (batchActive) return`：它也指望别人接着走。于是三条开场白发了一条、
对方回了一句之后，整场就停在那里，只剩心跳每 30 秒喊一次。

## 判据守什么

1. 分条轮询的每个「我不做了」出口都要经过 `demoHandBack`（一个收口，不是四份 `postDelayed`）；
2. 「对方插话」清队列之后也要叫一次；
3. `demoHandBack` 自己不许抢别人正在做的事：有东西排着 / 在等确认 / 在算 / 在冷却 / 在等粘贴 → 不叫；
4. 只留一个待跑的那拍（两个出口前后脚到时不许叠成两个 batchStep）；
5. 心跳把 `nextSegmentTask` 也算成「排着」—— 不算进去，5 分钟的合法等待会被兜底抢走；
6. 演示里「刚确认发出」的第一拍用 [DEMO_SEGMENT_AFTER_SEND_MS]，其余仍按轮询间隔；
7. 按场清零。
"""
import os
import re

ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")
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
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    out = []
    for line in s.splitlines():
        i = line.find("//")
        if i > 0 and line[i - 1] == ":":
            i = -1
        out.append(line if i < 0 else line[:i])
    return "\n".join(out)


def body_of(src, header, max_len=60000):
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


src = strip_comments(read(CS))
seg = body_of(src, "fun scheduleNextSegment(")
if not seg:
    bad("scheduleNextSegment 不存在")
    print("\n分条交出去之后没人接手: 1 项未通过")
    raise SystemExit(1)
hand = body_of(src, "private fun demoHandBack(")
if not hand:
    bad("demoHandBack 不存在")
    print("\n分条交出去之后没人接手: 1 项未通过")
    raise SystemExit(1)
hb = body_of(src, "private fun armDemoHeartbeat()")
confirm = body_of(src, "private fun demoConfirmSent")

print("== 1. 分条轮询的每个「我不做了」出口都要交回去 ==")
# 数的是「净身退出」的形态：先置 null 再 return，且这一支里没有排下一拍。
bare = re.findall(r"nextSegmentTask = null\s+(?:(?!postDelayed)[\s\S]){0,400}?return", seg)
if not bare:
    bad("一个「净身退出」都没有 —— 判据的锚点变了，先看清现在的写法再改这里")
else:
    missing = [b for b in bare if "demoHandBack(" not in b]
    if missing:
        bad("有 %d 个出口置了 nextSegmentTask = null 就 return，没有 demoHandBack："
            "那一刻演示没有任何定时器，整场就停在那里（真机症状就是每 30 秒一行"
            "「没有任何动作」）%s" % (len(missing), ""))
    else:
        ok("%d 个「我不做了」出口全部经过 demoHandBack" % len(bare))
if seg.count("demoHandBack(") < 4:
    bad("demoHandBack 只接了 %d 处：队列空 / 超时 / 读不到兜底 / 填不进去，"
        "四处都可能是最后一个人" % seg.count("demoHandBack("))
else:
    ok("四处出口都接了（队列空 / 超时 / 读不到兜底 / 填不进去）")
# 队列空那一支尤其要查：它不是「超时」也不是「出错」，最常见的一条
m = re.search(r"if \(com\.autoreply\.app\.core\.guard\.DraftQueue\.size\(\) == 0\) \{([\s\S]{0,400}?)\n\s{16}\}", seg)
if not m:
    bad("找不到「轮询发现队列空了」那一支")
elif "demoHandBack(" not in m.group(1):
    bad("队列空了就只是 nextSegmentTask = null：演示里队列是**别人**清掉的"
        "（对方插话），清完那人自己就 return 了，两个出口互相指望")
else:
    ok("队列空 → 交回主循环（不是原地撒手）")

print("== 2. 「对方插话」清完队列也要叫一次 ==")
# 两处清队列：batchStep 里那处清完自己继续往下走（不需要叫），
# maybeAutoReplyOnChange 里那处清完紧接着 `if (batchActive) return`。
calls = [i for i in range(len(src)) if src.startswith("demoHandBack(", i)]
plugged = 0
for i in calls:
    ctx = src[max(0, i - 900):i]
    if "DraftQueue.clear()" in ctx and "对方插话" in ctx:
        plugged += 1
if plugged == 0:
    bad("「对方插话 → 丢掉还没发的分段」之后没有 demoHandBack："
        "打招呼三条只发了一条、对方回一句，整场就停")
else:
    ok("对方插话那条出口也交回主循环")
auto = body_of(src, "private fun maybeAutoReplyOnChange(")
if "DraftQueue.clear()" not in auto:
    bad("maybeAutoReplyOnChange 里找不到清队列那句 —— 判据的锚点变了")
elif "demoHandBack(" not in auto:
    bad("清完队列就走 `if (batchActive) return`：演示里这一下就是终点")
else:
    ok("清队列与交回主循环在同一个函数里")

print("== 3. demoHandBack 不许抢别人正在做的事 ==")
for token, why in (
    ("demoSendTask != null", "已经排上点发送"),
    ("demoRestTask != null", "两条之间正歇着"),
    ("nextSegmentTask != null", "分条轮询还活着"),
    ("demoPendingSend", "点了发送还没确认"),
    ("autoRunning", "这一代还在算"),
    ("demoPasteUntil != 0L", "在等手动粘贴"),
    ("demoCoolStart != 0L", "在冷却"),
):
    if token not in hand:
        bad("demoHandBack 没排除「%s」：会把别人正在做的事抢掉（二次 batchStep）" % why)
if all(t in hand for t in ("demoSendTask != null", "nextSegmentTask != null",
                           "demoPendingSend", "autoRunning")):
    ok("三道防线：排着的 / 待确认 / 生成中 / 冷却 / 等粘贴 全排除")
if "if (!demoActive || !batchActive) return" not in hand:
    bad("demoHandBack 不看 demoActive/batchActive：连点结束后它还会把 batchStep 拉起来")
else:
    ok("只在「演示还在跑」时才叫")
if "if (demoHandBackTask != null)" not in hand:
    bad("没有「已经排上了」的闸：两个出口前后脚到，会排成两个 batchStep，"
        "同一秒里点两次「下一个未读」")
else:
    ok("只留一个待跑的那拍")

print("== 4. 心跳把分条轮询也算成「排着」 ==")
i = hb.find("val planned =")
if i < 0:
    bad("心跳里没有 planned")
else:
    line = hb[i:hb.find("\n", hb.find("nextSegmentTask", i) if "nextSegmentTask" in hb[i:] else i)]
    if "nextSegmentTask != null" not in hb[i:i + 300]:
        bad("planned 不含 nextSegmentTask：分条最长盯 5 分钟，这期间三个定时器字段"
            "全是 null，兜底每 20 秒把上一句还没发出的分段丢掉、拉回 batchStep 重新生成")
    else:
        ok("planned 含 nextSegmentTask（合法的等不被当成卡住）")

print("== 5. 演示里「刚确认发出」的第一拍是短的 ==")
if "scheduleNextSegment(DEMO_SEGMENT_AFTER_SEND_MS)" not in confirm:
    bad("demoConfirmSent 没用短的第一拍：走到「确认发出」的判据就是框已经空了，"
        "再花一整个 8 秒去轮询一个已知事实 —— 三条开场白因此要 30 秒")
else:
    ok("确认发出之后 1.4 秒就填下一段")
if not re.search(r"fun scheduleNextSegment\(firstMs: Long\? = null\)", src):
    bad("scheduleNextSegment 不接受 firstMs：那条短的第一拍没有入口")
elif not re.search(r"mainHandler\.postDelayed\(task,\s*first\)", seg):
    bad("算出了 first 却没用它排程（还是 gap）：改了等于没改")
else:
    ok("第一拍可调，其余仍按 burstGapSeconds 轮询")
if "val gap = (config?.burstGapSeconds ?: 8).coerceAtLeast(2) * 1000L" not in seg:
    bad("轮询间隔不再是 burstGapSeconds：用户那个设置会失效")
else:
    ok("轮询间隔仍来自设置")

print("== 6. 按场清零 ==")
clr = body_of(src, "private fun clearDemoState()")
# 查完整的「撤 + 置空」两句：只查 `mainHandler.removeCallbacks(it)` 会被
# 上面几行（demoBeat / demoRestTask）的同一句骗过去 —— 那几行撤的不是这一拍。
if "demoHandBackTask?.let { mainHandler.removeCallbacks(it) }" not in clr:
    bad("clearDemoState 不撤「回主循环」那一拍：上一场拖着的那一下会在新一场"
        "开始 0.7 秒后插进来，跟新一场自己的第一步撞上")
elif "demoHandBackTask = null" not in clr:
    bad("撤了回调却没置空：`if (demoHandBackTask != null)` 会一直以为已经排上了")
else:
    ok("按场撤掉那一拍（并置空）")
if "stepAt = 0L" not in clr:
    bad("clearDemoState 不清 stepAt：新一场第一拍之前会被判成「主循环刚排过」，"
        "兜底白等一轮")
else:
    ok("stepAt 也按场清零")

print()
if fail:
    print("分条交出去之后没人接手: %d 项未通过" % fail)
    raise SystemExit(1)
print("分条交出去之后没人接手：全部通过")
