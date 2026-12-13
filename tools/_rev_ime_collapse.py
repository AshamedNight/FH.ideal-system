#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「上下文 1 条 = 面板把消息区压扁」判据的反向验证。

在临时镜像树里跑，不原地改真文件。
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL = [
    ("tools/verify_ime_collapse.py", None),
    ("app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt", None),
    ("app/src/main/java/com/autoreply/app/platform/ReplyRunner.kt", None),
]
IME = "app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt"
RR = "app/src/main/java/com/autoreply/app/platform/ReplyRunner.kt"

CASES = [
    # ── 临时折叠改不动界面（面板高度只看用户偏好）──
    ("C1 面板高度不认临时折叠",
     IME,
     "        val expanded = cfg.imePanelExpanded && !tempCollapsed\n",
     "        val expanded = cfg.imePanelExpanded\n"),

    # 折叠态也去做一次重建 → 每次读都白重建一遍面板
    ("C2 折叠态也重建",
     IME,
     "        if (!AppConfig(this).imePanelExpanded) return false\n",
     "        if (false) return false\n"),

    # 没折叠过也重建 → 每次生成结束面板都闪一下
    ("C3 没折叠过也重建",
     IME,
     "    fun restoreAfterRead() {\n        if (!tempCollapsed) return\n",
     "    fun restoreAfterRead() {\n"),

    # 无条件 post → 主线程上排在 sleep 后面，等于白收
    ("C4 重建塞进 post",
     IME,
     "        if (android.os.Looper.myLooper() == android.os.Looper.getMainLooper()) {\n"
     "            apply()\n"
     "        } else {\n"
     "            mainHandler.post { apply() }\n"
     "        }\n",
     "        mainHandler.post { apply() }\n"),

    # 用户点展开时不清标记 → 他刚展开又被收回去
    ("C5 用户展开不作废临时折叠",
     IME,
     "        tempCollapsed = false\n"
     "        cfg.imePanelExpanded = !cfg.imePanelExpanded\n",
     "        cfg.imePanelExpanded = !cfg.imePanelExpanded\n"),

    # 无条件收 → 每次生成都折叠一次面板
    ("C6 无条件折叠",
     RR,
     "        if (messages.size <= 1) {\n",
     "        if (true) {\n"),

    # 收起来不等布局 → 读到的还是旧那一条
    ("C7 收起来不等布局",
     RR,
     "                SystemClock.sleep(READ_AFTER_COLLAPSE_MS)\n",
     ""),

    # 重读不比较条数 → 救没救回来日志看不出来
    ("C8 重读不比较条数",
     RR,
     "                if (again.size > messages.size) {\n",
     "                if (again.size >= 0) {\n"),

    # 等待时长改到 100ms → 树还没重排
    ("C9 等待太短",
     RR,
     "        private const val READ_AFTER_COLLAPSE_MS = 450L\n",
     "        private const val READ_AFTER_COLLAPSE_MS = 100L\n"),

    # 还原挪到回调之后 → onDone 里刷新到要被换掉的旧 View
    ("C10 先回调再还原",
     RR,
     "        com.autoreply.app.ime.AutoReplyImeService.instance?.restoreAfterRead()\n"
     "        onDone?.invoke(Result(trace, draft, note, filled, copied, needsIme, pending, filledText))\n",
     "        onDone?.invoke(Result(trace, draft, note, filled, copied, needsIme, pending, filledText))\n"
     "        com.autoreply.app.ime.AutoReplyImeService.instance?.restoreAfterRead()\n"),
]


def newline_of(path):
    with open(path, "rb") as f:
        raw = f.read()
    return "\r\n" if b"\r\n" in raw else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_ime_collapse.py")],
                       capture_output=True, text=True, encoding="utf-8")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_ime_collapse_")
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
