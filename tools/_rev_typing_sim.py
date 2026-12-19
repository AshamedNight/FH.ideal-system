#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「模拟打字 + 断句合并」判据的反向验证（临时镜像树，不动真文件）。

每一处都改回「会出事」的写法，确认 verify_typing_sim.py 会变红：
  R1  TYPING_SIM 放到别的分组（输入方式组里找不到）
  R2  TYPING_SIM 默认关（老包升级后仍是整句一次上屏）
  R3  useTypedCommit 不看 Feature.TYPING_SIM（开了关不掉/关了也会分段）
  R4  commit 不再分段（startTyping 分支被去掉，整句一次提交）
  R5  typingStep 每拍提交整句而不是一小段 chunk
  R6  标点后不再多停（所有段同节奏）
  R7  demoAwaitFill 不等分段打字（第一段上屏就点发送）
  R8  demoDoSend 不等分段打字（照样发半句）
  R9  clearOwnDraft 不认半句前缀（旧半句留在框里、新句接在后面）
  R10 收键盘不取消分段打字（定时器继续往下一个输入框写）
  R11 读降级平台断句段重新用 \\n 拼（输入框里又出现换行）
  R12 startTyping 不排第一拍而是立即整句提交
  R13 finishTyping 写完不回读校验
  R14 buildTypingChunks 不再按 code point 切（emoji 可能被劈开）
  R15 isTyping 恒 false（演示永远不等）
"""

import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IME = "app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt"
CAP = "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"
RUNNER = "app/src/main/java/com/autoreply/app/platform/ReplyRunner.kt"
FEAT = "app/src/main/java/com/autoreply/app/core/Features.kt"
REL = [IME, CAP, RUNNER, FEAT, "tools/verify_typing_sim.py"]

CASES = [
    ("R1  TYPING_SIM 不在输入方式组", FEAT,
     'TYPING_SIM(\n        "typing_sim", FeatureGroup.INPUT,',
     'TYPING_SIM(\n        "typing_sim", FeatureGroup.TOOL,'),

    ("R2  TYPING_SIM 默认关", FEAT,
     '        "整句一次写进输入框（更快，但平台看到的是瞬间整段上屏）。",\n    ),',
     '        "整句一次写进输入框（更快，但平台看到的是瞬间整段上屏）。",\n        onByDefault = false,\n    ),'),

    ("R3  useTypedCommit 不看开关", IME,
     "        return AppConfig(this).feature(com.autoreply.app.core.Feature.TYPING_SIM)",
     "        return true"),

    ("R4  commit/replaceAll 不分段（整句一次提交）", IME,
     "        if (useTypedCommit(text)) {\n"
     "            startTyping(ic, text, wrotePkg)\n"
     "        } else {\n"
     "            ic.commitText(text, 1)",
     "        if (false) {\n"
     "            startTyping(ic, text, wrotePkg)\n"
     "        } else {\n"
     "            ic.commitText(text, 1)"),

    ("R5  typingStep 每拍提交整句", IME,
     "            conn.commitText(chunk, 1)",
     "            conn.commitText(typingFull, 1)"),

    ("R6  标点后不再多停", IME,
     "            '。', '！', '？', '…', '!', '?', '.', '\\n' -> base + 160L + kotlin.random.Random.nextLong(220L)\n"
     "            else -> base",
     "            '。', '！', '？', '…', '!', '?', '.', '\\n' -> base\n"
     "            else -> base"),

    ("R7  demoAwaitFill 不等分段打字", CAP,
     "        if (com.autoreply.app.ime.AutoReplyImeService.instance?.isTyping() == true) {\n"
     "            mainHandler.postDelayed({ if (demoActive) demoAwaitFill(attempt) }, 300L)\n"
     "            return\n"
     "        }\n",
     ""),

    ("R8  demoDoSend 不等分段打字", CAP,
     "        if (com.autoreply.app.ime.AutoReplyImeService.instance?.isTyping() == true) {\n"
     "            val wait = Runnable { demoDoSend(attempt) }\n"
     "            demoSendTask = wait\n"
     "            mainHandler.postDelayed(wait, 350L)\n"
     "            return\n"
     "        }\n",
     ""),

    ("R9  clearOwnDraft 不认半句前缀", IME,
     "        val inFlight = typingActive\n"
     "        val mine = if (inFlight && typingTyped.isNotEmpty()) typingTyped else lastCommitted",
     "        val inFlight = false\n"
     "        val mine = lastCommitted"),

    ("R10 收键盘不取消分段打字", IME,
     "        if (finishingInput) {\n"
     "            cancelTyping()\n"
     "            boundPkg = \"\"\n"
     "        }",
     "        if (finishingInput) boundPkg = \"\""),

    ("R11 读降级平台断句段重新用 \\n 拼", RUNNER,
     '                    val sep = if (outcome.parts.isNotEmpty()) "\\n" else ""',
     '                    val sep = "\\n"'),

    ("R12 startTyping 立即整句提交", IME,
     "        scheduleTypingStep(80L + kotlin.random.Random.nextLong(120L))",
     "        ic.commitText(text, 1)"),

    ("R13 finishTyping 写完不回读", IME,
     "        noteFallbackSelfWrite(text, pkg)\n"
     "        statusView?.text = \"已写入：${text.take(12)}\"\n"
     "        verifyWritten(text)\n"
     "        refreshDraftLine()",
     "        noteFallbackSelfWrite(text, pkg)\n"
     "        statusView?.text = \"已写入：${text.take(12)}\"\n"
     "        refreshDraftLine()"),

    ("R14 buildTypingChunks 不按 code point 切", IME,
     "                val cp = text.codePointAt(i)\n"
     "                val s = String(Character.toChars(cp))\n"
     "                sb.append(s)\n"
     "                i += Character.charCount(cp)",
     "                val s = text[i].toString()\n"
     "                sb.append(s)\n"
     "                i += 1"),

    ("R15 isTyping 恒 false", IME,
     "        typingActive && (pkg.isNullOrEmpty() || typingPkg.isEmpty() || typingPkg == pkg)",
     "        false"),
]


def newline_of(path):
    data = open(path, "rb").read()
    return "\r\n" if b"\r\n" in data else "\n"


def run(dst):
    p = subprocess.run(
        [sys.executable, os.path.join(dst, "tools", "verify_typing_sim.py")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("✗")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_typing_sim_")
    try:
        for rel in REL:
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
                orig = f.read()
            if old not in orig:
                print("%s → MISS（镜像里找不到要改的那段）" % name)
                misses += 1
                continue
            mutated = orig.replace(old, new, 1)
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(mutated)
            try:
                rc2, red2 = run(dst)
                if rc2 != 0 and red2:
                    print("%s → 红 %d 项 ✓（%s）" % (name, len(red2), red2[0][:60]))
                else:
                    print("%s → 仍然绿 ✗（判据没抓到）" % name)
                    misses += 1
            finally:
                with open(path, "w", encoding="utf-8", newline=nl) as f:
                    f.write(orig)

        rc3, _ = run(dst)
        print("全部还原后：%s" % ("绿 ✓" if rc3 == 0 else "红 ✗"))
        if rc3 != 0:
            misses += 1
        return 0 if misses == 0 else 1
    finally:
        shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
