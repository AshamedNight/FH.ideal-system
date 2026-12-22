#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""输入法顶栏显示「运行问题」判据（2026-12-22 用户需求）。

## 用户原话

「现在能不能在输入法的顶栏，就是展开的左边那个部分，如果遇到了什么运行问题可以在
  这个地方显示，避免卡住后需要回到软件查看日志」

## 这次落地的形态

- 读屏服务（CaptureService）给一行 `runProblemNote()`：
  · 从内存日志环（autoLog）由新往旧找第一条「问题行」——
    停下原因（演示停下/演示结束/演示没有开始/连点停止/连点结束/这个平台读不到会话列表）
    / 卡住告警（已经 N 秒没有任何动作、上一步超时、看不到目标界面、请手动切到目标应用）
    / 被环境打断（切到目标应用失败）；
  · 这一行时间戳超过 10 分钟 → 当过期，返回空（不把旧问题挂在顶栏）；
  · 返回一行短文案（前缀「⚠ 」），不带时间戳。
- 输入法（AutoReplyImeService）：
  · 把手行 `statusView`（展开时的左边 TextView）作为显示位；`setStatus()` 记住
    `lastStatus`，有 `lastRunProblem` 时**让给运行问题**（不被「已写入…」盖掉）；
  · 每 1.5 秒轮询一次 `runProblemNote()`（`runProblemTick`，onCreate 挂、onDestroy 撤）；
    只在内容变化时 setText，避免无谓重绘；
  · 有运行问题用醒目色，清掉后还原成 lastStatus（没有就回默认标题）。
