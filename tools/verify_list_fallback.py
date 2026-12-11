#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""列表页读不到红点，要能自己按「最上面一行」进去 —— 而且不能绕圈。

## 2026-12-11 用户

「720 这台设备没有办法开小窗，那么在这个情况下，如果先打开了一个聊天会话，
那么会直接退出到聊天列表页，然后日志里只会出现一条，但是一直在 7 秒以上」

## 真因：这台机器的未读红点根本不在无障碍树里

`检测问题欢友.txt`（720x1600）里 `#tv_next` 带 `noimp`，`tv_unread_count`
一个都没有；而列表行 `cl_content` 是命中的（2026-12-10 修文案时已确认过）。

于是发完一条、平台自己退回列表之后：

| 步骤 | 实际发生 |
|---|---|
| 发完 1 条 | `演示：已发出 1/30 条` |
| 主间隔 | `下一条约 N 秒后`（4~10 秒随机，`demoGapMs`） |
| 回到 batchStep | `hasComposer == false` → 在列表页 |
| `listUnreadRow` | **恒 null**（红点读不到） |
| 结果 | `stopDemo`「列表页上没有可识别的未读角标」 |

用户看到的正是「只有一条日志 + 7 秒以上」：那 7 秒就是主间隔，
中间唯一那行是「下一条约 N 秒后」—— 它不是卡住，是**在等一个永远不会来的红点**。

## 修法

`listFallbackRow`：红点找不到时，退一步按 `listFirstRow`（最上面那一行，不看红点）进去。
两个上限防止「点开 → 不用回 → 又回列表 → 再点同一行」的空转：
  1. 累计 `LIST_FALLBACK_MAX` 次；
  2. 连续两次点到**同一个**会话就停。
真正发出去一条（`demoConfirmSent`）才清零 —— 那证明这条路确实有效。

## 判据分五段

1. `listFirstRow` 真的不看红点（函数体里不许出现 `rowHasUnreadMark`），且按 `top` 取最上。
2. `listFallbackRow` 三件事齐全：只在演示、次数上限、判重。
3. 接线：在「不在聊天页」那个分支里，**红点优先、兜底在后**，且都在 `clickListRow` 之前。
4. 清零两处：发出去了（`demoConfirmSent`）、换一场（`clearDemoState`）。
5. `LIST_FALLBACK_MAX` 只有一个定义。

## 反向验证（tools/_rev_list_fallback.py，5 向）

    a. 去掉 `if (!demoActive) return null`        → 段 2 红（连点行为被改）
    b. 去掉次数上限                                → 段 2 红（会无限兜底）
    c. 去掉判重                                    → 段 2 红（原地空转）
    d. 删掉 demoConfirmSent 里的清零               → 段 4 红（发完就再也不能兜底）
    e. `listFirstRow` 改成也判红点                 → 段 1 红（720 上恒 null，等于没修）
