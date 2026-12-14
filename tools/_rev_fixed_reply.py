#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「固定回复库」判据的反向验证。

在**临时镜像树**里跑，不原地改真文件。每一处都改回"看起来能跑、其实静默退回模型"的写法。

F1 少了作用域：任何平台都走这批固定话术（用户以为只改了 BOSS）
F2 少了库非空条件：库一清空就再也不回话
F3 游标串台：发一条固定话术，开场白游标也跟着前进一格
F4 开关默认开：老用户升级后静默换了回复引擎
F5 保存不回写：填完保存、重启就没了
F6 来源标错：日志里分不清这句是库还是模型写的
F7 pkg 没传进引擎：BOSS 里开着也不生效（作用域永远判定"不在"）
F8 作用域包名写错：功能整体失效，或落到别的应用上
F9 包名读不到时放行：不确定停在哪也照做
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = "app/src/main/java/com/autoreply/app/core/AppConfig.kt"
ENG = "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt"
SET = "app/src/main/java/com/autoreply/app/ui/SettingsActivity.kt"
FEAT = "app/src/main/java/com/autoreply/app/core/Features.kt"
FLOW = "app/src/main/java/com/autoreply/app/core/guard/ReplyFlow.kt"
REL = [
    ("tools/verify_fixed_reply.py", None),
    (CFG, None),
    (ENG, None),
    (SET, None),
    (FEAT, None),
    (FLOW, None),
    # 判据要读这两个文件（"真实包名有没有传下来"），缺一个就是 FileNotFoundError，
    # 那种"红"看起来像判据咬住了，其实是镜像不全。
    ("app/src/main/java/com/autoreply/app/platform/ReplyRunner.kt", None),
    ("app/src/main/java/com/autoreply/app/ui/MainActivity.kt", None),
]

CASES = [
    ("F1 少了作用域（任何平台都走固定话术）",
     ENG,
     "        if (config.featureOn(Feature.FIXED_REPLY, pkg)) {\n",
     "        if (config.feature(Feature.FIXED_REPLY)) {\n"),

    ("F2 少了库非空条件（库清空就再也不回话）",
     ENG,
     "            if (fixed.isNotEmpty()) {\n",
     "            if (true) {\n"),

    ("F3 游标串台（固定库推进开场白游标）",
     ENG,
     "        pickRotatingLine(lines, config.fixedReplyCursor, peer, echo) {\n"
     "            config.fixedReplyCursor = it\n",
     "        pickRotatingLine(lines, config.greetingCursor, peer, echo) {\n"
     "            config.greetingCursor = it\n"),

    ("F4 开关默认打开（老用户静默换引擎）",
     FEAT,
     '        "回复交给模型写。库里的句子还在，只是不用。",\n        onByDefault = false,\n',
     '        "回复交给模型写。库里的句子还在，只是不用。",\n        onByDefault = true,\n'),

    ("F5 保存不回写（填完保存、重启就没了）",
     SET,
     '        config.fixedReplyLines = inputs["fixedReplyLines"]?.text?.toString().orEmpty()\n'
     "            .split('\\n').map { it.trim() }.filter { it.isNotEmpty() }\n",
     ""),

    ("F6 来源标成「模型」（日志分不清用哪条）",
     ENG,
     '                    return Result.Draft(it, 1, 0, 0, 0, single = true, source = "固定回复库")\n',
     '                    return Result.Draft(it, 1, 0, 0, 0, single = true, source = "模型")\n'),

    ("F7 pkg 没传进引擎（BOSS 里开着也不生效）",
     FLOW,
     "            relationStage = relationStage,\n            pkg = pkg,\n",
     "            relationStage = relationStage,\n"),

    ("F8 作用域包名写错（功能失效或落到别的应用）",
     FEAT,
     '    val BOSS_PKGS = setOf("com.hpbr.bosszhipin")\n',
     '    val BOSS_PKGS = setOf("com.hpbr.boss")\n'),

    ("F9 包名读不到时放行（不确定也照做）",
     FEAT,
     "        if (pkg.isNullOrBlank()) return false\n",
     "        if (pkg.isNullOrBlank()) return true\n"),
]


def newline_of(p):
    with open(p, "rb") as f:
        return "\r\n" if b"\r\n" in f.read() else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_fixed_reply.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_fixed_reply_")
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
    sys.exit(main())
