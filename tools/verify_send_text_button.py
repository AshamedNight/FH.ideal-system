#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
「发送键写着『发送』就直接点它」这条链的接线检查。

## 真机事实

2026-12-12，一台新设备（OPPO R15 / 1080x2280 / ColorOS 7.1 / Android 10）上
复现了 720 那台的症状：**能填入、点了不发、也点不动「下一个未读」**。
用户给的截图里有两处硬证据：

  · 输入框里还躺着「你好呀，我是大学生」—— 第一条压根没发出去，
    所以「多条开场白只发第一条」不是第二个 bug：第一条没确认发出，
    第二条按设计就不会填（见 `fillNextSegment` 的调用点）。
  · 右边那个粉色按钮上**明明白白写着「发送」两个字** —— 它是有文案的。

而 `sendEdgeTap` 的平台（同城/欢友这套 SDK）在 `demoDoSend` 里**把文案判据整个跳过**
（`if (profile.sendEdgeTap) null else findSendButton`），只走几何：
「输入框右边那个贴边的方块」→「发送格的格中点」→ 比例。几何来自某一张 dump
量出来的关系（发送键和左边那个键同宽、同一个右边距），换个机型/ROM 就在边沿上飘。

## 这条链有四道接缝，每一道都能编译过、CI 全绿、行为不对

1. 又说回「没有输入框就退回最靠右下」—— `findSendButton` 在摘掉输入框的平台上
   正是这么做的，而欢友右下角是「下一个未读 >>」：点下去等于**切会话**。
   所以新判据必须自己带「必须有输入框」的闸，不能图省事复用。
2. 位置约束只剩「有文案」—— 消息区里对方说一句「发送一下试试」就命中，
   点下去打开图片、播放语音。必须同一行 + 在输入框右边。
3. 只按文案却不先试几何 —— 反过来也不行：同城的发送键是自绘 `FrameLayout`，
   没文案。所以文案这条只做**加法**（先试），几何那三档必须留着。
4. 失败了不留现场 —— 这一年最难查的故障是「已点发送、平台没收到」，
   事后只剩一句日志。现场（屏幕/输入框矩形/右侧键/文案发键）必须写进
   面板日志**和**诊断上传。
