#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 60 步：前台自己看，不等事件（前台轮询 + 事件流体检 + 切换回看）。

为什么再加一步：第 59 步把"窗口轨迹"落了盘，可 2026-12-11 720 那台的截图
还是读不出结论 —— 轨迹最新一条停在 `21:05:21`，而结论写在 `21:05:51`，
中间**一条 `TYPE_WINDOW_STATE_CHANGED` 都没有**（前台已经变成桌面）。
也就是说：轨迹对"什么事件都没发生的那 30 秒"是瞎的，而问题全在那 30 秒里。

这一节守四件事：
  1. 所有无障碍事件都计数（[evRecv]）—— 这是"事件流断了没有"唯一的证人；
  2. 演示 / 连点期间每 1.5 秒**自己读一次前台**，不用等事件；
     · 前台变了 → 写进轨迹（标「轮询」「无事件」）；
     · 连续 4.5 秒零事件 → 判「事件断流」落盘；
     · 这条 tick 自己迟到 → 主线程被占（必须带 screen，否则和 doze 分不开）；
  3. 程序**自己发的切换动作**也进轨迹（`动作·切→xxx`）——
     只有结果没有动作，是这次最难读的地方；
  4. 切完 0.8 秒回看一眼：startActivity 不抛异常 ≠ 系统真的切了
     （MIUI 关掉「后台弹出界面」时静默丢弃，连询问框都不弹）。

