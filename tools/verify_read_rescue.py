#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
爱聊「有系统灰框 → 读不到上下文 → 不回」这条链的**根因**判据。

## 为什么又复发了一次

2026-12-03 那一版把「读空」当成了唯一的异常：只要 `messages` 非空就当读到了。
可灰框最常见的形态不是"一条都没读到"，而是：

    视口 = 我方 2 条气泡 + 系统灰框 2 条 + 平台卡 1 张      ← 对方那句被顶到上面一屏

这时 `messages` 非空、也不全是代发招呼 → 老条件一次都不翻页 → 一路走到
「对方还没回」→ 自动流程把这个会话当已处理、切走。用户看到的就是
「有灰框就读不到上下文，回都不回」。

## 这条链要同时成立五件事，少一件就复发

1. **要问的问题**是「读到可以说的话没有」，不是「读到消息没有」
   —— 判据必须是 `fromOther && !fromAssistant`，不能是 `!fromAssistant`
   （后者对我方气泡也成立，一页旧的我方消息就能让它收工）。
2. **什么时候该翻页**要有证据，不能无条件翻，也不能不翻：
   · 顶栏写着还有 N 条未读（爱聊 `#newMeaasgeCount`）—— 平台自己承认还有没看到的；
   · 视口里有系统灰框 —— 它占一条消息的高度，正是把话顶出去的那个东西。
   两条都没有 = 对方真没回，翻了是白翻（每次 250ms）。
3. **翻几页**要够。一屏 1728px 只装得下「资料卡 415 + 折叠卡 355 + 灰框 111×2」，
   两页刚够越过去；写死 2 页等于把之前那次修的又退回去。
4. **每翻一页都要重取 root**。列表项的 `AccessibilityNodeInfo` 在滚动后会被回收，
   拿旧引用读到的还是滚之前那屏。
5. **失败要有现场**。这一种失败在面板上只剩一句「读不到上下文」，
   而「选择器过时 / 被灰框顶走 / 对方真没回」的处置完全不同。

## 还有一条独立的坑（第 1 节）

