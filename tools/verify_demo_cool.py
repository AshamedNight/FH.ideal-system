#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""演示的「冷却自启动」：暂时没有下一个会话时不要结束，等它回来。

## 2026-12-07 用户

「在没有下一个会话的时候，已经用完了三次点击下一个会话，那么在重新出现下一个会话的时候，
就不会自动再点击下一个会话，能不能做一个冷却的自启动？在检测到新会话的时候重新激活继续运行」

真机日志（用户截图）：
    13:33:55  没看到「下一个未读」，稍等再看（第 3 次）
    13:33:54  没看到「下一个未读」，稍等再看（第 2 次）
    13:33:50  没看到「下一个未读」，稍等再看（第 1 次）
    13:33:50  演示：已发 0/30

三次重试合计约 4 秒。而「对面几分钟后才回」是这个平台的常态 ——
于是演示在这里 `stopDemo` 收工，等箭头真的重新出现，已经没人去点了。

## 判据分四段

1. 找不到箭头 → **冷却是唯一出口**（不是结束）；只有"框里还留着没发出去的字"才停。
2. 冷却自己会退避（4s→8s→16s→20s 封顶）、有上限（15 分钟）、**不消耗时长预算**。
3. 有两条叫醒路径：定时轮询 + 无障碍事件里一看到箭头就立刻接上（`wakeDemoCool`）。
   两条必须互斥（先撤排队的轮询再叫醒），否则会连点两次箭头、连切两个会话。
4. 停止 / 开新一场必须把冷却一起清掉 —— 否则点了「停止」它 20 秒后又自己动。

## 反向验证（写完必须做，否则等于没写）

    a. 把 enterDemoCool 换回 stopDemo → 用户报的"箭头回来也不点了"原样复现
    b. demoGuardOk 去掉 `demoCoolStart == 0L` → 冷却期间到时长上限就被收掉
    c. leaveDemoCool 去掉 `demoDeadline += waited` → 同上，只是晚一步
    d. enterDemoCool 里不 removeCallbacks 就 postDelayed → 两次轮询叠在一起
    e. wakeDemoCool 去掉 `demoCoolStart == 0L` → 不在冷却也每 2 秒跑一次 batchStep
    f. wakeDemoCool 里先 post 再 removeCallbacks → 排队的那条没撤，两条链同时跑
    g. clearDemoState 不清 demoCoolStart → 点了停止，20 秒后它自己又动
    h. clearDemoState 不撤 demoCoolTask → 同上（而且更隐蔽：标记清了，任务还在）
    i. 把 SEND 那道闸删掉 → 框里还留着没发出去的字时，会进冷却而不是停下说清楚
    j. 沙盒 armCoolTest 不排除当前会话 → 点「下一个」切回自己，判成"没换会话"
