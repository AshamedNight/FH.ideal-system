#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
「上下文 1 条」—— 我们自己展开的输入法面板把消息区压成一条。

## 真机事实（2026-12-13，新设备）

生成了一条要换，面板上写着「上下文 1 条」，换出来是破冰话；
之后「换一句」「生成下一条」「破冰」三个入口全都一样。
用户的原话："可能是我们的输入法窗口展开太大了"。

链条是这么接起来的：

  面板展开（人设行 + 常用短语 + 草稿预览 + 多排按钮）
    → 输入法窗口占掉半屏
    → Android 把聊天页 resize，消息区只剩一两条能渲染
    → `readMessages` 只读到 1 条
    → `turns.size = 1`
    → 模型手里只有一句，只能从破冰重新开始

**翻页救援救不了它**：那道闸的触发条件是"没有对方的话"
（`!hasPeerWord`），而这里读到的这一条恰恰是对方的话 —— 闸门一次都不开。
所以修法不是"再翻一页"，是**读之前就把面板收起来**。

## 判据守什么

1. 临时折叠是**独立的一个标记**（`tempCollapsed`），不改用户的展开偏好；
2. 只在"读到的少得可疑"（≤1 条）时才收 —— 正常会话不为它白等 450ms；
3. 收起之后**立刻还原**，收口在 `finish`（所有出口都经过它）；
4. 用户自己点展开/收起时，临时折叠当场作废（他刚展开不许被我们改回去）；
5. 主线程直接重建面板 —— `post` 会排在 `sleep` 后面，等于白收；
6. 收起重读**没变多**时，把 `readScene` 写下来：分得清"面板压的"和"本来就没几条"。
"""
import os
import re

ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")
IME = os.path.join(J, "ime", "AutoReplyImeService.kt")
RR = os.path.join(J, "platform", "ReplyRunner.kt")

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
    m = re.search(r"fun\s+" + re.escape(name) + r"\s*\(", text)
    if not m:
        return ""
    close = text.find(")", m.end())
    if close < 0:
        return ""
    return block_from(text, close)


ime = strip_comments(read(IME))
rr = strip_comments(read(RR))

print("1) 临时折叠是一个独立标记，不碰用户偏好")
if re.search(r"@Volatile\s+private\s+var\s+tempCollapsed\s*=\s*false", ime):
    ok("tempCollapsed 是 @Volatile（生成线程问、主线程重建）")
else:
    bad("没有 @Volatile tempCollapsed")
bp = fn_body(ime, "buildPanel")
if not bp:
    bad("没有 buildPanel")
elif "cfg.imePanelExpanded && !tempCollapsed" in bp:
    ok("面板高度 = 用户偏好 && 没被临时收起")
else:
    bad("buildPanel 不是「用户偏好 && !tempCollapsed」：临时折叠改不动界面")
if re.search(r"cfg\.imePanelExpanded\s*=\s*false", ime):
    bad("代码里有把 imePanelExpanded 写成 false —— 读一次上下文就把用户的展开偏好记住了")
else:
    ok("临时折叠不写 imePanelExpanded（偏好一个字都不改）")

print("2) 只在展开时收，收完返回 true")
col = fn_body(ime, "collapseForRead")
if not col:
    bad("没有 collapseForRead")
else:
    if "if (tempCollapsed) return false" in col:
        ok("已经收着就不重复做")
    else:
        bad("没挡重复折叠：每次读都会重建一次面板")
    if "imePanelExpanded" in col and "return false" in col:
        ok("本来就是折叠态就直接返回（不白重建）")
    else:
        bad("没判「本来就是折叠态」：折叠态调用会无谓重建面板")
    if "tempCollapsed = true" in col and "rebuildPanelNow()" in col:
        ok("置标记 + 立刻重建")
    else:
        bad("collapseForRead 没置标记或没重建")
    if re.search(r"fun\s+collapseForRead\s*\(\s*\)\s*:\s*Boolean", ime):
        ok("返回 Boolean —— 调用方据此决定要不要等布局")
    else:
        bad("collapseForRead 没有返回值：调用方无从知道该不该 sleep")

print("3) 还原：没折叠过就什么都不做")
res = fn_body(ime, "restoreAfterRead")
if not res:
    bad("没有 restoreAfterRead")
else:
    if "if (!tempCollapsed) return" in res:
        ok("没折叠过就空转（finish 每次都调，不能每次都重建面板）")
    else:
        bad("restoreAfterRead 没挡「没折叠过」：每次生成结束都重建面板，面板会闪")
    if "tempCollapsed = false" in res and "rebuildPanelNow()" in res:
        ok("清标记 + 重建")
    else:
        bad("restoreAfterRead 没清标记或没重建")

print("4) 主线程直接建，别 post 到 sleep 后面")
rb = fn_body(ime, "rebuildPanelNow")
if not rb:
    bad("没有 rebuildPanelNow")
else:
    if "getMainLooper()" in rb and "mainHandler.post" in rb:
        ok("主线程直接建 / 别的线程才 post")
    else:
        bad("rebuildPanelNow 没有分线程：主线程上 post + sleep 会让折叠发生在 sleep 之后，等于白收")

print("5) 用户自己的操作优先")
tg = fn_body(ime, "togglePanel")
if not tg:
    bad("没有 togglePanel")
elif "tempCollapsed = false" not in tg:
    bad("togglePanel 不清临时折叠：用户刚展开就被「读完自动恢复」改回去")
else:
    ok("用户点展开/收起时作废临时折叠")

print("6) ReplyRunner：读到的少得可疑才收")
mark = rr.find("if (messages.size <= 1)")
if mark < 0:
    bad("ReplyRunner 没有「≤1 条才收」的闸 —— 每次生成都折叠面板")
else:
    ok("只在 messages.size <= 1 时收")
seg = block_from(rr, mark)
if not seg:
    bad("闸门里没内容")
else:
    if "collapseForRead()" in seg:
        ok("调到 collapseForRead()")
    else:
        bad("闸门里没调 collapseForRead()")
    # 2026-12-25：读消息改走 UiSurface（方案稿 4.1）—— `surface.messages(root)`
    # 委托的仍是 NodeQuery.readMessages；判据只看「这里确实重读了一次」，两种写法都算。
    if ("surface.messages" in seg or "readMessages" in seg) and "again.size > messages.size" in seg:
        ok("重读并比较条数（变了才敢说「救回来了」）")
    else:
        bad("没有重读 + 比较条数：收起有没有用，日志里看不出来")
    if "只读到" in seg and "收起来重读到" in seg:
        ok("救回来时把「几条 → 几条」写进日志")
    else:
        bad("救回来时没写条数：用户看不出这一下起了作用没有")
    if "readScene" in seg:
        ok("没救回来时写读消息现场（分得清「面板压的」和「本来就没几条」）")
    else:
        bad("没救回来时没写现场：下一次还是只能猜")
    if "freshAfter(READ_AFTER_COLLAPSE_MS)" in seg:
        ok("重读前重新取根节点（折叠会让树整棵换掉）")
    else:
        bad("重读还用旧 root：折叠后树已重建，旧节点可能失效")

print("7) 还原收口在 finish（所有出口都经过它）")
fin = fn_body(rr, "finish")
if not fin:
    bad("没有 finish")
else:
    if "restoreAfterRead()" in fin:
        ok("finish 里还原面板")
    else:
        bad("finish 里没还原：任何一条出错路径都会把面板留在折叠态")
    if fin.find("restoreAfterRead()") < fin.find("onDone?.invoke"):
        ok("先还原再回调（回调里刷草稿行时面板已经在了）")
    else:
        bad("先回调再还原：onDone 里的 refreshDraftLine 会刷新到要被换掉的旧 View")
if re.search(r"private const val READ_AFTER_COLLAPSE_MS\s*=\s*\d+L", rr):
    ok("等待时长是一个有名字的常量")
else:
    bad("等待时长写死在调用处（下一个改的人不知道它为什么是那个数）")
m = re.search(r"READ_AFTER_COLLAPSE_MS\s*=\s*(\d+)L", rr)
if m:
    v = int(m.group(1))
    if 300 <= v <= 1200:
        ok("等 %dms：短了树还没重排，长了白等" % v)
    else:
        bad("等 %dms 不合理（300~1200 之外）" % v)

print()
if fail:
    print("SUMMARY: %d 项不通过" % fail)
    raise SystemExit(1)
print("SUMMARY: 全部通过（%d 节）" % 7)