"""
import os
import re
import sys

ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAP = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
IME = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt")

fails = []


def check(cond, msg):
    if cond:
        print("  ok   " + msg)
    else:
        fails.append(msg)
        print("  FAIL " + msg)


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def strip_comments(src):
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?m)//.*$", "", src)


def between(text, start, end, label):
    i = text.find(start)
    if i < 0:
        check(False, "找不到 " + label)
        return ""
    j = text.find(end, i + len(start))
    if j < 0:
        check(False, "找不到 " + label + " 的结尾")
        return ""
    return text[i:j]


cap = strip_comments(read(CAP))
ime = strip_comments(read(IME))

print("== 1. 读屏服务的 runProblemNote ==")
check("fun runProblemNote(" in cap, "CaptureService 有 runProblemNote()")
rpn = between(cap, "fun runProblemNote(", "private fun isProblemLine(", "runProblemNote")
check("autoLog.toList()" in rpn, "只读内存日志环（不读盘、不阻塞）")
check("isProblemLine(line)" in rpn, "用 isProblemLine 判哪行算问题")
check("RUN_PROBLEM_FRESH_MS" in rpn, "带 10 分钟过期判断（不挂旧问题）")
check('"⚠ "' in rpn and ".take(60)" in rpn, "返回一行短文案（⚠ 前缀，截到 60 字）")
check("return \"\"" in rpn, "没有问题时返回空串")

print("\n== 2. 问题行判据 ==")
ipl = between(cap, "private fun isProblemLine(", "private fun lineStampMs(", "isProblemLine")
check("PROBLEM_PREFIXES" in ipl, "isProblemLine 用 PROBLEM_PREFIXES 表")
check("没有任何动作" in ipl and "上一步超时" in ipl, "另外认「已经 N 秒没有任何动作」「上一步超时」")
check('substringAfter("] ", line)' in ipl, "比对时去掉 [HH:mm:ss] 时间戳前缀")
pre = between(cap, "PROBLEM_PREFIXES = listOf(", ")", "PROBLEM_PREFIXES")
for p in ("演示停下", "演示结束", "演示没有开始", "连点停止", "连点结束",
          "这个平台读不到会话列表", "切到目标应用失败", "看不到目标界面", "请手动切到目标应用"):
    check(f'"{p}"' in pre, "PROBLEM_PREFIXES 含「%s」" % p)

print("\n== 3. 时间戳解析 ==")
lsm = between(cap, "private fun lineStampMs(", "private fun onBatchSent(", "lineStampMs")
check("Regex(" in lsm and "(\\\\d{2}):(\\\\d{2}):(\\\\d{2})" in lsm, "行首 [HH:mm:ss] 用正则取")
check("Calendar.getInstance()" in lsm, "拼成今天的毫秒时刻")
m = re.search(r"RUN_PROBLEM_FRESH_MS\s*=\s*([0-9_ *]+)L", cap)
check(m is not None, "能从 .kt 读到 RUN_PROBLEM_FRESH_MS")
if m:
    expr = m.group(1).replace("_", "")
    check("10" in expr and "60_000" in m.group(1), "过期窗口是 10 分钟（10 * 60_000L）")

print("\n== 4. 输入法顶栏接线 ==")
check("private var lastStatus = \"\"" in ime, "记 lastStatus（最后一次 setStatus）")
check("private var lastRunProblem = \"\"" in ime, "记 lastRunProblem（上次刷到把手行的）")
check("private val runProblemTick = object : Runnable" in ime, "有 runProblemTick 轮询")
rpt = between(ime, "private val runProblemTick = object : Runnable", "private val mainHandler",
              "runProblemTick")
check("refreshRunProblem()" in rpt and "postDelayed(this, RUN_PROBLEM_POLL_MS)" in rpt,
      "tick 里刷新并按间隔排下一拍")
check("RUN_PROBLEM_POLL_MS = 1_500L" in ime, "轮询间隔 1.5 秒")
oc = between(ime, "override fun onCreate() {", "override fun onDestroy()", "onCreate")
check("postDelayed(runProblemTick" in oc, "onCreate 挂上 runProblemTick")
od = between(ime, "override fun onDestroy() {", "private fun panelSig(", "onDestroy")
check("removeCallbacks(runProblemTick)" in od, "onDestroy 撤掉 runProblemTick（不泄漏）")
ss = between(ime, "private fun setStatus(s: String) {", "private fun refreshRunProblem(", "setStatus")
check("lastStatus = s" in ss, "setStatus 先记 lastStatus")
check("lastRunProblem.isNotEmpty()" in ss and "if (lastRunProblem.isNotEmpty()) lastRunProblem else s" in ss,
      "有运行问题时把手行让给它（不被瞬时提示盖掉）")
rf = between(ime, "private fun refreshRunProblem() {", "private fun generate(", "refreshRunProblem")
check("CaptureService.instance" in rf, "从 CaptureService.instance 读")
check("CaptureService.instance ?: return" in rf,
      "读屏服务没开时直接返回（不是「运行问题」，不显示）")
check("svc.runProblemNote()" in rf, "调 runProblemNote()")
check("if (note == lastRunProblem) return" in rf, "内容没变不重绘")
check("v.text = when" in rf and "panelExpanded" in rf and "lastStatus.isNotEmpty() -> lastStatus" in rf,
      "清了就还原：lastStatus → 默认标题（看展开态）")
check("R.color.danger" in rf and "R.color.ink_soft" in rf, "有运行问题用醒目色、没有恢复常规色")
bp = between(ime, "private fun buildPanel(): View {", "if (!expanded) return root", "buildPanel")
check("panelExpanded = expanded" in bp, "buildPanel 记下当前展开态")
check("lastRunProblem = \"\"" in bp, "建面板时清 lastRunProblem（新面板先按无问题画，下一拍再顶上去）")

print("\n== 5. 纯逻辑复算：哪些日志行会被当成「运行问题」（前缀表从 .kt 读）==")
m = re.search(r"PROBLEM_PREFIXES = listOf\((.*?)\)", cap, re.S)
pref = re.findall(r'"([^"]+)"', m.group(1)) if m else []
check(len(pref) >= 6, "能从 .kt 读到 PROBLEM_PREFIXES（%d 条）" % len(pref))

def is_problem(line):
    body = line.split("] ", 1)[1] if "] " in line else line
    if any(body.startswith(p) for p in pref):
        return True
    if body.startswith("已经 ") and "没有任何动作" in body:
        return True
    return "上一步超时" in body

cases = [
    ("[14:20:01] 演示结束：BOSS 搜索已到本场上限 30 个（本场已打招呼 30 个）", True, "演示结束 → 是问题"),
    ("[14:20:02] 演示停下：找不到返回按钮（回结果列表）", True, "演示停下 → 是问题"),
    ("[14:20:03] 演示没有开始：\\n · BOSS 直聘：今天已打招呼 50/50 个", True, "演示没有开始 → 是问题"),
    ("[14:20:04] 已经 30 秒没有任何动作", True, "静默告警 → 是问题"),
    ("[14:20:05] 上一步超时（21 秒没有回调），已强制复位，继续往下走", True, "上一步超时 → 是问题"),
    ("[14:20:06] 看不到目标界面：前台是「com.android.launcher3」", True, "看不到目标界面 → 是问题"),
    ("[14:20:07] 演示：BOSS 搜索 —— 已点「立即沟通」：「销售」", False, "正常进度 → 不是问题"),
    ("[14:20:08] 已写入：你好呀", False, "普通日志 → 不是问题"),
    ("[14:20:09] 演示：BOSS 接续上一场 —— 已打过招呼 17 个", False, "接续提示 → 不是问题（还在跑）"),
]
for line, want, label in cases:
    got = is_problem(line)
    check(got == want, f"{label}（got={got}）")

print()
if fails:
    print("输入法顶栏运行问题判据 %d 项不通过。" % len(fails))
    sys.exit(1)
print("输入法顶栏运行问题判据全部通过。")
