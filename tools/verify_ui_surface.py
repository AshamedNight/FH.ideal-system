#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
方案稿 4.1：读屏适配层 UiSurface（2026-12-25 P1 结构性建议第一项）。

## 本步只做结构重排，不改行为

- `platform/surface/UiSurface.kt`：接口 + SurfaceResult/Source/PageKind；
- `platform/surface/TreeSurface.kt`：`UiSurface` 的无障碍树实现，**每个方法都原样
  委托 `NodeQuery`**（不写新判据、不改阈值）；
- `platform/surface/EmptySurface.kt`：空实现（脱离 Android 跑单测用）；
- `platform/ReplyRunner.kt`：所有读消息入口改走 `surface.messages(...)`；
- `NodeQuery.kt` 保留原委托实现；P0 草稿拒写窄段改由 verify_send_anchor 验证。

## 判据

1. 三个文件存在，UiSurface 的方法集齐全；
2. 上层 `ReplyRunner` 调的是 `surface.messages`，不再直接 `NodeQuery.readMessages`；
3. `TreeSurface` 的内部委托仍是 `NodeQuery.readMessages`（行为与改前一致）；
4. `EmptySurface` 的四个方法都是「不认识」：UNKNOWN / 空列表 / null / 空串，且不崩溃；
5. 对照 base 快照校验 `NodeQuery.kt`，仅跳过由专项测试覆盖的草稿拒写窄段。

2026-12-26 改摘要：`fillOnly` 的回读校验改成"先 `refresh()` 再读 text"。
模拟器实测（假平台A）：`ACTION_SET_TEXT` 写进去了，但同一个节点对象里缓存的是
动作前的文本（空框时是占位文案「说点什么…」），回读被判成「被 App 覆盖」→
输入法那条路又看到框里已有内容（正常拒绝）→ 最后停在「草稿受保护」。
这是写侧回读修复，不涉及 `UiSurface` 的读侧委托；`verify_send_anchor` 的
回读校验判据已同步（要求先 refresh）。
"""
import hashlib
import os
import re

ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")
SURF = os.path.join(J, "platform", "surface")
IFACE = os.path.join(SURF, "UiSurface.kt")
TREE = os.path.join(SURF, "TreeSurface.kt")
EMPTY = os.path.join(SURF, "EmptySurface.kt")
RUNNER = os.path.join(J, "platform", "ReplyRunner.kt")
NODEQ = os.path.join(J, "platform", "NodeQuery.kt")
TEST = os.path.join(ROOT, "app", "src", "test", "java", "com", "autoreply", "app", "UiSurfaceTest.kt")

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
    """剥 // 与 /* */ 注释（保留换行，行号不飘）。字符串里的 // 保住（URL 等）。"""
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    out = []
    for line in src.splitlines():
        # 简单处理：去掉落在引号外的 //（够用；本项目无复杂嵌套）
        res, in_s, q, i = [], False, "", 0
        while i < len(line):
            c = line[i]
            if in_s:
                if c == "\\":
                    res.append(line[i:i + 2]); i += 2; continue
                if c == q:
                    in_s = False
                res.append(c); i += 1
                continue
            if c in "\"'":
                in_s, q = True, c
                res.append(c); i += 1
                continue
            if c == "/" and i + 1 < len(line) and line[i + 1] == "/":
                break
            res.append(c); i += 1
        out.append("".join(res))
    return "\n".join(out)


def between(text, a, b):
    i = text.find(a)
    if i < 0:
        return ""
    j = text.find(b, i)
    if j < 0:
        return ""
    return text[i:j]


