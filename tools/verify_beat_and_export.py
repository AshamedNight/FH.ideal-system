#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
「这 44 秒是代码卡住，还是进程被系统限速？」+「完整日志怎么拿回来」两条接缝。

## 真机事实（2026-12-12 12:42，OPPO R15 / ColorOS 7.1 / 1080x2280）

面板只剩四行：

    [12:42:31] 演示：已经 44 秒没有任何动作（这次没有在等发送确认，也没有排着下一条）
    [12:41:47] 对方插话：丢掉还没发的分段，按新话重新生成
    [12:41:34] 演示：已发出 3/200 条（消息区出现了刚写的那句）
    [12:41:31] 已点发送（第 3/200 条，按坐标点（979,1802）），等平台确认…

**发送本身是好的**（点 979,1802 命中了，3 秒后确认）。问题在那 44 秒静默，而
「44 秒没有任何动作」有两种成因，处理方式相反：

  · 逻辑卡住（某个出口忘了排下一步）→ 改代码；
  · 进程被系统限速/冻结（没小窗、整屏切走、省电没放开）→ **改代码没用**。

区分它们只需要一个数：心跳固定每 15 秒跳一次。若 `now - lastBeatAt` 也是 44 秒，
说明 `postDelayed` 被拖住了，"没人排下一步"这个解释当场作废。

## 四道接缝

1. 只有 `lastLogAt`（多久没推进）而没有 `lastBeatAt`（心跳自己按时没有）→ 永远分不开；
2. 心跳间隔不用"上一次心跳"，而用 `lastLogAt` → 又变回同一个数，等于没加；
3. `clearDemoState` 不清 `lastBeatAt` → 下一场开场先弹一行「晚了 600 秒」的假告警；
4. 面板只画 4 行，完整日志在 `filesDir/log/run-*.log` 里却**没有导出入口**
   （`RunLog.files()` 写好了没人调）→ 排查只能靠用户截图，永远缺前因。
"""
import os
import re

ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")
CS = os.path.join(J, "capture", "CaptureService.kt")
SA = os.path.join(J, "ui", "SettingsActivity.kt")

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


def body_of(src, header, max_len=40000):
    """`max_len` 只是防失控的上限，**不能当窗口用**：原来 6000，而 `demoDoSend`
    一直在长，配对没走完就被截断 —— 下半段的判据会静默变成"看不见"，
    2026-12-13 就因为函数涨了 40 行、`1_200L` 被挤出 6000 而误报"还是 2.5 秒"。"""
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


cs = strip_comments(read(CS))
sa = strip_comments(read(SA))

# ---- 1. lastBeatAt 是一个独立的数 ----
print("== 1. 心跳间隔用「上一次心跳」，不是「上一次日志」 ==")
if re.search(r"private var lastBeatAt\s*=\s*0L", cs):
    ok("有独立的 lastBeatAt 字段")
else:
    bad("没有 lastBeatAt：只剩 lastLogAt 一个数，分不开「逻辑卡住」和「被限速」")

beat = body_of(cs, "private fun armDemoHeartbeat(")
if not beat:
    bad("找不到 armDemoHeartbeat")
else:
    if re.search(r"val beatGap = if \(lastBeatAt > 0L\) now - lastBeatAt else 0L", beat):
        ok("beatGap = now - lastBeatAt（上一跳到现在）")
    else:
        bad("beatGap 不是用 lastBeatAt 算的 —— 又变回 lastLogAt，等于没加")
    if re.search(r"beatGap[^\n]*\n[^\n]*lastBeatAt = now", beat) or "lastBeatAt = now" in beat:
        ok("算完就更新 lastBeatAt（否则每跳都是累计值）")
    else:
        bad("没有更新 lastBeatAt：下一跳算出来的是「从开场到现在」")
    if re.search(r"beatGap > DEMO_HEARTBEAT_MS \* 2", beat):
        ok("心跳被拖长就单独写一行（排着下一条时不被告警分支挡住）")
    else:
        bad("没有「心跳晚了」这条判据：静默发生在计划间隔里时还是看不出来")
    if "心跳自己" in beat:
        ok("告警行里带上心跳间隔（一句话就能分因）")
    else:
        bad("告警行没写心跳间隔：用户截图还是看不出是哪种")

# ---- 2. 开场不许带着上一场的间隔 ----
print("== 2. clearDemoState 清零 lastBeatAt ==")
clear = body_of(cs, "private fun clearDemoState(")
if not clear:
    bad("找不到 clearDemoState")
elif "lastBeatAt = 0L" in clear:
    ok("按场清零（不会一开场就弹「晚了 600 秒」的假告警）")
else:
    bad("clearDemoState 没清 lastBeatAt：上一场结束到这一场开始的时间会被算成心跳延迟")

# ---- 3. 确认轮询从 2.5 秒压到 1.2 秒 ----
print("== 3. 「已点发送 → 确认」不再固定等 2.5 秒 ==")
send = body_of(cs, "private fun demoDoSend(")
if 'demoAfterTap(attempt) }, 1_200L' in send:
    ok("1.2 秒就回看（每发一条省 1.3 秒，是真机上「发送慢」的一部分）")
else:
    bad("确认还是 2.5 秒：用户每发一条都要白等这 1.3 秒")
if "demoAfterTap(attempt) }, 2_500L" in send:
    bad("2.5 秒那条还在（两条会各排一次确认）")
if "demoPolls" not in cs:
    bad("提前回看却没有「多看两拍」的兜底 —— 会变成「没发出去又点一次」")

# ---- 4. 完整日志要有导出入口 ----
print("== 4. 设置页能导出运行日志（面板只有 4 行） ==")
for token, why in (
    ("REQ_EXPORT_RUNLOG = 4002", "独立请求码"),
    ("RunLog.tail(this, 6000)", "真的读 RunLog 的完整日志"),
    ('"导出运行日志") { exportRunLog() }', "界面上有入口（且确实接着 exportRunLog）"),
    ("AutoReply-runlog-", "导出的文件名能认出来"),
):
    if token in sa:
        ok("有" + why)
    else:
        bad("缺" + why + "（token=" + token + "）")
if re.search(r"if \(requestCode != REQ_EXPORT_CHATLOG && requestCode != REQ_EXPORT_RUNLOG\) return", sa):
    ok("onActivityResult 同时认两个请求码（两条导出共用落盘代码）")
else:
    bad("onActivityResult 只认聊天记录 → 运行日志选了位置也不会写盘")
if re.search(r'requestCode == REQ_EXPORT_RUNLOG', sa):
    ok("提示文案分得开（否则用户不知道导的是哪一份）")
else:
    bad("两条导出的提示文案没分开")

print()
if fail:
    print("verify_beat_and_export: %d 项未通过" % fail)
    raise SystemExit(1)
print("verify_beat_and_export: 全部通过")
