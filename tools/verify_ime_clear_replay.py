#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""草稿被平台清空之后：**重放同一句**，不许重新生成。

## 2026-12-07 真机

用户：「这一次可以自动点击发送了，但是遇到那种被清空，粘贴到剪切板里的情况，
就可能会卡住，只不过这一次最后重复生成了一次，所以最终成功自动发送了。」

把这条链路摊开看，是三个各自独立的缺口叠在一起：

1. `AutoReplyImeService.verifyWritten` 250ms 回读，看到输入框变空 → 把草稿放进剪贴板，
   状态行写「被 App 清空了 · 剪贴板：…」。**但它没告诉服务。**
   服务以为写进去了，照样去点发送 —— 点的是空框。
2. 等 5~6 秒发现没上屏，`demoAwaitRowText` / `demoAwaitFill` 的出口是
   「跳过这个会话 → batchStep」—— 而 batchStep 会**重新调模型生成一条新话术**。
   于是同一条消息让模型说了两遍，两次措辞不同，用户不知道该发哪条。
3. `ReplyRunner.deliver` 里 `dedup.mark(..., selfText = messageText)` 传的是**对方那句**，
   而判重用的是 `lastSelfText`（我方最后一条）—— 同一轮两边算出两个不同的指纹，
   `isDuplicate` 永远不命中。发送侧的去重形同虚设（这也是"又生成一次"的帮凶）。

用户还有一个关键观察：**第二次写进去是能留住的**（他就是这么最终发出去的）。
所以正确处置不是"换个说法再来一次"，而是**把同一句原样重写**。

## 判据分四段

1. 输入法把"没留住"这个事实回传给服务（而且要**在放剪贴板之后**，重放时剪贴板里才有货）。
2. 服务收到后撤回已排的「点发送」，只对当前这条草稿、「还没点过发送」时重放。
3. `demoReplayDraft` 写的是 **demoDraftText 本身**，绝不碰 runAuto/ReplyRunner；
   重放前先确认"其实已经发出去了"（有的平台清空即发送），换会话不重放。
4. 三个终点（demoAwaitFill / demoAwaitRowText / demoDoSend）都必须**先重放**，
   而且**不许再 batchStep** —— 那正是"重新生成一次"的入口。
   第二台真机（2026-12-07 21:55）又补了一条：重放两次都留不住时**不许整场停下**
   （用户的「无论输入框有没有内容，都会一直卡在这里」），
   先看框里有没有字（有就发出去），真没有才**跳过这一条**。

## 反向验证（写完必须做，否则等于没写）

    a. 删掉 verifyWritten 里的 onImeDraftCleared 调用 → 服务永远不知道被清空
    b. 把它挪到 copyDraft 之前 → 重放时剪贴板里可能还是上一条
    c. onImeDraftCleared 里不撤 demoSendTask → 照样对着空框点发送
    d. onImeDraftCleared 里去掉 demoPendingSend 判断 → "清空即发送"的平台会发两条
    e. demoReplayDraft 改成 `TextWriter.write(this, profile, nextDraft)` 之外的写法
       （或直接调 runAuto）→ 又变成重新生成
    f. demoReplayDraft 里删掉 demoSeenOwnDraft 那一眼 → 已经发出去的重放成第二条
    g. 任一终点把 demoReplayDraft 换成 batchStep → 回到"重新生成"
    h. dedup.mark 改回 selfText = messageText → 指纹永不匹配（本轮的老 bug）
    i. 终点里把 demoSkipDraft 换回 stopDemo → 一条草稿留不住就把整场演示停掉
    j. 沙盒 clearTimes 换回布尔 → "连着清两次"复现不出来
