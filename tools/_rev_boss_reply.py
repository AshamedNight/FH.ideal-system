#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「BOSS 查回复收口」判据的反向验证（在临时镜像树里跑，不原地改真文件）。

每一向都还原成 2026-12-22 用户真机截图之前那种「看起来在跑、其实静默跳过」的坏法：

R1  候选不看红点：对方没回、只有平台自动招呼的会话也挨个点开
R2  convRows 不算 unread：所有行恒当没红点，永远一个都不点
R3  角标只看 badge_view 在不在、不看内容：已读行是空容器，整页当未读
R4  角标不要求可见：隐藏旧行里残留的未读数字被算成红点
R5  convRows 不挡横向屏外：点到 ViewPager 隔壁页的行（返回已派发但页面不跳）
R6  点行退回 ACTION_CLICK：返回「已派发」，但 BOSS 列表行不跳聊天页（原 bug）
R7  还没进聊天页时不再补点：一次没跳页就把这一位当失败跳过
R8  一屏没红点不往下翻：排在下面几屏的回复永远轮不到
R9  翻屏不看「是不是同一屏」：到底了也一直翻，永远不收工
R10 翻屏上限放大到 99：列表到底也停不下来
R11 岗位名不去截断符：被 BOSS 截成「...」的职位永远匹配不上
R12 进会话等 0 拍就判死：平台渲染慢 1 秒就当没进聊天页
R13 候选只要没红点的（取反）：有回复的不点、专门去点没回复的
R14 不核对最后一条是不是对方发的：自己刚发的招呼也当回复再发一句
R15 换微信不看「主动换微信」开关：插件关着也会点出去
R16 收尾不清 atBottom / 翻屏指纹：下一轮直接认为已经到底
R17 补点不设「只补一次」：一直停在列表就无限重点
R18 翻屏后不排下一拍直接收工：翻完不重扫，等于没翻
"""
import io
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NQ = "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt"
CAP = "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"
DUMP = "dumps/boss消息列表-20261218.txt"

REL = [
    "tools/verify_boss_reply.py",
    "tools/verify_send_anchor.py",
    "tools/verify_assistant_greeting.py",
    NQ,
    CAP,
    DUMP,
]

CASES = [
    ("R1 候选不看红点（没回复的也点开）", CAP,
     "row.key !in bossReplyDoneKeys && row.unread && convMatchesGreeted(row.position)",
     "row.key !in bossReplyDoneKeys && convMatchesGreeted(row.position)"),

    ("R2 convRows 不算 unread（所有行恒 false）", NQ,
     "out.add(ConvRow(name, position, last, status, rowHasUnreadMark(row, profile), row, key))",
     "out.add(ConvRow(name, position, last, status, false, row, key))"),

    ("R3 角标只看 badge_view 在不在、不看内容", NQ,
     "            if (!id.contains(\"badge\") && !id.contains(\"unread\")) return@collect false\n"
     "            rowUnreadMarkHasContent(n)\n",
     "            if (!id.contains(\"badge\") && !id.contains(\"unread\")) return@collect false\n"
     "            true\n"),

    ("R4 角标不要求可见（隐藏旧行的数字被算红点）", NQ,
     "    private fun rowUnreadMarkHasContent(node: AccessibilityNodeInfo): Boolean {\n"
     "        if (!node.isVisibleToUser) return false\n",
     "    private fun rowUnreadMarkHasContent(node: AccessibilityNodeInfo): Boolean {\n"),

    ("R5 convRows 不挡横向屏外（点到隔壁页）", NQ,
     "            if (screen.width() > 0 && (rb.right <= screen.left || rb.left >= screen.right)) continue\n",
     ""),

    ("R6 点行退回 ACTION_CLICK（页面不跳）", CAP,
     "            if (!clickListRow(row.node)) {\n"
     "                bossReplyDoneKeys.add(row.key)\n"
     "                logAuto(\"演示：BOSS 回复检查 —— 会话「${row.name}」点不开，跳过\")",
     "            if (!tapNode(row.node, \"会话「${row.name}」\")) {\n"
     "                bossReplyDoneKeys.add(row.key)\n"
     "                logAuto(\"演示：BOSS 回复检查 —— 会话「${row.name}」点不开，跳过\")"),

    ("R7 没进聊天页时不再补点", CAP,
     "            if (bossReplyTries == 2 && !bossReplyReclicked &&\n"
     "                NodeQuery.messageListPage(root, profile)\n"
     "            ) {",
     "            if (false && !bossReplyReclicked &&\n"
     "                NodeQuery.messageListPage(root, profile)\n"
     "            ) {"),

    ("R8 一屏没红点不往下翻", CAP,
     "            } else if (bossReplyScrolls < BOSS_SEARCH_REPLY_SCROLL_MAX) {",
     "            } else if (false && bossReplyScrolls < BOSS_SEARCH_REPLY_SCROLL_MAX) {"),

    ("R9 翻屏不看是不是同一屏（到底也一直翻）", CAP,
     "            if (sig == bossReplyLastScrollSig) {",
     "            if (false) {"),

    ("R10 翻屏上限放大到 99", CAP,
     "        private const val BOSS_SEARCH_REPLY_SCROLL_MAX = 6",
     "        private const val BOSS_SEARCH_REPLY_SCROLL_MAX = 99"),

    ("R11 岗位名不去截断符", CAP,
     ".replace(\"...\", \"\").replace(\"…\", \"\").trim()",
     ".trim()", "ALL"),

    ("R12 进会话等 0 拍就判死", CAP,
     "            if (bossReplyTries <= 4) {\n"
     "                scheduleBossSearch(1_200L)\n"
     "                return\n"
     "            }\n"
     "            logAuto(\"演示：BOSS 回复检查 —— 点开后没进到聊天页",
     "            if (bossReplyTries <= 0) {\n"
     "                scheduleBossSearch(1_200L)\n"
     "                return\n"
     "            }\n"
     "            logAuto(\"演示：BOSS 回复检查 —— 点开后没进到聊天页"),

    ("R13 候选只要没红点的（取反）", CAP,
     "row.key !in bossReplyDoneKeys && row.unread && convMatchesGreeted(row.position)",
     "row.key !in bossReplyDoneKeys && !row.unread && convMatchesGreeted(row.position)"),

    ("R14 不核对最后一条是不是对方发的", CAP,
     "        if (last == null || !last.fromOther) {",
     "        if (last == null) {"),

    ("R15 换微信不看「主动换微信」开关", CAP,
     "        if (!cfg.featureOn(Feature.EXCHANGE_ASK, profile.pkg)) {",
     "        if (false) {"),

    ("R16 收尾不清 atBottom / 翻屏指纹", CAP,
     "        bossReplyScrolls = 0\n"
     "        bossReplyLastScrollSig = \"\"\n"
     "        bossReplyAtBottom = false\n"
     "        bossReplyReclicked = false\n"
     "        if (bossSearchGreeted >= demoLimit) {",
     "        bossReplyReclicked = false\n"
     "        if (bossSearchGreeted >= demoLimit) {"),

    ("R17 补点不设「只补一次」", CAP,
     "            if (bossReplyTries == 2 && !bossReplyReclicked &&",
     "            if (bossReplyTries == 2 &&"),

    ("R18 翻屏后不排下一拍直接收工", CAP,
     "                    scheduleBossSearch(1_200L)\n"
     "                    return\n"
     "                }\n"
     "            } else {\n"
     "                logAuto(\"演示：BOSS 回复检查 —— 已经往下翻了",
     "                }\n"
     "            } else {\n"
     "                logAuto(\"演示：BOSS 回复检查 —— 已经往下翻了"),
]


def newline_of(p):
    with open(p, "rb") as f:
        return "\r\n" if b"\r\n" in f.read() else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_boss_reply.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_boss_reply_")
    try:
        for rel in REL:
            src = os.path.join(ROOT, rel)
            if not os.path.exists(src):
                continue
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
        for case in CASES:
            name, rel, old, new = case[:4]
            all_occ = len(case) > 4 and case[4] == "ALL"
            path = os.path.join(dst, rel)
            nl = newline_of(path)
            with open(path, encoding="utf-8") as f:
                s = f.read()
            if old not in s:
                print("%s → MISS（镜像里找不到要改的那段）" % name)
                misses += 1
                continue
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(s.replace(old, new) if all_occ else s.replace(old, new, 1))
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
    sys.exit(main())
