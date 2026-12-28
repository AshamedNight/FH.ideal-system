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

## 2026-12-06 第二轮：框里有字时，那一行会多出个表情键

用户后来又抓了一份**填了回复**的页（`dumps/同城聊天页-有字.txt`）：

    ll_edit_input              [0,1895,1080,2045]
      all_et_content_container [135,1925,756,2030]    ← 输入框缩窄了 159px
      FrameLayout              [765,1928,885,2042]    ← 表情键（这一份里才出现）
      View                     [0,0,0,0] hidden       ← 发送键退化成 0×0，树里点不到

于是：`sendAnchor` 一个候选都没有（表情键过不了"贴右缘"那条），
旧比例算出来 x = 756 + 0.66×105 = 825 → **表情键正中心**。
点下去弹表情面板：手势派发成功、日志全绿、框里那句还在 —— 用户看到的就是"填了不发送"。

所以同城改用 `sendEdgeTap`：x = 屏宽 × 0.90 = 972，y = 输入框那一行的中心 1985。
这一节就是钉住这三点：
  · 新 dump 上 `sendAnchor` 必须返回 **None**（不许退化成表情键）
  · 旧比例点 (825,1985) 必须**落在表情键里**（反证旧配置就是元凶）
  · 新落点必须**在表情键右边、且在发送键那一段里**

## 判据分两层

1. **离线复刻**：把 `inputBox` / `sendAnchor` / `sendEdgePoint` 的算法用 Python 重写一遍，
   喂两份同城真机 dump，要求选中的矩形/坐标就是那个按钮，**并且反例必须点空**。
2. **接线**：Kotlin 里那个函数是不是真的按这个顺序、这个条件在跑
   （只查名字存在 = 没查，这是本项目已经踩过四次的坑）。

## 反向验证（写完必须做过，否则等于没写）

    a. 把 sendAnchor 的 `cursor = cursor.parent` 删掉 → 找不到兄弟，返回 null
    b. 把 sendEdgePoint 的 y 从输入框中心改成 `screen.height * 0.5` → 点到半屏
    c. 把 sendTarget 里 sendAnchor / sendEdgePoint 的顺序对调 → 表情键先被点到
    d. 把 demoDoSend 的 `if (profile.sendEdgeTap) null else findSendButton` 去掉
       → 又回到"文案兜底命中别的节点、把会话点走"
    e. 把 demoAfterTap 开头的 hasComposer 判断删掉 → 点走了会话还在说"已发出"
    f. 把 demoAfterTap 里的 demoPolls 判断删掉 → 一眼没清空就重点一次（两条一样的话）
    g. 把 IME 的 IME_ACTION_SEND 判据去掉 → 多行输入框里 insert 一个换行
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

NODEQ = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt")
CAPTURE = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
IME = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt")
PROFILES = os.path.join(ROOT, "app/src/main/assets/profiles.json")
DUMP = os.path.join(ROOT, "dumps", "同城聊天页.txt")
# 2026-12-06 第二轮真机：输入框里**填着回复**时抓的那一份（多出个表情键，
# 发送键在树里退化成 0×0）。这份是 sendEdgeTap 的唯一依据。
DUMP_FILLED = os.path.join(ROOT, "dumps", "同城聊天页-有字.txt")

ok_n = 0
bad_n = 0

# 落点比例：从 NodeQuery.kt 里读，读不到就用一个必然不对的值，让判据当场红。
_m = re.search(r"EDGE_TAP_X_RATIO\s*=\s*([0-9.]+)f", read(NODEQ) if os.path.exists(NODEQ) else "")
EDGE_RATIO = float(_m.group(1)) if _m else -1.0
# 「贴屏幕右缘」的界线，同样从源码读（sendAnchor / inputRowTail 共用这一个常量）
_m2 = re.search(r"RIGHT_EDGE_RATIO\s*=\s*([0-9.]+)f", read(NODEQ) if os.path.exists(NODEQ) else "")
RIGHT_EDGE = float(_m2.group(1)) if _m2 else -1.0
# 屏幕右缘那圈内边距（sendEdgePoint 推发送键中心用），同样从源码读
_m3 = re.search(r"EDGE_PAD_RATIO\s*=\s*([0-9.]+)f", read(NODEQ) if os.path.exists(NODEQ) else "")
EDGE_PAD = float(_m3.group(1)) if _m3 else -1.0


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
    __slots__ = ("cls", "vid", "desc", "text", "box", "hidden", "noimp", "depth",
                 "parent", "children")

    def __init__(self, cls, vid, desc, box, hidden, noimp, depth, text=""):
        self.cls = cls
        self.vid = vid
        self.desc = desc
        # 节点自带的那句文案（dump 里 `#id "文案" [l,t,r,b]` 中间那段）。
        # 输入框空着时读到的占位文案要靠它判 —— BOSS 的「和Ta聊一聊~」就是从这里来的。
        self.text = text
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
    """把 dump 的缩进树变成 Node 树。结尾的 `# ---- 统计 ----` 一律跳过。

    **先把「文案里带了换行」的续行拼回去。** 一条节点行被切成两条之后，后半截
    的缩进只有 1 格、深度算成 0，堆栈被清空 —— **从那以后所有节点都挂到这截
    碎片下面，从根节点不可达**。BOSS 直聘的 JD 摘要是 `\\r\\n`，2026-12-10 三份
    dump 因此被读成两截：输入框、发送键、整个输入行凭空消失，看上去就像
    "这个平台的输入框不进无障碍树"——而真相是解析器自己把树劈开了。

    判据是**缩进的奇偶**，不是"匹配不匹配"：结构行永远是 2 空格的整数倍
    （NodeDumper 每层 2 格），续行的缩进是 1 格。用奇偶判，两种 dump
    （文案里带 CR 的 / 已经被抹平的）都能读对。
    """
    raw = io.open(path, encoding="utf-8", newline="").read().replace("\r", " ")
    lines = []
    for s in raw.split("\n"):
        if not s.strip():
            continue
        odd_indent = (len(s) - len(s.lstrip(" "))) % 2 == 1
        is_comment = s.lstrip().startswith("#")
        if lines and not is_comment and (odd_indent or not NODE_RE.match(s)):
            lines[-1] += " " + s.strip()
            continue
        lines.append(s)

    nodes = []
    stack = []
    for s in lines:
        if s.lstrip().startswith("#"):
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
        textm = re.search(r'"([^"]*)"', mid)
        n = Node(cls, vidm.group(1) if vidm else "", descm.group(1) if descm else "",
                 (int(l), int(t), int(r), int(b)),
                 "hidden" in tail, "noimp" in mid or "noimp" in tail, depth,
                 textm.group(1) if textm else "")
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
    """NodeQuery.sendAnchor 的 Python 版：在输入框右边那排里，取**贴屏幕右缘、最右边**那个。"""
    sw = root.width
    edge = max(sw * RIGHT_EDGE, 24)
    flush = [c for c in right_side_buttons(nodes, root, profile)
             if sw - c.box[2] <= edge]
    return max(flush, key=lambda c: c.box[2]) if flush else None


