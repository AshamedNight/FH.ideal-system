#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""演示「点发送」的落点：是不是真的落在那个方块上。

## 为什么要有这个脚本

2026-12-06 真机截图（同城夜聊，1080 宽）：
面板写着「已点发送（第 1/30 条），等平台确认…」，输入框里那句
「刚腾出手，你说」**还在**，什么都没发出去，也没有任何报错。

这类失败没有任何症状 —— 手势派发成功、日志一路绿灯、平台也不弹窗，
就是"点了等于没点"。能出错的地方只有一处：**点到的那个坐标不在按钮上**。

同城那一行在节点树里是这样（`dumps/同城聊天页.txt`）：

    ll_edit_input              [0,1895,1080,2045]     ← 整行，右缘就是屏幕边
      all_et_content_container [135,1925,915,2030]    ← 输入框本体（宽 780）
        et_content_container   [135,1925,915,2030]
      FrameLayout              [924,1928,1044,2042]   ← 发送键（无 id / 文案 / desc）

`sendTapOffset{dx:0.66,dy:0.07}` 是"以输入框右缘为原点、按输入框高度折算"的偏移，
落在按钮中心 (984,1985) —— 前提是**基准取的是输入框本体**。
一旦基准取成整行容器（`firstMatch` 在容器缺失时就可能给这个），
x = 1080 + 0.66×150 = 1179 → 夹回屏幕右缘 1079，正好落在
输入框和按钮之间那 11px 的空隙里。**这就是本脚本要盯住的东西。**

## 判据分两层

1. **离线复刻**：把 `inputBox` / `sendAnchor` 的算法用 Python 重写一遍，
   喂同城的真机 dump，要求选中的矩形**就是**那个 FrameLayout，中心 (984,1985)。
   同时算出"如果基准取整行容器"的点，要求它**在按钮外** —— 证明这条判据不是自娱自乐。
2. **接线**：Kotlin 里那个函数是不是真的按这个顺序、这个条件在跑
   （只查名字存在 = 没查，这是本项目已经踩过四次的坑）。

## 反向验证（写完必须做过，否则等于没写）

    a. 把 sendAnchor 的 `cursor = cursor.parent` 删掉 → 找不到兄弟，返回 null
    b. 把 sendTapPoint 的基准从 inputBox 换回 firstMatch → 用整行容器，点空
    c. 把 sendTarget 里 sendAnchor / sendTapOffset 的顺序对调 → 退回比例优先
    d. 把 demoAfterTap 里的 demoPolls 判断删掉 → 一眼没清空就重点一次（两条一样的话）
    e. 把 IME 的 IME_ACTION_SEND 判据去掉 → 多行输入框里 insert 一个换行