判据一律查**位置和完整条件**，不查"这几个字出现过" —— 本项目假绿过三次。
"""
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KT = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")

ok_n = 0
bad_n = 0


def ok(msg):
    global ok_n
    ok_n += 1
    print("  \u2713 " + msg)


def bad(msg):
    global bad_n
    bad_n += 1
    print("  \u2717 " + msg)


def read(p):
    with io.open(p, encoding="utf-8") as f:
        return f.read()


def strip_comments(s):
    out = []
    i = 0
    n = len(s)
    while i < n:
        c = s[i]
        if c == "/" and i + 1 < n and s[i + 1] == "/":
            j = s.find("\n", i)
            i = n if j < 0 else j
        elif c == "/" and i + 1 < n and s[i + 1] == "*":
            j = s.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif c == '"':
            j = i + 1
            while j < n:
                if s[j] == "\\":
                    j += 2
                    continue
                if s[j] == '"':
                    j += 1
                    break
                j += 1
            out.append(s[i:j])
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def fn_body(code, sig):
    i = code.find(sig)
    if i < 0:
        return None
    b = code.find("{", i)
    if b < 0:
        return None
    depth = 0
    j = b
    while j < len(code):
        if code[j] == "{":
            depth += 1
        elif code[j] == "}":
            depth -= 1
            if depth == 0:
                return code[b + 1:j]
        j += 1
    return None


def main():
    if not os.path.exists(KT):
        bad("文件不存在：" + os.path.relpath(KT, ROOT))
        print("\n自检未通过")
        return 1
    kt = strip_comments(read(KT))

    print("== 1. 事件计数：所有事件都数，且排在轨迹之前 ==")
    oe = fn_body(kt, "override fun onAccessibilityEvent(event: AccessibilityEvent?)")
    if oe is None:
        bad("找不到 onAccessibilityEvent")
    elif "evRecv++" not in oe:
        bad("没有事件计数：30 秒零事件时，分不清「没人切窗口」和「服务没在收事件」")
    elif kt.count("evRecv++") != 1:
        bad("evRecv++ 出现 %d 次：重复计数就等于没计数" % kt.count("evRecv++"))
    elif oe.find("evRecv++") > oe.find("traceWindow("):
        bad("计数排在轨迹之后：轨迹先 return 的那些事件（pkg==null）不会被数到")
    else:
        ok("所有事件都计数 · 位置在轨迹之前 · 只加一次")

    print("== 2. 轮询要挂得住：attached 闸之前挂，生命周期两头都收 ==")
    ac = fn_body(kt, "private fun attachAsConnected()")
    if ac is None:
        bad("找不到 attachAsConnected")
    elif "armFgWatch()" not in ac:
        bad("没有挂前台轮询：这条仪器写了没人开")
    elif "if (attached)" in ac and ac.find("armFgWatch()") > ac.find("if (attached)"):
        bad("轮询挂在 `if (attached)` 之后：系统 unbind 再 onRebind 时这里会提前 return，"
            "重新连上之后出事就没有取证了")
    else:
        ok("armFgWatch 挂在 attached 闸之前（onRebind 也能挂上）")
    od = fn_body(kt, "override fun onDestroy()")
    ob = fn_body(kt, "override fun onUnbind(intent: Intent?)")
    if od is None or "stopFgWatch()" not in od:
        bad("onDestroy 没撤轮询：服务销毁后 tick 还在跑，每次都要跨进程读窗口")
    elif ob is None or "stopFgWatch()" not in ob:
        bad("onUnbind 没撤轮询：解绑之后 tick 还在，读到的前台全是别人的")
    else:
        ok("onDestroy / onUnbind 两头都撤")

    print("== 3. 轮询本体：接力守卫 / 只在忙时读 / 迟到 / 断流 ==")
    aw = fn_body(kt, "private fun armFgWatch()")
    if aw is None:
        bad("找不到 armFgWatch")
    else:
        if "fgTickTask !== this" not in aw:
            bad("没有接力守卫：stopFgWatch 之后队列里那条还会再 post 一次，变成两条链并行")
        elif "postDelayed(this, FG_TICK_MS)" not in aw:
            bad("没有按 FG_TICK_MS 接力：只跑一次就断")
        elif "demoActive || batchActive || autoRunning" not in aw:
            bad("没有「只有忙的时候才读」的闸：平时每 1.5 秒一次跨进程读窗口是白烧电")
        elif "gap > FG_TICK_LATE_MS" not in aw:
            bad("不记 tick 迟到：主线程被占 30 秒和「根本没在跑」长得一模一样")
        elif "screen=" not in aw:
            bad("迟到那行没带 screen：doze 和主线程被占分不开（两种处置正相反）")
        elif "fgQuietTicks >= FG_QUIET_TICKS" not in aw:
            bad("没有连续零事件的判据：一次零事件是正常，4.5 秒零事件才是断流")
        elif "RunLog.append(" not in aw:
            bad("迟到 / 断流都没落盘：界面上 4 格留不住，等于没记")
        elif "tracePoll(" not in aw:
            bad("轮询看到的前台变化没写进轨迹：用户看到的还是那条断在 21:05:21 的轨迹")
        else:
            ok("接力守卫 · 只在忙时读 · 迟到带 screen · 断流判据 · 落盘 · 进轨迹")

    print("== 4. 轮询写进轨迹时要说清「这是轮询、这段时间没事件」 ==")
    tp = fn_body(kt, "private fun tracePoll(cur: String?, ev: Long)")
    if tp is None:
        bad("找不到 tracePoll")
    elif "pkgLabel(" not in tp:
        bad("tracePoll 没走 pkgLabel：同一个包名会在一份轨迹里有两种叫法")
    elif "无事件" not in tp:
        bad("轮询这条没标「无事件」：事后分不清这个切面是事件送的还是自己读到的")
    elif "winTrace.removeLast()" not in tp:
        bad("tracePoll 没走轨迹上限：一直涨会吃内存")
    else:
        ok("tracePoll · 走 pkgLabel · 标「无事件」· 有上限")

    print("== 5. 程序自己发的切换动作也要进轨迹 ==")
    ta = fn_body(kt, "private fun traceAction(what: String)")
    if ta is None:
        bad("找不到 traceAction：轨迹里只有结果、没有动作，那是最难读的一种")
    elif "winTrace.removeLast()" not in ta:
        bad("traceAction 没走轨迹上限")
    else:
        ok("traceAction 有上限 · 已定义")
    calls = kt.count("traceAction(") - 1
    if calls < 2:
        bad("traceAction 只被调用 %d 次：两个 startActivity 出口都要记" % calls)
    else:
        # 位置：每处 traceAction 后面（200 字内）必须紧跟它要记的那次 startActivity
        i = kt.find("private fun traceAction")
        good = 0
        start = 0
        while True:
            j = kt.find("traceAction(", start)
            if j < 0:
                break
            start = j + 1
            if i >= 0 and abs(j - i) < 40:
                continue
            seg = kt[j:j + 240]
            if "startActivity(intent)" in seg:
                good += 1
        if good < 2:
            bad("只有 %d 处 traceAction 紧挨着 startActivity：记的和做的对不上" % good)
        else:
            ok("两个 startActivity 出口都在动作之前记了一笔（%d 处）" % good)

    print("== 6. 切完 0.8 秒回看一眼：startActivity 不抛异常 ≠ 切过去了 ==")
    # 锚点取那句文案本身（它在回看的 lambda 体里），前后各留一段 ——
    # 用 "SWITCH_VERIFY_MS)" 当锚点会落到 postDelayed 的收尾括号之后，什么都看不到。
    k = kt.find("切了 ")
    if k < 0:
        bad("没有「切完回看」：MIUI 拦后台启动时 startActivity 照样返回成功，"
            "日志里只剩「正在切到目标应用…」然后干等 16 秒")
    else:
        seg = kt[max(0, k - 600):k + 400]
        if "SWITCH_VERIFY_MS" not in seg:
            bad("回看没按 SWITCH_VERIFY_MS 排：这条结论永远不出现")
        elif "!isTarget(after)" not in seg:
            bad("回看只判了 null 没判「是不是目标」：切到别的 App 也会被当成切成功")
        elif "后台弹出界面" not in seg:
            bad("回看没给出可执行的结论（MIUI「后台弹出界面」）：用户知道被拦了也不知道去哪开")
        elif "stopWork(" in seg or "stopDemo(" in seg:
            bad("回看里停了活：这一条只许说话，不许改行为")
        else:
            ok("0.8 秒回看 · 判 isTarget · 给出权限建议 · 不改行为")

    print()
    if bad_n:
        print("自检未通过：%d 项" % bad_n)
        return 1
    print("全部通过（%d 项）" % ok_n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