`readMessages` 会先滚到底再读。灰框和平台卡都在**底部**，滚到底恰好把它们全塞进
视口、把对方那句挤出去；此时 `afterScroll` 非空（我方气泡还在），
原来只有「滚完是空的」才回退 → 读数回退不了。这一条只做加法。
"""
import json
import os
import re
from check_read_flow import manual_read
from verify_assistant_greeting import func_body, strip_comments

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")
ASSET = os.path.join(ROOT, "app", "src", "main", "assets", "profiles.json")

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


def slice_between(s, start, end):
    i = s.find(start)
    if i < 0:
        return ""
    j = s.find(end, i + len(start))
    return s[i:j if j > 0 else len(s)]


nq = read(os.path.join(J, "platform", "NodeQuery.kt"))
rr = read(os.path.join(J, "platform", "ReplyRunner.kt"))

print("== 1. 滚到底读到的是卡堆，就退回滚之前那份 ==")
rm = slice_between(nq, "fun readMessages(", "fun scrollUpOnce(")
if not rm:
    bad("找不到 readMessages()")
else:
    fallback = "afterScroll.none { it.fromOther } && beforeScroll.any { it.fromOther }"
    if fallback not in rm:
        bad("readMessages 没有「滚完没有对方的话就回退」—— 灰框被滚进视口时"
            "afterScroll 非空（我方气泡还在），读数回退不了，上层只看到「没有对方的话」")
    # 顺序：必须在 when 里、且排在 `afterScroll.isEmpty()` 之后（空那份已经回退了）
    i_empty = rm.find("afterScroll.isEmpty() -> beforeScroll")
    i_fb = rm.find(fallback)
    if i_empty > 0 and 0 < i_fb < i_empty:
        bad("回退判据排在「滚完是空的」之前 —— 逻辑顺序反了")
    if i_fb > 0:
        ok("滚完没有对方的话 → 退回滚之前那份")

print("== 2. 要问的是「有没有可以说的话」，不是「有没有消息」 ==")
base = fail
rescue = slice_between(rr, "val onlyAssistantGreeting = messages.isNotEmpty()",
                       "// 上下文来源计数")
if not rescue:
    bad("找不到上滑救援那段")
else:
    if "val hasPeerWord = messages.any { it.fromOther && !it.fromAssistant }" not in rescue:
        bad("没有 hasPeerWord（fromOther && !fromAssistant）—— "
            "判定退化成「有消息」的话，视口里只有我方气泡也会被当成读到了")
    if "if (messages.isEmpty() || onlyAssistantGreeting || covered)" not in rescue:
        bad("救援触发条件里没有 covered：「读到了消息、但没有对方的话」这条走不进去，"
            "就是 2026-12-12 复发的那个形态")
    if "val covered = !hasPeerWord && ((unreadInChat ?: 0) > 0 || notices > 0)" not in rescue:
        bad("covered 的两条证据不全：顶栏未读数 / 视口灰框 —— "
            "少一条就会多翻（白等）或漏翻（照旧不回）")
    if fail == base:
        ok("问的是「有没有可以说的话」；读到了但没有对方的话也会去翻")

print("== 3. 证据从树上真读得到（不是自己编的数） ==")
base = fail
if "val unreadInChat = NodeQuery.unreadLeft(root, profile)" not in rescue:
    bad("unreadInChat 不是从 NodeQuery.unreadLeft 读的 —— 顶栏那个数字没被用上")
if "val notices = NodeQuery.noticeCount(root, profile)" not in rescue:
    bad("notices 不是从 NodeQuery.noticeCount 读的 —— 灰框没被数")
if "fun unreadLeft(" not in nq:
    bad("NodeQuery 没有 unreadLeft()")
if "fun noticeCount(" not in nq:
    bad("NodeQuery 没有 noticeCount()")
if fail == base:
    ok("两条证据都是树上读出来的（unreadLeft / noticeCount）")

print("== 4. 翻页找人：一份实现、页数够、每页重取根节点、只看真人话 ==")
base = fail
search = func_body(strip_comments(nq), "searchPeerWord") or ""
if not search:
    bad("NodeQuery 没有 searchPeerWord/PeerSearch —— 翻页找人必须是全项目一份实现："
        "ReplyRunner 和演示主循环各写一遍，改一处漏一处，症状是「点生成能回、演示照样跳」")
else:
    if "for (step in 1..maxPages)" not in search:
        bad("翻页循环没用 maxPages 参数")
    if "if (!scrollUpOnce(cur, profile))" not in search:
        bad("翻不动时没有收口 —— 会和到顶一样白转满 maxPages 圈")
    # 必须查**翻页循环体内**：调用方在外面还会重取一次根节点，
    # 用整块查的话，循环里那次删掉了判据照样绿（2026-12-12 反向验证抓到的假绿）。
    if not re.search(r"pages = step\s+cur = freshRoot\(\) \?: return null\s+"
                     r"val again = readMessages\(cur, profile, scrollToBottom = false\)", search):
        bad("每页没有重取根节点 —— 滚动后列表项被回收，旧引用读到的还是滚之前那屏")
    if "again.count { it.fromOther && !it.fromAssistant } > 0" not in search:
        bad("救回来的判据不是「真人说的话」")
    if "again.any { !it.fromAssistant }" in search:
        bad("出现了旧判据 `!it.fromAssistant` —— 它对我方气泡也成立，"
            "一页旧的我方消息就能让它收工")
    i_grace = search.find("if (again.isNotEmpty() && (best.isEmpty() || !best.any { it.fromOther }))")
    if i_grace < 0:
        bad("没有「只捞到招呼/我方」时的兜底赋值：翻到最后一页才遇到招呼卡，前面那份读数就丢了")
    else:
        grace = search[i_grace:i_grace + 200]
        k = grace.find("best = again")
        if k < 0:
            bad("兜底那段里没有 best = again")
        elif "break" in grace[k:k + 60]:
            bad("只捞到代发招呼/我方就收工了 —— 一页招呼卡不代表上面没有整段对话")

pgs = slice_between(nq, "private const val PEER_SEARCH_PAGES", "\nobject NodeQuery")
if "PEER_SEARCH_PAGES" not in pgs:
    bad("没有 PEER_SEARCH_PAGES 常量（页数散在循环和默认参数里，改一处漏一处）")
else:
    num = "".join(ch for ch in pgs.split("=")[1].split("\n")[0] if ch.isdigit())
    if not num or int(num) < 4:
        bad("PEER_SEARCH_PAGES = %s，一屏装不下那堆卡，至少 4 页" % (num or "?"))
    else:
        ok("最多翻 %s 页" % num)

manual = manual_read(rr)
if not ("service.resumeReplyRoot(readEpoch, readWindow, profile, treePeer, initialMessages)" in manual
        and re.search(r"NodeQuery\.searchPeerWord\(root, profile, messages\) \{\s*"
                      r"freshAfter\(250L\)\?\.also \{ refreshedRoot = it \}\s*"
                      r"\} \?: return cancelRead\(\)\s*root = refreshedRoot", manual)):
    bad("ReplyRunner 没走 searchPeerWord（自己再写一遍循环，两处判据迟早打架）")
if "for (step in 1.." in rescue:
    bad("ReplyRunner 里还有内联翻页循环 —— 应该只调 searchPeerWord 那唯一一份")

cs = read(os.path.join(J, "capture", "CaptureService.kt"))
cs = func_body(strip_comments(cs), "batchStep") or ""
if not re.search(r"NodeQuery\.searchPeerWord\(root, profile, messages\) \{\s*"
                 r"replyReadDelay\.after\(250L\) \{\s*"
                 r"resumeReplyRoot\(epoch, windowId, profile, peer, messages\)\s*"
                 r"\}\?\.also \{ current = it \}", cs):
    bad("演示主循环（batchStep）没走 searchPeerWord —— "
        "它自己只按「一条都没读到」重试，「读到了但没有对方的话」直接跳过，"
        "用户看到的就是「有灰框就不回」")
if "val noticesHere = NodeQuery.noticeCount(root, profile)" not in cs:
    bad("演示主循环没数灰框：没有证据就翻页会白等，没证据不翻就会漏")
if "val unreadHere = NodeQuery.unreadLeft(root, profile)" not in cs:
    bad("演示主循环没读顶栏未读数：明明是「被顶走」却报「最后一句是我方说的」")
if fail == base:
    ok("两份调用方都走同一份 searchPeerWord · 每页重取根节点 · 只认真人话")

print("== 5. 失败要有现场（面板只剩一句「读不到上下文」时靠它定案） ==")
base = fail
if "读消息现场：" not in rescue:
    bad("失败时不写「读消息现场」—— 用户截到面板也看不出是哪种失败")
if "NodeQuery.readScene(root, profile, messages)" not in rescue:
    bad("现场不是 readScene 生成的（各处自己拼，迟早给出互相矛盾的结论）")
scene = slice_between(nq, "fun readScene(", "private fun noticeCoverHint(")
if not scene:
    bad("NodeQuery 里没有 readScene()")
else:
    for key, why in (("列表", "列表找没找到（找不到 = 连翻页都做不到）"),
                     ("对方 ", "对方几条（0 条 = 就是这条链的问题）"),
                     ("灰框 ", "灰框几条占多高（顶走消息的那个东西）"),
                     ("顶栏未读", "顶栏未读（平台自己说的还剩几条）")):
        if key not in scene:
            bad("readScene 少了「%s」：%s" % (key.strip(), why))
    if "noticeHeight(root, profile)" not in scene:
        bad("readScene 没写灰框占多少像素 —— 只说「2 条」会让人以为问题不大")
nh = slice_between(nq, "fun noticeHeight(", "fun readScene(")
if not nh:
    bad("没有 noticeHeight()")
elif "noticeNodes(root, profile)" not in nh:
    bad("noticeHeight 没走 noticeNodes（就丢了作用域限制与滤空，顶栏同名 id 也会被算进去）")
if fail == base:
    ok("失败时一行现场：列表 / 对方几条 / 灰框几条占多高 / 顶栏未读")

print("== 6. 配置：爱聊聊天页顶栏那个未读数登记了 ==")
try:
    with open(ASSET, encoding="utf-8") as f:
        d = json.load(f)
except Exception as e:
    bad("profiles.json 读不动：%s" % e)
    d = {}
mos = d.get("com.mosheng") or {}
uc = mos.get("unreadCount") or []
vals = [x.get("value") for x in uc if isinstance(x, dict)]
if "newMeaasgeCount" not in vals:
    bad("爱聊没登记 unreadCount=newMeaasgeCount（dump 里顶栏那个 TextView，"
        "平台自己拼错成 Meaasge）：少一条证据，「真没回」和「被灰框顶走」就分不开")
else:
    ok("unreadCount = %s" % vals)
if "system_info" not in [x.get("value") for x in (mos.get("notice") or []) if isinstance(x, dict)]:
    bad("爱聊的 notice=system_info 被删了（灰框又数不出来）")

print("== 7. 「对方还没回」不能一律这么说 ==")
base = fail
exit_block = slice_between(rr, "if (lastOther == null && !reengage) {", "// 聊天记录（默认关）")
if not exit_block:
    bad("找不到 lastOther == null 那个出口")
else:
    if "NodeQuery.unreadLeft(root, profile)" not in exit_block:
        bad("出口没读顶栏未读数：明明还写着 3 条未读，却说「对方还没回」")
    if "noticeCoverHint" not in exit_block:
        bad("出口没认平台提示卡：被挡住时只能说「对方还没回」")
    if "对方还没回，想主动换话题请点「破冰」" not in exit_block:
        bad("连「对方还没回」这句都没了 —— 真没回时用户不知道下一步做什么")
    elif exit_block.count("对方还没回") > 1 and "when {" not in exit_block:
        bad("只保留了「对方还没回」的旧写法，没有按证据分叉")
    if fail == base:
        ok("按证据分三类说人话：还有未读 / 被卡挡住 / 真没回")

print()
if fail:
    print("读不到上下文（灰框）判据未通过 %d 项" % fail)
    raise SystemExit(1)
print("读不到上下文（灰框）判据通过")