"""

import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from verify_assistant_greeting import read, strip_comments, func_body  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

NODEQ = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt")
CAPTURE = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
IME = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt")
PROFILES = os.path.join(ROOT, "app/src/main/assets/profiles.json")
DUMP = os.path.join(ROOT, "dumps", "同城聊天页.txt")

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
    pos = -1
    for n in needles:
        i = body.find(n, pos + 1)
        if i < 0:
            return n
        pos = i
    return None


# ---------------------------------------------------------------- dump 解析

NODE_RE = re.compile(
    r"^(\s*)(\S+)(.*?)\[(-?\d+),(-?\d+),(-?\d+),(-?\d+)\](.*)$"
)


class Node:
    __slots__ = ("cls", "vid", "desc", "box", "hidden", "noimp", "depth", "parent", "children")

    def __init__(self, cls, vid, desc, box, hidden, noimp, depth):
        self.cls = cls
        self.vid = vid
        self.desc = desc
        self.box = box          # (l, t, r, b)
        self.hidden = hidden
        self.noimp = noimp
        self.depth = depth
        self.parent = None
        self.children = []

    # ---- 和 Kotlin 里 r() / usableAsButton() 对齐 ----
    @property
    def width(self):
        return self.box[2] - self.box[0]

    @property
    def height(self):
        return self.box[3] - self.box[1]

    def usable(self):
        l, t, r, b = self.box
        if r - l <= 0 or b - t <= 0:
            return False
        return b > 0 and r > 0

    def center(self):
        return ((self.box[0] + self.box[2]) / 2.0, (self.box[1] + self.box[3]) / 2.0)

    def __repr__(self):
        return "<%s #%s %s>" % (self.cls, self.vid, self.box)


def parse_dump(path):
    """把 dump 的缩进树变成 Node 树。结尾的 `# ---- 统计 ----` 一律跳过。"""
    nodes = []
    stack = []
    for line in io.open(path, encoding="utf-8"):
        s = line.rstrip("\n")
        if not s.strip() or s.lstrip().startswith("#"):
            continue
        m = NODE_RE.match(s)
        if not m:
            continue
        indent, cls, mid, l, t, r, b, tail = m.groups()
        if not indent:
            continue
        vidm = re.search(r"#([A-Za-z_0-9]+)", mid)
        descm = re.search(r'desc="([^"]*)"', mid)
        depth = len(indent) // 2
        n = Node(cls, vidm.group(1) if vidm else "", descm.group(1) if descm else "",
                 (int(l), int(t), int(r), int(b)),
                 "hidden" in tail, "noimp" in mid or "noimp" in tail, depth)
        while stack and stack[-1].depth >= depth:
            stack.pop()
        if stack:
            n.parent = stack[-1]
            stack[-1].children.append(n)
        stack.append(n)
        nodes.append(n)
    return nodes


def all_nodes(root):
    out = []
    stack = [root]
    while stack:
        n = stack.pop()
        out.append(n)
        stack.extend(n.children)
    return out


# ---------------------------------------------------------------- 算法复刻

def selectors_of(profile):
    return profile.get("input") or []


def sel_matches(sel, n):
    """只复刻本项目用到的 by 类型；id 一律比最后一段（和 Selector.matches 一致）。"""
    by = sel.get("by")
    if by == "viewId":
        return n.vid == sel.get("value")
    if by == "className":
        return n.cls == sel.get("value")
    return False


def input_box(nodes, root, profile):
    """NodeQuery.inputBox 的 Python 版：宽度 < 92% 屏宽的候选里取面积最大的。"""
    cap = root.width * 0.92 if root.width > 0 else float("inf")
    hits = [n for n in all_nodes(root)
            if n.usable() and any(sel_matches(sel, n) for sel in selectors_of(profile))]
    body = [n for n in hits if n.width <= cap]
    pool = body or hits
    if not pool:
        return None
    return max(pool, key=lambda n: n.width * n.height)


def send_anchor(nodes, root, profile):
    """NodeQuery.sendAnchor 的 Python 版：往上走 3 层，找**贴屏幕右缘、最右边**那个方块。"""
    box = input_box(nodes, root, profile)
    if box is None:
        return None
    b = box.box
    sw = root.width
    min_side = max(root.height * 0.015, 24)
    max_width = max(sw * 0.4, 120)
    edge = max(sw * 0.10, 24)
    best = None
    cursor, level = box, 0
    while cursor is not None and level <= 3:
        for c in cursor.children:
            if c is box:
                continue
            cb = c.box
            if cb[2] <= cb[0] or cb[3] <= cb[1]:
                continue
            if c.width < min_side or c.height < min_side:
                continue
            if c.width > max_width:
                continue
            if c.height > box.height * 1.6:
                continue
            if cb[2] <= b[2]:
                continue
            if sw - cb[2] > edge:
                continue
            overlap = min(cb[3], b[3]) - max(cb[1], b[1])
            if overlap < min(c.height, box.height) * 0.6:
                continue
            if best is None or cb[2] > best.box[2]:
                best = c
        if best is not None:
            break
        cursor, level = cursor.parent, level + 1
    return best


def nearest_anchor(nodes, root, profile):
    """**旧的**判据（离输入框最近那个）—— 只用来反证它会在真机上选中表情键。"""
    box = input_box(nodes, root, profile)
    if box is None:
        return None
    b = box.box
    max_width = max(root.width * 0.4, 120)
    best, best_gap = None, float("inf")
    for c in box.parent.children:
        if c is box or c.width > max_width or c.width < 24 or c.height < 24:
            continue
        gap = c.box[0] - b[2]
        if c.box[2] <= b[2] or gap < -8:
            continue
        overlap = min(c.box[3], b[3]) - max(c.box[1], b[1])
        if overlap < min(c.height, box.height) * 0.4:
            continue
        if gap < best_gap:
            best_gap, best = gap, c
    return best


def tap_point(box, off, screen):
    """NodeQuery.sendTapPoint 的 Python 版（含夹到窗口内）。"""
    h = float(box.height)
    x = box.box[2] + float(off.get("dx", 0)) * h
    y = (box.box[1] + box.box[3]) / 2.0 + float(off.get("dy", 0)) * h
    max_x = screen.box[2] - 1 if screen.width > 0 else x
    max_y = screen.box[3] - 1 if screen.height > 0 else y
    return (min(max(x, 1), max_x), min(max(y, 1), max_y))


def main():
    nodeq = strip_comments(read(NODEQ))
    cap = strip_comments(read(CAPTURE))
    ime = strip_comments(read(IME))
    prof = json.load(io.open(PROFILES, encoding="utf-8"))
    fox = prof.get("com.huwei.fox") or {}

    # ---- 1. 离线复刻：落点必须真的在按钮里 ----
    print("== 1. 用同城真机 dump 复刻落点 ==")
    if not os.path.exists(DUMP):
        bad("没有 dumps/同城聊天页.txt：这条判据没有依据")
        return 1
    nodes = parse_dump(DUMP)
    root = nodes[0]
    if root.width != 1080:
        bad("dump 根节点不是 1080 宽（%s）：坐标对不上真机" % root.width)
    box = input_box(nodes, root, fox)
    if box is None:
        bad("复刻版找不到输入框：profiles.json 的 input 和 dump 对不上")
        return 1
    if abs(box.width - 780) > 2:
        bad("输入框取错了：宽 %d，dump 里本体是 780（1080 的 72%%）；"
            "取到整行容器 [0,1895,1080,2045] 就会点空" % box.width)
    else:
        ok("输入框基准 = 本体（宽 %d，不是整行容器的 1080）" % box.width)

    anchor = send_anchor(nodes, root, fox)
    if anchor is None:
        bad("sendAnchor 复刻版什么都没找到：往上走 3 层就一定能碰到那个 FrameLayout")
    else:
        l, t, r, b = anchor.box
        if (l, t, r, b) != (924, 1928, 1044, 2042):
            bad("锚点选错了：%s，dump 里的发送键是 [924,1928,1044,2042]" % (anchor.box,))
        else:
            ok("锚点 = 输入框右边的 FrameLayout %s" % (anchor.box,))
        ax, ay = anchor.center()
        if abs(ax - 984) <= 2 and abs(ay - 1985) <= 2:
            ok("锚点中心 (%.0f,%.0f) 就是 dump 里量出来的按钮中心" % (ax, ay))
        else:
            bad("锚点中心 (%.0f,%.0f) 偏离 dump 里的按钮中心 (984,1985)" % (ax, ay))

    # 比例兜底：基准是本体 → 落在按钮里；基准是整行 → 落在按钮外
    off = fox.get("sendTapOffset") or {}
    px, py = tap_point(box, off, root)
    if anchor is not None:
        l, t, r, b = anchor.box
        inside = l <= px <= r and t <= py <= b
        if inside:
            ok("比例兜底 (%.0f,%.0f) 也落在按钮内（dx/dy 没跑偏）" % (px, py))
        else:
            bad("比例兜底 (%.0f,%.0f) 落在按钮 [%d,%d,%d,%d] 外" % (px, py, l, t, r, b))
    row = next((n for n in nodes if n.vid == "ll_edit_input"), None)
    if row is None:
        bad("dump 里没有 ll_edit_input：这条反例没有依据")
    else:
        rx, ry = tap_point(row, off, root)
        l, t, r, b = anchor.box if anchor is not None else (924, 1928, 1044, 2042)
        if l <= rx <= r and t <= ry <= b:
            bad("拿整行容器当基准居然也能点中（%.0f,%.0f）—— 这个 dump 无法证明"
                "「基准取错就点空」，得换一份" % (rx, ry))
        else:
            ok("拿整行容器当基准 → (%.0f,%.0f) 落在按钮外 + 屏幕右缘，"
               "正对 2026-12-06 那次「已点发送、什么都没发」" % (rx, ry))

    # ---- 2. 真机的真实形态：输入框右边排着三个键 ----
    #
    # 同城 dump 那一份里，输入框右边**只有**发送键，所以"取最近的"恰好也对。
    # 真机不是这样：2026-12-06 截图里输入区是「输入框 | 表情 | 加号 | 发送」，
    # 取最近的必然选中表情键 —— 点下去弹出表情面板，一条消息都没发出去。
    # 这一段就是给那种形态钉的判据。
    print("== 2. 合成界面：输入框右边排着表情 / 加号 / 发送 ==")
    three = """
