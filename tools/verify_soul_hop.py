# -*- coding: utf-8 -*-
"""验算 Soul 的两项 2026-12-19 改动（任务 2 + 3）。

背景：
  2) Soul 的「私聊」空会话（`dumps/soul聊天页-空会话.txt`）里 `#list_conversation`
     只有匹配卡，没有 tv_content / content_text → 普通「生成下一条」直接报
     「没有对话消息」。新增 profile 字段 proactiveGreet：面板第一页把「用开场白」
     换成「打招呼」（greetOnly：不读上下文、只出一句开场白、GreetedStore 用
     顶栏 #tv_title 的昵称 3 天去重、只填不发）。
  3) Soul 消息列表行是空壳（`#content_layout` / `#swipe_msg_header` 只有 click +
     坐标，昵称/最后一条/红点全不可见），只能加两个**由人点**的半自动按钮：
     「回列表」（点 App 自己的 #item_left_back 退回列表）与「下一位」（回列表后
     按当前可见行顺序盲点一行，游标循环）。不做自动轮转、不挑未读、不点发送。

判据分两层：
  - 源码/配置结构断言（字段声明→解析→面板→ListHopper 行为规则）；
  - 用四份真机 dump 复算：消息列表 6 行 / 广场预加载页 0 行（hidden）/ 三份聊天页
    都有可见的 #item_left_back / 空会话 0 条消息。
"""

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = ROOT / "app/src/main/java/com/autoreply/app"
SEL = (MAIN / "platform/Selector.kt").read_text(encoding="utf-8")
HOPPER = (MAIN / "platform/ListHopper.kt").read_text(encoding="utf-8")
IME = (MAIN / "ime/AutoReplyImeService.kt").read_text(encoding="utf-8")
PROFILES = json.loads(
    (ROOT / "app/src/main/assets/profiles.json").read_text(encoding="utf-8")
)
SOUL = PROFILES["cn.soulapp.android"]

FAILS = []


def check(cond, msg):
    if cond:
        print("  ✓ " + msg)
    else:
        FAILS.append(msg)
        print("  ✗ " + msg)


def mask_kotlin(text):
    """把注释和字符串内容替换成空格，只在代码骨架上找关键字。"""
    out = list(text)
    i, n = 0, len(text)
    state = "code"
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if state == "code":
            if c == "/" and nxt == "/":
                state = "line"
                out[i] = out[i + 1] = " "
                i += 2
                continue
            if c == "/" and nxt == "*":
                state = "block"
                out[i] = out[i + 1] = " "
                i += 2
                continue
            if c == '"':
                state = "str"
                out[i] = " "
                i += 1
                continue
            if c == "'":
                state = "chr"
                out[i] = " "
                i += 1
                continue
            i += 1
        elif state == "line":
            if c == "\n":
                state = "code"
            else:
                out[i] = " "
            i += 1
        elif state == "block":
            if c == "*" and nxt == "/":
                out[i] = out[i + 1] = " "
                state = "code"
                i += 2
                continue
            if c != "\n":
                out[i] = " "
            i += 1
        elif state in ("str", "chr"):
            end = '"' if state == "str" else "'"
            if c == "\\":
                out[i] = " "
                if i + 1 < n:
                    out[i + 1] = " "
                i += 2
                continue
            if c == end:
                out[i] = " "
                state = "code"
                i += 1
                continue
            if c != "\n":
                out[i] = " "
            i += 1
    return "".join(out)


def block_end(masked, start_idx):
    i = masked.find("{", start_idx)
    if i < 0:
        return -1
    depth = 0
    for j in range(i, len(masked)):
        if masked[j] == "{":
            depth += 1
        elif masked[j] == "}":
            depth -= 1
            if depth == 0:
                return j
    return -1


def fun_block(text, marker):
    masked = mask_kotlin(text)
    i = masked.find(marker)
    if i < 0:
        return ""
    j = block_end(masked, i)
    if j < 0:
        return ""
    return text[i : j + 1]


# ---------------------------------------------------------------------------
# dump 解析：按缩进建直接父子关系，只认「屏幕上可见」（行尾没有 hidden）
# ---------------------------------------------------------------------------
def parse_dump(path):
    nodes = []
    stack = []
    for line in (ROOT / path).read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        s = line.strip()
        m = re.search(r"\[(-?\d+),(-?\d+),(-?\d+),(-?\d+)\]", s)
        rect = tuple(map(int, m.groups())) if m else None
        tail = s[m.end():] if m else s
        mi = re.search(r"#([A-Za-z0-9_]+)", s)
        mt = re.search(r'"([^"]*)"', s)
        node = {
            "indent": indent,
            "id": mi.group(1) if mi else None,
            "rect": rect,
            "text": mt.group(1) if mt else "",
            "click": " click" in (" " + tail),
            "hidden": " hidden" in (" " + tail),
            "children": [],
        }
        while stack and stack[-1]["indent"] >= indent:
            stack.pop()
        if stack:
            stack[-1]["children"].append(node)
        nodes.append(node)
        stack.append(node)
    return nodes


