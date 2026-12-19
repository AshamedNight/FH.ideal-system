#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分段输入防重复判据的反向验证（临时镜像树）。

  R1  fillOnly 不认 inputPlaceholder（Soul 空框被当已有草稿）
  R2  boxState 不把占位文案当空
  R3  generate 没有并发守卫
  R4  generateBusy 不复位
  R5  commit 不认「同一句正在分段输入」
  R6  commit 不认「同一句已完整在框里」
  R7  replaceAll 不认重复写入
  R8  flushPending 不认同一句在输入
  R9  startTyping 自身不兜底同句
  R10 clearOwnDraft 不兜底树读（删不掉旧句）
  R11 clearOwnDraft 不校验结尾就删（会误删用户自己打的字）
  R12 replaceAll 的 viaBox 不清整框
  R13 replaceAll 备份没用树读到的文字
  R14 readBackWritten 回读为空不交叉验证树
  R15 readBackWritten 交叉验证后没 return（照样走清空重放）
  R16 ownDraftStillThere 不兜底树读
  R17 boxTextNow 不读无障碍输入框
"""
import os, shutil, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IME = "app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt"
NQ = "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt"
SINK = "app/src/main/java/com/autoreply/app/platform/AccessibilityReplySink.kt"
REL = [IME, NQ, SINK, "tools/verify_typing_dedup.py"]

CASES = [
    ("R1  fillOnly 不认 inputPlaceholder", NQ,
     "        val placeholder = existing.isNotEmpty() && profile.inputPlaceholder.any { it == existing }\n",
     "        val placeholder = false\n"),
    ("R2  boxState 不把占位文案当空", SINK,
     "        val placeholder = text.isNotEmpty() && profile.inputPlaceholder.any { it == text }\n"
     "        return if (text.isEmpty() || text == hint || placeholder) BoxState.EMPTY else BoxState.HAS_TEXT\n",
     "        return if (text.isEmpty() || text == hint) BoxState.EMPTY else BoxState.HAS_TEXT\n"),
    ("R3  generate 没有并发守卫", IME,
     "        if (generateBusy) {\n",
     "        if (false) {\n"),
    ("R4  generateBusy 不复位", IME,
     "            mainHandler.post {\n                generateBusy = false\n",
     "            mainHandler.post {\n"),
    ("R5  commit 不认同一句正在分段输入", IME,
     "        // 同一句正在分段输入：跳过第二次（清掉重打只会让同一句出现两遍/从头再打）。\n"
     "        if (typingActive && typingFull == text &&\n",
     "        // mutate\n        if (false && typingFull == text &&\n"),
    ("R6  commit 不认同一句已完整在框里", IME,
     "        if (!replaceFirst && lastCommitted == text && ownDraftStillThere(ic, text)) {\n",
     "        if (false) {\n"),
    ("R7  replaceAll 不认重复写入", IME,
     "        if (lastCommitted == text && ownDraftStillThere(ic, text)) {\n",
     "        if (false) {\n"),
    ("R8  flushPending 不认同一句在输入", IME,
     "        if (typingActive && typingFull == pending &&\n",
     "        if (false && typingFull == pending &&\n"),
    ("R9  startTyping 自身不兜底同句", IME,
     "        // 同一句已经在分段输入：重复触发不再重启一轮（会多写一遍/从头再打）。\n"
     "        if (typingActive && typingFull == text &&\n",
     "        // mutate\n        if (false && typingFull == text &&\n"),
    ("R10 clearOwnDraft 不兜底树读", IME,
     "            val box = boxTextNow()\n"
     "            if (!box.isNullOrEmpty() && box.endsWith(last)) {\n"
     "                runCatching { ic.deleteSurroundingText(last.length, 0) }\n"
     "            }\n",
     "            val box: String? = null\n            if (false) {\n            }\n"),
    ("R11 clearOwnDraft 不校验结尾就删", IME,
     "            if (!box.isNullOrEmpty() && box.endsWith(last)) {\n",
     "            if (!box.isNullOrEmpty()) {\n"),
    ("R12 replaceAll 的 viaBox 不清整框", IME,
     "            if (viaBox) {\n"
     "                // 不知道光标在哪：前后各删 total 个字符足以清完整框。\n"
     "                runCatching { ic.deleteSurroundingText(total, total) }\n"
     "            } else {\n",
     "            if (false) {\n"
     "                runCatching { ic.setSelection(0, total) }\n"
     "            } else {\n"),
    ("R13 replaceAll 备份没用树读到的文字", IME,
     "        lastFillBackedUp = total > 0 && !ours && copyDraft(backupText)\n",
     "        lastFillBackedUp = total > 0 && !ours && copyDraft(before + after)\n"),
    ("R14 readBackWritten 不交叉验证树", IME,
     "                val box = boxTextNow()\n"
     "                if (!box.isNullOrEmpty()) {\n"
     "                    statusView?.text = \"已写入 ${text.take(12)}（回读通道未同步，树里有字）\"\n"
     "                    return\n"
     "                }\n",
     "                val box: String? = null\n                if (false) {\n                }\n"),
    ("R15 readBackWritten 交叉验证后没 return", IME,
     "                    statusView?.text = \"已写入 ${text.take(12)}（回读通道未同步，树里有字）\"\n"
     "                    return\n",
     "                    statusView?.text = \"已写入 ${text.take(12)}（回读通道未同步，树里有字）\"\n"),
    ("R16 ownDraftStillThere 不兜底树读", IME,
     "        return !box.isNullOrEmpty() && box.endsWith(mine)\n",
     "        return false\n"),
    ("R17 boxTextNow 不读无障碍输入框", IME,
     "            com.autoreply.app.platform.NodeQuery.inputText(root, profile)\n",
     "            \"\"\n"),
]


def newline_of(path):
    data = open(path, "rb").read()
    return "\r\n" if b"\r\n" in data else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_typing_dedup.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("✗")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_typing_dedup_")
    try:
        for rel in REL:
            src = os.path.join(ROOT, rel)
            to = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(src, to)
        code, red = run(dst)
        print("原样：%s" % ("绿（判据可跑）" if code == 0 else "红 %d 项 —— 判据本身有问题" % len(red)))
        if code != 0:
            for r in red: print("   " + r)
            return 1
        misses = 0
        for name, rel, old, new in CASES:
            path = os.path.join(dst, rel)
            nl = newline_of(path)
            orig = open(path, encoding="utf-8").read()
            if old not in orig:
                print("%s → MISS（镜像里找不到要改的那段）" % name)
                misses += 1
                continue
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(orig.replace(old, new, 1))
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
        if rc3 != 0: misses += 1
        return 0 if misses == 0 else 1
    finally:
        shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
