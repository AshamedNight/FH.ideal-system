#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""BOSS「查回复」收口判据（2026-12-22 真机截图：点开后没进到聊天页 → 直接收工）。

## 用户现场

手机日志（最近处理记录）只有四行：

    [14:44:22] 演示：BOSS 回复检查 —— 点开后没进到聊天页，退回消息列表
    [14:44:23] 演示：BOSS 回复检查 —— 回到消息列表，继续看下一个会话
    [14:44:24] 演示：BOSS 回复检查 —— 查完了，本场也打满了 30/30 个招呼
    [14:44:25] 演示结束：BOSS 搜索已到本场上限 30 个（本场已打招呼 30 个）

退出搜索页 / 切消息页 / 切「全部」都走到了，卡在「点开带回复的会话」：
1. 旧实现用 `tapNode(row.node)` → `AccessibilityNodeInfo.ACTION_CLICK`。BOSS 会话行是
   RecyclerView 项，ACTION_CLICK 返回「已派发」但页面根本不跳（普通列表进会话那条路
   早就改成 `clickListRow` 的真实手势了：行右侧 62%、垂直中心）；
2. 旧实现按「公司 | 职位」匹配到本场打过招呼的**所有**会话，不区分有没有红点：
   对方还没回的也会被挨个点开（白等 6 秒再退回来）；
3. 消息列表只扫当前一屏，30 个招呼排在下面几屏的回复永远轮不到；
4. 位图/截断职位名（「诸城市律媛法律咨... | 法律顾问」）带「...」，按字面比会漏。

## 这次收口后必须成立的事

- 只点「带红点（对方已回复）」且「岗位对得上本场招呼」的会话；没红点的先搁置；
- 点行必须用真实手势 `clickListRow`；还在列表页时补点一次，不把一次没跳页当失败；
- 一屏没有就往下翻（`#recyclerView` 滚动 / 手势上滑），翻到底 / 翻够上限就收工；
- 进会话后仍只对「最后一条是对方发的」发固定回复 + 换微信（原判据不变）；
- 红点识别按 2026-12-18 真机消息列表 dump 复核：`#badge_view` 每行恒在，
  已读是空容器 / 整行 hidden，未读才有可见的非空数字。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NQ = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt")
CAP = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
DUMP = os.path.join(ROOT, "dumps/boss消息列表-20261218.txt")

fails = []


def check(cond, msg):
    if cond:
        print("  ok   " + msg)
    else:
        fails.append(msg)
        print("  FAIL " + msg)


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def fn_body(src, name, span=6000):
    m = re.search(r"(?:private\s+)?fun\s+" + re.escape(name) + r"\s*\(", src)
    if not m:
        return ""
    i = m.start()
    j = src.find("\n    private fun ", i + 10)
    j2 = src.find("\n    fun ", i + 10)
    if j2 > i and (j < 0 or j2 < j):
        j = j2
    return src[i:j if 0 < j < i + span else i + span]


nq = read(NQ)
cap = read(CAP)

print("== 1. 红点识别（NodeQuery）：#badge_view 恒在，只认可见的非空角标 ==")
check("val unread: Boolean" in nq, "ConvRow 带 unread 字段（有红点 = 对方回复了）")
cvr = fn_body(nq, "convRows", 3000)
check("rowHasUnreadMark(row, profile)" in cvr
      and "ConvRow(name, position, last, status, rowHasUnreadMark(row, profile), row, key)" in cvr,
      "convRows 用 rowHasUnreadMark 算出每行的 unread 并带出去")
check("rb.right <= screen.left || rb.left >= screen.right" in cvr,
      "convRows 挡掉横向屏外的行（BOSS 消息页是 ViewPager，隔壁页在 ±屏宽）")
rum = fn_body(nq, "rowHasUnreadMark", 2600)
check('id.contains("badge")' in rum and 'id.contains("unread")' in rum
      and "rowUnreadMarkHasContent(n)" in rum,
      "rowHasUnreadMark 兜底认「id 像角标 + 里面真的有内容」的红点（不把 badge_view 直接配进 listUnread）")
ruc = fn_body(nq, "rowUnreadMarkHasContent", 1800)
check("if (!node.isVisibleToUser) return false" in ruc
      and "trim().orEmpty().isNotEmpty()" in ruc
      and "collect(node, maxDepth = 4)" in ruc,
      "rowUnreadMarkHasContent 要求角标可见、自身或子树里有可见的非空文字/描述（空 badge_view / hidden 旧行不算）")

