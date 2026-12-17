#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""演示预检指路判据的反向验证（临时镜像树，不动真文件）。

每一处都改回「真机上用户还是不知道缺哪一步」的写法：
R1  预检恢复只给通用「没有一个平台能自动读会话」（58 又被误导成缺 message 选择器）
R2  发送键定位不了只给通用句，不查 demoBlockReason（BOSS 又只看到「没配 send」）
R3  demoBlockReason 不认 com.wuba（58 缺步诊断直接失效）
R4  整套开关没开时不指到「插件页 → X（整套开关）」（只说没开，用户找不到）
R5  关键词为空时不指向「BOSS / 58 搜索关键词」（只说配置不完整）
R6  插件页「全开」toast 不再提示要保持原样、单独点开
R7  另一个平台被挡的原因不列出来（修完 BOSS 才看到 58）
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL = [
    "app/src/main/java/com/autoreply/app/capture/CaptureService.kt",
    "app/src/main/java/com/autoreply/app/ui/PluginsActivity.kt",
    "app/src/main/java/com/autoreply/app/core/Features.kt",
    "tools/verify_demo_preflight.py",
]
CAP = "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"
PLUG = "app/src/main/java/com/autoreply/app/ui/PluginsActivity.kt"

CASES = [
    ("R1 预检恢复只给通用「没有一个平台能自动读会话」",
     CAP,
     '        if (usable.isEmpty()) {\n'
     '            if (blockedReasons.isNotEmpty()) {\n'
     '                blockedReasons.forEach { problems.add(it) }\n'
     '            } else {\n'
     '                problems.add("没有一个平台能自动读会话（缺 message 选择器，或只支持剪贴板交付）")\n'
     '            }\n'
     '        } else {',
     '        if (usable.isEmpty()) {\n'
     '            problems.add("没有一个平台能自动读会话（缺 message 选择器，或只支持剪贴板交付）")\n'
     '        } else {'),

    ("R2 发送键定位不了只给通用句，不查 demoBlockReason",
     CAP,
     '                val sendReasons = cannotSend.mapNotNull { demoBlockReason(cfg, it) }.distinct()\n'
     '                if (sendReasons.isNotEmpty() || blockedReasons.isNotEmpty()) {',
     '                val sendReasons: List<String> = emptyList()\n'
     '                if (false) {'),

    ("R3 demoBlockReason 不认 com.wuba",
     CAP,
     '            "com.wuba" -> Feature.WUBA_SEARCH',
     '            "com.wuba" -> Feature.DRILL'),

    ("R4 整套开关没开时不指到插件页整套开关",
     CAP,
     '去 插件页 → $name 点一下整套开关（「全开」预设故意不打开它：它会替你对外出手）',
     '「$name」还没开'),

    ("R5 关键词为空时不指向搜索关键词设置",
     CAP,
     '$name：「${feat.title}」开着，但 设置 →「BOSS / 58 搜索关键词」是空的 —— 先填至少一个关键词',
     '$name 配置不完整'),

    ("R6 全开 toast 不再提示保持原样、单独点开",
     PLUG,
     '                val extra = if (p == Features.Preset.ALL) {',
     '                val extra = if (false) {'),

    ("R7 另一个被挡平台的原因不列出来",
     CAP,
     '                    blockedReasons.filter { it !in sendReasons }.forEach { problems.add(it) }\n',
     ''),
]


def newline_of(path):
    data = open(path, "rb").read()
    return "\r\n" if b"\r\n" in data else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_demo_preflight.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_demo_preflight_")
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
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(orig.replace(old, new, 1))
            code, red = run(dst)
            hit = code != 0 and red
            print("%s → %s%s" % (name, "✓ 变红" if hit else "✗ 仍然绿（判据没咬住）",
                                 ("：" + red[0]) if red else ""))
            if not hit:
                misses += 1
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(orig)

        code, red = run(dst)
        print("\n全部还原后复跑：%s" % ("通过" if code == 0 else "仍有 %d 项红" % len(red)))
        return 1 if (code != 0 or misses) else 0
    finally:
        shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
