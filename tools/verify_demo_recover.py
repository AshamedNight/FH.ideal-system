#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""草稿被连着清空之后**卡死**：框里有字却不点发送。

## 2026-12-07 21:55 真机（用户截图）

    21:55:22  平台清空了输入框 —— 不重新生成，把同一句再写一遍（第 1/2 次）
    21:55:22  平台把刚填进去的那句清空了（250ms 内）—— 不点空框，把同一句重写
    21:55:18  平台清空了输入框 —— 不重新生成，把同一句再写一遍（第 1/2 次）
    21:55:18  平台把刚填进去的那句清空了（250ms 内）—— 不点空框，把同一句重写
    …然后就没有然后了。屏幕上输入框里躺着一整句（发送键亮着），程序一动不动。

用户的原话：「目前如果提示两次被删除了输入框的内容之后，就不会再生成，同时，
无论输入框有没有内容，都会一直卡在这里，不点发送」。

上一版（3f37bb9）修的是"重放同一句、不重新生成"，但**重放预算烧完之后的出口全是
`return false` → 调用方 stopDemo/跳过**。于是出现了三个独立的缺口：

1. **框里有字没人发**：写进去了（或者平台把草稿自己恢复了），可没人再看一眼输入框，
   所有判据都只关心"我们心里记的那句还在不在框里"。
2. **一条留不住 = 整场停**：`stopDemo("…手动长按输入框粘贴…")`。下面还有一屏未读会话，
   用户看到的却是"卡住不干活"。
3. **切会话时框里还留着字**：`commitText` 是插入不是覆盖 —— 下一段会接在旧字后面，
   或者把一条写好的回复丢在别人的对话框里。

## 判据分五段

1. 一个收口函数 `demoSendWhatIsThere`：**框里有字就发出去**，而且只发我们写的那句
   （读得到内容就逐字比；读不到、又不是当前这条草稿，就不动）。
2. 所有"写不进去/救不回来"的出口都先过它：重放放弃分支、SEND 那道闸、切会话前的闸门、心跳。
3. 真救不回来 → `demoSkipDraft`（跳过这一条，本场继续），不是 `stopDemo`。
4. 跳过只清"发给谁/还剩几次"，**那句本身留一份**（`demoSkippedDraft`）：
   平台常把草稿自己恢复回输入框，到那时只有它还认得出"框里这句子是我们的"。
5. 心跳是兜底：静默 8 秒 + 有草稿 + 没排任何定时器 → 自己去看一眼框里有没有字。
   每条草稿只救一次（`demoRescued`），否则会反复点发送。

## 反向验证（写完必须做，否则等于没写）

    a. demoSendWhatIsThere 删掉 similar 比对 → 会把用户自己打了一半的话发出去
    b. demoSendWhatIsThere 里删掉 `usingSkipped` 时"读不到内容就不发" → 在摘掉输入框的
       平台上照形状点空框
    c. demoSkipDraft 换回 stopDemo → 一条草稿留不住就把整场演示停了（用户报的「卡住」）
    d. demoSkipDraft 里先把 demoDraftText 清掉再存 demoSkippedDraft → 永远存到空串
    e. 心跳里的救火条件去掉 `demoRescued` → 每 30 秒点一次发送，可能真发两遍
    f. 心跳里加回 `demoCoolStart == 0L` → 冷却中框里有字也不救（截图那个状态永远不救）
    g. 切会话前那道闸挪到 clickNextUnread 之后 → 照样带着满框切走
    h. 切会话闸门里只看 tail 不看内容 → 发送键恒常可见的平台每轮空转（本机实测）
