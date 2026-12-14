#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
「输入框可以填字，但是不能发送」—— 那一半原因可能是我们自己的键盘。

## 真机事实（2026-12-13 10:39:41，720 那台）

    10:39:26  已点发送（第 1/200 条，按坐标点（640,1203）），等平台确认…
    10:39:40  没看到刚写的那句上屏，换一种方式点发送
    10:39:41  输入框读不到内容（这个平台的输入框不在无障碍树里），按已填入处理
    10:39:41  演示停下：这个平台的发送键点不动（坐标手势、节点点击都试了，
              输入框也没声明「发送」动作）—— 把上面几行发我，我按坐标补配置

三件事实：

  · 字**填进去了**（平台收到了 commitText，用户可以看见）；
  · 点发送（坐标手势）**派发成功**（`dispatchGesture` 返回 true，日志没报失败）；
  · 平台**一条没收到**，三次都这样。

`dispatchGesture` 返回 true 只说明"手势进了系统"，**不说明谁消费了它**。
输入法自己也是一个窗口 —— 落点只要落在键盘上，触摸先到输入法，App 一个字节都收不到。
屏幕矮的机器（720 那台）输入行贴着键盘上沿，最容易撞上；而 `tapAt` 的落点
按输入框矩形算，算得再准也躲不开"那一格被键盘盖住"。

## 判据守什么

1. 输入法报得出**面板顶边在屏幕上的 y**（`panelTopY()`），键盘显示时测、收起时清；
2. 落点压在面板上时**不许点**（点了也是空点，只会让日志看起来像成功）；
3. 那种情形下先走**编辑器动作**（不经过屏幕坐标的唯一通道）；
4. 编辑器动作的判据是**输入框自己声明的** action（SEND / GO / DONE），
   而且**多行输入框一个都不碰**（多行的回车是换行）；
5. `performSendAction` 把声明的那个 action **原样发回去**，不许硬写 SEND；
6. 每一行「点发送」都带面板顶 y —— 事后能直接判断"量错了"还是"被挡住了"。
"""
import os
import re

ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")
IME = os.path.join(J, "ime", "AutoReplyImeService.kt")
CS = os.path.join(J, "capture", "CaptureService.kt")

fail = 0


def bad(msg):
    global fail
    fail += 1
    print("  FAIL " + msg)


def ok(msg):
    print("  ok   " + msg)


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def strip_comments(src):
    """去掉 // 与 /* */ 注释，保留字符串 —— 判据只认代码，不认注释里的同名话。"""
    out = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == '"':
            out.append(c)
            i += 1
            while i < n:
                if src[i] == "\\":
                    out.append(src[i:i + 2])
                    i += 2
                    continue
                out.append(src[i])
                if src[i] == '"':
                    i += 1
                    break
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
        out.append(c)
        i += 1
    return "".join(out)


def block_from(text, idx, opener="{"):
    """从 idx 起第一个 opener 开始，按括号配对切出整块（含花括号）。

    **起点必须由调用方给**（函数声明的 end / 锚点字符串的位置）——
    早先写成「全局 find 一个字符」时，切出来的是文件里第一块花括号，
    于是每个函数体检查都在看同一段代码，判据全绿却什么都没守。
    """
    j = text.find(opener, idx)
    if j < 0:
        return ""
    depth = 0
    k = j
    while k < len(text):
        if text[k] == "{":
            depth += 1
        elif text[k] == "}":
            depth -= 1
            if depth == 0:
                return text[j:k + 1]
        k += 1
    return ""


def fn_body(text, name):
    """按 `fun name(` 定位函数体（先跳过参数表，再配对大括号）。"""
    m = re.search(r"fun\s+" + re.escape(name) + r"\s*\(", text)
    if not m:
        return ""
    close = text.find(")", m.end())
    if close < 0:
        return ""
    return block_from(text, close)


ime = strip_comments(read(IME))
cs = strip_comments(read(CS))

print("1) 输入法报得出面板占屏幕哪一块")
if re.search(r"@Volatile\s+private\s+var\s+imePanelTop", ime):
    ok("imePanelTop 是 @Volatile（UI 线程写、演示线程读）")
else:
    bad("没有 @Volatile imePanelTop —— 跨线程读到的可能是旧位置")
if re.search(r"fun\s+panelTopY\s*\(\s*\)\s*:\s*Int\s*=\s*imePanelTop", ime):
    ok("panelTopY() 就是那个数")
else:
    bad("panelTopY() 没有返回 imePanelTop")
if "imePanelBottom" in ime and re.search(r"fun\s+panelBottomY\s*\(", ime):
    ok("底边也报得出来（判'落点是否在面板里'要两头夹）")