print("\n== 2. 2026-12-18 真机消息列表 dump 复算红点 ==")
if not os.path.exists(DUMP):
    print("  skip dumps/boss消息列表-20261218.txt 不在本机")
else:
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import verify_send_anchor as V

    nodes = V.parse_dump(DUMP)
    W = 1080

    def subtree(n, d=0, lim=6):
        if d > lim:
            return []
        return [n] + [x for c in n.children for x in subtree(c, d + 1, lim)]

    def has_content(n):
        if n.hidden:
            return False
        if (n.text or "").strip() or (n.desc or "").strip():
            return True
        return any((not c.hidden) and ((c.text or "").strip() or (c.desc or "").strip())
                   for c in subtree(n, 1, 4))

    def row_unread(row):
        for n in subtree(row, 0, 6):
            if n.hidden:
                continue
            vid = (n.vid or "").lower()
            if ("badge" in vid or "unread" in vid) and has_content(n):
                return True
        return any("未读" in (n.text or "") or "未读" in (n.desc or "")
                   for n in subtree(row, 0, 6))

    def in_screen(n):
        return n.box[2] > 0 and n.box[0] < W

    rows = []
    for n in nodes:
        if n.vid == "tv_name" and (n.text or "").strip() and not n.hidden and n.parent:
            row = n.parent
            if not row.hidden and in_screen(row):
                pos = next((x.text for x in subtree(row) if x.vid == "tv_position" and x.text), "")
                st = next((x.text for x in subtree(row) if x.vid == "iv_msg_status" and x.text), "")
                rows.append((n.text.strip(), pos, st, row_unread(row)))
    by_name = {r[0]: r for r in rows}
    check(len(rows) >= 6, "可见会话行 %d 条（dump 里解析到的可见行）" % len(rows))
    check("郭艾国" in by_name and by_name["郭艾国"][3] is True,
          "未读行「郭艾国」（#badge_view 里有可见的「2」）→ 判为有红点")
    check("廖文力" in by_name and by_name["廖文力"][3] is False
          and "[送达]" in by_name["廖文力"][2],
          "自己刚发完的「廖文力」（#badge_view 是空容器、状态 [送达]）→ 判为没有红点，先搁置")
    unread_rows = [r for r in rows if r[3]]
    check(len(unread_rows) >= 4, "dump 里至少 4 行判成有红点（%s）" % [r[0] for r in unread_rows])
    check(all(r[2] == "" for r in unread_rows),
          "判成有红点的行都没有 [送达] 状态（红点行 = 最后一条是对方的）")
    check(all(not r[3] for r in rows if "送达" in r[2] or "已读" in r[2]),
          "带 [送达]/[已读] 状态的行（最后一条是自己发的）都不算红点")
    off = [n for n in nodes if n.vid == "tv_name" and (n.box[0] >= W or n.box[2] <= 0)]
    check(len(off) > 0,
          "dump 里确实有横向屏外的会话行（%d 个）—— convRows 不挡横向就会点到隔壁页" % len(off))

print("\n== 3. 消息列表阶段：只点带红点 + 对得上岗位的会话，用真实手势 ==")
lst = fn_body(cap, "bossSearchReplyListStep", 8000)
check("row.key !in bossReplyDoneKeys && row.unread && convMatchesGreeted(row.position)" in lst,
      "候选过滤：没进过 + 有红点 + 岗位对得上本场招呼")
check("clickListRow(row.node)" in lst and "tapNode(row.node" not in cap,
      "点会话行改用真实手势 clickListRow（ACTION_CLICK 在 BOSS 行上返回已派发但不跳页）")
i_cand = lst.find("val candidates = rows.filter")
i_click = lst.find("clickListRow(row.node)")
i_phase = lst.find("bossReplyPhase = BOSS_REPLY_PHASE_CHAT")
check(0 < i_cand < i_click < i_phase,
      "先筛红点候选再点行，点完才进会话阶段")
check("点开带红点的" in lst,
      "日志写明「点开带红点的…」——用户能区分「对方没回先搁置」和「点了没进去」")
check("没回复的先搁置" in lst and "没回复" in lst,
      "收工日志说明没回复的先搁置（不是静默跳过）")