"""

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from check_read_flow import batch_chat
from verify_assistant_greeting import read, strip_comments, func_body  # noqa: E402
from verify_demo_cool import block_after, seq  # noqa: E402

CAP = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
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
    mock = strip_comments(read(MOCK)) if os.path.exists(MOCK) else ""
    if not cap:
        bad("读不到 CaptureService.kt")
        print()
        sys.exit(1)

    # ------------------------------------------------------------ 1. 收口函数
    print("== 1. 「框里有字就发出去」是唯一出口 ==")
    send = func_body(cap, "demoSendWhatIsThere") or ""
    if not send:
        bad("demoSendWhatIsThere 不存在：框里有字时没人点发送（用户报的「卡在这里」）")
    else:
        if not re.search(r"if \(ours\.isBlank\(\)\) return false", send):
            bad("没要求「知道写的是哪句」：不知道就发，会把用户自己打的字发出去")
        elif "demoDraftText.isBlank()" not in send or "demoSkippedDraft" not in send:
            bad("只认当前草稿、不认「上一条被跳过的那句」：平台把草稿恢复回输入框时认不出来")
        elif "GreetingProgress.similar" not in send:
            bad("框里的字不比对我们写的那句：会把用户自己打了一半的话发出去")
        elif "usingSkipped" not in send:
            bad("没有区分「当前草稿」和「跳过的那句」：后者读不到内容时不该照形状发")
        # 形状判据现在只在 demoBoxHasText 里（2026-12-11 收成一份）；
        # 这里只要求「这一处判有没有字」真的走了它，细节由 verify_demo_boxtext.py 守。
        elif "demoBoxHasText(root, profile)" not in send:
            bad("读不到输入框内容时没有形状判据：摘掉输入框的平台会被当成「框里没字」")
        elif "armDemoSend(" not in send:
            bad("最后没有 armDemoSend：判完就完了，还是不点发送")
        elif "runAuto(" in send or "ReplyRunner" in send:
            bad("这里出现了生成/交付的调用：框里有字时只该点发送，不许重新生成")
        else:
            ok("demoSendWhatIsThere：认得出是我们写的那句 → 点发送（读不到内容时看形状）")

    # ------------------------------------------------------------ 2. 调用点
    print("== 2. 所有「写不进去」的出口都先过它 ==")
    rp = func_body(cap, "demoReplayDraft") or ""
    if "demoSendWhatIsThere(" not in rp:
        bad("demoReplayDraft 的放弃分支没试「发框里剩下的字」：预算烧完就直接返回 false")
    elif seq(rp, "不再重写", "demoSendWhatIsThere(") is not None:
        bad("顺序不对：先要判「还写不写」，写完不了再试发框里剩下的字")
    else:
        ok("demoReplayDraft：重写不了 → 先试发框里剩下的字")

    bs = batch_chat(cap)
    if "demoSendWhatIsThere(" not in bs:
        bad("batchStep 里没有「框里有字就发」：找不到箭头/切会话时那句会被晾在那儿")
    elif bs.count("demoSendWhatIsThere(") < 2:
        bad("batchStep 里只有一处：SEND 那道闸和「切会话前」是两个不同的出口，都要过")
    else:
        ok("batchStep：SEND 那道闸 + 切会话之前，两处都先把它发出去")

    # 切会话之前那道闸必须在 clickNextUnread **之前**
    gate = "切下一个会话之前，输入框里还留着字"
    if gate not in bs:
        bad("没有「切会话之前不许有满框」这道闸：下一段会接在旧字后面，或者丢在别人的对话框里")
    elif "if (demoActive) {\n            if (demoBoxHasText(root, profile) &&" not in bs:
        # 这道闸只在演示里做（连点是人在按，替他发是另一回事）。条件被挪出这个
        # `if (demoActive)` 就是"看着接了、其实永远不会走"。
        bad("闸门不在「演示中」这个作用域里：看着接了，实际永远走不到")
    elif "if (demoBoxHasText(root, profile) &&\n                demoSendWhatIsThere(" not in bs:
        # 只查「这句话在文件里」不够：套一个 `if (false)` 或挪进别的分支照样能过 ——
        # 2026-12-07 反向验证第 7 向就是这么假绿的。
        bad("闸门不在「框里有字 → 先发」这个条件里：等于没接上")
    elif seq(bs, gate, "clickNextUnread(") is not None:
        bad("这道闸排在点「下一个未读」之后：照样带着满框切走")
    elif "demoBoxHasText(root, profile)" not in bs:
        # 「内容优先、形状兜底」现在是 demoBoxHasText 内部的事（见 verify_demo_boxtext.py）。
        # 这里只钉住"闸门问的是那一份判据"，不再在脚本里复刻它的分支。
        bad("闸门没有走统一判据：摘掉输入框的平台会漏掉这一道")
    else:
        ok("切会话前：框里有字 → 先处理，再点「下一个未读」（内容优先，形状兜底）")

    hb = func_body(cap, "armDemoHeartbeat") or ""
    # 只查这个**条件块**（从判据第一行到调用处）：整段里别处也有 demoCoolStart
    #（"冷却中的静默不报警"那条要用它），查整段等于判反。
    i = hb.find("if (!demoPendingSend && !demoRescued")
    j = hb.find("demoSendWhatIsThere(", i) if i >= 0 else -1
    guard = hb[i:j] if i >= 0 and j > i else ""
    if "demoSendWhatIsThere(" not in hb:
        bad("心跳没有兜底：任何一步漏了排程，界面就定在「一整句 + 没人点发送」上")
    elif "demoRescued" not in hb:
        bad("心跳兜底没有「每条草稿只救一次」的标记：每 30 秒点一次发送，可能真发两遍")
    elif not guard:
        bad("找不到心跳救火的条件块（if (!demoPendingSend && !demoRescued …）—— 结构变了")
    elif "demoCoolStart" in guard:
        bad("心跳兜底排除了冷却期：冷却中框里有字也不救（截图那个状态就是这么来的）")
    elif "demoSkippedDraft" not in guard:
        bad("兜底只认当前草稿：平台把跳过的草稿贴回输入框时不会救")
    else:
        ok("心跳：静默 + 有草稿 + 没排定时器 → 自己看一眼框里，救一次（冷却中也救）")

    # ------------------------------------------------------------ 3. 跳过，不是停场
    print("== 3. 一条救不回来 → 跳过这一条，不是整场停 ==")
    skip = func_body(cap, "demoSkipDraft") or ""
    if not skip:
        bad("demoSkipDraft 不存在：救不回来就只剩停下这一条路")
    else:
        if "stopDemo(" in skip:
            bad("demoSkipDraft 里调了 stopDemo：等于换了个名字继续停场")
        elif "batchStep()" not in skip:
            bad("demoSkipDraft 不接回主循环：跳过之后就没人往下走了（还是卡住）")
        elif seq(skip, "demoSkippedDraft = demoDraftText", "demoDraftText = \"\"") is not None:
            bad("跳过时先清 demoDraftText 再存：永远存到空串，「恢复回来的草稿」就认不出来了")
        elif "demoReplayLeft = 0" not in skip or "demoDraftPeer = \"\"" not in skip:
            bad("跳过不清预算/收件人：下一个会话的空框会把上一个人的话写一遍")
        else:
            ok("demoSkipDraft：留一份原文 → 清预算/收件人 → 接回 batchStep")

    # 三条等待链的放弃分支里不许再出现 stopDemo（真正的"界面没了"才允许停）
    for fn, branch in [("demoAwaitFill", "draft.isEmpty() ->"),
                       ("demoAwaitRowText", "NodeQuery.InputRowTail.NO_SEND ->")]:
        b = func_body(cap, fn) or ""
        arm = block_after(b, branch) if b else None
        if not arm:
            bad("%s 的放弃分支取不到分支体 —— 结构变了，脚本要跟着改" % fn)
        elif "stopDemo(" in arm:
            bad("%s 的放弃分支还停整场：用户报的「卡在这里」就是它" % fn)
        else:
            ok("%s：放弃分支不停场（交给 demoSkipDraft）" % fn)

    # ------------------------------------------------------------ 4. 状态跟着草稿走
    print("== 4. 草稿换了，救火状态必须跟着换 ==")
    ab = func_body(cap, "afterBatchFill") or ""
    if seq(ab, "demoDraftText = result.filledText", "demoRescued = false") is not None:
        bad("afterBatchFill 换了草稿却没清「已救过一次」：新草稿没有自己的那次机会")
    elif "demoSkippedDraft = \"\"" not in ab:
        bad("afterBatchFill 不清 demoSkippedDraft：上一条被跳过的话可能在下一个会话被认成"
            "「我们的」")
    else:
        ok("afterBatchFill：新草稿 → demoRescued / demoSkippedDraft 都清零")

    fs = func_body(cap, "fillNextSegment") or ""
    if fs and ("demoRescued = false" not in fs or "demoSkippedDraft = \"\"" not in fs):
        bad("fillNextSegment 换了草稿没清救火状态：分条的第二段会带着上一段的标记")
    elif fs:
        ok("fillNextSegment：下一段也是新草稿，状态同样清零")

    cf = func_body(cap, "demoConfirmSent") or ""
    if "demoRescued = true" not in cf:
        bad("确认发出后没标记「别救了」：心跳会去点发送，把同一句再发一遍")
    elif "demoSkippedDraft = \"\"" not in cf:
        bad("确认发出后没清 demoSkippedDraft：旧句子会一直被当成可发的候选")
    else:
        ok("demoConfirmSent：发过就作废（不救、不留旧句）")

    cl = func_body(cap, "clearDemoState") or ""
    if any(x not in cl for x in ["demoReplayLeft = 0", "demoDraftPeer = \"\"",
                                 "demoRescued = false", "demoSkippedDraft = \"\""]):
        bad("clearDemoState 没把这一轮的草稿状态清干净：下一场会带着上一场的预算/收件人")
    else:
        ok("clearDemoState：预算 / 收件人 / 救火标记 / 跳过的那句，全清")

    # ------------------------------------------------------------ 5. 沙盒能复现
    print("== 5. 沙盒能复现截图那个态 ==")
    if not mock:
        bad("读不到假平台源码")
    else:
        if "clearTimes" not in mock or "clearLeft" not in mock:
            bad("沙盒没有「清前 N 次」（真机是连着清两次）：预算烧完那一刻复现不出来")
        elif "restoreDraft" not in mock:
            bad("沙盒没有「平台把草稿贴回输入框」：截图里「框里有一整句、程序不动」复现不出来")
        elif seq(mock, "input.setText(\"\")", "restoreDraftMs") is not None:
            bad("恢复草稿排在清空之前：应该在清完之后才贴回来")
        else:
            ok("沙盒：clearTimes（清前 N 次）+ restoreDraft（清完再贴回来）")

    print()
    if fails:
        print("未通过 %d 项：" % len(fails))
        for f in fails:
            print("  - " + f)
        sys.exit(1)
    print("卡死自恢复自检全部通过。")


if __name__ == "__main__":
    main()