else:
    bad("缺 panelBottomY()：只有顶边时，pc 上的落点无法判断")

print("2) 键盘显示时测、收起时清")
shown = fn_body(ime, "onWindowShown")
hidden = fn_body(ime, "onWindowHidden")
if not shown:
    bad("没有 onWindowShown —— 键盘弹起后位置不测，panelTopY 永远是 -1")
else:
    if "imePanelTop = -1" in shown and "measurePanel()" in shown:
        ok("onWindowShown：先清成 -1，再排一次测量（那一帧还没 layout）")
    else:
        bad("onWindowShown 没做「清 -1 + 排测量」这两步")
    if "postDelayed" in shown:
        ok("测量是延后一拍的 —— 刚 show 那帧位置全是 0")
    else:
        bad("onWindowShown 立刻测量：那一帧 decorView 还没 layout")
if not hidden:
    bad("没有 onWindowHidden —— 键盘收起后留着旧 y，下一次判断会拿旧位置当证据")
elif "imePanelTop = -1" not in hidden:
    bad("onWindowHidden 没把 imePanelTop 清回 -1")
else:
    ok("onWindowHidden 清回 -1")

print("3) 测量取的是整个输入法窗口")
meas = fn_body(ime, "measurePanel")
if not meas:
    bad("没有 measurePanel()")
else:
    if "decorView" in meas:
        ok("量的是 decorView（整个输入法窗口，不是折叠态的 root）")
    else:
        bad("measurePanel 没取 decorView：root 可能只占半截键盘，判据会漏")
    if "getLocationOnScreen" in meas:
        ok("用 getLocationOnScreen 拿屏幕坐标（getTop 是相对父容器，不是屏幕）")
    else:
        bad("measurePanel 没用 getLocationOnScreen")
    if "height" in meas:
        ok("底边 = 顶边 + 高度")
    else:
        bad("measurePanel 没算高度")

print("4) 编辑器动作按输入框自己声明的来")
rem = fn_body(ime, "rememberEditorAction")
if not rem:
    bad("没有 rememberEditorAction")
else:
    if "inputMultiline" in rem and "TYPE_TEXT_FLAG_MULTI_LINE" in rem:
        ok("记下了 inputType 的多行位")
    else:
        bad("rememberEditorAction 没记多行位 —— 多行框的回车是换行，替他按就改坏草稿")
    if re.search(r"if\s*\(\s*info\s*==\s*null\s*\)", rem):
        ok("info 为空时复位（不把上个 App 的设置带过来）")
    else:
        bad("info 为空时没复位：上一台 App 的 GO/多行会漏到这一台上")

can = fn_body(ime, "canSendViaEditorAction")
if not can:
    bad("没有 canSendViaEditorAction")
else:
    if re.search(r"if\s*\(\s*inputMultiline\s*\)\s*(return\s+false|\{\s*return\s+false)", can.replace("\n", " ")):
        ok("多行框第一道闸就返回 false")
    else:
        bad("canSendViaEditorAction 没有先挡多行")
    for act in ("IME_ACTION_SEND", "IME_ACTION_GO", "IME_ACTION_DONE"):
        if act in can:
            ok("认 " + act)
        else:
            bad("不认 " + act + "：很多聊天 App 声明的就是它，只认 SEND 等于把它们挡在外面")
    if "SEARCH" in can or "NEXT" in can:
        bad("canSendViaEditorAction 把 SEARCH/NEXT 也算能发送")
    else:
        ok("SEARCH / NEXT 不算（那些在聊天框里不表示发送）")

per = fn_body(ime, "performSendAction")
if not per:
    bad("没有 performSendAction")
else:
    if "performEditorAction(EditorInfo.IME_ACTION_SEND)" in per:
        bad("performSendAction 还在硬写 SEND：声明的动作是 GO/DONE 时，按下去的键和平台认的不是同一个")
    else:
        ok("没有硬写 SEND")
    if re.search(r"performEditorAction\s*\(\s*act\s*\)", per) and re.search(r"val\s+act\s*=\s*editorAction", per):
        ok("把声明的 action 原样发回去")
    else:
        bad("performSendAction 没把 editorAction 原样回给 App")

print("5) 落点压在键盘上就不点")
im = cs.find("val imeTop = imeSvc?.panelTopY()")
if im < 0:
    bad("demoDoSend 里没读 panelTopY()")
else:
    ok("demoDoSend 读了面板顶 y")
cov = re.search(r"val\s+covered\s*=\s*(.+)", cs)
if not cov:
    bad("没有 covered 判据")