"""

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from verify_assistant_greeting import func_body, strip_comments  # noqa: E402

CAP = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
NQ = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt")

fails = []


def ok(msg):
    print("  ✓ " + msg)


def bad(msg):
    print("  ✗ " + msg)
    fails.append(msg)


def read(path):
    return strip_comments(io_read(path))


def io_read(path):
    import io
    return io.open(path, encoding="utf-8", newline="").read()


def block_after(code, anchor):
    """从 anchor 找到它后面的 { } 块体（用于看某个 if 分支里有什么）。"""
    i = code.find(anchor)
    if i < 0:
        return None
    return block_at(code, i + len(anchor) - 1)


def block_at(code, i):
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


def composer_branch(code):
    """「不在聊天页」那个分支的块体。

    `if (!NodeQuery.hasComposer(...))` 在文件里有两处（demoDoSend 一处守发送、
    batchStep 一处换进列表）。**只认带 listUnreadRow 的那个** —— 取第一个
    会在 demoDoSend 上判，那里本来就没有列表逻辑。
    """
    anchor = "if (!NodeQuery.hasComposer(root, profile)) {"
    start = 0
    while True:
        i = code.find(anchor, start)
        if i < 0:
            return None
        body = block_at(code, i + len(anchor) - 1)
        if body is not None and "listUnreadRow" in body:
            return body
        start = i + len(anchor)


def main():
    cap = read(CAP)
    nq = read(NQ)

    print("== 1. listFirstRow：真的不看红点 ==")
    body = func_body(nq, "listFirstRow")
    if not body:
        bad("NodeQuery 里没有 listFirstRow —— 兜底无从谈起")
    else:
        if "rowHasUnreadMark" in body:
            bad("listFirstRow 里还在判红点 —— 720 上这个判据恒 null，等于没修")
        elif "getBoundsInScreen" not in body or "top" not in body:
            bad("listFirstRow 没按屏幕位置取「最上面」那一行")
        elif "listItem" not in body:
            bad("listFirstRow 没校验 listItem（没配 listItem 的平台会拿空列表去排序）")
        else:
            ok("按 top 取最上一行，不判红点")

    print("== 2. listFallbackRow：三件事齐全 ==")
    fb = func_body(cap, "listFallbackRow")
    if not fb:
        bad("没有 listFallbackRow —— 兜底没实现")
    else:
        if not re.search(r"!\s*demoActive", fb):
            bad("兜底没限定在演示里：连点会被这套逻辑改掉（连点的语义是「绝不自己进会话」）")
        # **必须查完整条件。** 只查 `LIST_FALLBACK_MAX` 存在会假绿 ——
        # logAuto 的字符串里也有它（反向验证 R2 就是这么漏的）。
        elif not re.search(
            r"if\s*\(\s*listFallbackTry\s*>=\s*LIST_FALLBACK_MAX\s*\)\s*return\s+null", fb
        ):
            bad("次数上限没写成「超了就 return null」：列表最上面那行是已读的，会一直点开又回来")
        elif not re.search(
            r"if\s*\(\s*name\.isNotEmpty\(\)\s*&&\s*name\s*==\s*listFallbackPeer\s*\)\s*return\s+null", fb
        ):
            bad("判重没写成「同名就 return null」：连续点同一个会话会原地空转")
        elif "listFirstRow" not in fb:
            bad("兜底不该自己扫列表 —— 取行只有 listFirstRow 这一处")
        elif "logAuto(" not in fb:
            bad("兜底不留日志：用户看到的就是「只发了一条就停」，没有第二种解释")
        else:
            ok("只在演示 · 有次数上限 · 有判重 · 取行走 listFirstRow · 留日志")

    print("== 3. 接线：红点优先，兜底在后 ==")
    branch = composer_branch(cap)
    if branch is None:
        bad("找不到「不在聊天页」那个分支 —— 接线位置变了，要重新对")
    else:
        i_unread = branch.find("listUnreadRow(")
        i_fb = branch.find("listFallbackRow(")
        i_click = branch.find("clickListRow(row)")
        if i_unread < 0:
            bad("这个分支不再按红点找行（原来的主判据丢了）")
        elif i_fb < 0:
            bad("兜底没接进这个分支 —— 写了函数但没人调，等于没做")
        elif i_click < 0:
            bad("这个分支没有 clickListRow —— 结构变了，要重新对")
        elif not (i_unread < i_fb < i_click):
            bad("顺序不对：必须「先红点 → 再兜底 → 才点」，反了会拿兜底盖掉主判据")
        else:
            ok("hasComposer 分支内：listUnreadRow → listFallbackRow → clickListRow")

    print("== 4. 清零两处（发出去了 / 换一场）==")
    cs = func_body(cap, "demoConfirmSent")
    if cs is None or "listFallbackTry = 0" not in cs:
        bad("demoConfirmSent 没清零：发出去一条之后兜底额度就永远用完了")
    else:
        ok("demoConfirmSent 清零（真的发出去才算这条路过得去）")
    cd = func_body(cap, "clearDemoState")
    if cd is None or "listFallbackTry = 0" not in cd:
        bad("clearDemoState 没清零：上一场用掉的额度会带进下一场")
    else:
        ok("clearDemoState 清零（额度按场算）")

    print("== 5. 常量只有一个定义 ==")
    defs = re.findall(r"\bLIST_FALLBACK_MAX\s*=", cap)
    if len(defs) != 1:
        bad("LIST_FALLBACK_MAX 定义了 %d 处（应当只有 1 处，否则调一个忘一个）" % len(defs))
    elif "LIST_FALLBACK_MAX = 3" not in cap.replace("  ", " "):
        bad("LIST_FALLBACK_MAX 不是 3 —— 改了就要在这里同步，否则这行判据就没意义")
    else:
        ok("LIST_FALLBACK_MAX = 3，只定义一处")

    print()
    if fails:
        print("✗ 未通过 %d 项" % len(fails))
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
