#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""草稿进了剪贴板之后：**手动粘贴也要能发出去**（停在这一页等你粘）。

## 2026-12-08 真机（用户截图）

    10:40:16  平台清空了输入框 —— 不重新生成，把同一句再写一遍（第 2/2 次）
    10:40:16  平台把刚写进去的那句清空了（250ms 内）—— 不点空框，把同一句重写
    10:40:12  平台清空了输入框 —— 不重新生成，把同一句再写一遍（第 1/2 次）
    10:40:12  平台把刚写进去的那句清空了（250ms 内）—— 不点空框，把同一句重写
    …然后面板就停在 10:40:16，一直到用户截图时（10:42）都没有新的一行。
    用户已经把草稿手动粘进输入框（框里一整句、发送键亮着），程序不点发送。

用户的原话：「因为剪切板被清空导致卡住，即便手动粘贴进了剪切板还是会停止自动发送」。

上一版（c32e423）做的是"一条救不回来就跳过这一条、本场继续"。两个缺口：

1. **跳过 = 走人**。用户随后把草稿粘进输入框时，这条已经不在"当前草稿"里了，
   心跳的救援又要求"框里有字"，而它是**先置 `demoRescued = true` 再去试**——
   试的那一下框还是空的，标记就烧掉了；之后用户真粘好了，条件 `!demoRescued`
   永远为假。**手动粘贴再也不会有任何反应。**
2. **没有任何东西兜底**。三个定时器全空、也没有草稿在等发送时，
   演示还开着却谁都不会再叫它（本次真机就是这样：一行"卡住"的告警都没触发）。

## 判据分六段

1. `demoAwaitPaste` 是"留不住"之后的唯一去处：先写一次日志说明在等什么，
   然后每 3 秒看一眼框里，**看到这句就点发送**，等满 90 秒才 `demoSkipDraft`。
2. 四个「救不回来」的出口（IME 回调 / 两条等待链 / 点发送时框空）都过它，
   而且分支体里**不许有** `demoSkipDraft(`——直接走人正是本次的根因。
3. 心跳的"救一次"标记只在**真的接手之后**才置位（顺序判据，不是存在判据）。
4. 心跳的最后一道网：演示还开着、三个定时器全空、45 秒没动作 → 自己接上。
   等待手动粘贴期间不算"卡住"（`demoPasteUntil == 0L` 是前提）。
5. 读不到输入框内容的平台：用**输入法的剪贴板**（默认输入法才有这个权限）
   证明"框里这句就是我们写的那句"，才敢按形状点发送。
6. 面板：日志一变就重画，**不再按 `busy` 过滤** —— 演示停下的那一行
   （"为什么停"）是 `demoActive` 变 false 之后才写进去的。
7. 分条定时器（`scheduleNextSegment`）在等粘贴期间**只等不写**：那段时间"框是空的"
   不是"上一段发出去了"，而是"平台刚把草稿清掉、用户还没粘"。

## 反向验证（写完必须做，否则等于没写）

    a. 把 `demoAwaitPaste` 的轮询改成 `demoSkipDraft` → 又变成"粘了也没人发"
    b. 四个出口换回 `demoSkipDraft(` → 第 2 段变红
    c. 心跳把 `demoRescued = true` 挪到 `demoSendWhatIsThere(` 之前 → 第 3 段变红
    d. 心跳自愈的条件里去掉 `demoPasteUntil == 0L` → 等粘贴期间被自愈拉走（第 4 段红）
    e. 删掉剪贴板证据分支（`clipboardDraft(`）→ 第 5 段红
    f. 面板把 `if (v != seenNotes)` 换回 `if (busy && v != seenNotes)` → 第 6 段红
    g. 分条定时器删掉 `demoPasteUntil` 让路 → 第 7 段红（用户粘进来的那句被下一段顶掉）
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from verify_assistant_greeting import read, strip_comments, func_body  # noqa: E402
from verify_demo_cool import block_after, seq  # noqa: E402

CAP = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
IME = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt")
MAIN = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/ui/MainActivity.kt")
MOCK = os.path.join(ROOT, "mockplatform/src/main/java/com/mock/chat/MainActivity.kt")

fails = []


def ok(msg):
    print("  ✓ " + msg)