def right_side_buttons(nodes, root, profile):
    """NodeQuery.rightSideButtons 的 Python 版：输入框右边那一排按钮，往上走 3 层。

    **这是发送键和「右端那格是什么」共用的唯一一份扫描**（Kotlin 那边也是同一个函数）。
    分成两份写就会给出相反结论，改一处像没改 —— 这个项目已经踩过。
    """
    box = input_box(nodes, root, profile)
    if box is None:
        return []
    b = box.box
    sw, sh = root.width, root.height
    min_side = max(sh * 0.015, 24)
    max_width = max(sw * 0.4, 120)
    cursor, level = box, 0
    while cursor is not None and level <= 3:
        out = []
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
            overlap = min(cb[3], b[3]) - max(cb[1], b[1])
            if overlap < min(c.height, box.height) * 0.6:
                continue
            out.append(c)
        if out:
            return out
        cursor, level = cursor.parent, level + 1
    return []


def row_tail(nodes, root, profile):
    """NodeQuery.inputRowTail 的 Python 版：右端那一格是「发送」还是「表情」。

    · 右端有 ≥2 个可见键 → 发送键就在树里（最后那个）→ SEND
    · 右端只有 1 个、且贴着屏幕右缘 → 那是表情/加号，这一排**没有发送键** → NO_SEND
    · 那 1 个不贴边（右边空出一格给画出来的发送键）→ SEND
    """
    if profile.get("sendEdgeTap") is not True:
        return "UNKNOWN"
    btns = right_side_buttons(nodes, root, profile)
    if not btns:
        return "UNKNOWN"
    sw = root.width
    if sw <= 0:
        return "UNKNOWN"
    edge = max(sw * RIGHT_EDGE, 24)
    if len(btns) >= 2:
        return "SEND"
    return "NO_SEND" if sw - btns[0].box[2] <= edge else "SEND"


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


def edge_point(box, screen, nodes=None, profile=None, ratio=None):
    """NodeQuery.sendEdgePoint 的 Python 版。

    两条路，和 Kotlin 一致：
      · 右端有个**不贴边**的键（= SEND 态的表情键被挤走了）→ 发送键和它同宽同右边距，
        中心 = 屏幕右缘 - 内边距 - 半个键宽；
      · 没有可参照的键 → 退回屏宽比例（EDGE_TAP_X_RATIO）。

    两个常量都从 .kt 源码里读，**不手抄** —— 手抄的常量改了源码也不会红，
    这条判据就成了摆设。
    """
    if ratio is None:
        ratio = EDGE_RATIO
    sw = screen.width
    x = screen.box[0] + sw * ratio
    if nodes is not None and profile is not None and EDGE_PAD > 0:
        edge = max(sw * RIGHT_EDGE, 24)
        btns = right_side_buttons(nodes, screen, profile)
        tail = max(btns, key=lambda c: c.box[2]) if btns else None
        if tail is not None and screen.box[2] - tail.box[2] > edge:
            pad = sw * EDGE_PAD
            x = screen.box[2] - pad - tail.width / 2.0
            x = min(max(x, tail.box[2] + 1), screen.box[2] - 1)
    y = (box.box[1] + box.box[3]) / 2.0
    x = min(max(x, screen.box[0] + 1), screen.box[2] - 1)
    y = min(max(y, screen.box[1] + 1), screen.box[3] - 1)
    return (x, y)


def slot_point(box, screen, nodes=None, profile=None):
    """NodeQuery.sendSlotPoint 的 Python 版：这一格的两条边界取中点。

    格子的两条边界是**现读**的：左边 = 这一排最右那个键的右边缘，
    右边 = 屏幕右缘。不看键宽、不看内边距 —— 那两样在这台 720 上
    和 1080 完全不是一回事（见 2d 节）。
    """
    if nodes is None or profile is None:
        return None
    sw = screen.width
    btns = right_side_buttons(nodes, screen, profile)
    tail = max(btns, key=lambda c: c.box[2]) if btns else None
    if tail is None:
        return None
    # 右端那个键还贴着边 = 右边没留格子
    if screen.box[2] - tail.box[2] <= max(sw * RIGHT_EDGE, 24):
        return None
    x = (tail.box[2] + screen.box[2]) / 2.0
    x = min(max(x, tail.box[2] + 1), screen.box[2] - 1)
    y = (box.box[1] + box.box[3]) / 2.0
    return (x, y)


def point_in(pt, box):
    """点是不是落在这个矩形里。"""
    return box[0] <= pt[0] <= box[2] and box[1] <= pt[1] <= box[3]


