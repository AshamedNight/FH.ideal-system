#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""`verify_fetch_apk.py` 的反向验证（2026-12-14）。

每一处都改回「看起来能跑、其实一遇限流就死」的写法，判据必须变红。

R1 catch 里不再调降级 —— 回到「403 就教用户去建 token」
R2 降级挪到 process.exit 之后 —— 写了但永远执行不到
R3 降级对象少了 assets —— 后面筛 .apk 拿到 undefined，报「这个 Release 里没有 .apk」
R4 资产名写死 —— CI 换资产名就永远 404
R5 删掉「同哈希跳过」—— 每次重跑都白拉 1.1MB
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = "tools/fetch-apk.js"

CASES = [
    ("R1 catch 里不再降级",
     "    rel = latestByDownload(repo);\n    if (rel) {",
     "    rel = null;\n    if (rel) {"),

    ("R2 降级被挪到 process.exit 之后",
     "    rel = latestByDownload(repo);\n    if (rel) {",
     "    process.exit(1);\n    rel = latestByDownload(repo);\n    if (rel) {"),

    ("R3 降级对象少了 assets",
     "    assets: [\n      { name: asset,",
     "    items: [\n      { name: asset,"),

    ("R4 资产名写死",
     "  const asset = String(meta.asset || 'app-release.apk').trim() || 'app-release.apk';",
     "  const asset = 'app-release.apk';"),

    ("R5 删掉同哈希跳过",
     "  if (fs.existsSync(outFile) && wantHash && sha256(outFile) === wantHash) {",
     "  if (false) {"),
]


def newline_of(p):
    with open(p, "rb") as f:
        return "\r\n" if b"\r\n" in f.read() else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_fetch_apk.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_fetch_apk_")
    try:
        os.makedirs(os.path.join(dst, "tools"))
        for name in ("verify_fetch_apk.py", "fetch-apk.js"):
            shutil.copyfile(os.path.join(ROOT, "tools", name), os.path.join(dst, "tools", name))

        code, red = run(dst)
        print("原样：%s" % ("绿（判据可跑）" if code == 0 else "红 %d 项 —— 判据本身有问题" % len(red)))
        if code != 0:
            for r in red:
                print("   " + r)
            return 1

        misses = 0
        path = os.path.join(dst, TARGET)
        nl = newline_of(path)
        for name, old, new in CASES:
            with open(path, encoding="utf-8") as f:
                s = f.read()
            if old not in s:
                print("%s → MISS（找不到要改的那段）" % name)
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
