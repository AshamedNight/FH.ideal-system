#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
「多发开场白跨重启续发」这条链路的接线检查。

## 为什么需要它

这套东西的每一处接缝都**编译能过、CI 全绿、运行不报错**，只是行为不对：

1. 续发分支要是写在 `!iSaidAlready` 那道门**里面**，它永远进不去 ——
   而续发的定义恰恰是"我已经说过话"。放错位置，功能等于没做。
2. `greetingIndex` 少传一层，游标永远记成第 0 条 →
   下次进来把已经填过的那条**再填一遍**。
3. `DraftQueue` 不记序号，自动填第 2 条时游标不动 → 同上，重复填。
4. 会话标识算法和 SentTracker 不一致 → 换个人也被当成同一个会话，
   把 A 的开场白接到 B 身上。
5. 游标不落盘（只在内存）→ 退出 App 就失效，正是这次要修的原始问题。
6. 冷却被改小 → "对方不回连甩三条"，是整套行为里最像脚本的一种。

所以这里逐条对名字、对顺序、对阈值。
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")


def path(*parts):
    return os.path.join(J, *parts)


ENGINE = path("core", "llm", "ReplyEngine.kt")
FLOW = path("core", "guard", "ReplyFlow.kt")
RUNNER = path("platform", "ReplyRunner.kt")
CAPTURE = path("capture", "CaptureService.kt")
PROGRESS = path("core", "guard", "GreetingProgress.kt")
QUEUE = path("core", "guard", "DraftQueue.kt")
IME = path("ime", "AutoReplyImeService.kt")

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


eng = read(ENGINE)
flow = read(FLOW)
runner = read(RUNNER)
cap = read(CAPTURE)
prog = read(PROGRESS)
queue = read(QUEUE)
ime = read(IME)

# ---- 1. 续发分支必须在 !iSaidAlready 之前 ------------------------------------
# 匹配完整条件而不是 `greetingPart >= 0`：后者在注释里、在别的分支里都会出现，
# 只查它等于查了个空气（这条检查第一版就是这么假绿的）。
resume_at = eng.find("if (greetAllowed && config.greetingMulti && greetingPart >= 0)")
gate_at = eng.find("if (greetAllowed && !iSaidAlready && peerOpenedWithGreeting)")
if resume_at < 0:
    bad("ReplyEngine 里没有续发分支（if greetAllowed && greetingMulti && greetingPart >= 0）")
elif gate_at < 0:
    bad("ReplyEngine 里找不到 !iSaidAlready 那道门（改名了？）")
elif resume_at > gate_at:
    bad("续发分支写在了「我已经说过话就不进」的门**里面** —— 它永远进不去")
else:
    ok("续发分支在 iSaidAlready 门之前（这正是它的场景）")

# ---- 2. greetingTotal / greetingIndex 透传三层 -------------------------------
# 查的是**赋值链**，不是字段名有没有出现：
# 少传一层不会报错，只会让游标永远记第 0 条，下次重复填。
chain = [
    ("ReplyEngine 返回", eng, "greetingIndex = greetingPart"),
    ("ReplyEngine 首次填", eng, "greetingIndex = 0"),
    ("ReplyFlow 透传", flow, "greetingIndex = draftRes.greetingIndex"),
    ("ReplyRunner 落游标", runner, "outcome.greetingIndex"),
]
missing = [(n, s) for n, src, s in chain if s not in src]
if missing:
    for n, s in missing:
        bad("%s 少了 `%s` —— 游标会记错条目" % (n, s))
else:
    ok("greetingIndex 四段赋值链完整")

for name, src in (("ReplyEngine", eng), ("ReplyFlow", flow)):
    if "greetingTotal: Int" not in src:
        bad("%s 没有 greetingTotal 字段 —— 调用方拿不到「这一套几条」，游标记不起来" % name)
if "greetingTotal" in eng and "greetingTotal" in flow and "outcome.greetingTotal" in runner:
    ok("greetingTotal 三层都透传了")

