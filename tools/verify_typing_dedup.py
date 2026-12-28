#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Soul 分段输入偶尔重复一条一模一样：防重复写入 + 占位文案/回读兜底判据（2026-12-19）。

Soul 输入框是自绘可编辑 View（#et_sendmessage）：
  - 空框把占位文案直接 setText 进 text（hintText 为空）→ 旧 fillOnly 不认 inputPlaceholder，
    把空框当「已有草稿」拒绝无障碍写入 → 退到输入法分段打字；
  - InputConnection 可能读不到框内文字（getTextBeforeCursor 为空）：
      ① clearOwnDraft 删不掉旧句 → 重复写入时新句接在旧句后面，变成一模一样的两遍；
      ② verifyWritten 回读为空 → 误判「被 App 清空」→ 演示重放同一句又写一遍。
本判据锁住：
  1. fillOnly / boxState 把占位文案当空框；
  2. 「生成」按钮有并发守卫，连点不并发两轮；
  3. 同一句正在分段输入 / 已经完整留在框里 → 重复触发不重写（commit/replaceAll/flushPending/startTyping）；
  4. clearOwnDraft / replaceAll 在 InputConnection 读不到内容时用无障碍树读框内文字兜底清自己那句；
  5. readBackWritten 回读为空时先看无障碍树：树里有字就不算「被清空」、不触发重放。
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
fails, oks = [], []


def check(cond, msg):
    if cond:
        oks.append(msg)
        print("  ✓ " + msg)
    else:
        fails.append(msg)
        print("  ✗ " + msg)


def read(p):
    return open(os.path.join(ROOT, p), encoding="utf-8", errors="replace").read()


def block(src, marker, span=6000):
    i = src.find(marker)
    if i < 0:
        return ""
    m = re.search(r"\n    (?:private |internal |public )?(?:fun|val|var) ", src[i + 10:])
    end = i + 10 + m.start() if m else min(len(src), i + span)
    return src[i:min(end, i + span)]


ime = read("app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt")
nq = read("app/src/main/java/com/autoreply/app/platform/NodeQuery.kt")
sink = read("app/src/main/java/com/autoreply/app/platform/AccessibilityReplySink.kt")

print("【1】占位文案当空框：Soul 空框不再被当成已有草稿")
fo = block(nq, "fun fillOnly(")
check("val placeholder = existing.isNotEmpty() && profile.inputPlaceholder.any { it == existing }" in nq,
      "fillOnly 认 inputPlaceholder")
check("val hasText = existing.isNotEmpty() && existing != hint && !placeholder" in nq,
      "占位文案不算已有内容（hasText 排除 placeholder）")
bs = block(sink, "override fun boxState(")
check("profile.inputPlaceholder.any { it == text }" in bs and "BoxState.EMPTY" in bs,
      "boxState 也把占位文案当空框")


def box_has_text(existing, hint, placeholders):
    existing = existing.strip()
    if not existing or existing == hint.strip():
        return False
    if existing in placeholders:
        return False
    return True


pl = ["对话由AI生成，非Soul立场", "文明聊天，友善交友~"]
check(box_has_text("文明聊天，友善交友~", "", pl) is False, "复算：Soul 空框占位文案 → 空")
check(box_has_text("对话由AI生成，非Soul立场", "", pl) is False, "复算：Soul 另一条占位文案 → 空")
check(box_has_text("晚上好呀", "", pl) is True, "复算：用户已有内容 → 非空（不覆盖）")
check(box_has_text("", "", pl) is False, "复算：普通空框 → 空")

print("\n【2】「生成」并发守卫：连点两次不并发两轮写入")
gen = block(ime, "private fun generate(")
check("private var generateBusy: Boolean = false" in ime, "声明 generateBusy")
check("if (generateBusy) {" in gen and "return" in gen[gen.find("if (generateBusy)"):gen.find("if (generateBusy)") + 220],
      "已有一轮在跑就直接 return（不并发、不清草稿）")
check(gen.find("if (generateBusy)") < gen.find("generateBusy = true") < gen.find("clearOwnDraft(it)"),
      "顺序：判 busy → 置 true → 才清草稿/开始")
check("generateBusy = false" in gen and gen.find("generateBusy = false") > gen.find("runOnce("),
      "回调里复位 generateBusy")