def main():
    nodeq = strip_comments(read(NODEQ))
    cap = strip_comments(read(CAPTURE))
    ime = strip_comments(read(IME))
    prof = json.load(io.open(PROFILES, encoding="utf-8"))
    fox = prof.get("com.huwei.fox") or {}

    # 注意：`/dumps/` 在 .gitignore 里（真机 dump 含真实聊天内容，绝不入库）。
    # 所以 [1]~[3] 的 dump 复刻是**本机加强**，不是 CI 门禁：clone 下来没有样本 → 跳过
    # 并说清楚，不要报红。样本在、却对不上 → 这才是回归，必须红。
    if not os.path.exists(DUMP):
        print("  skip dumps/同城聊天页.txt 不在本机（dump 不入库，CI 上属正常）—— [1]~[3] 的 dump 复刻跳过")
    else:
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
        #
        # 0.66/0.07 已经**从配置里撤掉了**（它在"框里有字"的新布局上会点到表情键，
        # 见下面第 2 节）。这里仍然按这对历史值算一遍，是因为它是这次故障的坐标 ——
        # 留着能证明"当时的配置在当时的 dump 上是对的，坏在布局变了"。
        off = {"dx": 0.66, "dy": 0.07}
        px, py = tap_point(box, off, root)
        if anchor is not None:
            l, t, r, b = anchor.box
            inside = l <= px <= r and t <= py <= b
            if inside:
                ok("空框那份 dump 上，0.66/0.07 落在按钮内（%.0f,%.0f）—— 当时没问题" % (px, py))
            else:
                bad("空框那份 dump 上 0.66/0.07 就点空了（%.0f,%.0f）" % (px, py))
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

        # ---- 2. 填了字的那一份：表情键挤进来，发送键从树里消失 ----
        #
        # 这一节是本轮真正的修复依据。"按键不在树里"和"按键在树里但宽度变了"
        # 是两种完全不同的故障，前者靠 anchor 永远救不回来，只能按屏幕右缘量。
        print("== 2. 有字那一份 dump：落点必须在表情键右边 ==")
        if not os.path.exists(DUMP_FILLED):
            bad("没有 dumps/同城聊天页-有字.txt：sendEdgeTap 没有依据（这份是用户 2026-12-06 抓的）")
        else:
            fnodes = parse_dump(DUMP_FILLED)
            froot = fnodes[0]
            fbox = input_box(fnodes, froot, fox)
            if fbox is None:
                bad("「有字」dump 上找不到输入框：input 选择器和真机对不上")
                return 1
            if abs(fbox.width - 621) > 2:
                bad("「有字」dump 的输入框取错了：宽 %d，dump 里本体是 621"
                    "（[135,1925,756,2030]）" % fbox.width)
            else:
                ok("「有字」dump：输入框本体宽 621（比空框时窄了 159 —— 表情键挤进来了）")

            emoji = next((n for n in fnodes if n.box == (765, 1928, 885, 2042)), None)
            if emoji is None:
                bad("「有字」dump 里没有那个表情键 [765,1928,885,2042]：反证没有依据")
            fanchor = send_anchor(fnodes, froot, fox)
            if fanchor is None:
                ok("「有字」dump：sendAnchor 返回空（表情键过不了「贴右缘」那条，没被当成发送键）")
            elif emoji is not None and fanchor.box == emoji.box:
                bad("「有字」dump：sendAnchor 选中了表情键 %s —— 点下去是弹表情面板" % (fanchor.box,))
            else:
                bad("「有字」dump：sendAnchor 选中了 %s，而这一份里发送键根本不在树里"
                    "（真身是 0×0 的 View），它只可能是别的东西" % (fanchor.box,))

            # 反证：旧比例在新布局上正好落到表情键中心
            fx, fy = tap_point(fbox, off, froot)
            if emoji is not None and point_in((fx, fy), emoji.box):
                ok("反证：旧比例 0.66/0.07 在新布局上算到 (%.0f,%.0f)，正落在表情键 %s 里 —— "
                   "「填了不发送」就是这么来的" % (fx, fy, emoji.box))
            else:
                bad("旧比例 (%.0f,%.0f) 居然没落在表情键 %s 上 —— "
                    "这份 dump 证明不了「旧配置点到表情键」" %
                    (fx, fy, emoji.box if emoji else "?"))

            # 新落点：必须在表情键右边，且在发送键那一段里
            ex, ey = edge_point(fbox, froot, fnodes, fox)
            if emoji is not None and ex <= emoji.box[2]:
                bad("sendEdgeTap 落点 x=%.0f 没越过表情键右缘 %d —— 还是会点到表情" %
                    (ex, emoji.box[2]))
            elif not (900 <= ex <= 1044):
                bad("sendEdgeTap 落点 x=%.0f 不在发送键那一段 [900..1044] 里" % ex)
            elif not (fbox.box[1] <= ey <= fbox.box[3]):
                bad("sendEdgeTap 落点 y=%.0f 不在输入框那一行 [%d..%d] 里"
                    % (ey, fbox.box[1], fbox.box[3]))
            else:
                ok("sendEdgeTap 落点 (%.0f,%.0f)：在表情键右边、在发送键那一段里、"
                   "和输入框同高" % (ex, ey))
            if fox.get("sendEdgeTap") is not True:
                bad("profiles.json 里同城没打开 sendEdgeTap：上面那些判据跑的是一个不存在的配置")
            else:
                ok("同城 profiles.json：sendEdgeTap = true，sendTapOffset 已撤（%s）"
                   % ("还留着" if "sendTapOffset" in fox else "没留"))

        # ---- 2b. 右端那一格：空框时它是**表情键**，有字才是发送键 ----
        #
        # 2026-12-06 第三轮真机，用户一句话把前提推翻了：
        # 「输入框没有文字的情况下，发送的位置是表情，但如果有了文字，那么会成为发送」。
        # 两份 dump 正好是这两态，差值只有一处 ——
        #   空框：右端**只有**一个键 [924..1044]，右边距 36px（3.3%），贴屏幕边
        #   有字：那个键被挤到 [765..885]（右边距 195px），右边空出一格给画出来的发送键
        # 于是"框里有没有字"可以不看输入框内容，只看这一排的形状。
        print("== 2b. 右端那一格：空框是表情键，有字才是发送键 ==")
        if not os.path.exists(DUMP_FILLED):
            bad("没有「有字」那份 dump：这一节没有对照物")
        else:
            # 上一节在异常情况下会提前 return，所以这里自己解析一次，保证这一节独立成立
            fn2 = parse_dump(DUMP_FILLED)
            tail_empty = row_tail(nodes, root, fox)
            tail_filled = row_tail(fn2, fn2[0], fox)
            if tail_empty != "NO_SEND":
                bad("空框那份 dump 判成了 %s，应该是 NO_SEND —— 那一排根本没有发送键，"
                    "点右端弹的是表情面板" % tail_empty)
            else:
                ok("空框那份 dump → NO_SEND（右端那个键贴屏幕右缘，是表情键）")
            if tail_filled != "SEND":
                bad("「有字」那份 dump 判成了 %s，应该是 SEND —— 表情键被挤到左边、"
                    "右边空出一格留给发送键，正是「可以点」的形状" % tail_filled)
            else:
                ok("「有字」那份 dump → SEND（右端空出的一格就是发送键）")
                e_btn = right_side_buttons(nodes, root, fox)
                f_btn = right_side_buttons(fn2, fn2[0], fox)
                if len(e_btn) != 1 or len(f_btn) != 1:
                    bad("两份 dump 的右端键数不对（空框 %d / 有字 %d）：判据前提没了"
                        % (len(e_btn), len(f_btn)))
                else:
                    e_margin = root.width - e_btn[0].box[2]
                    f_margin = fn2[0].width - f_btn[0].box[2]
                    if e_margin >= f_margin:
                        bad("空框的右边距 %d 不比有字的 %d 小：「贴不贴边」就分不开这两态"
                            % (e_margin, f_margin))
                    else:
                        ok("两态的右边距 %dpx vs %dpx（判据界线 %dpx）—— 形状判据成立"
                           % (e_margin, f_margin, int(fn2[0].width * RIGHT_EDGE)))
            # 反证：如果不管贴不贴边（都当发送键），两态就会给出同一个答案 —— 那样的判据没用
            if row_tail(nodes, root, fox) == row_tail(fn2, fn2[0], fox):
                bad("空框和有字判出了同一个结论：这个判据区分不了「有没有发送键」")
            else:
                ok("反证：同一个函数在空框/有字两份 dump 上给出不同结论（这才叫判据）")
            # sendEdgePoint 在空框那份上给出的点，正落在那个「表情键」里 ——
            # 没有闸门时，它点下去就是这个结果
            ex0, ey0 = edge_point(box, root)
            ebt = right_side_buttons(nodes, root, fox)
            if ebt and point_in((ex0, ey0), ebt[0].box):
                ok("没有闸门时 sendEdgeTap 点 (%.0f,%.0f)，落在空框那份的右端键 %s 里 —— "
                   "「框里没字也点发送」就是这么连点三次的" % (ex0, ey0, ebt[0].box))
            else:
                bad("sendEdgeTap 在空框那份上没落在右端键里（%.0f,%.0f）—— 反证不成立"
                    % (ex0, ey0))

        # ---- 2c. 第二个同源平台（欢友）：形状判据和落点都得独立成立 ----
        #
        # 2026-12-08 用户补了两份 dump（有字聊天页 + 会话列表）。欢友和同城是同一套 SDK，
        # 但"同源"不等于"同一份 dump 上也成立" —— 上面 2 / 2b 两节只证明同城。
        # 这一节用欢友自己的两份 dump 再跑一遍同一组函数，任何一处靠"照抄"的假设都会露馅。
        print("== 2c. 欢友（同源平台）：两态形状 + 落点 ==")
        hy = prof.get("com.pangdaishu.huanyou") or {}
        HY_EMPTY = os.path.join(ROOT, "dumps", "欢友聊天页.txt")
        HY_FILLED = os.path.join(ROOT, "dumps", "欢友聊天页-有字.txt")
        if not (os.path.exists(HY_EMPTY) and os.path.exists(HY_FILLED)):
            print("  skip 欢友的两份 dump 不在本机（dump 不入库，CI 上属正常）")
        elif not hy:
            bad("profiles.json 里没有欢友 —— 这份判据没有配置可查")
        else:
            hn = parse_dump(HY_EMPTY)
            hroot = hn[0]
            hf = parse_dump(HY_FILLED)
            hfroot = hf[0]
            hbox = input_box(hn, hroot, hy)
            hfbox = input_box(hf, hfroot, hy)
            if hbox is None or hfbox is None:
                bad("欢友两份 dump 里至少一份找不到输入框：input 选择器和真机对不上")
            else:
                # 形态 1：框里有字 → 输入框变窄、右端那个键被挤走
                if hbox.width - hfbox.width < 100:
                    bad("欢友「有字」那份的输入框只窄了 %d px（空框 %d / 有字 %d）—— "
                        "两份 dump 可能不是同一个界面"
                        % (hbox.width - hfbox.width, hbox.width, hfbox.width))
                else:
                    ok("欢友：输入框 %d → %d（窄了 %d px）"
                       % (hbox.width, hfbox.width, hbox.width - hfbox.width))

                htail0 = row_tail(hn, hroot, hy)
                htail1 = row_tail(hf, hfroot, hy)
                if htail0 != "NO_SEND" or htail1 != "SEND":
                    bad("欢友两态判成了 %s / %s，应该是 NO_SEND / SEND" % (htail0, htail1))
                else:
                    ok("欢友：空框 NO_SEND / 有字 SEND（和同城同一套形状判据）")

                # 形态 2：空框那个键就是"发送键将来要占的那一格" —— 这是本轮新 dump 给出的新证据
                ebtns = right_side_buttons(hn, hroot, hy)
                fbtns = right_side_buttons(hf, hfroot, hy)
                if len(ebtns) != 1 or len(fbtns) != 1:
                    bad("欢友两份 dump 的右端键数不对（%d / %d）" % (len(ebtns), len(fbtns)))
                else:
                    slot = ebtns[0].box          # 空框时表情键那一格 = 有字时发送键的位置
                    emb = fbtns[0].box           # 有字时被挤到左边的表情键
                    if emb[2] >= slot[0]:
                        bad("欢友「有字」的表情键右缘 %d 没落在空框那一格左缘 %d 的左边 —— "
                            "两态不是「同一格换了个键」" % (emb[2], slot[0]))
                    else:
                        ok("欢友：表情键 %s 被挤到 %s 左边，右边空出的那一格 %s 就是发送键"
                           % (emb, slot, slot))

                    # 落点：必须在表情键右边，且落在那一格里（这是"点得中"的唯一证据）
                    hx, hyy = edge_point(hfbox, hfroot, hf, hy)
                    if hx <= emb[2]:
                        bad("欢友落点 x=%.0f 没越过有字态表情键右缘 %d —— 会点开表情面板"
                            % (hx, emb[2]))
                    elif not (slot[0] <= hx <= slot[2]):
                        bad("欢友落点 x=%.0f 不在空框那一格 %s 里 —— 那格才是发送键"
                            % (hx, slot))
                    elif not (hfbox.box[1] <= hyy <= hfbox.box[3]):
                        bad("欢友落点 y=%.0f 不在输入框那一行" % hyy)
                    else:
                        ok("欢友落点 (%.0f,%.0f)：在表情键右边、在发送键那一格 %s 里、和输入框同高"
                           % (hx, hyy, slot))

                    # 死比例为什么不够：它在这份 dump 上贴着格的左缘
                    dead = hfroot.width * EDGE_RATIO
                    if hx - slot[0] <= dead - slot[0]:
                        bad("现读落点 x=%.0f 并不比死比例 %.0f 更靠格中心：这处改动没起作用"
                            % (hx, dead))
                    else:
                        ok("死比例 %.0f 距格左缘只有 %.0f px，现读落点 %.0f 距 %.0f px —— "
                           "按钮画窄一点，死比例就点空了" % (dead, dead - slot[0], hx, hx - slot[0]))

                if hy.get("sendEdgeTap") is not True:
                    bad("欢友没打开 sendEdgeTap：上面这些落点判据跑的是一个不存在的配置")
                else:
                    ok("欢友 profiles.json：sendEdgeTap = true")

        # ---- 2d. 720 那台：右边留了一整格，公式落点贴到按钮右缘 ----
        #
        # 2026-12-10 用户第二台设备的聊天页 dump（720x1600，`检测问题欢友.txt`）。
        # 同一个 App、同一份 profiles.json，但这台的输入行**右边留了一整格 160px**：
        # 表情键 [504,560]，屏宽 720。于是：
        #   · 公式 `屏宽 - 3.1% - 键宽/2` 落 670 —— 贴着按钮右缘（截图里那颗紫色
        #     「发送」是 600~678），量偏一点就是空处，而点空没有任何症状；
        #   · 「这一格」的两条边界 560 / 720 取中点才是 640，和截图里的按钮中心一致。
        # 所以演示必须有两个落点：公式（1080 那台正中）+ 格中点（720 那台正中）。
        print("== 2d. 720 那台的 160px 空位：两个落点都得在格子里 ==")
        SMALL = os.path.join(ROOT, "检测问题欢友.txt")
        if not os.path.exists(SMALL):
            print("  skip 检测问题欢友.txt 不在本机（真机 dump 不入库，CI 上属正常）")
        elif not hy:
            bad("profiles.json 里没有欢友 —— 这份判据没有配置可查")
        else:
            sn = parse_dump(SMALL)
            sroot = sn[0]
            sbox = input_box(sn, sroot, hy)
            sbtns = right_side_buttons(sn, sroot, hy)
            if sbox is None or not sbtns:
                bad("720 那份 dump 定位不到输入框或右端键 —— 这台和 1080 的界面结构不同，"
                    "先看 dump 里输入行的 id 还是不是配置里那个")
            else:
                stail = max(sbtns, key=lambda c: c.box[2])
                gap = sroot.box[2] - stail.box[2]
                if gap <= sroot.width * RIGHT_EDGE:
                    print("  skip 这台右边距 %d 没超过界线，不属于「留整格」的形态" % gap)
                else:
                    # 这一条不是"通过项"，是把隐患钉在判据里：形状判不出有没有字
                    ok("720 那台：空框右边距 %d px（界线 %.0f）—— 形状判据在这台上判不出有没有字，"
                       "只能靠落点覆盖，见下面两条" % (gap, sroot.width * RIGHT_EDGE))
                    pe = edge_point(sbox, sroot, sn, hy)
                    ps = slot_point(sbox, sroot, sn, hy)
                    left, right = stail.box[2], sroot.box[2]
                    if ps is None:
                        bad("slot_point 在这台上返回 None：右边明明留了 %d px" % gap)
                    elif not (left < ps[0] < right):
                        bad("格中点 x=%.0f 不在 %d~%d 这一格里" % (ps[0], left, right))
                    elif min(ps[0] - left, right - ps[0]) < 10:
                        bad("格中点 x=%.0f 离格子边界不足 10px —— 等于又贴边了" % ps[0])
                    else:
                        ok("格中点 (%.0f,%.0f)：落在 %d~%d 正中，距两边 %.0f / %.0f px"
                           % (ps[0], ps[1], left, right, ps[0] - left, right - ps[0]))
                    if not (left < pe[0] < right):
                        bad("公式落点 x=%.0f 掉出了这一格 —— 那一下点在格子外面" % pe[0])
                    elif pe[0] - left < 10:
                        bad("公式落点 x=%.0f 离格左缘只剩 %.0f px：按 1080 的键宽推出来的，"
                            "这台按钮画得窄就点空" % (pe[0], pe[0] - left))
                    else:
                        ok("公式落点 x=%.0f 也在格里（距左缘 %.0f px）—— 两发互为兜底"
                           % (pe[0], pe[0] - left))
                    if abs(pe[0] - ps[0]) < 20:
                        bad("两个落点只差 %.0f px：等于点同一个地方，多给的那一发没有意义"
                            % abs(pe[0] - ps[0]))
                    else:
                        ok("两个落点相差 %.0f px（%.0f / %.0f）：按钮画在哪一段都能覆盖"
                           % (abs(pe[0] - ps[0]), pe[0], ps[0]))

                    # 反过来：**1080 空框那台右边没有格子**，格中点必须是 None。
                    # 这一条是上一段那个"贴边闸门"的功能判据 —— 闸门去掉之后
                    # 它会算出 1063（表情键右边那一小截空处），点下去落在屏幕最边上。
                    if os.path.exists(HY_EMPTY):
                        en = parse_dump(HY_EMPTY)
                        ebox = input_box(en, en[0], hy)
                        if ebox is not None and slot_point(ebox, en[0], en, hy) is not None:
                            bad("1080 空框那份也算出了格中点：那台表情键贴着屏幕边，右边没有格子，"
                                "该返回 None")
                        elif ebox is not None:
                            ok("1080 空框：表情键贴边 → 格中点返回 None（不会去点屏幕最边上那截空处）")

        # ---- 3. 真机的真实形态：输入框右边排着三个键 ----
        #
        # 同城 dump 那一份里，输入框右边**只有**发送键，所以"取最近的"恰好也对。
        # 真机不是这样：2026-12-06 截图里输入区是「输入框 | 表情 | 加号 | 发送」，
        # 取最近的必然选中表情键 —— 点下去弹出表情面板，一条消息都没发出去。
        # 这一段就是给那种形态钉的判据。
        print("== 3. 合成界面：输入框右边排着表情 / 加号 / 发送 ==")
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

    # ---- 4. Kotlin 接线：只查名字不算 ----
    print("== 4. 接线（函数体里的顺序和条件）==")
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

    rsb = func_body(nodeq, "rightSideButtons") or ""
    if not rsb:
        bad("NodeQuery.rightSideButtons 不存在：锚点和「右端那格是什么」又会各写一份扫描，"
            "两套判据必然在某个界面上打架")
    elif "cursor.parent" not in rsb:
        bad("rightSideButtons 不往上走：输入框常被套两层，只在第一层找兄弟一个都找不到")
    elif "cb.right <= b.right" not in rsb:
        bad("rightSideButtons 没限制「在输入框右边」：整行容器会被当成本排按钮")
    elif "cb.right <= cb.left" not in rsb:
        bad("rightSideButtons 没丢掉失效矩形（top>bottom）：界面重排时节点会报负矩形")
    elif "overlap < minOf(cb.height(), b.height()) * 0.6f" not in rsb:
        bad("rightSideButtons 没判「同一行」：上下两排的按钮会混进来")
    else:
        ok("rightSideButtons：往上 3 层 + 只取输入框右边的 + 同一行 + 丢掉失效矩形")

    sa = func_body(nodeq, "sendAnchor") or ""
    if not sa:
        bad("NodeQuery.sendAnchor 不存在：自绘发送键只能靠写死的比例")
    elif "rightSideButtons(root, profile)" not in sa:
        bad("sendAnchor 没走那份共用扫描：锚点和形状判据会各自出结论")
    elif "RIGHT_EDGE_RATIO" not in sa:
        bad("sendAnchor 的「贴右缘」界线不是共用常量：判据的数字会分两处漂移")
    elif "sw - it.rect.right <= edge" not in sa:
        bad("sendAnchor 没有「贴屏幕右缘」判据：表情键、加号键也在输入框右边，"
            "分不开它们，点下去弹的是表情面板")
    elif "maxByOrNull { it.rect.right }" not in sa:
        bad("sendAnchor 不是「取最右边那个」：取最近的必然是表情键")
    elif "bestGap" in sa:
        bad("sendAnchor 里还留着「按间隙取最近」的旧判据：两套判据并存，改哪处都像没改")
    else:
        ok("sendAnchor：贴屏幕右缘 + 取最右（扫描共用 rightSideButtons）")

    ir = func_body(nodeq, "inputRowTail") or ""
    if not ir:
        bad("NodeQuery.inputRowTail 不存在：读不到输入框内容的平台上，"
            "「框里有没有字」就只有靠猜 —— 空框也点发送")
    elif "if (!profile.sendEdgeTap) return InputRowTail.UNKNOWN" not in ir:
        bad("inputRowTail 没按平台开关：别的平台发送键有 id/文案、输入框读得到内容，"
            "不该被形状判据左右")
    elif "buttons.size >= 2" not in ir:
        bad("inputRowTail 没处理「右端有两个以上可见键」：那种界面上发送键就在树里，"
            "得判成 SEND")
    elif "RIGHT_EDGE_RATIO" not in ir:
        bad("inputRowTail 的界线不是 RIGHT_EDGE_RATIO：和 sendAnchor 用的是两个数，"
            "改一处就会出现「锚点说贴边、形状说没贴」")
    elif not (0.05 <= RIGHT_EDGE <= 0.20):
        bad("RIGHT_EDGE_RATIO=%.2f 不在 0.05~0.20 之间：两份 dump 的右边距是 36px / 195px"
            "（1080 宽），界线必须夹在中间" % RIGHT_EDGE)
    elif "sw - only.right <= edge" not in ir:
        bad("inputRowTail 没比「右边距」：贴边的是表情/加号，不贴边才说明右边还留着一格给发送键")
    else:
        ok("inputRowTail：按平台开关 + 右端键数 + 右边距（贴边=表情，不贴边=发送）")

    st = func_body(nodeq, "sendTarget") or ""
    if not st:
        bad("NodeQuery.sendTarget 不存在：调用方又要自己拼「先树里找、再按比例」")
    else:
        e = seq(st, "InputRowTail.NO_SEND", "sendAnchor(root, profile)",
                "sendEdgePoint(root, profile)", "profile.sendTapOffset")
        if e:
            bad("sendTarget 的顺序不对（缺 %r）：第一道必须是「右端还是表情键就不给点」，"
                "然后才是 树里的方块 → 屏幕右缘那一行 → 旧的比例" % e)
        else:
            ok("sendTarget：先闸「框里没字」→ 树里的方块 → 屏幕右缘那一行 → 比例")

    ep = func_body(nodeq, "sendEdgePoint") or ""
    if not ep:
        bad("NodeQuery.sendEdgePoint 不存在：同城框里有字时发送键不在树里，只能按屏幕右缘量")
    elif "profile.sendEdgeTap" not in ep:
        bad("sendEdgePoint 没有按平台开关：所有平台都会被按屏幕比例猜一个点，点错了没处说理")
    elif "inputBox(root, profile)" not in ep or "b.exactCenterY()" not in ep:
        bad("sendEdgePoint 的 y 没跟着输入框走：键盘弹起/消息上屏一挪就点到别处"
            "（必须取 inputBox 的 exactCenterY）")
    elif "EDGE_TAP_X_RATIO" not in ep:
        bad("sendEdgePoint 的 x 不是屏幕右缘比例：写死 972 换分辨率就偏")
    elif not (0.80 <= EDGE_RATIO <= 0.97):
        bad("EDGE_TAP_X_RATIO=%.2f 不在 0.80~0.97 之间：往左会点表情键、往右出屏幕" % EDGE_RATIO)
    elif "rightSideButtons(root, profile)" not in ep or "EDGE_PAD_RATIO" not in ep:
        bad("sendEdgePoint 又退回死比例了：右端那个键不贴边时，发送键和它**同宽同右边距**，"
            "中心要按当次的 dump 现算（rightSideButtons + EDGE_PAD_RATIO）。"
            "死比例 0.90 在欢友那份有字 dump 上离按钮左缘只剩 9px")
    elif "tail != null && screen.right - tail.rect.right > edge" not in ep:
        # 只查上面两个名字存在是不够的：把条件改成 `if (false)` 照样能过 ——
        # 这个项目在 verify_greeting_resume / verify_demo_recover 上都栽过同一件事。
        bad("sendEdgePoint 里那段现读没接在条件上：必须有「右端那个键不贴边」这个完整判断，"
            "否则它算出来的 x 根本用不上")
    elif not (0.02 <= EDGE_PAD <= 0.05):
        bad("EDGE_PAD_RATIO=%.3f 不在 0.02~0.05 之间：两态 dump 量的是 33~36px / 1080" % EDGE_PAD)
    else:
        ok("sendEdgePoint：按平台开关 + y 跟输入框 + x 现读右端键推中心"
           "（内边距 %.3f，比例 %.2f 只作兜底）" % (EDGE_PAD, EDGE_RATIO))

    tp = func_body(nodeq, "sendTapPoint") or ""
    if "inputBox(root, profile)" not in tp:
        bad("sendTapPoint 的基准不是 inputBox：整行容器/EditText 都会让点偏")
    elif "profile.sendTapOffset ?: return null" not in tp:
        bad("sendTapPoint 没配 sendTapOffset 时应该明确返回 null")
    else:
        ok("sendTapPoint（旧的比例兜底）：基准走 inputBox，没配就返回 null")

    send = func_body(cap, "demoDoSend") or ""
    if "NodeQuery.sendTarget(root, profile)" not in send:
        bad("demoDoSend 没换成 sendTarget：还是那条会点空的旧路")
    elif "target.label" not in send:
        bad("demoDoSend 点完没把落点写进日志：下次还得靠猜")
    elif "NodeQuery.describeAt(root, target.x, target.y)" not in send:
        bad("demoDoSend 只写了坐标，没写「那个位置压着什么」："
            "点歪了还是分不清落在表情键还是空处")
    elif re.search(
        r"if \(profile\.sendEdgeTap\) \{\s*NodeQuery\.sendTextButton\(root, profile\)", send
    ) is None:
        # 2026-12-12 变了：这一档不再是裸 null，而是「树里有没有写着『发送』的节点」。
        # 两种退化都不能放过去：
        #   · 退回 findSendButton —— 它在摘掉输入框时返回「最靠右下」，欢友那里是
        #     「下一个未读 >>」，点下去等于切会话（2026-12-06 真机原样复发）；
        #   · 干脆不试文案 —— 1080x2280 那台上粉色键就写着「发送」，几何点偏了边，
        #     日志一路绿、框里那句一动不动。
        # 判据：sendEdgeTap 这一档必须调 sendTextButton，而它自带「必须有输入框」的闸。
        bad("demoDoSend 在 sendEdgeTap 的平台上没走 sendTextButton："
            "要么仍走 findSendButton（摘掉输入框时会退回右下角，把「下一个未读」当发送点），"
            "要么根本没试文案（2026-12-12 那台就是这么点了不发的）")
    elif "sendTextButton(root, profile)" in send and "inputBox(root, profile) ?: return null" not in func_body(nodeq, "sendTextButton"):
        bad("sendTextButton 缺「必须有输入框」的闸：会退回右下角")
    elif "ACTION_CLICK" not in send:
        bad("demoDoSend 只有坐标手势一种注入方式：只认点击回调的自绘控件点不动")
    elif "performSendAction()" not in send:
        bad("demoDoSend 没有第三条路（输入法发送动作）：前两种都没反应时只能停")
    else:
        ok("demoDoSend：量过的平台直接点右缘 → 坐标点 / 节点点击 / 输入法发送，三档都接了")

    # 2d 那节算出来的是"两个落点都在按钮里"，但只有**接进演示**才算数 ——
    # 落点函数写得再对，demoDoSend 只点一次，720 那台照样点空。
    slot_fn = func_body(nodeq, "sendSlotPoint") or ""
    if "((tail.rect.right + screen.right) / 2f)" not in slot_fn:
        bad("sendSlotPoint 的 x 不是「这一格的两条边界取中点」—— 拿键宽或比例算的话，"
            "720 那台（右边一格 160px）和 1080 那台（右边距 33px）只能顾一头")
    elif "profile.sendEdgeTap" not in slot_fn:
        bad("sendSlotPoint 没按平台开关：没量过布局的平台会被点一个凭空的格中点")
    elif "rightSideButtons(root, profile)" not in slot_fn:
        bad("sendSlotPoint 没现读右端那个键：格子的左边界是它给的")
    elif "RIGHT_EDGE_RATIO" not in slot_fn:
        bad("sendSlotPoint 没挡「右端键还贴着边」的形态：那时右边根本没有格子")
    elif "if (screen.right - tail.rect.right <= edge) return null" not in slot_fn:
        bad("sendSlotPoint 里那个贴边闸门没接在条件上（只留了个常量名）："
            "1080 空框那台会算出屏幕最右边的空处")
    else:
        ok("sendSlotPoint：格左边界现读右端键、右边到屏幕缘取中点，贴边时返回 null")

    if "attempt <= 2" not in send:
        bad("demoDoSend 还是只有两档：第二个落点没有机会跑（720 那台会连点两次同一个点）")
    elif ("NodeQuery.sendSlotPoint(root, profile) ?: NodeQuery.sendTarget(root, profile)"
          not in send):
        bad("demoDoSend 第二档没换成 sendSlotPoint —— 那一发还是贴按钮右缘的老公式")
    else:
        ok("demoDoSend：第一档走公式、第二档走格中点（点不动才换输入法动作）")

    aft = func_body(cap, "demoAfterTap") or ""
    if "attempt < 3" not in aft:
        bad("demoAfterTap 最多只让重试到第 2 次：第二档落点等于没接（点空了就判死）")
    else:
        ok("demoAfterTap：确认不了会一路重试到第 3 档（两个落点 + 输入法）")

    # 「读不到输入框内容就照点」是 2026-12-06 第三轮那次连点三次的根因：
    # 那个平台上发送键和表情键是同一格，框里没字时点下去弹的是表情面板。
    g = seq(send, "if (draft == null)", "NodeQuery.inputRowTail(root, profile)",
            "InputRowTail.NO_SEND", "demoAwaitRowText(0)")
    if g:
        bad("demoDoSend 的「框里没字就不点」这道闸不完整（缺 %r）：draft==null 时必须"
            "先看 inputRowTail == NO_SEND，再转去 demoAwaitRowText 等上屏" % g)
    else:
        ok("demoDoSend：读不到输入框内容时先判「右端是表情键就不点」，转去等上屏")

    aw = func_body(cap, "demoAwaitRowText") or ""
    if not aw:
        bad("demoAwaitRowText 不存在：框里没字时没有任何人盯着「发送键出现了没有」")
    else:
        a = seq(aw, "NodeQuery.inputRowTail(root, profile)", "InputRowTail.SEND",
                "armDemoSend", "InputRowTail.NO_SEND")
        if a:
            bad("demoAwaitRowText 的顺序不对（缺 %r）：必须是「SEND → 点发送」在"
                "「NO_SEND → 继续等/跳过」之前" % a)
        elif "demoReplayDraft(" not in aw or "stopDemo(" not in aw:
            bad("demoAwaitRowText 等不到上屏时没说怎么收场：必须先把**同一句**重放一次，"
                "仍留不住才停（既不点空框，也不回 batchStep 重新生成 —— 那会让模型再说一遍）")
        else:
            ok("demoAwaitRowText：等到 SEND 才点，等不到就先重放同一句、再停")

    f2 = func_body(cap, "demoAwaitFill") or ""
    if "NodeQuery.inputRowTail(root, profile)" not in f2:
        bad("demoAwaitFill 在「读不到输入框」时没判形状：草稿没上屏也会 armDemoSend，"
            "又回到空框点发送")
    else:
        ok("demoAwaitFill：读不到输入框时同样先判形状，没字就交回 demoAwaitRowText")

    at = func_body(cap, "demoAfterTap") or ""
    has_c = "NodeQuery.hasComposer(root, profile)" in at
    e = seq(at, "NodeQuery.hasComposer(root, profile)",
            "NodeQuery.inputText(root, profile)")
    if not has_c:
        bad("demoAfterTap 没查「还在不在聊天页」：点走了会话还会说已发出")
    elif e:
        bad("demoAfterTap 里 hasComposer 必须排在读输入框之前（缺 %r）" % e)
    elif "那一下把会话点走了" not in at:
        bad("demoAfterTap 停下来的那句话没说清是「会话被点走了」：用户分不清是没发还是点歪了")
    elif "demoPolls" not in at:
        bad("demoAfterTap 没有「多看几眼」：一眼没清空就重点一次 = 对方收到两条一样的话")
    else:
        e = seq(at, "demoPolls < 2", "demoDoSend(attempt + 1)")
        if e:
            bad("demoAfterTap 里「再看一眼」必须排在「换一种点法」之前（缺 %r）；"
                "反过来的话，平台慢一点就会连发两条" % e)
        else:
            ok("demoAfterTap：先确认还在聊天页 → 再看几眼 → 才换招")

    # 演示的"已发出"不许走条数判据 —— 这是 2026-12-06 那次假绿的根因。
    mo = func_body(cap, "maybeAutoReplyOnChange") or ""
    if "if (demoActive) sentByText else (sentByCount || sentByText)" not in mo:
        bad("演示的「已发出」又退回条数判据了：表情面板弹起把消息区顶得重排 → 条数 +1 → "
            "日志写「已发出」、对方一个字都没收到（2026-12-06 真机原样）")
    elif "if (demoPendingSend) demoConfirmSent(\"消息区出现了刚写的那句\")" not in (func_body(cap, "onBatchSent") or ""):
        bad("onBatchSent 的演示分支没写上「是文本命中的」—— 日志会说不清这条凭什么算发出")
    else:
        ok("演示只认文本判据（条数判据只服务连点）")

    if "demoOwnBefore" in cap:
        bad("CaptureService 里还留着「我方消息 +1」这条确认判据：消息区一重排就会多读出一条，"
            "日志写「已发出」而输入框里那句还在（2026-12-06 真机）")
    elif "demoSeenOwnDraft(" not in at:
        bad("demoAfterTap 没拿「刚写进去的那句」去消息区找：确认发出又回到数条数")
    elif "similar(demoDraftText, lastOwn)" not in (func_body(cap, "demoSeenOwnDraft") or ""):
        bad("demoSeenOwnDraft 里没有「原文相似度」判据：抽成 helper 之后不能把内容弄丢")
    elif "消息区出现了刚写的那句" not in at:
        bad("demoAfterTap 没把确认理由写进日志：事后分不清是真看到了还是猜的")
    else:
        ok("demoAfterTap：只认「消息区出现了刚写的那句」，不数条数")

    bs = batch_chat(cap)
    if "GLOBAL_ACTION_BACK" in cap or "demoWentBack" in cap:
        bad("演示还在按返回回会话列表：用户明确要求不要切列表"
            "（右下角箭头不在 = 没有未读，一直在会话页里换就行）")
    elif "enterDemoCool(" not in bs:
        bad("batchStep 找不到箭头时没有冷却：演示会直接结束，"
            "用户要的「箭头回来就继续」落空（2026-12-07）")
    elif "没看到「下一个未读」入口" not in bs:
        bad("batchStep 没把「没看到箭头」写进日志：用户看不出它在等什么")
    else:
        ok("演示不回列表：箭头不在就冷却待命（不是结束），一直在会话页里换会话")

    perf = func_body(ime, "performSendAction") or ""
    if "canSendViaEditorAction" not in ime or "performEditorAction" not in ime:
        bad("输入法没有「替用户按发送」的通道：自绘按钮的平台上第三种点法无从谈起")
    elif "editorAction == EditorInfo.IME_ACTION_SEND" not in ime:
        # 只查整份文件里有没有 IME_ACTION_SEND 不够 —— performSendAction 里
        # 那句就带着它，把**判据**改成恒真（editorAction >= 0）照样能绿。
        # 也不能用 func_body：canSendViaEditorAction 是表达式体（`= ...`），
        # 那个工具会返回**下一个函数**的函数体，于是这条判据永远绿（刚踩过）。
        bad("canSendViaEditorAction 的判据连 IME_ACTION_SEND 都不认了")
    elif "inputMultiline" not in ime:
        # 2026-12-13 把判据从"只认 SEND"放宽到 SEND/GO/DONE —— 很多聊天 App
        # 声明的就是 GO 或 DONE，只认 SEND 等于把它们全判成「点不动」。
        # 放宽的代价是"多行输入框里那一按就是插一个换行"，所以闸必须在：
        # 不认多行位就没有放宽的资格。
        bad("编辑器动作没有「多行框一律不发」的闸：放宽到 GO/DONE 之后，"
            "多行输入框里那一按就是插一个换行，草稿直接改坏")
    elif "performEditorAction(EditorInfo.IME_ACTION_SEND)" in perf:
        bad("performSendAction 还硬写 SEND：平台声明的是 GO/DONE 时，"
            "按下去的那个键和它认的不是同一个")
    elif "val act = editorAction" not in perf or "performEditorAction(act)" not in perf:
        bad("performSendAction 没把输入框声明的 action 原样发回去")
    elif "rememberEditorAction(info)" not in ime:
        bad("onStartInputView 没有记住 imeOptions：判据永远读到默认值 IME_ACTION_NONE")
    else:
        ok("输入法：按输入框自己声明的动作发（SEND/GO/DONE），多行框一律不碰")

    note = fox.get("_note") or ""
    if "sendAnchor" not in note:
        bad("同城的 _note 没写锚点方案：下一个人还是会去调 0.66/0.07")
    elif "整行容器" not in note:
        bad("同城的 _note 没说清「基准不能取整行容器」—— 这正是这次点空的原因")
    else:
        ok("同城的 _note 记下了：锚点优先、比例兜底、基准只能是输入框本体")

    # ---- 5. 断句的第二段：replaceExisting 是不是真的接到了无障碍那条通道 ----
    #
    # TextWriter 有两条通道（无障碍 / 输入法）。`replaceExisting` 原来只给输入法那条，
    # 无障碍那条一律"框里有内容就不覆盖" —— 于是第二段被推给输入法，
    # 而输入法的 commit 是**乐观返回**：报"已写入"，字没上屏，
    # 下一轮读到空框 → 演示停在「输入框是空的，没敢点发送」。
    # 2026-12-06 本机实测就是这样丢的第二句。
    print("== 5. 断句第二段：replaceExisting 真的接上了吗 ==")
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
    elif not (0 <= fill_only.find("hasText && replaceExisting && input.text?.toString() == text")
              < fill_only.find("draftProtected = true") < fill_only.find("input.performAction(")) or not (
              0 <= tw.find("fill.draftProtected") < tw.find("ime.commit(")):
        bad("续段必须区分同文和已有草稿，拒写不能绕行 IME")
    elif "back != want" not in fill_only:
        bad("fillOnly 写完没回读校验：ACTION_SET_TEXT 返回 true 只代表请求被接受，"
            "平台可以在 TextWatcher 里改掉")
    elif not (0 <= fill_only.find("input.refresh()") < fill_only.find("back != want")):
        bad("fillOnly 回读前没 refresh 节点：ACTION_SET_TEXT 之后节点里缓存的还是动作前的"
            "旧文本（空框时是占位文案），会把「写进去了」读成「被 App 覆盖」→ 输入法那条路"
            "又按「框里已有内容」拒绝 → 永远停在「草稿受保护」（2026-12-26 模拟器实测）")
    else:
        ok("replaceExisting 一路接到无障碍 setText（带回读校验，先 refresh 再读）")
    fn = func_body(cap, "fillNextSegment") or ""
    # 查**完整条件**：只查 `demoDraftText = next` 的话，把条件改成 `if (false)` 照样绿
    #（这个坑在 verify_greeting_resume 上踩过）。
    if "(res.written || res.pending) && next.isNotBlank()" not in fn or "demoDraftText = next" not in fn:
        bad("fillNextSegment 没更新 demoDraftText（要 written **或 pending**）："
            "挂起的那一段上屏后被平台清掉，就不知道该怎么重放")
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