"""
import os
import re

# 反向验证（tools/_rev_send_text_button.py）要能在临时目录里跑同一份判据：
# 用 AR_ROOT 指到一棵只改了目标文件的镜像树上，红/绿才说明判据在看代码而不是在看运气。
ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")
NQ = os.path.join(J, "platform", "NodeQuery.kt")
CS = os.path.join(J, "capture", "CaptureService.kt")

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
    """去掉行注释与块注释。

    教训（precheck 里记过好几次）：注释里写着 `sendTextButton` 也算命中，
    于是判据永远绿、真删了代码也不会红。
    """
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    out = []
    for line in s.splitlines():
        i = line.find("//")
        # `://` 这种（URL/风格串）不当作注释起点
        if i > 0 and line[i - 1] == ":":
            i = -1
        out.append(line if i < 0 else line[:i])
    return "\n".join(out)


def body_of(src, header, max_len=40000):
    """从 `header` 那一行开始，按大括号配对取出整个函数体。

    `max_len` 只是防失控的上限，**不能当窗口用**：原来是 4000，而
    `demoDoSend` 一直在大（2026-12-13 加完"落点被键盘挡住"那一档之后更长），
    配对没走完就被截断，后半段的判据静默变成"看不见" —— 绿得毫无根据。
    """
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


nq = strip_comments(read(NQ))
cs = strip_comments(read(CS))

# ---- 1. NodeQuery.sendTextButton 的四个条件都没缺 ----
print("== 1. sendTextButton：有文案 + 同一行 + 在输入框右边 + 必须有输入框 ==")
fn = body_of(nq, "fun sendTextButton(")
if not fn:
    bad("NodeQuery 里没有 sendTextButton（文案发送键这条路整个不存在）")
else:
    if re.search(r"inputBox\(root,\s*profile\)\s*\?:\s*return null", fn):
        ok("必须有可读输入框：拿不到输入框就直接返回（不会退回右下角）")
    else:
        bad("缺「必须有输入框」的闸 —— 摘掉输入框的平台上会退回最靠右下，"
            "那里是「下一个未读」，点下去等于切会话")
    if "looksLikeSendButton(n)" in fn:
        ok("用 looksLikeSendButton 判文案（去掉「发送中/重发」这些不能点的）")
    else:
        bad("没走 looksLikeSendButton —— 自己写一份「等于发送」就会漏掉角标/英文"
            "/「重新发送」这些坑")
    if re.search(r"sameRow\(r\(n\),\s*b\)", fn):
        ok("同一行约束（挡掉消息区里那句「发送一下试试」）")
    else:
        bad("没有同一行约束 —— 气泡里出现「发送」两个字就会被当成按钮点下去")
    if re.search(r"r\(n\)\.left\s*>=\s*b\.right", fn):
        ok("必须在输入框右边（挡掉左边的语音键和表情面板里的同文案按钮）")
    else:
        bad("没有「在输入框右边」—— 左边那个「语音」或表情面板里的同名按钮会被点中")
    if re.search(r"minByOrNull\s*\{\s*r\(it\)\.left\s*\}", fn):
        ok("多个候选时取最靠左那个（贴着输入框右边第一个）")
    else:
        bad("没挑最靠左的候选：会点到更右边的东西")

# ---- 2. sendScene 把四样现场都写出来 ----
print("== 2. sendScene：屏幕 / 输入框 / 右侧键 / 文案发键 ==")
sc = body_of(nq, "fun sendScene(")
if not sc:
    bad("NodeQuery 里没有 sendScene —— 失败时又只剩一句「已点发送」")
else:
    for token, why in (
        ("screen.width()", "屏幕尺寸"),
        ("输入框 ", "输入框矩形"),
        ("右侧键 ", "右侧键候选"),
        ("文案发送键", "文案发送键命中与否"),
    ):
        if token in sc:
            ok("现场含" + why)
        else:
            bad("现场缺" + why + " —— 少这一项就分不清是量错落点还是点对没生效")
    if "sendTextButton(root, profile)" in sc:
        ok("现场与点击用同一个判据（sendTextButton），不会各说一套")
    else:
        bad("现场没复用 sendTextButton：日志说「没有」而点击又点了一次，两边会打架")

# ---- 3. demoDoSend 先试文案、几何三档必须还在 ----
print("== 3. demoDoSend：sendEdgeTap 先按文案点，几何那三档不许被删 ==")
send = body_of(cs, "private fun demoDoSend(")
if not send:
    bad("CaptureService 里没有 demoDoSend")
else:
    if re.search(r"if\s*\(profile\.sendEdgeTap\)\s*\{\s*NodeQuery\.sendTextButton\(root,\s*profile\)", send):
        ok("sendEdgeTap 的平台先按文案找发送键（不再直接 null）")
    else:
        bad("sendEdgeTap 分支没接 sendTextButton —— 这一条加了等于没加")
    if re.search(r"if\s*\(profile\.sendEdgeTap\)\s*null\b", send):
        bad("还留着 `if (profile.sendEdgeTap) null` —— 文案这条路被短路了")
    if re.search(r"else\s*\{\s*NodeQuery\.findSendButton\(root,\s*profile\)", send):
        ok("别的平台仍走 findSendButton（原有行为没被改）")
    else:
        bad("非 sendEdgeTap 的平台没走 findSendButton —— 那是 BOSS/他趣唯一的路")
    if "NodeQuery.sendTarget(root, profile)" in send and "sendSlotPoint" in send:
        ok("几何两档（公式 / 格中点）都还在，文案只是第一发")
    else:
        bad("几何档被删了 —— 同城的发送键是自绘 FrameLayout，没文案，只有几何能点中")

# ---- 4. 失败出口都把现场写下来（四处）+ 诊断里带 scene ----
print("== 4. 失败现场：面板日志四处 + 诊断上传一处 ==")
n_log = len(re.findall(r'logAuto\("点发送现场：\$\{NodeQuery\.sendScene\(root,\s*profile\)\}', cs))
if n_log == 4:
    ok("四处失败出口（没派发 / 三档都没清空 / 三次都没上屏 / 落点被自家键盘挡住）都留了现场")
elif n_log == 0:
    bad("一处现场都没写")
else:
    bad("现场只写了 %d 处，应当 4 处（漏掉的那处就是下次要查的那次）" % n_log)

if re.search(r'\.put\("scene",\s*NodeQuery\.sendScene\(root,\s*profile\)\)', cs):
    ok("诊断上传里带 scene（手机不在手边也能看出量错了没有）")
else:
    bad("诊断 JSON 没有 scene —— 上传上去还是一句「点了三次没生效」")

# ---- 5. 老闸门不许被这条新路绕开 ----
print("== 5. 空框不许点（NO_SEND 闸）仍然在 sendTarget 里 ==")
st = body_of(nq, "fun sendTarget(")
if re.search(r"inputRowTail\(root,\s*profile\)\s*==\s*InputRowTail\.NO_SEND\)\s*return null", st):
    ok("inputRowTail == NO_SEND 仍然直接不给点（这条新路走的是同一个入口）")
else:
    bad("空框闸被动了 —— 框里没字时那一格是表情键，点下去弹表情面板、一条都发不出去")

print()
if fail:
    print("verify_send_text_button: %d 项未通过" % fail)
    raise SystemExit(1)
print("verify_send_text_button: 全部通过")
