#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""演示（全自动代发）的三道新闸门 + 一处假校验，接线是否真的接上了。

## 为什么需要这个脚本

2026-12-05 真机一句话概括了三个 bug：
「能填入，但不会发送，会直接退出会话，而且在还有未读的情况下提示没有未读消息了」。

拆开是三件事，每一件都不是"算法不对"，而是**接线错了**：

    1. 草稿交给输入法后是"挂起"（pending），不是"没写进去"。
       演示把 pending 当成没写进去，直接往下走 —— 点下一个未读、切走会话。
       用户看到：字在框里，没发出去，界面自己跳走了。

    2. 演示可能停在**会话列表页**，而列表页每行的"最后一条消息"会被当成
       会话内容读出来；按输入框算出的坐标又落在某个列表行上。
       点下去 = 跳进/跳出会话。

    3. 读不到昵称的平台（同城），"点了下一个未读换没换会话"的校验
       写成 `afterPeer.isNotEmpty() && afterPeer == peer` —— 两个空串，
       条件直接跳过。等于**没有校验**，日志还会写「已切到「」」。

这三条都属于"编译能过、precheck 也绿、真机上才炸"。所以判据全部查**顺序**
和**完整条件**，不查名字存在 —— 名字存在正是最早那版假绿的原因。

## 反向验证（写完之后必须逐条做过，否则等于没写）

    a. 把 pending 分支删掉（只剩 filled / else）
    b. 把 hasComposer 闸门从 demoDoSend 删掉
    c. 把 batchStep 的"不在聊天页"分支挪到 readMessages 之后
    d. 把 sameSession 的 else 分支改成 false
    e. 把 >> 加回 profiles.json
