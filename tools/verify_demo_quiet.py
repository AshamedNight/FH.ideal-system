#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
「30 秒没有任何动作」这句告警，自己把静默计时清零了。

## 真机事实（2026-12-12 20:24，新设备 / 1080x2280）

面板四行全是同一句（读数逐条往下换）：

    [20:24:40] 演示：已经 30 秒没有任何动作（…心跳自己 15 秒才跳一次，应 15 秒）
    [20:24:10] 演示：已经 35 秒没有任何动作（…心跳自己 16 秒才跳一次，应 15 秒）
    [20:23:34] 演示：已经 30 秒没有任何动作（…）
    [20:23:04] 演示：已经 37 秒没有任何动作（…）

三条事实叠在一起才看得出问题：

  · **心跳间隔正常**（15/16 秒，应 15 秒）→ 进程没被限速，`postDelayed` 没被拖住；
  · 读数在 30~37 秒之间来回晃，**不是一路涨到几分钟**；
  · 一条「重新接上（回主循环）」都没有 —— 而那道兜底就写在告警下面。

原因在 `logAuto` 里：它每次都 `lastLogAt = now`。而静默计时用的正是
`now - lastLogAt`。于是：

    静默 30 秒 → 告警自己写一行日志 → 计时归零 → 心跳跳两下 → 又 30 秒 → 再告警

告警阈值 30 秒、兜底阈值 45 秒，**计时永远到不了 45 秒**：那道
「谁都没排下一步就自己接上」的兜底从加进来的那天起一次都没跑过。
告警在报告静默，其实自己在结束静默。

## 判据守什么

1. 静默计时是**独立的一个数**（`demoQuietSince`），不从 `lastLogAt` 推；
2. 「有事在等」（排程 / 冷却 / 等粘贴）时归零 —— 否则冷却期会被当成静默；
3. 告警文案里的状态可查证，不许写死「这次没有在等发送确认」；
4. 兜底还在，且排除等粘贴 / 冷却 / 排程；
5. 兜底前先销两笔账（`autoRunning` / `demoPendingSend`）—— 不销就是"接上也白接"；
6. 按场清零；
7. 落盘那行同时写 idle（多久没写日志）与 quiet（多久没推进）。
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


def body_of(src, header, max_len=9000):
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
hb = body_of(src, "private fun armDemoHeartbeat()")
if not hb:
    bad("armDemoHeartbeat 不存在")
    print("\nheartbeat quiet: 1 项未通过")
    raise SystemExit(1)

print("== 1. 静默计时必须是独立的一个数 ==")
if not re.search(r"private var demoQuietSince\s*=\s*0L", src):
    bad("没有 demoQuietSince：静默计时只能又回到 lastLogAt，"
        "而告警自己会把它清零 —— 45 秒的兜底永远轮不到")
else:
    ok("有独立的 demoQuietSince 字段")
# 错法长这样：val idle = now - lastLogAt
m = re.search(r"val (\w+)\s*=\s*now\s*-\s*lastLogAt", hb)
if m:
    bad("心跳里还有 `val %s = now - lastLogAt`：这个数被 logAuto 自己刷新，"
        "拿它判静默 = 边喊边把证据抹掉（真机上表现为 30/35/30/37 来回晃）" % m.group(1))
else:
    ok("心跳里没有从 lastLogAt 推静默时长")
if "val idle = if (demoQuietSince == 0L) 0L else now - demoQuietSince" not in hb:
    bad("idle 不是从 demoQuietSince 算的（要么没接上，要么又换回了日志时间）")
else:
    ok("idle = now - demoQuietSince（多久什么都没在等）")

print("== 2. 「有事在等」不算静默 ==")
if not re.search(r"val waiting = planned \|\| demoPasteUntil != 0L \|\| demoCoolStart != 0L", hb):
    bad("没有把「排程 / 冷却 / 等粘贴」归到 waiting：冷却 4~20 秒才看一次，"
        "会被当成静默，每 30 秒喊一次假告警")