def bad(msg):
    fails.append(msg)
    print("  ✗ " + msg)


def main():
    raw = read(CAP) if os.path.exists(CAP) else ""
    cap = strip_comments(raw)
    ime = strip_comments(read(IME)) if os.path.exists(IME) else ""
    mainkt = strip_comments(read(MAIN)) if os.path.exists(MAIN) else ""
    mock = strip_comments(read(MOCK)) if os.path.exists(MOCK) else ""
    if not cap:
        bad("读不到 CaptureService.kt")
        print()
        sys.exit(1)

    # ------------------------------------------------------- 1. 等粘贴这个状态
    print("== 1. 「留不住」之后停在这一页等手动粘贴 ==")
    aw = func_body(cap, "demoAwaitPaste") or ""
    poll = func_body(cap, "pollPasteWait") or ""
    if not aw:
        bad("没有 demoAwaitPaste：草稿留不住就只剩「跳过」或「整场停」两条路")
    else:
        if "DEMO_PASTE_WAIT_MS" not in aw:
            bad("等粘贴没有时限：会一直停在这一页，用户以为程序死了")
        elif "if (demoPasteUntil != 0L) return" not in aw:
            # 本机实测：两条等待链在同一时刻都调进来，各起一轮轮询 →
            # 同一句话被点两次发送；先到期的那条跳过后，后到期的那条又在
            # **下一个会话**上重开一次 90 秒等待（一条草稿留不住变成卡两分半）。
            bad("等粘贴没有「已经在等就别再开一条」的守卫：两条链会各点一次发送、"
                "并在跳过后于下一个会话上重开等待")
        elif "++demoPasteSeq" not in aw or "pollPasteWait(" not in aw:
            bad("等粘贴没走带编号的轮询：跳过/换会话之后旧轮询照样会到点，跑在别人头上")
        elif "DEMO_PASTE_POLL_MS" not in poll:
            bad("轮询里没有间隔：只写一次日志，之后再也不看框里")
        elif "token != demoPasteSeq" not in poll:
            bad("轮询不认编号：作废之后还会继续跑（在下一个会话上点发送）")
        elif "demoSendWhatIsThere(" not in poll:
            bad("等粘贴期间不点发送：用户粘进去了也没人发（本次真机的原话）")
        elif "quiet = true" not in poll:
            bad("轮询没有安静模式：框里没字/不是我们那句会每 3 秒刷一行日志")
        elif "demoSkipDraft(" not in poll:
            bad("等不到就永远不会走：这一条会把整场演示钉在这里")
        elif "batchStep()" in aw or "runAuto(" in aw or "batchStep()" in poll or "runAuto(" in poll:
            bad("等粘贴里出现 batchStep/runAuto：那会重新生成一条新话术（重复生成）")
        elif seq(poll, "demoSendWhatIsThere(", "demoSkipDraft(") is not None:
            bad("顺序反了：必须先「看到这句就发」，等不到才跳过")
        else:
            ok("demoAwaitPaste：一轮一编号 → 每 3 秒看框里 → 有这句就发 → 等不到才跳过")

    # 作废点：跳过 / 发出确认 / 停止 / 开新一场 都必须关掉这扇门。
    for fn, why in (
        ("demoSkipDraft", "跳过这一条"),
        ("demoConfirmSent", "这一条已经发出去"),
        ("demoDoSend", "已经点了发送"),
        ("clearDemoState", "停止/开新一场"),
        ("startDemo", "开始演示"),
    ):
        b = func_body(cap, fn) or ""
        if not b:
            bad("%s 不存在" % fn)
        elif "cancelPasteWait()" not in b:
            bad("%s 里没有 cancelPasteWait：%s 之后还排着的轮询会跑在下一个会话上" % (fn, why))
        else:
            ok("%s：%s → 作废等粘贴的轮询" % (fn, why))

    # ------------------------------------------------------- 2. 四个出口
    print("== 2. 所有「救不回来」的出口都先停下来等粘贴 ==")
    # (函数, 分支锚点, 允许没有分支锚点)
    outs = [
        ("onImeDraftCleared", "if (!demoReplayDraft(", False),
        ("demoAwaitFill", "draft.isEmpty() ->", True),
        ("demoAwaitRowText", "NodeQuery.InputRowTail.NO_SEND ->", True),
        ("demoDoSend", "draft != null && draft.isEmpty()", True),
    ]
    for fn, anchor, need_branch in outs:
        body = func_body(cap, fn) or ""
        if not body:
            bad("%s 不存在：这个出口被改掉了？" % fn)
            continue
        scope = block_after(body, anchor) if need_branch else body
        if not scope:
            bad("%s 里取不到「救不回来」那一段（大括号配对失败 / 锚点变了）" % fn)
            continue
        if "demoAwaitPaste(" not in scope:
            bad("%s：救不回来就直接走人 —— 用户手动粘贴的那一句再也没人发" % fn)
        elif "demoSkipDraft(" in scope:
            bad("%s：还留着 demoSkipDraft 的直接出口（跳过 = 走人，粘贴就白粘了）" % fn)
        else:
            ok("%s：救不回来 → 停在这一页等粘贴" % fn)

    # ------------------------------------------------------- 3. 救援标记只在接手后置位
    print("== 3. 心跳的「救一次」标记：真的接手之后才记 ==")
    hb = func_body(cap, "armDemoHeartbeat") or ""
    if not hb:
        bad("armDemoHeartbeat 不存在")
    elif "demoSendWhatIsThere(" not in hb:
        bad("心跳没有兜底：某个出口忘了排下一步时，框里那句永远没人发")
    elif "demoRescued = true" not in hb:
        bad("心跳兜底没有「一条草稿只救一次」的标记：可能每 15 秒点一次发送")
    elif hb.find("demoRescued = true") < hb.find("demoSendWhatIsThere("):
        # 2026-12-08 真机的根因：标记先置、试探在后 —— 试探那一下框还是空的，
        # 标记就烧掉了，用户几十秒后真粘好了反而被 `!demoRescued` 挡住。
        # 比的是**第一次出现的位置**：只查"两句话都在"没用（挪到前面照样绿）。
        bad("心跳先置 demoRescued 再去试：试的那一下框是空的，标记烧掉后手动粘贴永不生效")
    elif "if (demoRestTask != null || demoSendTask != null) return" in hb:
        bad("心跳还被「计划内的等待」整个挡住：排着下一条时框里有字也不救")
    else:
        ok("心跳：先试 → 真接手才记「已救」；计划内的等待不再挡住救援")

    # ------------------------------------------------------- 4. 最后一道网
    print("== 4. 谁都没排下一步 → 自己接上（45 秒）==")
    if "DEMO_STALL_RECOVER_MS" not in cap:
        bad("没有「没有任何定时器」的判据常量：本次真机那种「一行日志都没有」的状态没人管")
    elif not re_search(cap, r"private const val DEMO_STALL_RECOVER_MS = \d+_000L"):
        bad("DEMO_STALL_RECOVER_MS 不是一个明确的毫秒数（改成了 0 就等于永不触发）")
    else:
        i = hb.find("DEMO_STALL_RECOVER_MS")
        # 取**紧贴它的那个 if 条件**（`rfind` 往前找最近的 `if (`），不是"往前 700 字符"——
        # 前面几十行还有一条"30 秒没动作"的告警，它同样带 `demoPasteUntil == 0L`，
        # 窗口开大了就会把那条读进来，改坏了自愈反而判绿（假绿的经典形态）。
        j = hb.rfind("if (", 0, i) if i > 0 else -1
        cond = hb[j:i] if j >= 0 else ""
        if i < 0:
            bad("心跳里没有用 DEMO_STALL_RECOVER_MS：定义了也没接线")
        elif "demoPasteUntil == 0L" not in cond:
            bad("自愈没排除「正在等手动粘贴」：等粘贴期间会被自愈拉去 batchStep，把这一页丢下")
        elif "demoCoolTask == null" not in cond:
            bad("自愈没排除冷却：冷却里本来就没有别的定时器，会被每 45 秒拉一次")
        elif "batchStep()" not in hb[i:]:
            bad("自愈只写日志、不接下一步：等于喊了一声继续卡着")
        else:
            ok("心跳：三个定时器全空 + 45 秒没动作 → 记一行并回主循环（等粘贴/冷却除外）")

    # ------------------------------------------------------- 5. 剪贴板证据
    print("== 5. 读不到输入框内容的平台：用剪贴板证明「这句是我们的」==")
    send = func_body(cap, "demoSendWhatIsThere") or ""
    if "quiet" not in send:
        bad("demoSendWhatIsThere 没有安静模式：轮询会把日志刷满")
    elif "clipboardDraft(" not in send:
        bad("「跳过的那句」在读不到内容时仍然直接放弃：手动粘贴的平台上永远发不出去")
    elif "usingSkipped" not in send:
        bad("没区分「当前草稿 / 跳过的那句」：两种证据强度不同，不能一视同仁")
    elif "if (demoSendTask != null) return true" not in send:
        # 2026-12-08 本机：粘贴回来之后，两条链同时看见框里有字，各自排了一次点发送 ——
        # 第二次把"马上要点"改回"再等 800ms"，然后对着空框补了一次重试。
        bad("已经排上点发送还会再排一次：两条链同时看见字时，那一下会被推迟再补一次空框重试")
    elif "fun clipboardDraft(" not in ime:
        bad("输入法没有 clipboardDraft：默认输入法才有读剪贴板的权限，这条证据拿不到")
    elif "primaryClip" not in ime:
        bad("clipboardDraft 没读 primaryClip：读了个别的东西")
    else:
        ok("剪贴板证据：读不到输入框时，剪贴板里就是这句 → 按形状发（否则不动）")

    # ------------------------------------------------------- 6. 面板要画出停下原因
    print("== 6. 面板：演示停下后也要把「为什么停」画出来 ==")
    tick = block_after(mainkt, "private val notesTick")
    if not tick:
        bad("MainActivity 里找不到 notesTick（面板的自动重画）")
    elif "busy && v != seenNotes" in tick:
        bad("面板只在演示/连点运行时重画：停止那一行永远画不出来，用户只看到「卡住」")
    elif "v != seenNotes" not in tick:
        bad("面板不按日志版本重画：日志加了也看不见")
    else:
        ok("面板：日志一变就重画（停止原因也能看见）")

    # ------------------------------------------------------- 7. 沙盒
    print("== 7. 沙盒：能复现「清空之后把草稿贴回输入框」==")
    if not mock:
        bad("找不到假平台源码")
    elif "restoreDraftMs" not in mock:
        bad("沙盒不能把草稿贴回输入框：这次的问题复现不出来")
    elif "input.setText(now)" not in mock:
        bad("恢复草稿没把内容写回输入框")
    else:
        ok("沙盒：restoreDraft（清空之后把草稿贴回输入框，模拟用户手动粘贴）")

    # ------------------------------------------------------- 8. 分条定时器让路
    print("== 8. 等粘贴期间，分条定时器不许把下一段写进框里 ==")
    seg = func_body(cap, "scheduleNextSegment") or ""
    if not seg:
        bad("scheduleNextSegment 不存在：分条这条链被改掉了？")
    elif "demoPasteUntil" not in seg:
        bad("分条定时器不知道「正在等粘贴」：把空框当成「上一段发出去了」，"
            "用户还没粘就把下一段写进去 —— 粘进来的那句被挤掉、或者拼成一句")
    elif seg.find("demoPasteUntil") > seg.find("fillNextSegment("):
        bad("让路的判据写在写下一段之后：等于没让（空框还是先被写成下一段）")
    else:
        ok("分条定时器：等粘贴期间只等不写（空框 ≠ 上一段已发）")

    fillw = func_body(cap, "demoAwaitFill") or ""
    if "if (demoSendTask != null) return" not in fillw:
        bad("demoAwaitFill 看见框里有字就重排一次点发送：和别的链同时到点时"
            "会喊两行「草稿已上屏」并把已经要点的往后推")
    else:
        ok("demoAwaitFill：已经排上点发送就不再排（两条链同时看见字）")

    print()
    if fails:
        print("未通过 %d 项：" % len(fails))
        for f in fails:
            print("  - " + f)
        sys.exit(1)
    print("等手动粘贴自检全部通过。")


def re_search(body, pattern):
    import re
    return re.search(pattern, body)


if __name__ == "__main__":
    main()