def two_taps(busy):
    runs = []
    for i in range(2):
        if busy[0]:
            continue
        busy[0] = True
        runs.append(i)
    return runs


b = [False]
check(two_taps(b) == [0], "复算：连点两次只启动一轮")
b[0] = False
check(two_taps(b) == [0], "复算：上一轮结束后可以再点")

print("\n【3】同一句重复触发不重写：commit / replaceAll / flushPending / startTyping")
cm = block(ime, "fun commit(")
check("if (typingActive && typingFull == text &&" in cm, "commit 认「同一句正在分段输入」")
check("if (!replaceFirst && lastCommitted == text && ownDraftStillThere(ic, text))" in cm,
      "commit 认「同一句已完整在框里」不重写")
check(cm.find("if (typingActive && typingFull == text &&") < cm.find("clearOwnDraft(ic)") and
      0 <= cm.find("ownDraftStillThere(ic, text)") < cm.find("!matchesEditor(ic, own)") < cm.find("clearOwnDraft(ic)")
      < cm.rfind('!matchesEditor(ic, "")') < cm.find("startTyping(ic, text, wrotePkg)"),
      "两个守卫都在清草稿/写入之前")
ra = block(ime, "fun replaceAll(")
check("if (typingActive && typingFull == text &&" in ra and
      "if (lastCommitted == text && ownDraftStillThere(ic, text))" in ra,
      "replaceAll 同样防重复（连点同一格不重打）")
check(ra.find("ownDraftStillThere(ic, text)") < ra.find("cancelTyping()"),
      "replaceAll 守卫在 cancelTyping 之前（不打断正在打的同一句）")
fp = block(ime, "private fun flushPending(")
check("if (typingActive && typingFull == pending &&" in fp and
      0 <= fp.find("typingFull == pending") < fp.find('!matchesEditor(ic, "")') < fp.find("rejectDraftWrite()")
      < fp.find("startTyping(ic, pending, wrotePkg)") and "clearOwnDraft(ic)" not in fp,
      "flushPending 认「同一句正在输入」不重打")
st = block(ime, "private fun startTyping(")
check("if (typingActive && typingFull == text &&" in st and
      st.find("typingFull == text") < st.find("cancelTyping()"),
      "startTyping 自身再兜一层（同句同包名不重启）")


class TypingSim:
    def __init__(self):
        self.active = False
        self.full = ""
        self.pkg = "cn.soulapp.android"
        self.commits = 0

    def start(self, text, pkg="cn.soulapp.android"):
        if self.active and self.full == text and self.pkg == pkg:
            return "noop"
        self.active = True
        self.full = text
        self.pkg = pkg
        self.commits += 1
        return "start"

    def finish(self):
        self.active = False


t = TypingSim()
check(t.start("吃了吗") == "start" and t.start("吃了吗") == "noop" and t.commits == 1,
      "复算：同一句连触发两次，只启动一轮分段输入")
check(t.start("睡了吗") == "start" and t.commits == 2,
      "复算：换了一句（新消息）正常重新打")

print("\n【4】自绘输入框清空兜底：InputConnection 读不到就用无障碍树读框内文字")
cl = block(ime, "private fun clearOwnDraft(")
check("val box = boxTextNow()" in cl and "box.endsWith(last)" in cl and
      "ic.deleteSurroundingText(last.length, 0)" in cl,
      "clearOwnDraft：回读为空时按树里框内文字删自己的那段")
check("if (!before.isNullOrEmpty()) {" in cl and "} else {" in cl,
      "优先 InputConnection；只有读不到（null/空）才走树兜底")
check(cl.count("if (inFlight) cancelTyping()") >= 2 and "if (before == null)" not in cl,
      "无论删没删成都会 cancelTyping（旧半句不会继续打完）")
own = block(ime, "private fun ownDraftStillThere(")
check("if (!before.isNullOrEmpty()) return before.endsWith(mine)" in own and "box.endsWith(mine)" in own,
      "ownDraftStillThere 同样 InputConnection 优先、树兜底")
bt = block(ime, "private fun boxTextNow(")
check("Profile.forPackage" not in bt and "Profiles.forPackage(pkg)" in bt and "NodeQuery.inputText(root, profile)" in bt,
      "boxTextNow 用平台配置读当前输入框（占位文案算空由 NodeQuery.inputText 处理）")