"""

import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from check_read_flow import batch_chat
from verify_assistant_greeting import read, strip_comments, func_body  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

CAPTURE = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
RUNNER = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/platform/ReplyRunner.kt")
NODEQ = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt")
SELECTOR = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/platform/Selector.kt")
PROFILES = os.path.join(ROOT, "app/src/main/assets/profiles.json")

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
    """这些片段必须按给定顺序出现，返回 None 或出错的那一段。"""
    pos = -1
    for n in needles:
        i = body.find(n, pos + 1)
        if i < 0:
            return n
        pos = i
    return None


def main():
    cap = strip_comments(read(CAPTURE))
    runner = strip_comments(read(RUNNER))
    nodeq = strip_comments(read(NODEQ))
    sel = strip_comments(read(SELECTOR))

    # ---- 1. pending 要一路传下去 ----
    print("== 1. 挂起（pending）不再被当成「没写进去」==")
    res = func_body(runner, "Result") or ""
    # data class 没有函数体，改用整段查
    m = re.search(r"data class Result\((.*?)\n    \)", runner, re.S)
    res = m.group(1) if m else ""
    if "val pending: Boolean" not in res:
        bad("ReplyRunner.Result 没有 pending 字段：演示分不清「等焦点」和「没写进去」")
    else:
        ok("Result.pending 存在")

    body = func_body(runner, "finish") or ""
    # 参数在 `{` 之前，func_body 只给函数体 —— 签名单独取
    msig = re.search(r"fun finish\((.*?)\)\s*\{", runner, re.S)
    sig = msig.group(1) if msig else ""
    if not re.search(r"pending:\s*Boolean\s*=\s*false", sig):
        bad("finish() 没有 pending 参数 —— 上游拿不到这个状态")
    elif not re.search(r"Result\(trace, draft, note, filled, copied, needsIme, pending\b", body):
        # 用正则是因为后面还会追加字段（2026-12-07 加了 filledText）。
        # 原来写死整串，加一个参数就让这条红掉 —— 判据应该盯「pending 有没有传」，不是盯整行。
        bad("finish() 没把 pending 传进 Result（参数加了但没接）")
    else:
        ok("finish() 把 pending 传进 Result")

    # 真正交付草稿那一处必须传 write.pending
    if "pending = write.pending" not in runner:
        bad("交付草稿那一处没有 pending = write.pending —— 一路上传到最后断了")
    else:
        ok("交付处传了 write.pending")

    after = func_body(cap, "afterBatchFill") or ""
    if "result.pending" not in after:
        bad("afterBatchFill 没有 result.pending 分支：挂起的草稿会被当成「这条不用回」往下走")
    else:
        e = seq(after, "result.filled", "result.pending", "demoAwaitFill")
        if e:
            bad("afterBatchFill 里 pending 分支不在 filled 之后 / 没调 demoAwaitFill（缺 %r）" % e)
        else:
            ok("afterBatchFill：filled → pending（等上屏）→ 其余才往下走")

    awaitfn = func_body(cap, "demoAwaitFill") or ""
    if not awaitfn:
        bad("没有 demoAwaitFill：pending 之后没有任何人去确认草稿上屏")
    else:
        if "hasComposer" not in awaitfn:
            bad("demoAwaitFill 不看 hasComposer —— 会话被切走后会对着别的界面乱点")
        if "armDemoSend" not in awaitfn:
            bad("demoAwaitFill 等到了草稿却不点发送（等于没用）")
        if "draft.isEmpty()" not in awaitfn:
            bad("demoAwaitFill 没判「框还是空的」—— 那就会对着空框点发送")
        ok("demoAwaitFill：有输入区 + 等到有字 + 才点发送")

    # ---- 2. 不在聊天页，一步都不能点 ----
    print("== 2. 会话列表页不能当成聊天页 ==")
    nb = func_body(nodeq, "hasComposer") or ""
    if not nb:
        bad("NodeQuery.hasComposer 不存在 —— 列表页和聊天页分不开")
    elif "profile.input.isEmpty()" not in nb:
        bad("hasComposer 没处理「这个平台没配 input」：会把演示挡在门外")
    else:
        ok("NodeQuery.hasComposer 存在（没配 input 的平台不做判断）")

    send = func_body(cap, "demoDoSend") or ""
    if "hasComposer" not in send:
        bad("demoDoSend 不看 hasComposer：列表页上会按输入框坐标乱点（= 直接退出会话）")
    else:
        # 必须在点发送之前 —— 放在后面就只是"点完再解释"
        e = seq(send, "hasComposer", "findSendButton")
        if e:
            bad("hasComposer 检查没有排在点发送之前（缺 %r 或顺序反了）" % e)
        else:
            ok("demoDoSend：先确认有输入区，再找发送键")

    after_tap = func_body(cap, "demoAfterTap") or ""
    if "hasComposer" not in after_tap:
        bad("demoAfterTap 不看 hasComposer：会话被点走之后会数到列表行上，误以为发出去了")
    else:
        ok("demoAfterTap 在数条数之前先确认还在聊天页")

    step = func_body(cap, "batchStep") or ""
    if "listUnreadRow" not in step:
        bad("batchStep 没有列表入口：停在列表页时永远只会「没看到下一个未读」")
    else:
        e = seq(step, "hasComposer", "listUnreadRow", "readMessages(root, profile)")
        if e:
            bad("列表入口没有排在「读消息」之前（缺 %r）—— 那还是会先把列表当会话读" % e)
        else:
            ok("batchStep：不在聊天页 → 点列表未读行 → 才读消息")

    # ---- 3. 换会话校验不能空转 ----
    print("== 3. 读不到昵称时也要能判「换没换会话」==")
    chat = batch_chat(cap)
    if not chat:
        bad("batchStep 的直接与挂起路径必须都进入 continueBatchChat")
    sp = func_body(nodeq, "sessionPrint")
    if sp is None:
        bad("NodeQuery.sessionPrint 不存在：读不到昵称的平台没有任何换会话判据")
    else:
        ok("NodeQuery.sessionPrint 存在")

    # 老写法必须已经被换掉：单独一个 isNotEmpty 短路 = 没有校验
    if re.search(r"if \(afterPeer\.isNotEmpty\(\) && afterPeer == peer\)", chat):
        bad("batchStep 还是老写法 `afterPeer.isNotEmpty() && afterPeer == peer`："
            "两个空串一起跳过，等于没校验")
    else:
        ok("老的「两个空串一起跳过」写法已经换掉")

    if "beforePrint" not in chat:
        bad("batchStep 没有记录点击前的指纹：afterPeer 为空时无从比较")
    else:
        e = seq(chat, "beforePrint", "clickNextUnread")
        if e:
            bad("指纹要在点击**之前**取（缺 %r）—— 点完再取，当然一样" % e)
        else:
            ok("点击前取指纹、点击后比对")
        # 光是"取了指纹"不算：必须真的拿它比对。第一版只查 beforePrint 存在，
        # 把 else 分支改成 false 照样全绿 —— 又一次「只查一半」。
        if "NodeQuery.sessionPrint(f, profile) == beforePrint" not in chat:
            bad("读不到昵称的分支没有真的比对指纹（`sessionPrint(...) == beforePrint`）—— 校验还是空转")
        else:
            ok("读不到昵称时用指纹比对（不是空口说换过了）")

    # ---- 4. 不再有「任何 >> 都当按钮」 ----
    print("== 4. 不再把任意 >> 当成「下一个未读」==")
    try:
        prof = json.load(io.open(PROFILES, encoding="utf-8"))
    except Exception as e:
        bad("profiles.json 读不了：%s" % e)
        prof = {}
    offenders = []
    for pkg, v in prof.items():
        if not isinstance(v, dict):
            continue
        for s in (v.get("nextUnread") or []):
            if s.get("by") == "text" and s.get("value") == ">>":
                offenders.append(pkg)
    if offenders:
        bad("这些平台还在用 text=>> 兜底：%s —— 界面上任何箭头都会被点，点错就是跳走"
            % ", ".join(offenders))
    else:
        ok("没有平台再用 text=>> 兜底")

    # ---- 6. 「没有未读」这句话必须是有依据的 ----
    print("== 6. 「没有未读」不能是「我没找到入口」==")
    if "unreadLeft" not in nodeq:
        bad("NodeQuery.unreadLeft 不存在：顶栏未读数读不到，「是否还有未读」就只能靠猜")
    else:
        ok("NodeQuery.unreadLeft 存在")
    if "unreadCount = o.selectors(" not in sel:
        bad("Selector 没解析 unreadCount（同城配了也不会生效）")
    else:
        ok("Selector 解析 unreadCount")
    if "NodeQuery.unreadLeft" not in cap:
        bad("unreadLeft 没有调用方 —— 定义了没人调 = 没做")
    else:
        ok("unreadLeft 有调用方")
    # 判据要落在**具体函数**上。第一版只在整份文件里找「顶栏还剩」，
    # 结果把 batchStep 那行删掉照样全绿（demoRotatePlatform 里还有一句）——
    # 又一次「只查名字/只查文件级」。
    stepb = chat
    if "NodeQuery.unreadLeft(root, profile)" not in stepb:
        bad("batchStep 没读顶栏未读数：每步日志里看不出「还剩几条」")
    elif "顶栏还剩" not in stepb:
        bad("batchStep 读到了未读数却没写进日志（读了不显示等于没读）")
    else:
        ok("batchStep 每步日志带顶栏未读数")

    rotb = func_body(cap, "demoRotatePlatform") or ""
    if "leftNow != null && leftNow > 0" not in rotb:
        bad("demoRotatePlatform 没有「未读数 > 0」这一支：还是会说「没有未读」")
    else:
        ok("demoRotatePlatform 按顶栏未读数区分两种「没找到」")
    if "暂时没有未读会话" in cap:
        bad("还在说「暂时没有未读会话」：判据只是没找到按钮，屏幕上的红点可能还在")
    else:
        ok("不再把「没找到入口」说成「没有未读」")

    # ---- 5. listItem / listUnread 不再是死配置 ----
    print("== 5. listItem / listUnread 真的被解析了 ==")
    if "listItem = o.selectors(" not in sel:
        bad("Selector 没解析 listItem —— 配置里写了也不会生效（心遇早就写了这一条，一直是死的）")
    else:
        ok("Selector 解析 listItem")
    if "listUnread = o.selectors(" not in sel:
        bad("Selector 没解析 listUnread")
    else:
        ok("Selector 解析 listUnread")

    # 声明了必须有调用方（"定义了没人调 = 没做"）
    if "listUnreadRow" not in cap:
        bad("listUnreadRow 没有调用方：写了等于没写")
    else:
        ok("listUnreadRow 有调用方")

    # 点击必须点行右侧：居中会落在头像上，进的是个人主页
    row = func_body(cap, "clickListRow") or ""
    if not row:
        bad("没有 clickListRow")
    elif "0.62" not in row:
        bad("clickListRow 没有落在行右侧（0.62）：点正中会命中头像，进的是个人主页")
    else:
        ok("clickListRow 点行右侧，避开头像")

    # ---- 7. 换会话：只靠「下一个未读」箭头，不回列表 ----
    #
    # 2026-12-06 用户明确要求：右下角那个箭头就是未读的存在证明 ——
    # 它在就还有未读，它不在就代表没有了。所以全程留在会话页里换，
    # **不要**按返回回列表（返回按多了就是一路退出 App）。
    print("== 7. 换会话：靠「下一个未读」箭头，不回列表 ==")
    if "demoWentBack" in cap:
        bad("还有 demoWentBack：演示又在按返回回列表了（用户要求不切会话列表）")
    else:
        ok("没有「按过返回」的标记：不会一路按到退出 App")
    if "GLOBAL_ACTION_BACK" in step or "GLOBAL_ACTION_BACK" in chat:
        bad("batchStep 还在按返回：用户要求一直在会话页里换会话")
    else:
        ok("batchStep 里没有返回动作")
    # 2026-12-07 起这里不再是「结束」：箭头不在 = 这一轮可能做完了，进**冷却待命**，
    # 等箭头回来接着发（用户报的正是"三次重试用完之后，箭头回来也不点了"）。
    if "enterDemoCool(" not in chat:
        bad("箭头不在就直接结束了：用户报的「三次重试用完、箭头回来也不点」会原样复现")
    else:
        # 必须排在「稍微再看」的重试**之后**：刚发完那一下箭头常常还没渲染出来，
        # 一次找不到就进冷却，等于一开始就先歇着。
        e = seq(chat, "没看到「下一个未读」", "enterDemoCool(")
        if e:
            bad("冷却排在重试之前（缺 %r）：刚发完那一下还没渲染出来就去歇着了" % e)
        else:
            ok("箭头不在 → 先重试几次，再进冷却待命（不回列表）")
    cool = func_body(cap, "enterDemoCool") or ""
    if "它不进无障碍树" not in cool:
        bad("冷却停下时的措辞没留余地：同城那颗球在屏幕上、却不在无障碍树里，"
            "直接断言「平台没有未读」会让用户看着球以为程序坏了")
    else:
        ok("措辞留了余地：说清「可能是它不进无障碍树」，而不是断言平台没有未读")
    # 停在列表页（开始演示时可能就在那）仍要能进去：这条入口还在
    if "profile.listItem.isEmpty()" not in step:
        bad("batchStep 在列表页上没有「没配 listItem 就停」的分支：只会在列表里瞎转")
    else:
        ok("停在列表页时仍按 listItem 进会话（没配就停，不瞎点）")

    # ---- 8. 同城两份真机 dump：列表页 / 聊天页怎么分（2026-12-06） ----
    print("== 8. 两页判别：列表行 vs 消息气泡（同城的同名 id）==")
    composer = func_body(nodeq, "hasComposer") or ""
    chatpage = func_body(nodeq, "isChatPage") or ""
    looks = func_body(nodeq, "looksLikeConversationList") or ""
    unread = func_body(nodeq, "unreadLeft") or ""

    if "looksLikeConversationList" not in composer:
        bad("hasComposer 没用 listItem 认列表页：同城的 pageHint 里有 #recyclerview，"
            "列表页也有同一个 id → 这一道永远返回 true")
    else:
        e = seq(composer, "looksLikeConversationList", "idHints")
        if e:
            bad("「树里有列表行 → 不是聊天页」排在 pageHint 之后（缺 %r）："
                "先命中 recyclerview 就 return true 了，这一行永远走不到" % e)
        else:
            ok("先按结构否掉列表页，再看 pageHint")

    if not re.search(r"messageList\.none\s*\{\s*it\s*==\s*\w+\s*\}", composer):
        bad("pageHint 里没排除「和 messageList 相同的选择器」—— "
            "那是消息列表，列表页也有，拿它当聊天页判据必假绿")
    else:
        ok("pageHint 排除了 messageList 里的选择器")

    if "looksLikeConversationList" not in chatpage:
        bad("isChatPage 还在只看 pageHint：列表页会被判成聊天页（生成/日志会读列表预览）")
    else:
        e = seq(chatpage, "looksLikeConversationList", "pageHint")
        if e:
            bad("isChatPage 的列表判据排在 pageHint 之后（缺 %r）" % e)
        else:
            ok("isChatPage 也先否掉列表页")

    if "CONTENT_BOX_IDS" not in looks:
        bad("looksLikeConversationList 只看 id 不看气泡：万一某个平台在聊天页也用 ll_root_view 包消息行，"
            "聊天页会被判成列表页（演示原地打转）")
    else:
        ok("列表行还要「子树里没有消息气泡」（防聊天页复用同名行 id）")

    if "insideListItem" not in unread:
        bad("unreadLeft 没排除列表行里的红点：同城 #tv_unread_count 在列表页是每行红点、"
            "聊天页是顶栏总数，会把「第一行 1 条」读成「总共还剩 1 条」")
    else:
        e = seq(unread, "insideListItem", "takeWhile")
        if e:
            bad("排除列表行的判断排在解析数字之后（缺 %r）：先 return 了" % e)
        else:
            ok("顶栏未读数跳过列表行里的同名红点")

    # 声明了没接线 = 没做
    for fn, why in (
        ("listUnreadCount", "列表页数不出「还有几行带红点」"),
        ("listRowName", "日志说不出点开的是谁"),
    ):
        if fn not in cap:
            bad("%s 没有调用方 —— %s（定义了没人调 = 没做）" % (fn, why))
        else:
            ok("%s 有调用方" % fn)

    if "enterChatFromList" not in cap:
        bad("从列表进会话只等一次：同城加载历史消息常超过 0.9 秒，一次判死会让演示"
            "停在「点了一下但没进到聊天页」")
    else:
        body = func_body(cap, "enterChatFromList") or ""
        # 查**重试条件**，不查常量名：常量还出现在结尾那句提示里
        # （"2 秒内没进到聊天页"），把 `if (attempt < ...)` 改成 `if (false)`
        # 照样能绿 —— 又一个「只查名字 = 没查」。
        if not re.search(r"if\s*\(\s*attempt\s*<\s*DEMO_ENTER_CHAT_TRIES\s*\)", body):
            bad("enterChatFromList 的重试条件不是 attempt < DEMO_ENTER_CHAT_TRIES："
                "写死一次就判死，或者根本没重试")
        elif "enterChatFromList(attempt + 1)" not in body:
            bad("enterChatFromList 没有递归重试（条件里加了次数，但不真的再试）")
        else:
            ok("进会话最多重试 DEMO_ENTER_CHAT_TRIES 次")

    prof = json.load(io.open(PROFILES, encoding="utf-8"))
    fox = prof.get("com.huwei.fox") or {}
    miss = [k for k in ("listItem", "listUnread", "listName") if not fox.get(k)]
    if miss:
        bad("同城没配 %s：从列表进不去，也没法判断哪一行有未读" % ("、".join(miss)))
    else:
        ok("同城 listItem / listUnread / listName 都配了")

    if "listName = o.selectors" not in sel:
        bad("Selector 没解析 listName —— 配置写了也没人读（声明了没接线）")
    else:
        ok("Selector 解析 listName")

    print()
    if bad_n == 0:
        print("演示闸门自检全部通过（%d 项）" % ok_n)
        return 0
    print("演示闸门自检未通过：%d 项失败 / %d 项通过" % (bad_n, ok_n))
    return 1


if __name__ == "__main__":
    sys.exit(main())