else:
    cond = cov.group(1)
    if "target.node == null" in cond:
        ok("树里那个方块不算被挡（ACTION_CLICK 不经过屏幕）")
    else:
        bad("covered 没排除 target.node != null：节点点击根本不过屏幕，挡不挡都一样")
    if "imeTop > 0" in cond:
        ok("量不到面板（-1）时不算被挡，退回原来的点法")
    else:
        bad("covered 没要求 imeTop > 0：量不到时会一律判成被挡，整条发送链停摆")
    if "target.y >= imeTop" in cond:
        ok("落点 y 与面板顶边比大小")
    else:
        bad("covered 没比 target.y 与 imeTop")

cov_body = block_from(cs, cs.find("if (covered)")) if cs.find("if (covered)") >= 0 else ""
if not cov_body:
    bad("没有 if (covered) 分支")
else:
    if "tapAt" in cov_body:
        bad("covered 分支里还在 tapAt —— 那一手正是被键盘吃掉的空点")
    else:
        ok("covered 分支里没有任何 tapAt")
    if "performSendAction" in cov_body:
        ok("covered 分支先走编辑器动作（不经过屏幕坐标的唯一通道）")
    else:
        bad("covered 分支没走编辑器动作")
    if "stopDemo" in cov_body:
        ok("走不通时停下来把现场写清楚，而不是空点")
    else:
        bad("covered 分支走不通时没有 stopDemo")

    # 2026-12-14 真机（1080x2280，输入行 y≈1750、我方面板顶 y=980）：
    # 编辑器动作那条不通时，**挡路的就是我们自己的面板**。收起来那一格就露出来了，
    # 原坐标再点一次即可 —— 这是唯一不用为每台设备高度补配置的路。
    if "hidePanel" in cov_body:
        ok("被挡时先收起自己的面板，再按原坐标点一次")
    else:
        bad("covered 分支没有 hidePanel：面板还盖着就停，等于放弃唯一不靠配置的那条路")
    hi = cov_body.find("hidePanel")
    ai = cov_body.find("armDemoSend")
    if hi >= 0 and ai > hi:
        ok("收起之后重新排一次发送（收到树、重新算落点，而不是拿旧坐标硬点）")
    elif hi >= 0:
        bad("收起面板后没有 armDemoSend：收了也不点，用户看到的是「停了」")
    # 只认「出现在条件里」：那句 `demoHidImeForSend = true` 光有赋值是没有闸的，
    # 早先按字符串包含判，拆掉闸的反向用例照样绿（K11）。
    if re.search(r"else\s+if\s*\([^)]*!\s*demoHidImeForSend", cov_body):
        ok("收面板只做一次（否则 收→挡→收 会转成死循环）")
    else:
        bad("covered 分支的条件里没有 !demoHidImeForSend 闸：收面板后仍判被挡就会无限重排")
    if "补配置" in cov_body:
        bad("停下文案还是开发者语言（补配置）—— 装 App 的人不知道那是什么")
    else:
        ok("停下文案是人话")

print("6) 每一行「点发送」都带着面板顶 y")
# 只截「那一行」：从字符串起点往后 260 个字符（describeAt 里自带括号，
# 用正则截到第一个 ')' 会提前断在 describeAt 的右括号上）。
si = cs.find('"点发送：${target.label}"')
if si < 0:
    bad("找不到「点发送：」那行的拼接")
else:
    frag = cs[si:si + 260]
    if "输入法面板顶 y=" in frag:
        ok("落点 + 那个位置上压着什么 + 面板顶 y，三样一起写")
    else:
        bad("「点发送」那行没写面板顶 y：事后分不清'量错了'还是'被键盘挡住了'")
    if "describeAt" in frag:
        ok("仍然写着那个位置上压着什么")
    else:
        bad("「点发送」那行丢了 describeAt")

print("7) 三档都不行时也要报面板与动作")
tail = cs.find("这个平台的发送键点不动")
if tail < 0:
    bad("找不到「发送键点不动」那句")
else:
    seg = cs[max(0, tail - 900):tail]
    if "panelTopY" in seg:
        ok("停下之前写了面板顶 y")
    else:
        bad("停下之前没写面板顶 y —— 用户把日志发过来还是看不出被挡住")
    if "canSendViaEditorAction" in seg:
        ok("也写了这个框能不能用编辑器动作发")
    else:
        bad("停下之前没说这个框声明的动作是什么")

print()
if fail:
    print("SUMMARY: %d 项不通过" % fail)
    raise SystemExit(1)
print("SUMMARY: 全部通过（%d 节）" % 7)
