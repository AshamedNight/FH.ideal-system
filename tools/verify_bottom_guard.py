#!/usr/bin/env python3
"""「末条是我方」必须到底了才算数 —— 「还会被跳过」这条链的判据。

现场（2026-12-13，新设备）：切进一个会话，程序上滑找过对方的话（或者平台自己
把列表停在半路），往下滑**没到底**就停住。这时读到的最新一条是我方那条，
它下面还有一条平台代发的招呼（「来自缘分小助手」）没进视口 —— 于是下游把
「最后一句是我方说的 / 已经回过」当成结论，把这个还能回的会话跳过去。
日志里一行红都没有，只有「这个会话不生成」反复出现。

这条链上有三个**必须同时成立**的点，少一个就复发：

  ① 绕过 2 秒节流。上滑刚刷新过 `lastScrollAt`，默认的 `scrollToBottom` 这次
     根本不滚 —— 读数与上滑前**一模一样**，看上去像"已经到底了"。所以
     `readBottomTail` 里必须先 `lastScrollAt = 0L` 再读；
  ② 不回退。到底以后底部只有招呼卡时，`readMessages` 会把读数退回滚之前那屏
     （那是给"读上下文"用的）。这里要的恰好相反：必须走 `keepTail`，
     并且把尾部招呼**接在**真实对话后面（`mergeTail`），而不是替换掉它；
  ③ 两处都接。演示走 CaptureService.batchStep、手动生成走 ReplyRunner.runOnce。
     少一处，症状就是「点生成能回、演示照样跳」，而两个界面都正常。

判据只看代码行、不看注释（注释里就写着这些标识符）。
"""
import os
import re
import sys
from check_read_flow import batch_chat, manual_read

ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE_QUERY = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt")
CAPTURE = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
RUNNER = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/platform/ReplyRunner.kt")

ok_n = 0
bad_n = 0


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def ok(msg):
    global ok_n
    ok_n += 1
    print(f"  ok   {msg}")


def bad(msg):
    global bad_n
    bad_n += 1
    print(f"  FAIL {msg}")


def need(cond, msg):
    (ok if cond else bad)(msg)


def strip_comments(src):
    out = []
    for line in src.splitlines():
        out.append(re.sub(r"(?<!:)//.*$", "", line))
    return "\n".join(out)


def code_only(src):
    """去掉 `/** */` 块注释：本文件与源码的说明里都写着这些标识符。"""
    return re.sub(r"/\*.*?\*/", "", strip_comments(src), flags=re.S)


def block_of(src, anchor):
    """从 anchor 起找到第一个 { 并配对出整块 —— 用来区分「在不在这个函数里」。"""
    i = src.find(anchor)
    if i < 0:
        return ""
    j = src.find("{", i + len(anchor))
    if j < 0:
        return ""
    depth = 0
    for k in range(j, len(src)):
        if src[k] == "{":
            depth += 1
        elif src[k] == "}":
            depth -= 1
            if depth == 0:
                return src[i:k + 1]
    return ""


def before(body, first, second):
    """first 出现在 second 之前（两者都必须存在）。顺序本身就是判据。"""
    a = body.find(first)
    b = body.find(second)
    return a >= 0 and b >= 0 and a < b


