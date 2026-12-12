#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「读不到上下文（灰框）」判据的反向验证。

在**临时镜像树**里跑，不原地改真文件：把判据要咬的每一处逐个改回"只做一半"的写法，
确认每一项都真变红。这些改法全都编译得过、行为却退回
「视口里有灰框就不回」/「两页翻不到就报读不到」。
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL = [
    ("tools/verify_read_rescue.py", None),
    ("app/src/main/java/com/autoreply/app/platform/NodeQuery.kt", None),
    ("app/src/main/java/com/autoreply/app/platform/ReplyRunner.kt", None),
    ("app/src/main/java/com/autoreply/app/capture/CaptureService.kt", None),
    ("app/src/main/assets/profiles.json", None),
]
J = "app/src/main/java/com/autoreply/app/platform/"
NQ = J + "NodeQuery.kt"
RR = J + "ReplyRunner.kt"
CS = "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"
ASSET = "app/src/main/assets/profiles.json"

CASES = [
    # ── 第 1 节：滚到底读进卡堆，读数回退不了 ──
    ("A1 滚完没有对方的话也不回退", NQ,
     '            afterScroll.none { it.fromOther } && beforeScroll.any { it.fromOther } -> beforeScroll\n',
     ''),

    # ── 第 2 节：把「有没有消息」当成「有没有可以说的话」 ──
    ("A2 hasPeerWord 退化成「有消息」", RR,
     '        val hasPeerWord = messages.any { it.fromOther && !it.fromAssistant }',
     '        val hasPeerWord = messages.isNotEmpty()'),

    # 触发条件里去掉 covered → 读到消息但没有对方的话，一次都不翻
    ("A3 触发条件漏掉 covered", RR,
     '        if (messages.isEmpty() || onlyAssistantGreeting || covered) {',
     '        if (messages.isEmpty() || onlyAssistantGreeting) {'),

    # 少一条证据 → 顶栏写着 3 条未读也不会去翻
    ("A4 covered 只认灰框", RR,
     '        val covered = !hasPeerWord && ((unreadInChat ?: 0) > 0 || notices > 0)',
     '        val covered = !hasPeerWord && notices > 0'),

    # ── 第 4 节：页数 / 判据 / 重取根节点 / 只捞到招呼 ──
    ("A5 页数退回 2 页", NQ,
     'private const val PEER_SEARCH_PAGES = 5',
     'private const val PEER_SEARCH_PAGES = 2'),

    ("A6 救回来只要求非空", NQ,
     '            if (again.count { it.fromOther && !it.fromAssistant } > 0) {',
     '            if (again.isNotEmpty()) {'),

    ("A7 每页不重取根节点", NQ,
     '            cur = freshRoot() ?: cur\n',
     ''),

    ("A8 只捞到招呼也 break", NQ,
     '            if (again.isNotEmpty() && (best.isEmpty() || !best.any { it.fromOther })) {\n'
     '                best = again\n'
     '            }',
     '            if (again.isNotEmpty() && (best.isEmpty() || !best.any { it.fromOther })) {\n'
     '                best = again\n'
     '                break\n'
     '            }'),

    # ReplyRunner 自己再写一遍循环（两处判据）
    ("A9 ReplyRunner 不走 searchPeerWord", RR,
     '            val found = NodeQuery.searchPeerWord(root, profile, messages) { service.targetRoot() }',
     '            val found = NodeQuery.readMessages(root, profile, scrollToBottom = false)'),

    # ── 第 5 节：失败没有现场 ──
    ("A10 失败不写读消息现场", RR,
     '                service.logAuto(\n'
     '                    "读消息现场：${NodeQuery.readScene(root, profile, messages)}" +\n'
     '                        "｜上滑 ${found.pages} 页${if (found.hitTop) "（滑不动/到顶）" else ""}"\n'
     '                )',
     ''),

    # ── 第 6 节：配置证据被删 ──
    ("A11 爱聊没登记顶栏未读数", ASSET,
     '    "unreadCount": [\n'
     '      {\n'
     '        "by": "viewId",\n'
     '        "value": "newMeaasgeCount"\n'
     '      }\n'
     '    ],\n',
     ''),

    # ── 第 7 节：出口一律「对方还没回」 ──
    ("A12 出口不分叉（只说对方还没回）", RR,
     '            val stillUnread = NodeQuery.unreadLeft(root, profile) ?: 0',
     '            val stillUnread = 0'),

    # ── 演示主循环也走同一份实现 ──
    # 变异：不翻页，直接把当前读数当成「上面没有了」（编译得过，行为就是「有灰框就跳过」）
    ("A13 演示主循环不调 searchPeerWord", CS,
     '                    val found = NodeQuery.searchPeerWord(root, profile, messages) { targetRoot() }',
     '                    val found = NodeQuery.PeerSearch(messages, 0, true, false)'),
]


def newline_of(path):
    with open(path, "rb") as f:
        raw = f.read()
    return "\r\n" if b"\r\n" in raw else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_read_rescue.py")],
                       capture_output=True, text=True, encoding="utf-8")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_read_rescue_")
    try:
        for rel, _ in REL:
            src = os.path.join(ROOT, rel)
            to = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(src, to)

        code, red = run(dst)
        print("原样：%s" % ("绿（判据可跑）" if code == 0 else "红 %d 项 —— 判据本身有问题" % len(red)))
        if code != 0:
            for r in red:
                print("   " + r)
            return 1

        misses = 0
        for name, rel, old, new in CASES:
            path = os.path.join(dst, rel)
            nl = newline_of(path)
            with open(path, encoding="utf-8") as f:
                s = f.read()
            if old not in s:
                print("%s → MISS（镜像里找不到要改的那段）" % name)
                misses += 1
                continue
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(s.replace(old, new, 1))
            code, red = run(dst)
            hit = code != 0 and red
            print("%s → %s%s" % (name, "✓ 变红" if hit else "✗ 仍然绿（判据没咬住）",
                                 ("：" + red[0]) if red else ""))
            if not hit:
                misses += 1
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(s)

        code, red = run(dst)
        print("\n全部还原后复跑：%s" % ("通过" if code == 0 else "仍有 %d 项红" % len(red)))
        return 1 if (code != 0 or misses) else 0
    finally:
        shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