else:
    ok("waiting = 排程 / 等粘贴 / 冷却")
head = hb[hb.find("val waiting"):]
head = head[:head.find("traceBeat")] if "traceBeat" in head else head
if "demoQuietSince = 0L" not in head:
    bad("waiting 时不归零 demoQuietSince：冷却结束后会带着一长段旧静默直接触发兜底")
else:
    ok("有事在等就归零（冷却 / 粘贴结束不会立刻被判静默）")

print("== 3. 告警里的状态要能查证 ==")
if "这次没有在等发送确认" in hb:
    bad("告警文案还在写死「这次没有在等发送确认」—— 它根本没查那个变量；"
        "真机上如果正是「待确认」卡住，这句话会把排查方向直接带偏")
else:
    ok("不再写死「没有在等发送确认」")
# 2026-12-13：告警和「接上」合成了一道闸 —— 只在真要接上的那一次写一行。
# 所以状态要从**兜底那段**里找，而不是找一句单独的告警。
ann = hb[hb.find("DEMO_STALL_RECOVER_MS"):]
ann = ann[:ann.find("return")] if "return" in ann else ann
for token, why in (
    ("待确认=$wasPending", "待确认"),
    ("生成中=$autoRunning", "生成中"),
    ("排程=$planned", "排程"),
):
    if token not in ann:
        bad("接上那行没带「%s」的实测值：一张截图分不清卡在哪" % why)
if all(t in ann for t in ("待确认=$wasPending", "生成中=$autoRunning", "排程=$planned")):
    ok("接上那行带 排程 / 待确认 / 生成中 三个实测状态")
if "45 秒" in hb:
    bad("心跳里还写着「45 秒还这样会自动接上」：阈值已经是 DEMO_STALL_RECOVER_MS，"
        "硬写一个数会让日志和代码对不上")
else:
    ok("文案不再硬写秒数（跟着 DEMO_STALL_RECOVER_MS 走）")

print("== 4. 兜底还在，且排除该排除的 ==")
if "DEMO_STALL_RECOVER_MS" not in hb:
    bad("心跳里没有用 DEMO_STALL_RECOVER_MS：定义了也没接线")
else:
    i = hb.find("DEMO_STALL_RECOVER_MS")
    j = hb.rfind("if (", 0, i)
    cond = hb[j:i] if j >= 0 else ""
    # 条件里必须有这些：等粘贴、冷却、排程、生成中、主循环刚排过下一拍。
    # 少一条就会把「正在等的那段」当成卡住，拉去 batchStep。
    for token, why in (
        ("demoPasteUntil == 0L", "等手动粘贴"),
        ("demoCoolStart == 0L", "冷却"),
        ("demoCoolTask == null", "冷却的任务还在"),
        ("!planned", "排着下一条"),
        ("!generating", "这一代还在算"),
        ("!stepFresh", "主循环刚排过下一拍"),
    ):
        if token not in cond:
            bad("兜底没排除「%s」：那段本来就在等，会被每 20 秒拉去 batchStep" % why)
    if all(t in cond for t in ("demoPasteUntil == 0L", "demoCoolTask == null", "!planned",
                               "!generating", "!stepFresh")):
        ok("兜底条件：等粘贴 / 冷却 / 排程 / 生成中 / 自己刚排过 全排除")
    if "stepAt" not in hb or "STEP_FRESH_MS" not in hb:
        bad("stepFresh 不是从 stepAt 推出来的：主循环 800ms 的重试循环会被当成"
            "「没人排下一步」，于是两条 batchStep 抢着跑")
    else:
        ok("stepFresh 认主循环自己排的那一拍")
    if "batchStep()" not in hb[i:]:
        bad("兜底只写日志、不接下一步：喊了一声继续卡着")
    else:
        ok("兜底真的接下一步")