"""

import io
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from check_read_flow import batch_chat
from verify_assistant_greeting import read, strip_comments, func_body  # noqa: E402

CAP = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
MOCK = os.path.join(ROOT, "mockplatform/src/main/java/com/mock/chat/MainActivity.kt")

fails = []


def ok(msg):
    print("  ✓ " + msg)


def bad(msg):
    fails.append(msg)
    print("  ✗ " + msg)


def need(cond, msg):
    if cond:
        ok(msg)
    else:
        bad(msg)
    return cond


def seq(body, *needles):
    """按顺序找。返回第一个找不到的 needle（全都按顺序找到 → None）。

    **注意方向**：返回 None 才是"顺序正确"。上一版判据写成 `seq(...) is None`
    表示失败，正好反了 —— 十二项判据全绿、改坏也不红。
    """
    pos = -1
    for n in needles:
        i = body.find(n, pos + 1)
        if i < 0:
            return n
        pos = i
    return None


def block_after(s, anchor):
    """anchor 之后的第一个 `{...}`（括号配对，跳过字符串）。

    只查"这句话在文件里"是不够的：同一个函数里有好几个 `{`，
    判据必须知道那句话**在不在那个分支里**（2026-12-07 踩过：把调用挪到别的分支，全绿）。
    """
    i = s.find(anchor)
    if i < 0:
        return None
    i = s.find("{", i)
    if i < 0:
        return None
    depth = 0
    j = i
    in_str = False
    while j < len(s):
        ch = s[j]
        if in_str:
            if ch == "\\":
                j += 2
                continue
            if ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return s[i + 1:j]
        j += 1
    return None


def main():
    raw_cap = read(CAP) if os.path.exists(CAP) else ""
    cap = strip_comments(raw_cap)
    raw_mock = read(MOCK) if os.path.exists(MOCK) else ""
    mock = strip_comments(raw_mock)

    if not cap:
        bad("读不到 CaptureService.kt")
        return
    if not mock:
        bad("读不到假平台 MainActivity.kt")
        return

    print("== 1. 找不到箭头 → 冷却，而不是结束 ==")
    # **rfind**：`val tail = inputRowTail` 在 demoDoSend 里也有一处（12 空格缩进），
    # find 会取到那一处，段就横跨半个文件 —— 数出 16 处 stopDemo，判据当场失去意义。
    start = cap.rfind("val tail = NodeQuery.inputRowTail(root, profile)")
    end = cap.find("if (batchWaitStart == 0L) {", start) if start >= 0 else -1
    if start < 0 or end < 0:
        bad("找不到演示收场那一段（val tail = inputRowTail … 到连点待命之前）—— 结构变了，脚本要跟着改")
        branch = ""
    else:
        branch = cap[start:end]
        if "enterDemoCool(" not in branch:
            bad("演示收场里没有 enterDemoCool：箭头不在就直接结束，用户报的「回来也不点」原样复现")
        elif "stopDemo(" not in branch:
            bad("演示收场里一个 stopDemo 都没有：框里那句认不出是谁写的时也会进冷却，等于把故障当等待")
        elif branch.count("stopDemo(") != 1:
            bad("演示收场里有 %d 处 stopDemo：除了「框里有字且认不出是我们写的」之外不该再停"
                % branch.count("stopDemo("))
        elif "&& demoBoxHasText(root, profile)" not in branch:
            # 有的平台发送键恒常可见（那一格和框里有没有字无关）——
            # 只看形状会把"已经发完、框是空的"也判成"上一条没发出去"，
            # 然后在这条分支上来回打转（本机实测：每 8 秒转一圈）。
            # 判据原来写的是 `&& hasDraft`（就地算内容/形状），2026-12-11 收成
            # demoBoxHasText 一份 —— 它内部就是"内容优先、读不到只认我们自己的账"，
            # 720x1600 那台空框恒判 SEND 的病根正是在它里面修的。
            bad("SEND 那道闸没配「框里真的有字」：发送键恒常可见的平台上会空转")
        elif seq(branch, "if (tail == NodeQuery.InputRowTail.SEND && demoBoxHasText(root, profile)) {",
                 "demoSendWhatIsThere(", "stopDemo(",
                 "enterDemoCool(") is not None:
            bad("顺序不对：必须先「框里有字 → 自己点发送」，发不了才停；其余才进冷却")
        elif "找不到「下一个未读」入口 —— 如果屏幕上右下角那颗球还在" in raw_cap:
            bad("还留着旧的无条件收尾文案：说明有一段没改到")
        else:
            ok("演示收场：SEND 且有字 → 自己点发送（发不了才停）；其余 → 冷却待命")

    # 短重试那一段在 `val tail` **之前**（branch 取不到），所以查整个 batchStep。
    bs = batch_chat(cap)
    if "demoCoolStart == 0L && nextMiss < nextMissLimit" not in bs:
        # 本机实测（2026-12-07）：冷却轮询每轮又走一遍三次短重试，
        # 日志变成「稍等再看 ×3 → 冷却 → 稍等再看 ×3」，还把 4 秒退避拖成 7 秒起。
        bad("冷却中还在走那三次短重试：每轮冷却先刷三行「稍等再看」，退避被拖成 7 秒起")
    else:
        ok("冷却中跳过那三次短重试（退避节奏才真的是 4/8/16/20 秒）")

    print("== 2. 冷却：退避、上限、不烧时长预算 ==")
    m_first = re.search(r"DEMO_COOL_FIRST_MS\s*=\s*([\d_]+)L", raw_cap)
    m_max = re.search(r"DEMO_COOL_MAX_MS\s*=\s*([\d_]+)L", raw_cap)
    m_lim = re.search(r"DEMO_COOL_LIMIT_MS\s*=\s*(.+?)\s*$", raw_cap, re.M)
    if not (m_first and m_max and m_lim):
        bad("三个冷却常量没找全（DEMO_COOL_FIRST_MS / MAX_MS / LIMIT_MS）")
        first = mx = lim = -1
    else:
        first = int(m_first.group(1).replace("_", ""))
        mx = int(m_max.group(1).replace("_", ""))
        lim_expr = m_lim.group(1).strip()
        lm = re.match(r"(\d+)\s*\*\s*60_000L", lim_expr)
        lim = int(lm.group(1)) * 60_000 if lm else -1
        if lim < 0:
            bad("DEMO_COOL_LIMIT_MS 不是「N * 60_000L」的形式，脚本读不出分钟数：%r" % lim_expr)
        else:
            if not (2_000 <= first <= 10_000):
                bad("冷却首次间隔 %dms 不合理：小于 2 秒太吵，大于 10 秒用户以为停了" % first)
            elif mx > 30_000:
                bad("冷却间隔封顶 %dms 太长：真机上一分钟才看一眼，等于没在等" % mx)
            elif mx < first * 2:
                bad("封顶 %dms 还不到首次的两倍（%dms）：根本没有退避" % (mx, first))
            elif lim < 5 * 60_000:
                bad("冷却上限只有 %d 分钟：对方几分钟后才回是常态，太短等于没做" % (lim // 60_000))
            else:
                # 离线复算：15 分钟里实际看几眼（太疏就等于没在等）
                poll, t, looks = first, 0, 0
                while t < lim:
                    t += poll
                    looks += 1
                    poll = min(poll * 2, mx)
                ok("冷却 %d~%dms、上限 %d 分钟；离线复算：上限内看了 %d 眼"
                   % (first, mx, lim // 60_000, looks))
                if looks < 30:
                    bad("上限内只看了 %d 眼：间隔太疏，箭头出现后要等很久才接上" % looks)

    cool = func_body(cap, "enterDemoCool") or ""
    if not cool:
        bad("enterDemoCool 不存在：冷却这条路没有实现")
    else:
        if "demoCoolPollMs = (demoCoolPollMs * 2).coerceAtMost(DEMO_COOL_MAX_MS)" not in cool:
            bad("enterDemoCool 没有退避：每 4 秒遍历一次整棵树，15 分钟就是 200 多次")
        elif "now - demoCoolStart >= DEMO_COOL_LIMIT_MS" not in cool:
            bad("enterDemoCool 没有上限：找不到箭头就永远等下去，用户不知道它到底还在不在")
        elif ("        demoCoolTask?.let { mainHandler.removeCallbacks(it) }\n"
              "        val task = Runnable {") not in cool:
            # 只查「出现过 removeCallbacks」不够：这个函数里有两处（超时那一支也有一处），
            # 删掉排队前那处照样绿（R4 反向验证抓到的）。要查**紧贴在 val task 之前**。
            bad("enterDemoCool 排下一轮之前没撤上一条（要的是紧贴在 val task 之前那一行）："
                "两条轮询会叠在一起")
        elif "stopDemo(" not in cool:
            bad("enterDemoCool 到上限后没停：会一直在冷却里转")
        else:
            ok("enterDemoCool：退避到 %dms 封顶、上限 %d 分钟、每轮只排一条"
               % (mx, lim // 60_000 if lim > 0 else -1))

    leave = func_body(cap, "leaveDemoCool") or ""
    if not leave:
        bad("leaveDemoCool 不存在：冷却结束后没人把等待的时间补回预算")
    else:
        if "demoDeadline += waited" not in leave:
            bad("leaveDemoCool 不补时长预算：跑 10 分钟 + 冷却 15 分钟，一回来就报「到上限」")
        elif "demoCoolStart = 0L" not in leave:
            bad("leaveDemoCool 不清 demoCoolStart：下一轮 batchStep 会以为还在冷却")
        elif "removeCallbacks" not in leave:
            bad("leaveDemoCool 不撤排队的轮询：箭头已经切过去了，旧任务还会再跑一次 batchStep")
        elif ("        demoCoolTask?.let { mainHandler.removeCallbacks(it) }\n"
              "        demoCoolTask = null") not in leave:
            bad("leaveDemoCool 撤了任务却没置空引用：下一个 enterDemoCool 会去 remove 一个已执行的任务"
                "（无害但会掩盖「其实没排上」）")
        else:
            ok("leaveDemoCool：清标记 + 撤轮询 + 把等待补回时长预算")

    guard = func_body(cap, "demoGuardOk") or ""
    if not guard:
        bad("demoGuardOk 不存在")
    elif "demoCoolStart == 0L && SystemClock.elapsedRealtime() > demoDeadline" not in guard:
        bad("demoGuardOk 的时长闸没排除冷却期：等 15 分钟回来第一眼就被「到上限」收掉")
    else:
        ok("demoGuardOk：冷却期间不判时长（等不是干活）")

    clicked = cap.find("leaveDemoCool(\"「下一个未读」回来了\")")
    if clicked < 0:
        bad("点中「下一个未读」之后没 leaveDemoCool：冷却不会结束，deadline 也不会补")
    else:
        before = cap[max(0, clicked - 400):clicked]
        if "nextMiss = 0" not in before:
            bad("leaveDemoCool 没挂在「点中了」那条路上：位置不对")
        else:
            ok("点中箭头 → 先清 nextMiss，再结束冷却")

    print("== 3. 第二条叫醒路径：界面事件（检测到新会话就接上） ==")
    wake = func_body(cap, "wakeDemoCool") or ""
    if not wake:
        bad("wakeDemoCool 不存在：只能等 4~20 秒的轮询，用户会觉得「好久才动」")
    else:
        if "demoCoolStart == 0L" not in wake or "!demoActive" not in wake:
            bad("wakeDemoCool 不判「在不在冷却」：不在冷却时也会每 2 秒叫一次 batchStep")
        elif "hasNextUnread" not in wake:
            bad("wakeDemoCool 不确认箭头真的出现了：界面随便变一下就重跑，等于轮询没了节流")
        elif seq(wake, "demoCoolTask?.let { mainHandler.removeCallbacks(it) }",
                 "mainHandler.post {") is not None:
            bad("wakeDemoCool 先叫醒再撤轮询：排队的那条没被撤掉，两条链会各点一次箭头")
        elif "2_000L" not in wake:
            bad("wakeDemoCool 没有节流：列表重排一次几十个事件，会把主线程拖住")
        else:
            ok("wakeDemoCool：只在冷却中、确认箭头在、撤掉轮询后再叫醒、节流 2 秒")

    if "wakeDemoCool(pkg)" not in cap:
        bad("onAccessibilityEvent 没接 wakeDemoCool：事件那条路等于没做")
    elif seq(cap, "if (!batchActive) maybeResumeBatch(pkg)", "wakeDemoCool(pkg)") is not None:
        bad("wakeDemoCool 不在 maybeResumeBatch 之后：两条「重新激活」的路径顺序乱了")
    else:
        ok("界面事件 → 冷却中的提前叫醒（接在连点观察期之后）")

    print("== 4. 停止 / 开新一场必须连冷却一起清掉 ==")
    clear = func_body(cap, "clearDemoState") or ""
    if not clear:
        bad("clearDemoState 不存在")
    else:
        if "demoCoolStart = 0L" not in clear:
            bad("clearDemoState 不清 demoCoolStart：点了停止，20 秒后轮询又把 batchStep 拉起来")
        elif "demoCoolTask?.let { mainHandler.removeCallbacks(it) }" not in clear:
            bad("clearDemoState 不撤 demoCoolTask：标记清了、任务还在，一样会自己动")
        else:
            ok("clearDemoState：标记 + 定时任务都清")

    startf = func_body(cap, "startDemo") or ""
    if not startf:
        bad("startDemo 不存在")
    elif "demoCoolStart = 0L" not in startf:
        bad("startDemo 不重置冷却：上一场留下的 demoCoolStart 会让新一场一开就跑完时限补偿")
    else:
        ok("startDemo：新一场从「不在冷却」开始")

    hb = func_body(cap, "armDemoHeartbeat") or ""
    if not hb:
        bad("armDemoHeartbeat 不存在")
    elif "demoCoolStart == 0L" not in hb or "idle > DEMO_STALL_RECOVER_MS" not in hb:
        bad("心跳的「没人排下一步」没排除冷却：冷却期每 20 秒被拉去 batchStep 一次，"
            "退避全废、用户以为坏了")
    else:
        ok("心跳：冷却中的静默不报警（那是设计，不是卡住）")

    print("== 5. 沙盒：复刻「箭头消失一阵子再回来」 ==")
    if 'hasExtra("coolTest")' not in mock:
        bad("假平台没有 coolTest 注入：本机永远验不出这条（演示一结束就没有下一个人）")
    elif 'putLong("cool_test_ms", coolTestMs)' not in mock:
        bad("coolTest 不落盘：演示中途会 am start 重进，第二段就退回「不收箭头」")
    elif "armCoolTest()" not in (func_body(mock, "commitSend") or ""):
        bad("commitSend 没调 armCoolTest：发完不会收箭头，冷却那条路走不到")
    else:
        arm = func_body(mock, "armCoolTest") or ""
        if not arm:
            bad("armCoolTest 不存在")
        elif "forEachIndexed" not in arm or "i == openIndex" not in arm:
            bad("放回未读时没排除当前会话：点「下一个」会切回自己，主 App 判「没换会话」")
        elif "renderNext()" not in arm:
            bad("armCoolTest 不刷新箭头：树里那个按钮的可见性没变，主 App 看不到")
        elif seq(arm, "1_500L", "1_500L + coolTestMs") is not None:
            bad("收箭头 / 放回来共用一个时刻：得先让它确认发出（1.5 秒）再收，隔 coolTestMs 才放回")
        else:
            ok("沙盒 armCoolTest：发完 1.5 秒收箭头 → coolTestMs 后放回（排除当前会话）")

    print()
    if fails:
        print("未通过 %d 项：" % len(fails))
        for f in fails:
            print("  - " + f)
        sys.exit(1)
    print("全部通过。")


if __name__ == "__main__":
    main()