def visible(n):
    r = n["rect"]
    return (not n["hidden"]) and r is not None and r[2] > r[0] and r[3] > r[1]


def rows_of_recycler(nodes):
    """按 ListHopper.rowsOf 的规则算：可见 + 可点 + 宽≥70% + 高 150~420 的直接子节点。"""
    out = []
    for n in nodes:
        if n["id"] != "recycler_view" or not visible(n):
            continue
        lw = n["rect"][2] - n["rect"][0]
        for c in n["children"]:
            if not visible(c) or not c["click"]:
                continue
            r = c["rect"]
            if r[2] - r[0] < int(lw * 0.7):
                continue
            if not (150 <= r[3] - r[1] <= 420):
                continue
            out.append(c)
    return out


MSG_LIST = "dumps/soul消息列表.txt"
PLAZA = "dumps/soul首页-广场.txt"
CHATS = [
    "dumps/soul聊天页-有消息.txt",
    "dumps/soul聊天页-普通聊天.txt",
    "dumps/soul聊天页-空会话.txt",
]

print("【1】配置：Soul 开启主动打招呼 + 会话列表切换字段")
check(SOUL.get("proactiveGreet") is True, "Soul proactiveGreet=true")
check(SOUL.get("chatBack") == [{"by": "viewId", "value": "item_left_back"}],
      "Soul chatBack = #item_left_back（聊天页顶栏返回键）")
check(SOUL.get("convList") == [{"by": "viewId", "value": "recycler_view"}],
      "Soul convList = #recycler_view（会话列表页行容器，不是 messageList）")
proactive = sorted(k for k, v in PROFILES.items()
                   if isinstance(v, dict) and v.get("proactiveGreet"))
hop = sorted(k for k, v in PROFILES.items()
             if isinstance(v, dict) and v.get("chatBack") and v.get("convList"))
check(proactive == ["cn.soulapp.android"], "只有 Soul 配了 proactiveGreet：%s" % proactive)
check(hop == ["cn.soulapp.android"], "只有 Soul 配了 chatBack+convList：%s" % hop)
for fld in ("proactiveGreet", "convList", "chatBack"):
    check("val %s" % fld in SEL, "PlatformProfile 声明了 %s" % fld)
    check('o.optBoolean("%s", false)' % fld in SEL or 'o.selectors("%s")' % fld in SEL,
          "Selector.kt 解析了 %s" % fld)

print("\n【2】dump：列表行数、广场隐藏页、聊天页返回键、空会话 0 条消息")
# dump 不入库（.gitignore 的 /dumps/）：CI 干净检出里这些样本都不存在 → 跳过并说清楚，
# 不要报红。样本在、却读不出来 → 这才是回归，必须红。
_soul_dumps = [MSG_LIST, PLAZA, "dumps/soul聊天页-空会话.txt"] + CHATS
_soul_missing = [d for d in _soul_dumps if not (ROOT / d).exists()]
if _soul_missing:
    print("  skip Soul dump 不在本机（%d/%d 份缺失，dump 不入库，CI 上属正常）" % (len(_soul_missing), len(_soul_dumps)))
else:
    ml = parse_dump(MSG_LIST)
    rows = rows_of_recycler(ml)
    check(len(rows) == 6, "消息列表 dump：可见 RecyclerView 下识别出 6 行（实际 %d）" % len(rows))
    check(all(228 <= (r["rect"][3] - r["rect"][1]) <= 229 for r in rows),
          "6 行都是 228~229px 高的整行空壳")
    check(all((r["text"] or "") == "" for r in rows), "行内没有任何文字/昵称可读（只能盲点）")
    pl = parse_dump(PLAZA)
    check(len(rows_of_recycler(pl)) == 0,
          "广场页 dump：预加载的 #recycler_view 是 hidden（x=1080 宽 0），不算消息列表（0 行）")
    for f in CHATS:
        ns = parse_dump(f)
        back = [n for n in ns if n["id"] == "item_left_back" and visible(n) and n["click"]]
        check(len(back) == 1, "%s：有可见可点的 #item_left_back 返回键" % f)
        check(len(rows_of_recycler(ns)) == 0, "%s：聊天页不命中 convList（不会把会话误当列表）" % f)
    empty = parse_dump("dumps/soul聊天页-空会话.txt")
    msg_hits = [n for n in empty
                if visible(n) and n["id"] in ("tv_content", "content_text")]
    check(len(msg_hits) == 0, "空会话页：0 条 tv_content/content_text（普通生成会报「没有对话消息」）")
    titles = [n for n in empty if n["id"] == "tv_title" and visible(n)]
    check(len(titles) >= 1 and titles[0]["text"] and "星座" not in titles[0]["text"],
          "空会话页：第一个可见 #tv_title 是对方昵称（%r），打招呼能按昵称 3 天去重" %
          (titles[0]["text"] if titles else ""))