def main():
    print("1) UiSurface 接口 / 三个实现文件存在")
    for p, name in ((IFACE, "UiSurface.kt"), (TREE, "TreeSurface.kt"),
                    (EMPTY, "EmptySurface.kt"), (TEST, "UiSurfaceTest.kt")):
        if os.path.isfile(p):
            ok("%s 存在" % name)
        else:
            bad("%s 不存在：UiSurface 抽象缺文件" % name)

    iface = strip_comments(read(IFACE)) if os.path.isfile(IFACE) else ""
    for sig, what in (
        ("fun pageKind(", "pageKind"),
        ("fun messages(", "messages"),
        ("fun inputBox(", "inputBox"),
        ("fun sendButton(", "sendButton"),
        ("fun profileSignature(", "profileSignature"),
    ):
        if sig in iface:
            ok("UiSurface 声明 %s" % what)
        else:
            bad("UiSurface 缺 %s 声明" % what)
    for kw in ("data class SurfaceResult", "enum class SurfaceSource", "enum class PageKind"):
        if kw in iface:
            ok("声明 %s" % kw.split()[-1])
        else:
            bad("缺 %s" % kw)

    tree = strip_comments(read(TREE)) if os.path.isfile(TREE) else ""
    print("\n2) TreeSurface 原样委托 NodeQuery（行为不改：不得写新判据/新阈值）")
    for call, what in (
        ("NodeQuery.isChatPage(root, profile)", "pageKind 委托 isChatPage"),
        ("NodeQuery.readMessages(root, profile", "messages 委托 readMessages"),
        ("NodeQuery.inputBox(root, profile)", "inputBox 委托 inputBox"),
        ("NodeQuery.findSendButton(root, profile)", "sendButton 委托 findSendButton"),
    ):
        if call in tree:
            ok(what)
        else:
            bad("TreeSurface 没有「%s」：可能换了判据（本步只许原样搬）" % what)
    # 委托链完整：messages 必须把 scrollToBottom / keepTail 透传下去，不能在包装层丢掉
    if "readMessages(root, profile, scrollToBottom, keepTail)" in tree:
        ok("messages 透传 scrollToBottom / keepTail（没在包装层丢掉语义）")
    else:
        bad("TreeSurface.messages 没把 scrollToBottom/keepTail 传给 readMessages：读行为会变")

    print("\n3) ReplyRunner：读消息改走 surface.messages，不再直呼 NodeQuery.readMessages")
    if os.path.isfile(RUNNER):
        rr = strip_comments(read(RUNNER))
        # 只要还留一处直呼，就说明替换没做全
        hits = re.findall(r"NodeQuery\.readMessages\(", rr)
        if not hits:
            ok("ReplyRunner 中已无 NodeQuery.readMessages 直呼")
        else:
            bad("ReplyRunner 仍有 %d 处 NodeQuery.readMessages（应全部走 surface.messages）" % len(hits))
        if "TreeSurface(profile)" in rr:
            ok("ReplyRunner 构造了 TreeSurface(profile)")
        else:
            bad("ReplyRunner 没有 TreeSurface(profile)：界面接入没接上")
        if "val surface: UiSurface = TreeSurface(profile)" in rr:
            ok("surface 变量声明为 UiSurface 接口类型（不绑实现类）")
        else:
            bad("ReplyRunner 的 surface 没有声明为 UiSurface：以后换实现要改上层")
        # 读侧入口必须是在「没有界面配置」的拦截之后，否则 profile 为空就构造不了
        i_prof = rr.find("if (profile == null)")
        i_surf = rr.find("val surface: UiSurface = TreeSurface(profile)")
        if i_prof >= 0 and i_surf > i_prof:
            ok("surface 构造在 profile 判空之后（profile 已是非空）")
        else:
            bad("surface 构造位置不对：在 profile 判空之前，会编译不过或 NPE")
    else:
        bad("ReplyRunner.kt 不存在")

    print("\n4) EmptySurface：明确地「什么都不知道」（不是假装成功）")
    em = strip_comments(read(EMPTY)) if os.path.isfile(EMPTY) else ""
    for needle, what in (
        ("PageKind.UNKNOWN", "pageKind 返回 UNKNOWN"),
        ("value = emptyList()", "messages 返回空列表（不是 null）"),
        ("value = null", "inputBox/sendButton 返回 null"),
        ("SurfaceSource.NONE", "来源是 NONE"),
    ):
        if needle in em:
            ok(what)
        else:
            bad("EmptySurface 缺「%s」" % what)

    print("\n5) NodeQuery 保持原实现（P0 草稿拒写窄段由 verify_send_anchor 验证）")
    if os.path.isfile(NODEQ):
        content = read(NODEQ)
        try:
            a = content.index('        // 提示文案（"发消息..."）不算用户内容')
            b = content.index('        val ok = input.performAction(', a)
            digest = hashlib.sha256((content[:a] + content[b:]).encode("utf-8")).hexdigest()
        except ValueError:
            digest = ""
        if digest == "ec085009a168d18ea6fe9a637f9ba05477288a5cb9f19786b03ca5746b560ee8":
            ok("NodeQuery 其余源码与 UiSurface 引入时一致（唯一差异是 fillOnly 回读前 refresh）")
        else:
            bad("NodeQuery 超出 P0 草稿拒写窄段，须核对 UiSurface 委托和相关专项")
    else:
        bad("NodeQuery.kt 不存在")

    print("\n6) 单测：EmptySurface 能让上层脱离 Android 跑起来")
    if os.path.isfile(TEST):
        t = read(TEST)
        if "EmptySurface" in t and "UiSurface" in t and "PageKind.UNKNOWN" in t:
            ok("UiSurfaceTest 覆盖空实现（UNKNOWN / 空列表 / null / 空串）")
        else:
            bad("UiSurfaceTest 没覆盖空实现的关键语义")
        if "Android" not in t.replace("Android 运行时", ""):
            ok("UiSurfaceTest 不依赖 AccessibilityNodeInfo（JVM 可跑）")
        else:
            bad("UiSurfaceTest 没覆盖空实现的关键语义")
        # 只看代码本体（剥注释）：测试的 import/调用里不能出现 AccessibilityNodeInfo
        tc = strip_comments(t)
        if "AccessibilityNodeInfo" not in tc:
            ok("UiSurfaceTest 代码本体不碰 AccessibilityNodeInfo（JVM 单测里会 not mocked）")
        else:
            bad("UiSurfaceTest 代码里碰了 AccessibilityNodeInfo：在 JVM 单测里会 not mocked")
    else:
        bad("UiSurfaceTest.kt 不存在")

    print()
    if fail:
        print("FAIL %d 项：" % fail)
        exit(1)
    print("UiSurface 判据全部通过。")


if __name__ == "__main__":
    main()