print("== 5. 接上之前先销两笔账（否则接上也白接） ==")
tail = hb[hb.find("DEMO_STALL_RECOVER_MS"):]
# 查**完整分支**，不查名字存在：`if (stuckAuto && false) autoRunning = false`
# 也能让 "autoRunning = false" 这个子串成立 —— 那样判据永远是绿的。
# 2026-12-12 反向验证就是这么抓到假绿的（Q5 / Q6 两向）。
if not re.search(r"if \(stuckAuto\)\s*autoRunning = false", tail):
    bad("兜底不清 autoRunning（或条件被短路）：卡在「上一步没回来」时，"
        "batchStep 一进 runAuto 就被 `if (autoRunning) ... return` 静默退回，等于没接")
elif "val stuckAuto = autoRunning &&" not in tail:
    bad("stuckAuto 不是从 autoRunning 推出来的：清的可能是个无关的开关")
elif "AUTO_STUCK_TIMEOUT_MS" not in tail:
    bad("清 autoRunning 时没看 AUTO_STUCK_TIMEOUT_MS：刚排上的一步会被误判成卡住")
else:
    ok("autoRunning 超时才复位（没超时说明人家还在跑）")
if not re.search(r"if \(wasPending\)\s*demoPendingSend = false", tail):
    bad("兜底不清 demoPendingSend（或条件被短路）：点了发送之后那条链断了"
        "（demoAfterTap 最长 5.2 秒），20 秒后仍然挂着「待确认」，主循环永远不接手")
elif "val wasPending = demoPendingSend" not in tail:
    bad("没先把待确认记下来就清：接上之后日志里看不出它原本是卡在哪一笔账上")
else:
    ok("demoPendingSend 也销账（并留了原值给日志）")

print("== 6. 按场清零 ==")
clr = body_of(src, "private fun clearDemoState()")
if "demoQuietSince = 0L" not in clr:
    bad("clearDemoState 不清 demoQuietSince：下一场第一次心跳就会算出"
        "「已经静默十几分钟」，立刻一条假告警 + 一次假接上，把真日志挤掉")
elif "demoStallRecoveries = 0" not in clr:
    bad("clearDemoState 不清 demoStallRecoveries：新一场第一句就是"
        "「本场第 5 次自动接上」，看着像一直在坏")
else:
    ok("按场清零（静默起点 + 接上次 数）")

print("== 7. 落盘那行要能分开两种静默 ==")
tb = body_of(src, "private fun traceBeat(")
if "quiet=" not in tb:
    bad("traceBeat 没写 quiet：导出的日志里只有「多久没写日志」，"
        "而「日志在滚、业务没动」恰恰是这次真机的形态")
elif "idle=" not in tb:
    bad("traceBeat 丢了 idle：两种静默都看不出差别")
else:
    ok("落盘同时写 idle 与 quiet")
if "traceBeat(now - lastLogAt, idle, planned)" not in hb:
    tb_call = re.search(r"traceBeat\([^)]*\)", hb)
    bad("traceBeat 调用没把 idle 传进去：签名改了、值没传（%s）"
        % (tb_call.group(0) if tb_call else "没找到调用"))
else:
    ok("调用处传的是 idle")

print("== 8. 「在等上一步」也不许静默 ==")
ra = body_of(src, "private fun runAuto(")
if not ra:
    bad("runAuto 不存在")
elif "noteStepWait(" not in ra:
    bad("runAuto 被「上一轮还没回来」挡住时又是裸 return：这条出口一行日志都不写，"
        "面板上和「没人排下一步」长得一模一样 —— 2026-12-12 那四条告警就是这么来的")
elif "config ?: run {" not in ra or "配置读不到" not in ra:
    bad("runAuto 里配置读不到时还是裸 return：演示会停在「生成」这一步，一个字都不说")
else:
    ok("两条静默出口都留痕（等上一步 / 配置读不到）")

print()
if fail:
    print("heartbeat quiet: %d 项未通过" % fail)
    raise SystemExit(1)
print("心跳静默计时：全部通过")