def main():
    nq = code_only(read(NODE_QUERY))
    cap_raw = read(CAPTURE)
    cap = code_only(cap_raw)
    runner = code_only(read(RUNNER))

    read_msgs = block_of(nq, "fun readMessages(")
    tail_fn = block_of(nq, "fun readBottomTail(")
    merge_fn = block_of(nq, "private fun mergeTail(")
    batch = batch_chat(cap)
    run_once = manual_read(runner)

    # ---- ① readBottomTail：存在、破节流、用 keepTail、滚完重取根再读

    need(bool(tail_fn), "NodeQuery 有 readBottomTail（一份实现，两处调用）")
    need("lastScrollAt = 0L" in tail_fn,
         "readBottomTail 清掉 2 秒节流（上滑刚刷新过它，不清就根本不滚）")
    need(before(tail_fn, "lastScrollAt = 0L", "readMessages("),
         "清节流发生在读取**之前**（写在后面等于这次还是没滚）")
    need(tail_fn.count("keepTail = true") == 2,
         "readBottomTail 的**两次**读取都传 keepTail=true（少一次就有一条路会回退）")
    need("freshRoot()" in tail_fn and "again.size >= atBottom.size" in tail_fn,
         "滚完重取根节点，且只在「新读数不比原来少」时替换（列表项回收会读到旧屏）")

    # ---- ② readMessages：keepTail 这一支真的接上尾部，而不是整段替换

    need(re.search(r"keepTail\s*:\s*Boolean\s*=\s*false", read_msgs) is not None,
         "readMessages 有 keepTail 参数，默认 false（不影响既有调用）")
    need(re.search(
        r"afterScroll\.all\s*\{\s*it\.fromAssistant\s*\}\s*&&\s*beforeScroll\.any\s*\{\s*!\s*it\.fromAssistant\s*\}\s*->\s*\n?\s*if\s*\(keepTail\)\s*mergeTail\(",
        read_msgs) is not None,
        "「滚到底只剩招呼」这一支：keepTail 时走 mergeTail（完整条件，不是只出现函数名）")
    need("mergeTail(beforeScroll, afterScroll)" in read_msgs,
         "mergeTail 的实参是「之前那屏 + 到底那屏」（写反就成了只留招呼）")
    need(bool(merge_fn), "有 mergeTail 实现")
    need("(it.fromOther to it.text) !in seen" in merge_fn,
         "mergeTail 按「方向 + 正文」认人（只按正文会把对方说的同一句算成重复）")
    need("takeLast(2)" in merge_fn,
         "mergeTail 最多接 2 条（底部一排重复渲染的系统卡会把提示词撑爆）")
    need("before + tail" in merge_fn,
         "mergeTail 是把尾部**接在**真实对话后面（返回 after 会丢掉整段上下文）")

    # ---- ③ 两处调用点：条件、位置、各自都在正确的函数里

    need(bool(batch), "batchStep 两条路径都接到 continueBatchChat")
    # 条件里有 `messages.last()` 这类嵌套括号，用正则去配 `if (...)` 会漏 ——
    # 直接取「readBottomTail 之前最近的那行 if (...) {」，它的条件就是这个闸的条件。
    gi = batch.find("readBottomTail")
    need(gi >= 0, "batchStep 里有「末条是我方 → 到底确认」的闸")
    if gi >= 0:
        head = batch[max(0, gi - 600):gi]
        cond = ""
        for line in reversed([l for l in head.splitlines() if l.strip()]):
            m = re.match(r"\s*if\s*\((.*)\)\s*\{\s*$", line)
            if m:
                cond = m.group(1)
                break
        need(bool(cond), "闸门是一句 if (...) 包住的（不是裸调用，也不是写在别的分支里）")
        need("batchActive" in cond, "闸门条件含 batchActive（演示与连点共用主循环）")
        need("justFilled" in cond,
             "闸门条件含 justFilled（刚填入 8 秒内读到的不算新话，别白滚）")
        need("messages.isNotEmpty()" in cond, "闸门条件含 messages.isNotEmpty()（空读数走另一条补救）")
        need(re.search(r"!\s*messages\.last\(\)\.fromOther", cond) is not None,
             "闸门只认「末条是我方」这一个形状（末条是对方本来就要回，不多滚一次）")
    need(before(batch, "readBottomTail", "val lastOther ="),
         "闸门在算 lastOther / pendingHere **之前**（写在后面，跳过判定已经做完了）")
    need("这个会话不跳过" in cap_raw,
         "闸门留了一行可判定的日志（真机核对时靠它区分「滚了没看到」和「没滚」）")

    need(bool(run_once), "runOnce 经 readDelay 调用 runOnMain")
    need("readBottomTail" in run_once,
         "runOnce 也接了同一份闸（手动「生成 / 生成下一条」走这里）")
    need(re.search(r"!\s*messages\.last\(\)\.fromOther", run_once) is not None,
         "runOnce 那边同样只认「末条是我方」")
    need(before(run_once, "readBottomTail", "val fromTree = messages.size"),
         "runOnce 的闸在「上下文来源计数」之前（否则记的是滚之前那份条数）")

    # ---- ④ 「一份实现」本身是判据：两处各写一份 = 迟早一处改成 5 页另一处 2 页

    need(cap.count("readBottomTail") == 1 and runner.count("readBottomTail") == 1,
         "两个调用点各只调一次（重复调会把列表来回滚，用户看着像卡住）")
    need(nq.count("fun readBottomTail(") == 1,
         "readBottomTail 只有一份实现（另一份抄在任何地方都会与这份漂移）")

    print()
    print(f"  底部确认：{ok_n} 项通过，{bad_n} 项失败")
    return 0 if bad_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