def clear_sim(before, box, last):
    if before is not None and before != "":
        return last if before.endswith(last) else None
    if box is not None and box != "" and box.endswith(last):
        return last
    return None


check(clear_sim("你好世界", None, "世界") == "世界", "复算：连接可读且结尾是自己那句 → 删自己的长度")
check(clear_sim("", "你好世界", "世界") == "世界", "复算：连接读空、树里有自己那句 → 删自己的长度")
check(clear_sim(None, "吃了吗世界", "世界") == "世界", "复算：连接 null、树里有自己那句 → 删自己的长度")
check(clear_sim("", "用户自己打的字", "世界") is None, "复算：树里没有自己那句（用户后打字）→ 一个字不删")
check(clear_sim("", None, "世界") is None, "复算：两边都读不到 → 不乱删")
check(clear_sim(None, "", "世界") is None, "复算：框确实空 → 不删")

rar = block(ime, "fun replaceAll(")
check("var viaBox = false" in rar and "if (total == 0) {" in rar and "backupText = box" in rar,
      "replaceAll：连接读不到整框时用树里文字兜底备份")
check("if (viaBox) {" in rar and "ic.deleteSurroundingText(total, total)" in rar,
      "replaceAll：viaBox 时前后各删 total 清完整框（不知道光标位置也安全）")
check("lastFillBackedUp = total > 0 && !ours && copyDraft(backupText)" in rar,
      "replaceAll：备份的是兜底读到的框内原文字")


def replace_all_plan(ic_before, ic_after, box):
    total = len(ic_before) + len(ic_after)
    backup = ic_before + ic_after
    via_box = False
    if total == 0:
        if box:
            total = len(box)
            backup = box
            via_box = True
    return total, backup, via_box


check(replace_all_plan("", "", "旧话") == (2, "旧话", True),
      "复算：连接读空 + 树里有『旧话』→ viaBox 清 2 字并备份旧话")
check(replace_all_plan("", "", "") == (0, "", False),
      "复算：两边都空 → 无需清、无需备份")
check(replace_all_plan("ab", "cd", "abcd") == (4, "abcd", False),
      "复算：连接可读 → 走原 setSelection 路径（不启用兜底）")

print("\n【5】回读校验不再假报「被清空」：树里有字就不触发重放")
rb = block(ime, "private fun readBackWritten(")
clearb = rb[rb.find("before.isEmpty() ->"):] if "before.isEmpty() ->" in rb else ""
check("val box = boxTextNow()" in clearb and "if (!box.isNullOrEmpty())" in clearb and
      "return" in clearb[clearb.find("if (!box.isNullOrEmpty())"):clearb.find("if (!box.isNullOrEmpty())") + 180],
      "回读为空时先看树：树里有字直接 return（不算清空）")
check(clearb.find("boxTextNow()") < clearb.find("copyDraft(text)") < clearb.find("onImeDraftCleared(text)"),
      "交叉验证在 copyDraft / onImeDraftCleared 之前（顺序锁死）")


def readback_verdict(ic_before, box):
    if ic_before is not None and ic_before != "":
        return "written"
    if box is not None and box != "":
        return "written_tree"
    return "cleared"


check(readback_verdict("", "你好呀") == "written_tree", "复算：连接回读空但树里有字 → 已写入、不重放")
check(readback_verdict("", "") == "cleared", "复算：两边都空 → 确实被清空（走原重放逻辑）")
check(readback_verdict("", None) == "cleared", "复算：平台摘了树读不到 → 保持旧行为（判清空）")
check(readback_verdict("你好呀", "") == "written", "复算：连接可读 → 按连接为准")

print("\n【6】写入路径没有新增发送动作")
for name, blk in [("commit", cm), ("replaceAll", ra), ("flushPending", fp), ("startTyping", st),
                  ("clearOwnDraft", cl)]:
    check("tapAt(" not in blk and "dispatchGesture" not in blk and "performSendAction" not in blk,
          f"{name} 不含发送/手势（只做写入与清理）")

print("\n" + ("全部通过：Soul 分段输入防重复判据" if not fails else "未通过 %d 项" % len(fails)))
sys.exit(1 if fails else 0)
