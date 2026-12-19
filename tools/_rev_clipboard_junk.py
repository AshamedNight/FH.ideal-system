#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「剪贴板去垃圾」判据的反向验证（临时镜像树，不动真文件）。

  R1  PACKAGE_LIKE 规则在 sanitize 里被去掉（包名进上下文）
  R2  ASCII_TOKEN 长度门槛被去掉（≥6 纯 ASCII 不再挡）
  R3  不再拦平台名/包名本身
  R4  觅友加了 message 选择器（误读广告卡）
  R5  觅友备注退回旧版（没写 2026-12-19 结论）
"""

import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLIP = "app/src/main/java/com/autoreply/app/platform/ClipboardPeerText.kt"
PROFILES = "app/src/main/assets/profiles.json"
REL = [CLIP, PROFILES, "tools/verify_clipboard_junk.py"]

CASES = [
    ("R1  去掉 PACKAGE_LIKE 拦截", CLIP,
     "        if (PACKAGE_LIKE.matches(text)) return null\n",
     ""),

    ("R2  去掉 ASCII_TOKEN 门槛", CLIP,
     "        if (ASCII_TOKEN.matches(text) && text.length >= 6) return null\n",
     ""),

    ("R3  不再拦平台名/包名", CLIP,
     "        if (isPlatformIdentity(text)) return null\n",
     ""),

    ("R4  觅友误配 message 选择器", PROFILES,
     '"label": "觅友",\n    "readFallback": true,\n    "message": [],',
     '"label": "觅友",\n    "readFallback": true,\n    "message": [{"by": "viewId", "value": "tvContent"}],'),

    ("R5  觅友备注退回旧版", PROFILES,
     "dumps/觅友聊天页.txt",
     "旧版备注"),
]


def newline_of(path):
    data = open(path, "rb").read()
    return "\r\n" if b"\r\n" in data else "\n"


def run(dst):
    p = subprocess.run(
        [sys.executable, os.path.join(dst, "tools", "verify_clipboard_junk.py")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("✗")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_clip_junk_")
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