check(lst.count("clickListRow(") == 1 and "bossReplyDoneKeys.add(row.key)" in lst,
      "列表阶段只点候选、每行最多点一次")

print("\n== 4. 进会话失败会补点一次，不因一次没跳页就放过这一位 ==")
chat = fn_body(cap, "bossSearchReplyChatStep", 2600)
check("bossReplyTries == 2 && !bossReplyReclicked" in chat
      and "NodeQuery.messageListPage(root, profile)" in chat
      and '.firstOrNull { it.key == bossReplyPeer }' in chat
      and "clickListRow(row.node)" in chat
      and "bossReplyReclicked = true" in chat,
      "还停在消息列表 → 按同一 key 找到那一行用 clickListRow 再点一次（且只补一次）")
i_reclick = chat.find("bossReplyReclicked = true")
i_giveup = chat.find("点开后没进到聊天页")
check(0 < i_reclick < i_giveup,
      "补点分支在「点开后没进到聊天页」之前")
check("bossReplyTries <= 4" in chat,
      "进会话仍保留最多 4 拍等待（平台渲染慢不判死）")

print("\n== 5. 消息列表往下翻屏（一屏没有就翻，到底 / 翻够上限才收工） ==")
check("BOSS_SEARCH_REPLY_SCROLL_MAX = 6" in cap, "翻屏上限常量 BOSS_SEARCH_REPLY_SCROLL_MAX = 6")
clr = fn_body(nq, "convListRecycler", 1500)
check("profile.listItem" in clr and "RecyclerView" in clr and "cur.parent" in clr,
      "convListRecycler 从会话行往上找 RecyclerView（BOSS 消息页列表是 #recyclerView）")
check("NodeQuery.convListRecycler(root, profile)" in lst
      and "ACTION_SCROLL_FORWARD" in lst
      and "TextWriter.swipeUpIn(this, recycler)" in lst,
      "列表阶段先 ACTION_SCROLL_FORWARD，不吃再手势上滑")
check("} else if (bossReplyScrolls < BOSS_SEARCH_REPLY_SCROLL_MAX) {" in lst
      and "if (sig == bossReplyLastScrollSig) {" in lst
      and "bossReplyAtBottom = true" in lst,
      "同一屏（指纹相同）→ 到底；翻够上限 → 不再翻")
i_scroll = lst.find("BOSS_SEARCH_REPLY_SCROLL_MAX")
i_wait = lst.find("scheduleBossSearch(1_200L)", i_scroll)
i_fin = lst.find("bossSearchReplyFinish(root, profile)", i_scroll)
check(0 < i_scroll < i_wait < i_fin,
      "翻屏后先排下一拍（scheduleBossSearch 1.2s）再 return；只有不翻/到底才收工")
check("val sig = rows.joinToString" in lst,
      "用当前屏行 key 集合当指纹判断翻没翻动")
check("bossReplyScrolls = 0" in cap and "bossReplyLastScrollSig = \"\"" in cap
      and "bossReplyAtBottom = false" in cap and "bossReplyReclicked = false" in cap,
      "翻屏/补点状态在代码里有初始化")
def assign_count(src, line):
    return len(re.findall(r"^[ \t]+" + re.escape(line) + r"[ \t]*$", src, re.M))


check(assign_count(cap, "bossReplyAtBottom = false") >= 4,
      "每轮查回复开始（重置/收工前/打满触发/收尾）都清掉 atBottom，不带到下一轮")
check(assign_count(cap, 'bossReplyLastScrollSig = ""') >= 4,
      "每轮查回复开始都清掉翻屏指纹")
check(assign_count(cap, "bossReplyScrolls = 0") >= 4,
      "每轮查回复开始都清掉翻屏计数")

print("\n== 6. 「公司 | 职位」匹配：截断的职位名也能对上 ==")
cmg = fn_body(cap, "convMatchesGreeted", 1800)
check('.replace("...", "").replace("…", "")' in cmg,
      "匹配前去掉 BOSS 截断符「...」「…」")

TITLES = {"法务专员/助理", "法律顾问", "新媒体运营（双休）", "淄博运营助理（会剪辑有责任心的优先）"}