"""

import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from verify_assistant_greeting import read, strip_comments, func_body  # noqa: E402
from verify_demo_cool import block_after, seq  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

CAPTURE = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
IME = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt")
RUNNER = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/platform/ReplyRunner.kt")
MOCK = os.path.join(ROOT, "mockplatform/src/main/java/com/mock/chat/MainActivity.kt")

ok_n = 0
bad_n = 0


def ok(msg):
    global ok_n
    ok_n += 1
    print("  ✓ %s" % msg)


def bad(msg):
    global bad_n
    bad_n += 1
    print("  ✗ %s" % msg)


def seq(body, *needles):
    """按顺序找。返回第一个找不到的 needle（全都按顺序找到就返回 None）。"""
    pos = -1
    for n in needles:
        i = body.find(n, pos + 1)
        if i < 0:
            return n
        pos = i
    return None


def branch_body(body, anchor):
    """取 `anchor -> { ... }` 这个大括号里的内容（按大括号配对，不是找下一个空行）。

    为什么需要它：判「调用在不在这个分支里」时只看 `body.find(...)` 是不够的 ——
    别处也调一次、或者把调用挪到分支外面，字符串还在，判据照样绿。
    `verify_greeting_resume` 第一版就是这么假绿的（查名字存在，不查位置）。
    """
    i = body.find(anchor)
    if i < 0:
        return ""
    j = body.find("{", i)
    if j < 0:
        return ""
    depth = 0
    for k in range(j, len(body)):
        c = body[k]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return body[j + 1:k]
    return ""


def main():
    if not os.path.exists(CAPTURE) or not os.path.exists(IME):
        print("✗ 找不到源码：路径变了？")
        return 1
    cap = strip_comments(read(CAPTURE))
    ime = strip_comments(read(IME))
    runner = strip_comments(read(RUNNER))
    mock = strip_comments(read(MOCK)) if os.path.exists(MOCK) else ""

    # ---------------------------------------------------------------- 1. 输入法侧
    print("== 1. 输入法：回读发现被清空，要通知服务 ==")
    # 回读在 `readBackWritten` 里（2026-12-10 拆出来做"空一次再等一轮"）；
    # 只在 verifyWritten 里找会假红，因为那个函数现在只负责排第一枪。
    vw = func_body(ime, "readBackWritten") or func_body(ime, "verifyWritten") or ""
    if not vw:
        bad("AutoReplyImeService.readBackWritten 不存在：commitText 乐观返回，没人回读")
    else:
        # **只看「清空」这一支。** 别处就算也调了一次，也救不了这条路径 ——
        # 真出事的就是 before.isEmpty() 里那一下。
        clear_br = branch_body(vw, "before.isEmpty() ->")
        if not clear_br:
            bad("回读里没有「框里已经没了」这一支：清空发生在别处，这里判不出来")
        elif "round < 1" not in vw:
            bad("空一次就判死：有的平台提交后先清空、再贴回来，250ms 那一眼会把它判成"
                "「被清空」—— 之后整条链路按空框走，界面上一整句却没人发（2026-12-10 720 那台）")
        elif "copyDraft(text)" not in clear_br:
            bad("清空后没把草稿放剪贴板：用户手里连一份能粘的都没有")
        elif "onImeDraftCleared(text)" not in clear_br:
            bad("清空后没回传服务 —— 服务以为写进去了，会对着空框点发送，"
                "再等 5 秒跳过会话、重新生成一条（2026-12-07 真机）")
        elif seq(clear_br, "copyDraft(text)", "onImeDraftCleared(text)"):
            bad("回传顺序不对：必须在 copyDraft 之后 —— 重放发生在剪贴板有货之后，"
                "颠倒的话用户粘到的是上一条旧话术")
        else:
            ok("回读的「清空」分支：先等一轮再确认 → 放剪贴板 → 通知服务（顺序锁死）")

    # ---------------------------------------------------------------- 2. 服务侧
    print("== 2. 服务：收到「被清空」先撤回点发送，再重放 ==")
    ob = func_body(cap, "onImeDraftCleared") or ""
    if not ob:
        bad("CaptureService.onImeDraftCleared 不存在：输入法的通知没有落点")
    else:
        if "mainHandler.post" not in ob:
            bad("onImeDraftCleared 没切主线程：它从输入法线程回调，直接改 autoLog / demo 状态会竞态")
        elif "removeCallbacks" not in ob:
            bad("onImeDraftCleared 没撤掉已排的「点发送」：那一枪打在空框上")
        elif "demoPendingSend" not in ob:
            bad("没判断「发送已经点过了」：有的平台清空输入框就是发出的信号，"
                "这时重放会变成两条一样的话")
        elif 'text.trim() != demoDraftText.trim()' not in ob:
            bad("没核对被清空的是不是当前这条草稿：上一条的残留回调也会触发重放，"
                "等于把旧话又写一遍")
        elif "迟到的「被清空」回调" not in ob:
            bad("没丢掉「迟到的清空回调」：那次回读挂在主线程队列上，等它挤出来时"
                "往往已经重放成功、框里有字 —— 再重放一次就是两行「草稿已上屏」，"
                "输入框里的字还会被插成两遍（2026-12-07 本机实测）")
        # **判「框里有没有字」的入口名换过一次**（2026-12-11）：原来是就地
        # `NodeQuery.inputRowTail(...)`，现在统一走 `demoBoxHasText(...)` ——
        # 720 那台空框也判 SEND，形状单独作证会每轮都以为框里还有字。
        # 判据跟的是"这一步有没有判"，所以认新名字，不认旧写法。
        elif seq(ob, "demoPendingSend", "demoBoxHasText(", "removeCallbacks", "demoReplayDraft("):
            bad("顺序不对：必须 判已发 → 判迟到（框里已有字就忽略）→ 撤发送 → 重放。"
                "先撤发送的话，迟到的回调会把已经上屏的那条撤掉")
        else:
            ok("onImeDraftCleared：主线程 → 判发过没有 → 丢掉迟到回调 → 撤发送 → "
                "只认当前这句 → 重放")

    # ---------------------------------------------------------------- 3. 重放本身
    print("== 3. demoReplayDraft：写的是同一句，绝不重新生成 ==")
    rb = func_body(cap, "demoReplayDraft") or ""
    if not rb:
        bad("demoReplayDraft 不存在：清空之后除了「跳过」没有别的出口")
    else:
        if "TextWriter.write(this, profile, demoDraftText)" not in rb:
            bad("重放写的不是 demoDraftText —— 必须把**刚生成的那句原文**再写一遍，"
                "写别的（比如队列下一条）等于换了一句话")
        elif "runAuto" in rb or "ReplyRunner" in rb or "batchStep()" in rb:
            bad("demoReplayDraft 里出现了重新生成的入口（runAuto / ReplyRunner / batchStep）："
                "这正是「重复生成一次」的来源，重放必须只写不生成")
        elif seq(rb, "demoSeenOwnDraft(", "demoConfirmSent(") is not None:
            bad("重放前没先看「其实已经发出去了」：有的平台清空输入框就是发送成功的信号，"
                "不看这一眼会多发一条一样的话")
        elif "demoDraftPeer" not in rb:
            bad("重放前没核对会话：把 A 的句子写进 B 的对话框是最坏的一种错")
        elif "demoReplayLeft--" not in rb:
            bad("重放没有次数上限：平台每次都清空的话会无限重写下去")
        elif "armDemoSend(" in rb:
            bad("demoReplayDraft 自己调了 armDemoSend：重放后要重新等上屏（demoAwaitFill），"
                "直接点发送就点到空框上了")
        else:
            ok("demoReplayDraft：先查已发出 → 核对会话 → 写回同一句 → 等上屏（不生成）")

    # ---------------------------------------------------------------- 4. 三个终点
    print("== 4. 三个等待终点：先重放，仍不行就停在这一页等手动粘贴 ==")
    ends = [
        # (函数, 这个等待链的放弃分支锚点)
        ("demoAwaitFill", "draft.isEmpty() ->"),
        ("demoAwaitRowText", "NodeQuery.InputRowTail.NO_SEND ->"),
    ]
    for fn, branch in ends:
        b = func_body(cap, fn) or ""
        if not b:
            bad("%s 不存在：这个等待链被改掉了？" % fn)
            continue
        if branch not in b:
            bad("%s 里找不到放弃分支的锚点（%s）—— 结构变了，脚本要跟着改" % (fn, branch))
            continue
        if "demoReplayDraft(" not in b:
            bad("%s 等不到上屏就直接走了：没有重放，用户看到的是「卡住」" % fn)
            continue
        # **只看这一个分支体。** 同一个函数里另有"界面读不到/没有输入框了 → 停"，
        # 那是真的没法继续（连点的地方都没有），不该被这条判据误伤。
        arm = block_after(b, branch) or ""
        if not arm:
            bad("%s 的放弃分支取不到分支体（大括号配对失败）—— 判据失去意义" % fn)
        elif "batchStep()" in arm:
            bad("%s 里还有 batchStep 的出口：那会重新调模型生成一条新话术（重复生成）" % fn)
        elif "stopDemo(" in arm:
            # 2026-12-07 第二台真机：两条草稿被清空之后整场演示就在这两支上停掉了，
            # 用户看到的是「无论输入框有没有内容，都会一直卡在这里」。
            bad("%s 的放弃分支里还有 stopDemo：一条草稿留不住就把整场演示停了" % fn)
        elif "demoAwaitPaste(" not in arm:
            # 2026-12-08 真机：直接 demoSkipDraft 也不行 —— 用户随后把草稿粘进输入框，
            # 程序已经走人，谁都不再点发送。必须先停在这一页等人粘。
            bad("%s：放弃分支里没有 demoAwaitPaste —— 直接跳过的话，"
                "用户手动粘贴的那一句再也没人发（2026-12-08 真机）" % fn)
        elif seq(arm, "demoReplayDraft(", "demoAwaitPaste(") is not None:
            # 必须：先重放（含"框里剩下的字就发出去"）→ 仍不行才停下来等手动粘贴
            bad("%s：放弃分支里「先重放、再等手动粘贴」的顺序不对" % fn)
        else:
            ok("%s：等不到 → 先重放同一句 → 仍不行就停在这一页等手动粘贴（不重生成、不停场）" % fn)

    db = func_body(cap, "demoDoSend") or ""
    if "draft != null && draft.isEmpty()" not in db:
        bad("demoDoSend 里找不到「框是空的」那个分支 —— 结构变了，脚本要跟着改")
    elif seq(db, "draft != null && draft.isEmpty()", "demoReplayDraft(",
             "fillNextSegment(", "demoAwaitPaste(") is not None:
        bad("demoDoSend 的空框分支没按「先重放 → 再下一段 → 都不行才等手动粘贴」写")
    else:
        ok("demoDoSend：框空着但刚写过 → 先重放同一句，仍不行才等手动粘贴（不再停场）")

    left_old = []
    if "这条跳过，看下一个会话" in (func_body(cap, "demoAwaitFill") or ""):
        left_old.append("demoAwaitFill")
    if "这条跳过，不发空框" in (func_body(cap, "demoAwaitRowText") or ""):
        left_old.append("demoAwaitRowText")
    if left_old:
        bad("演示的等待链里还留着「这条跳过」的旧出口（%s）—— 它们都连着 batchStep，"
            "会重新生成一条新话术" % "、".join(left_old))
    else:
        ok("旧的「跳过看下一个会话」出口已经撤掉（演示不再有重新生成的后门）")

    # ---------------------------------------------------------------- 5. 预算
    print("== 5. 重放预算：真的交付过才充，确认发出就作废 ==")
    ab = func_body(cap, "afterBatchFill") or ""
    if "if ((result.filled || result.pending) && result.draft.isNotBlank())" not in ab:
        bad("afterBatchFill 的交付判据变了：脚本按「filled || pending」写的锚点要跟着改")
    elif seq(ab, "if ((result.filled || result.pending) && result.draft.isNotBlank())",
             "demoReplayLeft = DEMO_REPLAY_MAX") is not None:
        bad("重放预算不是在「真的交付过」的分支里充的：没交付时 demoDraftText 是上一条，"
            "重放会把旧话再发一遍")
    else:
        ok("afterBatchFill：只有 filled / pending 才充预算（没交付不重放）")

    if "demoReplayLeft = 0" not in func_body(cap, "demoConfirmSent"):
        bad("demoConfirmSent 没把重放预算清零：下一个会话的空框会把上一句再写一遍")
    else:
        ok("demoConfirmSent：确认发出 → 预算作废（不会跨会话重放）")

    # 分条：demoDraftText 必须是「实际填进去的那一段」，不是整段原文。
    # 拿整段去比，平台清空回调带的是 parts.first() → 判成"不是当前这条" → 不重放
    # → 第一段丢掉、只发出后半句（2026-12-07 本机实测，日志里那条
    # 「平台清空的是…不是当前这条草稿」就是它）。
    if "demoDraftText = result.filledText" not in cap:
        bad("demoDraftText 记的不是「实际填进去的那一段」：分条时框里只有 parts.first()，"
            "拿整段去比会让第一段的清空回调被判成别的草稿，那一段就发不出去了")
    elif "filledText = parts.first()" not in runner:
        bad("ReplyRunner 没把 parts.first() 作为 filledText 传出来：Result.draft 是整段原文")
    else:
        ok("分条：demoDraftText 记的是实际填入的那一段（清空回调能对上）")

    if "const val DEMO_REPLAY_MAX = 2" not in cap:
        bad("DEMO_REPLAY_MAX 不是 2：重放 1 次多半不够（真机第二次才留住），"
            "3 次以上就是在跟一个不吃自动填入的平台较劲")
    else:
        ok("DEMO_REPLAY_MAX = 2（对应真机「第二次写入能留住」）")

    # ---------------------------------------------------------------- 6. 去重指纹
    print("== 6. 去重指纹：mark 和 isDuplicate 要用同一个 selfText ==")
    if "selfText = messageText" in runner:
        bad("ReplyRunner 里还有 dedup.mark(selfText = messageText) —— 传的是对方那句，"
            "而判重传的是我方最后一条，指纹永不匹配，30 分钟去重等于没开")
    elif runner.count("selfText = lastSelfText") < 3:
        bad("dedup.mark 没有全部改成 lastSelfText（应有三处：剪贴板 / 写入 / 未写入）")
    elif "lastSelfText: String," not in runner:
        bad("deliver 没有 lastSelfText 参数：mark 拿不到「我方上一句」")
    elif "anchorText, lastSelfText, now, dedup" not in runner:
        bad("deliver 调用处没按位置传 lastSelfText（参数顺序错位会编译失败，"
            "但改成命名参数后可能漏传）")
    else:
        ok("三处 mark 都用 lastSelfText，deliver 也真的把它传进来了")

    # ---------------------------------------------------------------- 7. 沙盒
    print("== 7. 沙盒：能复现「写入 200ms 后被清空」==")
    if not mock:
        bad("找不到假平台源码")
    else:
        if "clear_times" not in mock:
            bad("假平台没有 clearTimes 的持久化：切平台重进就丢了，测了个空")
        elif "hasExtra(\"clearTimes\")" not in mock:
            bad("clearTimes 不能从 am start 注入：本机跑演示必须能一键复现这个态")
        elif "setPrimaryClip" not in mock:
            bad("清空时没把内容放进剪贴板：真机上用户就是在剪贴板里看到那句话的")
        elif "clearLeft" not in mock:
            bad("没有「清前 N 次」的计数：布尔表达不了真机的「连着清两次」，"
                "预算烧完那一刻就复现不出来")
        elif "restore_draft_ms" not in mock or "restoreDraft" not in mock:
            bad("没有「清完之后平台又把草稿贴回来」这一态：截图里那个"
                "「框里有一整句、程序不动」本机复现不出来")
        elif "200L" not in mock:
            bad("清空延时不是 200ms：必须早于输入法 250ms 的回读，否则那次回读看到还有字，"
                "「被清空」分支根本不触发")
        else:
            ok("沙盒：clearTimes + restoreDraft（注入 + 落盘 + 200ms 清空 + 落剪贴板）")

    print()
    if bad_n == 0:
        print("清空重放自检全部通过（%d 项）" % ok_n)
        return 0
    print("清空重放自检未通过：%d 项失败 / %d 项通过" % (bad_n, ok_n))
    return 1


if __name__ == "__main__":
    sys.exit(main())