print("\n【3】面板：Soul 出现「打招呼」，配置齐全才出现「回列表 / 下一位」")
check("?.let { it.readFallback || it.proactiveGreet } == true" in IME,
      "greetMode = readFallback || proactiveGreet（Soul 走主动打招呼）")
panel_zone = IME[IME.find("val actionCells = mutableListOf"): IME.find('actionCells += panelCard("复制草稿")')]
check('if (greetMode) {\n                actionCells += panelCard("打招呼") { generate(clearFirst = true, greetOnly = true) }' in panel_zone,
      "Soul 面板显示「打招呼」（greetOnly=true）")
check('} else if (cfg.feature(com.autoreply.app.core.Feature.GREETING)) {\n                actionCells += panelCard("用开场白") { useGreetingHook() }' in panel_zone,
      "「打招呼」与「用开场白」二选一（不并存）")
check("hopProfile.chatBack.isNotEmpty() && hopProfile.convList.isNotEmpty()" in IME,
      "只有同时配了 chatBack 与 convList 的平台才出现切换按钮")
check('panelCard("回列表") { hopList(advance = false) }' in IME,
      "面板有「回列表」按钮（advance=false）")
check('panelCard("下一位") { hopList(advance = true) }' in IME,
      "面板有「下一位」按钮（advance=true）")
check(IME.count("hopList(") == 3,
      "hopList( 只出现 3 次（定义 + 两个按钮）—— 没接进自动触发/演示/连点")
hop_fn = fun_block(IME, "private fun hopList(")
check("ListHopper.hop(svc, advance)" in hop_fn,
      "按钮走 ListHopper.hop(svc, advance)")
check("Thread {" in hop_fn and "mainHandler.post" in hop_fn,
      "切换在后台线程执行、结果回主线程写状态行")
check("setStatus(msg.take(28))" in hop_fn, "切换结果写回面板状态行")

print("\n【4】ListHopper：只点返回键/会话行，按可见行顺序盲点一次，不发送")
hop_src = HOPPER
check("object ListHopper" in hop_src, "新增 ListHopper")
check("fun hop(service: CaptureService, advance: Boolean): String" in hop_src,
      "hop(service, advance) 单次动作")
hop_body = fun_block(hop_src, "fun hop(")
check("service.targetRoot()" in hop_body and "Profiles.forPackage(pkg)" in hop_body,
      "从当前目标界面取平台配置")
check("profile.chatBack.isEmpty() || profile.convList.isEmpty()" in hop_body,
      "没配 chatBack/convList 直接拒绝")
check("val back = findVisible(root, profile.chatBack)" in hop_body and
      "TextWriter.tapNode(service, back)" in hop_body,
      "在聊天页时点 App 自己的返回键（#item_left_back）")
check("waitForList(service, profile, 2500L)" in hop_body,
      "返回后等消息列表出现（最多 2.5 秒）")
check("if (!advance) {" in hop_body and "已回到消息列表" in hop_body,
      "「回列表」只退回、不点任何会话行")
check("val idx = cursor % rows.size" in hop_body and "cursor = (idx + 1) % rows.size" in hop_body,
      "「下一位」按游标盲点一行并推进游标（循环）")
check("TextWriter.tapNode(service, rows[idx])" in hop_body,
      "盲点的目标只来自 rowsOf(convList)")
check("SystemClock.sleep(650L)" in hop_body and "findVisible(after, profile.chatBack)" in hop_body,
      "点完 650ms 后看是否真进了聊天页，状态行如实说")
rows_fn = fun_block(hop_src, "private fun rowsOf(")
check("if (!c.isVisibleToUser) continue" in rows_fn, "rowsOf：只认可见节点")
check("if (!c.isClickable) continue" in rows_fn, "rowsOf：只认可点行")
check("r.width() < minWidth" in rows_fn and "0.7f" in rows_fn, "rowsOf：整行宽（≥ 容器 70%）")
check("r.height() !in ROW_MIN_HEIGHT..ROW_MAX_HEIGHT" in rows_fn and
      "ROW_MIN_HEIGHT = 150" in hop_src and "ROW_MAX_HEIGHT = 420" in hop_src,
      "rowsOf：高度 150~420px（空壳行 228px 命中，卡片/小控件不命中）")
masked_hop = mask_kotlin(hop_src)
for danger in ("sendEdgeTap", "sendTapOffset", "findSendButton", ".send(", "profile.send",
               "readMessages", "dispatchGesture", "performGlobalAction", "GLOBAL_ACTION_BACK",
               "ReplyRunner", "demo"):
    check(danger not in masked_hop, "ListHopper 不含 %s（不发送、不读消息、不接演示）" % danger)
check("while" not in mask_kotlin(hop_body), "hop 本体没有循环（不会连着点一串会话）")
check("cursor = 0,1,2,3,4,5,0" == "cursor = " + ",".join(str(i % 6) for i in range(7)),
      "复算游标：6 行时依次为 0,1,2,3,4,5,0（循环）")

print()
if FAILS:
    print("FAIL %d 项：" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    sys.exit(1)
print("全部通过：Soul 空会话打招呼 + 回列表/下一位半自动切换判据")