def matches(position, titles=TITLES):
    if not position:
        return False
    tp = position.split("|", 1)[1].strip() if "|" in position else ""
    tp = tp.replace("...", "").replace("…", "").strip()
    for raw in titles:
        raw = raw.strip()
        if len(raw) < 2:
            continue
        t = raw.replace("...", "").replace("…", "").strip()
        if len(t) < 2:
            continue
        if raw in position or t in position:
            return True
        if tp and (t in tp or tp in t):
            return True
    return False


check(matches("惠州市中律数据科技 | 法务专员/助理"), "正常「公司 | 职位」能对上")
check(matches("诸城市律媛法律咨... | 法律顾问"), "职位名被截断成「…」的也能对上")
check(matches("某公司 | 新媒体运营..."), "截断在职位名尾部（「新媒体运营...」）也能对上")
check(not matches("某公司 | 会计"), "不相关的岗位不会误匹配")
check(not matches("", TITLES), "空字符串不匹配")

print("\n== 7. 模拟列表扫描：没红点的绝不点、一屏没找到会翻、到底就停 ==")


def simulate(screens, titles=TITLES, limit=6):
    """按 bossSearchReplyListStep 的逻辑做最小复刻。screens: 每屏 [(name,pos,unread)]"""
    done = set()
    scrolls = 0
    last_sig = ""
    at_bottom = False
    idx = 0
    clicks = []
    guard = 0
    while guard < 60:
        guard += 1
        rows = screens[idx]
        cands = [(n, p) for (n, p, u) in rows
                 if ("%s|%s" % (n, p)) not in done and u and matches(p, titles)]
        if cands:
            n, p = cands[0]
            key = "%s|%s" % (n, p)
            done.add(key)
            clicks.append(n)
            # 进会话处理完 → 回到同一屏
            continue
        if not at_bottom:
            sig = "|".join("%s%s" % (n, p) for (n, p, _u) in rows)
            if sig == last_sig:
                at_bottom = True
            elif scrolls < limit:
                scrolls += 1
                last_sig = sig
                if idx + 1 < len(screens):
                    idx += 1
                    continue
                at_bottom = True
            else:
                pass
        break
    return clicks, scrolls


sc = [
    [("甲", "A公司 | 法务专员/助理", False), ("乙", "B公司 | 法律顾问", True)],
    [("丙", "C公司 | 法务专员/助理", False)],
    [("丁", "D公司 | 法律顾问", True), ("戊", "E公司 | 法务专员/助理", True)],
]
clicks, scrolls = simulate(sc)
check(clicks == ["乙", "丁", "戊"],
      "只点带红点的「乙/丁/戊」，没红点的「甲/丙」不点、翻两屏找全（实际 %s，翻 %d 屏）" % (clicks, scrolls))
clicks0, scrolls0 = simulate([[("甲", "A公司 | 法务专员/助理", False)],
                              [("丙", "C公司 | 法务专员/助理", False)]])
check(clicks0 == [] and scrolls0 >= 1,
      "整页都没红点：一个都不点（没回复的搁置）")
big = [[("r%d" % i, "X公司 | 法务专员/助理", False)] for i in range(20)]
clicks_b, scrolls_b = simulate(big, limit=6)
check(clicks_b == [] and scrolls_b == 6,
      "一直没红点也不会无限翻：到上限 6 屏就停（实际 %d 屏）" % scrolls_b)

print("\n== 8. 既有口径没被放松：只有对方最后说话才发固定句 + 换微信 ==")
judge = fn_body(cap, "bossSearchReplyJudgeStep", 4200)
check("if (last == null || !last.fromOther)" in judge
      and "bossSearchReplyLeaveChat()" in judge,
      "只有最后一条是对方发的才算有回复；否则离开、不发固定句")
check("cfg.fixedReplyLines.firstOrNull" in judge
      and "TextWriter.write(this, profile, line)" in judge,
      "有回复才写固定回复库第一句")
exs = fn_body(cap, "bossSearchReplyExchangeStep", 3200)
check("Feature.EXCHANGE_ASK" in exs and "Feature.EXCHANGE_ACCEPT" in exs
      and "NodeQuery.exchangeAskNode(root, profile)" in exs,
      "固定句发出后再按开关点「换微信」/ 同意对方请求（闸门不变）")

print()
if fails:
    print("%d 项不通过。" % len(fails))
    raise SystemExit(1)
print("BOSS 查回复收口判据全部通过。")
