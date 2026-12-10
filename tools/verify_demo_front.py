#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""演示启动时**不许把目标 App 重置回首页** —— 否则从聊天页开演示等于白开。

## 2026-12-10 用户（720x1600 那台）

「在这个设备上，可以正常填入消息，但是无法发送」

面板日志：

    12:29:36  已通过输入法写入（未发送）
    12:29:35  提问 / 记忆
    12:29:25  演示停下：列表上有 0 行，但都没有可识别的未读标记

从 12:29:25 到 12:29:36 之间**没有**任何「已点发送」—— 因为演示已经停了。
停的原因不是发送键点不中（这台 dump 算出来是 (670,1336)，正落在紫色「发送」
按钮中心），而是演示**根本没跑进会话**：

    startDemo → bringTargetToFront → getLaunchIntent + FLAG_ACTIVITY_RESET_TASK_IF_NEEDED
    → 目标 App 被重置到根 Activity（消息列表）→ 列表上这台的红点不进无障碍树
    → listUnread 一行都不命中 → stopDemo

1080 那台能跑，只是因为它的列表角标是文字（`#tv_unread_count "1"`），程序能自己
点进去。换一台就把"必须从列表进"这个隐含前提暴露了。

## 判据

1. `bringTargetToFront` **不许**出现 `FLAG_ACTIVITY_RESET_TASK_IF_NEEDED`
   （两处启动点都算；这个 flag 的语义就是"重置到根 Activity"）。
2. 两处都必须带 `FLAG_ACTIVITY_NEW_TASK` —— 它是"把已存在的任务带到前台并
   保留栈顶"的那一半，去掉就变成每次都新建任务。
3. `startDemo` 里 `bringTargetToFront()` 必须在第一个 `batchStep()` **之前**
   （拉前台 → 再进主循环；反过来的话主循环先读的是上一页的树）。
4. 列表页两条出口都要给出「手动点进一个会话再点开始演示」这条路 ——
   从列表进不去的平台上，这是唯一能用的操作，光让用户去填 listUnread 是死路。
5. 文案不许再把 `leftOnList` 说成"列表上有 N 行"：它是**带红点的行数**，
   写成行数会让用户以为列表是空的（720 那台就是这么被误读的）。

## 反向验证（做完才算写完）

    a. 两处加回 RESET_TASK_IF_NEEDED → 第 1 项红
    b. 删掉 candidates 循环里的 NEW_TASK → 第 2 项红
    c. 把 bringTargetToFront 挪到 batchStep 之后 → 第 3 项红
    d. 两条 stopDemo 删掉「手动点进」→ 第 4 项红
    e. 文案改回「列表上有 $leftOnList 行」→ 第 5 项红
"""

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CAP = ROOT / "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"

fails = []


def check(cond, msg):
    if cond:
        print(f"  \u2713 {msg}")
    else:
        print(f"  \u2717 {msg}")
        fails.append(msg)


def strip_comments(src):
    """去掉 // 与 /* */（字符串里的不动）。

    必须剥：这个文件里我在说明"为什么不能带 RESET_TASK_IF_NEEDED"时
    把 flag 名字写进了注释 —— 不剥的话第 1 项会假红，而假红比不写判据更糟
    （下一个改代码的人会去删注释，而不是看代码）。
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
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            i += 2
            while i + 1 < n and not (src[i] == "*" and src[i + 1] == "/"):
                i += 1
            i += 2
            continue
        if c == "'":
            # char 字面量：'.' '/' 这类，跳过去，别让里面的引号打乱状态机
            j = i + 1
            while j < n and src[j] != "'":
                if src[j] == "\\":
                    j += 1
                j += 1
            out.append(src[i:j + 1])
            i = j + 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def body(src, start, end, name):
    i = src.find(start)
    if i < 0:
        print(f"  \u2717 找不到 {name}（{start}）—— 判据失效，先修判据")
        fails.append(f"{name} 不存在")
        return ""
    j = src.find(end, i + len(start))
    if j < 0:
        print(f"  \u2717 找不到 {name} 的结尾（{end}）")
        fails.append(f"{name} 结尾不存在")
        return ""
    return src[i:j]


def seq(src, needles):
    """按顺序全找到返回 None；否则返回第一个没找到的。"""
    at = 0
    for s in needles:
        i = src.find(s, at)
        if i < 0:
            return s
        at = i + len(s)
    return None


raw = io.open(CAP, encoding="utf-8").read()
code = strip_comments(raw)

print("[1] bringTargetToFront 不许把目标 App 重置回首页")
front = body(code, "private fun bringTargetToFront", "fun stopBatch", "bringTargetToFront")
check("FLAG_ACTIVITY_RESET_TASK_IF_NEEDED" not in front,
      "不带 RESET_TASK_IF_NEEDED（这个 flag 会把任务重置到根 Activity=消息列表，"
      "用户在聊天页开演示会被踢回列表，列表读不到未读就当场停）")

print()
print("[2] 两处启动点都只带 NEW_TASK")
check(front.count("FLAG_ACTIVITY_NEW_TASK") >= 2,
      f"NEW_TASK 出现 ≥2 次（实际 {front.count('FLAG_ACTIVITY_NEW_TASK')}）—— "
      "连点中那条和 candidates 那条都要带，少了就是每次都新建任务、栈顶丢失")

print()
print("[3] startDemo：先拉前台，再进主循环")
start = body(code, "fun startDemo(", "fun stopDemo(", "startDemo")
missing = seq(start, ["bringTargetToFront", "postDelayed({ batchStep() }"])
check(missing is None,
      "bringTargetToFront() 在第一个 batchStep() 之前"
      if missing is None
      else f"顺序不对：在 {missing} 之前没找到 bringTargetToFront —— "
           "主循环会先读上一页的树，然后按那一页去点")

print()
print("[4] 从列表进不去时，两条出口都要给「手动点进会话」这条路")
check(code.count("手动点进") >= 2,
      f"「手动点进」出现 ≥2 次（实际 {code.count('手动点进')}）—— "
      "listItem 没命中和角标不命中是两种故障，但出路相同：手动点进一个会话再开演示")

print()
print("[5] 文案不许把「带红点的行数」说成「列表上有 N 行」")
check('"列表上有 $leftOnList 行' not in code and "列表上有 $leftOnList 行" not in code,
      "没有「列表上有 $leftOnList 行」这种写法 —— 0 行会被读成「列表是空的」，"
      "而真相是行都命中了、只是红点不进树")
check("带红点的行：$leftOnList" in code,
      "logAuto 里写的是「带红点的行：N」")

print()
if fails:
    print(f"{len(fails)} 项不通过。")
    sys.exit(1)
print("演示启动路径自检全部通过。")