# 合成：一排三个键
FrameLayout [0,0,1080,2248]
  LinearLayout #ll_edit_input [0,1895,1080,2045]
    LinearLayout #all_et_content_container [80,1925,700,2030]
      RelativeLayout #et_content_container [80,1925,700,2030]
    FrameLayout #fl_emoji [710,1928,806,2032] noimp
    FrameLayout #fl_plus [812,1928,908,2032] noimp
    FrameLayout #fl_send [914,1928,1052,2032] noimp
"""
    tmp = os.path.join(ROOT, ".verify-send-anchor.tmp.txt")
    io.open(tmp, "w", encoding="utf-8").write(three)
    try:
        tnodes = parse_dump(tmp)
    finally:
        os.unlink(tmp)
    troot = tnodes[0]
    tbox = input_box(tnodes, troot, fox)
    if tbox is None or tbox.vid != "all_et_content_container":
        bad("合成界面上复刻版没找到输入框本体（%r）" % (tbox,))
    else:
        tanchor = send_anchor(tnodes, troot, fox)
        if tanchor is None or tanchor.vid != "fl_send":
            bad("一排三个键时选错了：选到 %r，应该是最右边那个 fl_send"
                % (tanchor.vid if tanchor is not None else None,))
        else:
            ok("一排三个键 → 选中贴右缘的 fl_send（不是离得最近的表情键）")
        tnear = nearest_anchor(tnodes, troot, fox)
        if tnear is None or tnear.vid == "fl_send":
            bad("「取最近」居然也选中了发送键 —— 这段合成界面证明不了"
                "「取最近会点表情键」，得照真机改成三连排")
        else:
            ok("反证：「取最近」选中 %s（表情键）—— 正是真机弹表情面板那一下"
               % tnear.vid)

    # ---- 3. Kotlin 接线：只查名字不算 ----
    print("== 3. 接线（函数体里的顺序和条件）==")
    ib = func_body(nodeq, "inputBox") or ""
    if not ib:
        bad("NodeQuery.inputBox 不存在：发送落点又回到「随手取第一个命中」")
    else:
        if "0.92" not in ib:
            bad("inputBox 没有「排除整行容器」的宽度上限（0.92）："
                "同城那一行的最外层是 1080 宽，右缘就是屏幕边")
        elif "maxByOrNull" not in ib:
            bad("inputBox 没有按面积挑：套娃两层时取到哪层全靠遍历顺序")
        else:
            ok("inputBox：宽度 < 92% 屏宽 + 按面积挑最大")

    sa = func_body(nodeq, "sendAnchor") or ""
    if not sa:
        bad("NodeQuery.sendAnchor 不存在：自绘发送键只能靠写死的比例")
    else:
        if "cursor.parent" not in sa:
            bad("sendAnchor 不往上走：输入框常被套两层，只在第一层找兄弟一个都找不到")
        elif "sw - cb.right > edge" not in sa:
            bad("sendAnchor 没有「贴屏幕右缘」判据：表情键、加号键也在输入框右边，"
                "分不开它们，点下去弹的是表情面板")
        elif "cb.right > best.rect.right" not in sa:
            bad("sendAnchor 不是「取最右边那个」：取最近的必然是表情键")
        elif "bestGap" in sa:
            bad("sendAnchor 里还留着「按间隙取最近」的旧判据：两套判据并存，改哪处都像没改")
        elif "cb.right <= cb.left" not in sa:
            bad("sendAnchor 没丢掉失效矩形（top>bottom）：界面重排时节点会报负矩形，点出去落在半屏外")
        else:
            ok("sendAnchor：贴屏幕右缘 + 取最右 + 丢掉失效矩形 + 同一行（60% 交集）")

    st = func_body(nodeq, "sendTarget") or ""
    if not st:
        bad("NodeQuery.sendTarget 不存在：调用方又要自己拼「先树里找、再按比例」")
    else:
        e = seq(st, "sendAnchor(root, profile)", "profile.sendTapOffset")
        if e:
            bad("sendTarget 的顺序反了（缺 %r）：比例优先 = 按钮一变宽就点空" % e)
        else:
            ok("sendTarget：先找树里的方块，再退回比例")

    tp = func_body(nodeq, "sendTapPoint") or ""
    if "inputBox(root, profile)" not in tp:
        bad("sendTapPoint 的基准不是 inputBox：整行容器/EditText 都会让点偏")
    elif "profile.sendTapOffset ?: return null" not in tp:
        bad("sendTapPoint 没配 sendTapOffset 时应该明确返回 null")
    else:
        ok("sendTapPoint：基准走 inputBox，没配就返回 null")

    send = func_body(cap, "demoDoSend") or ""
    if "NodeQuery.sendTarget(root, profile)" not in send:
        bad("demoDoSend 没换成 sendTarget：还是那条会点空的旧路")
    elif "target.label" not in send:
        bad("demoDoSend 点完没把落点写进日志：下次还得靠猜")
    elif "ACTION_CLICK" not in send:
        bad("demoDoSend 只有坐标手势一种注入方式：只认点击回调的自绘控件点不动")
    elif "performSendAction()" not in send:
        bad("demoDoSend 没有第三条路（输入法发送动作）：前两种都没反应时只能停")
    else:
        ok("demoDoSend：树里找方块 → 坐标点 / 节点点击 / 输入法发送，三档都接了")

    at = func_body(cap, "demoAfterTap") or ""
    if "demoPolls" not in at:
        bad("demoAfterTap 没有「多看几眼」：一眼没清空就重点一次 = 对方收到两条一样的话")
    else:
        e = seq(at, "demoPolls < 2", "demoDoSend(attempt + 1)")
        if e:
            bad("demoAfterTap 里「再看一眼」必须排在「换一种点法」之前（缺 %r）；"
                "反过来的话，平台慢一点就会连发两条" % e)
        else:
            ok("demoAfterTap：先多等两拍，确认没反应才换招")

    if "demoOwnBefore" in cap:
        bad("CaptureService 里还留着「我方消息 +1」这条确认判据：消息区一重排就会多读出一条，"
            "日志写「已发出」而输入框里那句还在（2026-12-06 真机）")
    elif "similar(demoDraftText, lastOwn)" not in at:
        bad("demoAfterTap 没拿「刚写进去的那句」去消息区找：确认发出又回到数条数")
    elif "消息区出现了刚写的那句" not in at:
        bad("demoAfterTap 没把确认理由写进日志：事后分不清是真看到了还是猜的")
    else:
        ok("demoAfterTap：只认「消息区出现了刚写的那句」，不数条数")

    bs = func_body(cap, "batchStep") or ""
    if "GLOBAL_ACTION_BACK" in cap or "demoWentBack" in cap:
        bad("演示还在按返回回会话列表：用户明确要求不要切列表"
            "（右下角箭头不在 = 没有未读，一直在会话页里换就行）")
    elif "没有「下一个未读」箭头了" not in bs:
        bad("batchStep 没把「箭头不在 = 这一轮结束」说出来：会白等到超时")
    else:
        ok("演示不回列表：箭头不在就结束，一直在会话页里换会话")

    perf = func_body(ime, "performSendAction") or ""
    if "canSendViaEditorAction" not in ime or "performEditorAction" not in ime:
        bad("输入法没有「替用户按发送」的通道：自绘按钮的平台上第三种点法无从谈起")
    elif "editorAction == EditorInfo.IME_ACTION_SEND" not in ime:
        # 只查整份文件里有没有 IME_ACTION_SEND 不够 —— performSendAction 里
        # 那句就带着它，把**判据**改成恒真（editorAction >= 0）照样能绿。
        # 也不能用 func_body：canSendViaEditorAction 是表达式体（`= ...`），
        # 那个工具会返回**下一个函数**的函数体，于是这条判据永远绿（刚踩过）。
        bad("canSendViaEditorAction 的判据不是 IME_ACTION_SEND：判据一放宽，"
            "多行输入框里那一按就是插一个换行")
    elif "performEditorAction(EditorInfo.IME_ACTION_SEND)" not in perf:
        bad("performSendAction 没按 IME_ACTION_SEND 触发")
    elif "rememberEditorAction(info)" not in ime:
        bad("onStartInputView 没有记住 imeOptions：判据永远读到默认值 IME_ACTION_NONE")
    else:
        ok("输入法：只有输入框声明了 actionSend 才替它按发送")

    note = fox.get("_note") or ""
    if "sendAnchor" not in note:
        bad("同城的 _note 没写锚点方案：下一个人还是会去调 0.66/0.07")
    elif "整行容器" not in note:
        bad("同城的 _note 没说清「基准不能取整行容器」—— 这正是这次点空的原因")
    else:
        ok("同城的 _note 记下了：锚点优先、比例兜底、基准只能是输入框本体")

    # ---- 4. 断句的第二段：replaceExisting 是不是真的接到了无障碍那条通道 ----
    #
    # TextWriter 有两条通道（无障碍 / 输入法）。`replaceExisting` 原来只给输入法那条，
    # 无障碍那条一律"框里有内容就不覆盖" —— 于是第二段被推给输入法，
    # 而输入法的 commit 是**乐观返回**：报"已写入"，字没上屏，
    # 下一轮读到空框 → 演示停在「输入框是空的，没敢点发送」。
    # 2026-12-06 本机实测就是这样丢的第二句。
    print("== 4. 断句第二段：replaceExisting 真的接上了吗 ==")
    sink_if = strip_comments(read(os.path.join(
        ROOT, "app/src/main/java/com/autoreply/app/platform/ReplySink.kt")))
    if "fun fill(text: String, replaceExisting: Boolean" not in sink_if:
        bad("ReplySink.fill 没有 replaceExisting 参数：断句第二段只能靠输入法插进去")
    else:
        ok("ReplySink.fill 带 replaceExisting")
    sink = strip_comments(read(os.path.join(
        ROOT, "app/src/main/java/com/autoreply/app/platform/AccessibilityReplySink.kt")))
    tw = strip_comments(read(os.path.join(
        ROOT, "app/src/main/java/com/autoreply/app/platform/TextWriter.kt")))
    fill_only = func_body(nodeq, "fillOnly") or ""
    if "NodeQuery.fillOnly(roots, profile, text, replaceExisting)" not in sink:
        bad("AccessibilityReplySink 没把 replaceExisting 传给 fillOnly：参数收下了却没用")
    elif "sink.fill(text, replaceExisting)" not in tw:
        bad("TextWriter 还是 sink.fill(text)：replaceExisting 又只喂给输入法那条通道")
    elif "hasText && !replaceExisting" not in fill_only:
        bad("fillOnly 没按 replaceExisting 决定覆不覆盖：框里有字就一律拒绝")
    elif "back != want" not in fill_only:
        bad("fillOnly 写完没回读校验：ACTION_SET_TEXT 返回 true 只代表请求被接受，"
            "平台可以在 TextWatcher 里改掉")
    else:
        ok("replaceExisting 一路接到无障碍 setText（带回读校验）")
    fn = func_body(cap, "fillNextSegment") or ""
    # 查**完整条件**：只查 `demoDraftText = next` 的话，把条件改成 `if (false)` 照样绿
    #（这个坑在 verify_greeting_resume 上踩过）。
    if "if (res.written && next.isNotBlank()) demoDraftText = next" not in fn:
        bad("fillNextSegment 没更新 demoDraftText：确认发出时拿上一段的文本去找，永远找不到")
    else:
        ok("填下一段时同步换了「刚写进去的那句」")

    print()
    if bad_n == 0:
        print("发送落点自检全部通过（%d 项）" % ok_n)
        return 0
    print("发送落点自检未通过：%d 项失败 / %d 项通过" % (bad_n, ok_n))
    return 1


if __name__ == "__main__":
    sys.exit(main())