# ---- 3. DraftQueue 带序号，且 fillNextSegment 在 poll 前读 --------------------
if "fun greetingIndex()" not in queue:
    bad("DraftQueue 没有 greetingIndex() —— 自动填下一段时游标不会推进")
elif "greetNext" not in queue:
    bad("DraftQueue 没记 greetNext")
else:
    ok("DraftQueue 带开场白序号")

i_read = cap.find("DraftQueue.greetingIndex()")
i_poll = cap.find("DraftQueue.poll()", i_read if i_read > 0 else 0)
if i_read < 0:
    bad("CaptureService.fillNextSegment 没读 DraftQueue.greetingIndex()")
elif i_poll < 0 or i_poll < i_read:
    bad("fillNextSegment 先 poll 后读序号 —— poll 已经把它推到下一条了，会错位一格")
else:
    ok("fillNextSegment 在 poll 之前读序号")

# ---- 4. 会话标识与 SentTracker 同一套算法 -----------------------------------
# 三处都应该是「昵称，读不到就用会话首条消息的前 12 字」
tracker = read(path("core", "guard", "SentTracker.kt"))
pat = r"take\(12\)"
n_cap = len(re.findall(pat, cap))
n_runner = len(re.findall(pat, runner))
n_track = len(re.findall(pat, tracker))
if n_cap >= 2 and n_runner >= 1 and n_track >= 1:
    ok("会话标识三处都用 peer.ifEmpty{ 首条消息.take(12) }")
elif n_track == 0:
    bad("SentTracker 里没有 take(12) —— 会话标识算法被改了，游标会串人")
else:
    bad(
        "会话标识算法不一致（CaptureService %d 处、ReplyRunner %d 处、SentTracker %d 处）"
        % (n_cap, n_runner, n_track)
    )

# ---- 5. 游标必须落盘，不能只在内存 ------------------------------------------
if "getSharedPreferences" not in prog:
    bad("GreetingProgress 没落盘 —— 退出 App 就失效，等于没做")
elif "fun mark(" not in prog or "fun resumeIndex(" not in prog:
    bad("GreetingProgress 缺 mark / resumeIndex")
else:
    ok("游标落盘（SharedPreferences），有 mark + resumeIndex")

# ---- 6. 冷却阈值不许被改小 ---------------------------------------------------8 分钟是"给对方回话机会"的下限
m = re.search(r"MIN_GAP_MS\s*=\s*([0-9_]+)\s*\*\s*([0-9_]+)", prog)
if not m:
    m2 = re.search(r"MIN_GAP_MS\s*=\s*([0-9_]+)L?", prog)
    mins = int(m2.group(1)) / 60000.0 if m2 else 0
else:
    mins = int(m.group(1).replace("_", "")) * int(m.group(2).replace("_", "")) / 60000.0
if mins < 5:
    bad("MIN_GAP_MS 只有 %.1f 分钟 —— 低于 5 分钟就是「对方不回连甩三条」" % mins)
else:
    ok("补发冷却 %.0f 分钟（够对方回话）" % mins)

# ---- 7. 两条填充路径都要推进游标 --------------------------------------------
if "GreetingProgress(service)" not in runner.replace(" ", ""):
    bad("ReplyRunner.deliver 没落游标 —— 第一次填完就退出，后面接不上")
if "GreetingProgress(this)" not in cap.replace(" ", ""):
    bad("CaptureService 没落游标 —— 自动填第二段时游标不动，会重复填")
if "greetStart" not in runner and "greetStart" not in ime:
    bad("DraftQueue.reset 没传 greetStart —— 队列不知道自己是开场白的第几条")
else:
    ok("两条填充路径（首次 / 自动下一段）都推进游标")

print()
if fail:
    print("  开场白续发：%d 处接缝对不上" % fail)
    raise SystemExit(1)
print("  开场白续发：接缝全部对上")
