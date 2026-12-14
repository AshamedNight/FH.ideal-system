#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 59 步：卡住时**把前因留住**（运行日志落盘 + 窗口轨迹）。

为什么单独一步：2026-12-11 用户拿到的截图只能证明「它现在在桌面」，
而「谁把它顶到桌面的」「顶之前最后在干什么」一条都不剩 ——
界面上四格日志被「看不到目标界面 / 正在切到目标应用」刷满了，
内存环 30 条也早被刷穿。**那不是功能缺失，是取证缺失**：
没有前因，任何修复都只能靠猜。

这一节守四件事：
  1. `logAuto` 每写一行就落盘（异步、有上限、可丢、按天分文件）；
  2. 窗口轨迹在 `isTarget` 之前记 —— 顶到桌面的那个窗口永远不是目标平台；
  3. 停在桌面时的停止文案要说清「不是列表页」和「后台启动可能被拦」；
  4. 现场包（TARGET_LOST）把轨迹送到面板，设备端还能长按复制。

判据是**位置和条件**，不是「出现过这几个字」—— 这个项目已经因为
「只查字符串存在」假绿过三次（见 .workbuddy/memory 12-10 / 12-11）。
"""
import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KT = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
RUNLOG = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/diag/RunLog.kt")
MAIN = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/ui/MainActivity.kt")
RELAY = os.path.join(ROOT, "relay/relay.js")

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
    """剥掉 // 与 /* */ —— 注释里到处都写着 isTarget / TYPE_WINDOW_STATE_CHANGED，
    不剥的话「位置判据」会被注释里的字骗过（这个项目踩过）。"""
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
    """取 `sig` 所在函数的 { } 体（大括号配对；字符串已剥好）。"""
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


def block_after(code, anchor):
    i = code.find(anchor)
    if i < 0:
        return None
    b = code.find("{", i + len(anchor) - 1)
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
    for p in (KT, RUNLOG, MAIN, RELAY):
        if not os.path.exists(p):
            bad("文件不存在：" + os.path.relpath(p, ROOT))
            print("\n自检未通过")
            return 1

    kt = strip_comments(read(KT))
    rl = strip_comments(read(RUNLOG))
    mn = strip_comments(read(MAIN))
    ry = read(RELAY)

    print("== 1. logAuto 每写一行就落盘 ==")
    la = fn_body(kt, "fun logAuto(note: String)")
    if la is None:
        bad("找不到 logAuto 函数体")
    else:
        if "RunLog.append(" not in la:
            bad("logAuto 没落盘：内存环一刷穿，出事前那几行就永远没了（这次就是）")
        elif "autoLog.first()" not in la:
            bad("落盘的不是带时间戳的那一行（append 之前 addFirst 已经把 hhmm 拼好了）")
        elif la.find("autoLog.addFirst(") > la.find("RunLog.append("):
            bad("落盘排在 addFirst 之前：写进盘的是上一行")
        else:
            ok("落盘 · 写的是 addFirst 之后那条（带 [HH:mm:ss]）")

    print("== 2. RunLog 的三条硬约束（异步 / 有上限 / 可丢） ==")
    if "Executors.newSingleThreadExecutor" not in rl:
        bad("没有单线程 IO 队列：主线程写盘会拖住演示（也可能 ANR）")
    elif "MAX_PENDING" not in rl or "dropped++" not in rl:
        bad("没有积压上限：主线程一卡，日志会一次性涌进来把内存吃光")
    elif "MAX_BYTES" not in rl or "appendText" not in rl:
        bad("没有单文件上限 / 不是追加写：文件会无限长，或者每次启动抹掉当天")
    elif "ThreadLocal.withInitial" in rl:
        bad("用了 ThreadLocal.withInitial（API 26+）—— minSdk 兜不住，低版本会崩")
    elif "applicationContext ?:" not in rl:
        bad("只抓 applicationContext：Application.onCreate 极早期它是 null（崩溃处理器就是这么被吞的）")
    else:
        ok("异步单线程 · 积压上限 · 按天上限 · 不用 API26 专属方法 · ctx 有兜底")

    print("== 2b. 心跳体检：只落盘，能回答「这 113 秒心跳跑没跑」 ==")
    hb = fn_body(kt, "private fun armDemoHeartbeat()")
    # 按名字找，**不锁参数表**：2026-12-12 加 quiet（多久没推进）时签名多了一个参数，
    # 锁死参数表的写法当场把这一节判红 —— 而那时候 traceBeat 本身好好的。
    tb = fn_body(kt, "private fun traceBeat(")
    if tb is None:
        bad("没有 traceBeat：下次再出现「N 秒没有任何动作」，那 N 秒里心跳跑没跑仍然无从判断")
    elif "RunLog.append(" not in tb:
        bad("心跳体检没落盘，等于没写")
    elif "logAuto(" in tb:
        bad("心跳体检写进了界面日志：4 格会被这行刷掉，用户反而看不到业务日志")
    elif "planned=" not in tb or "screen=" not in tb:
        bad("心跳体检缺关键字段（planned / screen）：息屏和「定时器没跑」两种原因分不开")
    elif "quiet=" not in tb:
        bad("心跳体检没写 quiet：只有「多久没写日志」，而「日志在滚、业务没动」"
            "恰恰是 2026-12-12 那台设备的形态")
    elif hb is None or "traceBeat(" not in hb:
        bad("traceBeat 没在心跳里调用（声明了不接线）")
    else:
        ok("traceBeat · 只落盘 · 在心跳里调用 · 带 planned/screen/quiet")

    print("== 3. 窗口轨迹：必须在 isTarget 之前记 ==")
    oe = fn_body(kt, "override fun onAccessibilityEvent(event: AccessibilityEvent?)")
    if oe is None:
        bad("找不到 onAccessibilityEvent")
    else:
        pt = oe.find("traceWindow(")
        pi = oe.find("if (!isTarget(pkg)) return")
        pm = oe.find("if (pkg == packageName) return")
        if pt < 0:
            bad("事件入口没记窗口轨迹：顶到桌面的那个包名永远不是目标平台，越过 isTarget 就丢了")
        elif pi < 0:
            bad("找不到 isTarget 那道闸 —— 判据位置没法验（可能被改写）")
        elif pt > pi:
            bad("轨迹记在 isTarget **之后**：等于没记（桌面 / 输入法 / 系统弹窗全被这行丢掉）")
        elif pm > 0 and pt > pm:
            bad("轨迹记在「自己的界面」之后：AutoReply 抢焦点这种情形看不到")
        else:
            ok("轨迹在 isTarget 和自己那两行 return 之前")

        if "TYPE_WINDOW_STATE_CHANGED" not in oe:
            bad("没判事件类型：所有事件都记会把 24 格瞬间刷穿")
        elif "TYPE_WINDOWS_CHANGED" in oe:
            bad("把 TYPE_WINDOWS_CHANGED 也记了：滚动 / 弹菜单就会刷穿（正是要避免的）")
        else:
            ok("只记 TYPE_WINDOW_STATE_CHANGED（不记 WINDOWS_CHANGED）")

    tw = fn_body(kt, "fun traceWindow(pkg: String?, cls: String?)")
    lb = fn_body(kt, "private fun pkgLabel(pkg: String?)")
    if tw is None:
        bad("找不到 traceWindow 函数")
    else:
        if "winTrace.removeLast()" not in tw:
            bad("轨迹没有上限：一直涨会吃内存")
        elif "pkgLabel(" not in tw:
            bad("轨迹没走 pkgLabel：包名 → 人话必须只有一份（否则「桌面」和 launcher 会混着出现）")
        elif "3_000L" not in tw:
            bad("没有同窗口去重：输入法自绘会连着发同一条，把有效轨迹挤掉")
        else:
            ok("有上限 · 有去重 · 包名走唯一的 pkgLabel")
    if lb is None:
        bad("找不到 pkgLabel：launcher 又没人翻成人话了")
    elif "桌面" not in lb:
        bad("pkgLabel 没把 launcher 翻成人话：用户看不懂 com.miui.home 是桌面")
    elif kt.count('"别的"') != 1:
        bad("「别的」这个兜底标签出现了不止一次：分类被写成了两套")
    else:
        ok("pkgLabel · launcher 翻成「桌面」· 分类只有一处")
    if kt.count("WIN_TRACE_MAX") < 2:
        bad("WIN_TRACE_MAX 没被用上（声明了不接线）")

    print("== 4. 停在桌面：说法要区分「不是列表页」 ==")
    br = block_after(kt, "if (frontFailCount > 25)")
    if br is None:
        bad("找不到 frontFail 的停止分支")
    else:
        if 'val onDesk = cur == null || cur == "com.miui.home"' not in br:
            bad("16 秒失败时不区分「在桌面」和「在别的 App」：用户拿着「请确认目标应用在前台」无从下手"
                "（判据查的是完整条件 —— 只查 onDesk / com.miui.home 出现过，改坏也能蒙过去）")
        elif "不是停在会话列表页" not in br:
            bad("没明说「不是停在列表页」：上一个 bug 的兜底会被误以为是同一个问题")
        elif "后台弹出界面" not in br:
            bad("没提 MIUI 拦后台启动：startActivity 静默失败时连询问框都不弹，那是唯一可执行的建议")
        else:
            ok("在桌面 · 认 com.miui.home · 说清不是列表页 · 给了可执行的权限建议")

        print("== 5. 现场包：轨迹要能上到面板 ==")
        if "TARGET_LOST" not in br:
            bad("停止时没上报现场包：面板上只剩「这台安静了」，和锁屏一个样")
        elif '"trace"' not in br:
            bad("现场包没带窗口轨迹：面板上看到的仍然只有结论")
        elif "windowTrace(10)" not in br:
            bad("现场包没取轨迹（只写了个空字段）")
        else:
            ok("TARGET_LOST · 带 trace · 取的是 windowTrace(10)")

    if "TARGET_LOST" not in ry:
        bad("relay 的 INC_LABEL 没有 TARGET_LOST：面板会直接显示英文 code")
    else:
        ok("relay 面板翻译了 TARGET_LOST")

    print("== 6. 设备上取得出（长按复制，且不阻塞主线程） ==")
    lg = block_after(mn, "statusVerdict.setOnLongClickListener")
    if lg is None:
        bad("状态块没有长按复制：日志落了盘却取不出来（设备没 root），等于没做")
    elif "RunLog.tail(" not in lg:
        bad("长按复制没读盘上的日志（那是唯一全量的）")
    elif "Thread {" not in lg:
        bad("读盘在主线程：几百 KB 会卡界面（甚至 ANR）")
    elif lg.find("RunLog.tail(") < lg.find("Thread {"):
        bad("RunLog.tail 排在 Thread 之外：看着搬进后台，实际还在主线程跑")
    elif "runOnUiThread" not in lg:
        bad("没有回到主线程写剪贴板：Android 上会抛（或被静默忽略）")
    else:
        ok("长按复制 · 后台读盘 · 回主线程写剪贴板")

    print()
    if bad_n:
        print("自检未通过：%d 项" % bad_n)
        return 1
    print("全部通过（%d 项）" % ok_n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
