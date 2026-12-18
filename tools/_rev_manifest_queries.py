#!/usr/bin/env python3
"""「Android 11+ 包可见性」判据的反向验证。

在临时镜像树里跑，不原地改真文件。每一条都改回"软件装了但看不见"的写法：

Q1  <queries> 漏掉 BOSS（真机踩到的原样）
Q2  <queries> 漏掉欢友（历史上另一个漏网平台）
Q3  去掉 MAIN + LAUNCHER 兜底（手填的非 profiles 包名打不开）
Q4  整个 <queries> 块删掉（所有平台都看不见）
Q5  <queries> 漏掉 Soul（2026-12-18 新接的平台）
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERIFY = "tools/verify_manifest_queries.py"
PROF = "app/src/main/assets/profiles.json"
MAN = "app/src/main/AndroidManifest.xml"

CASES = [
    ("Q1 <queries> 漏掉 BOSS（真机踩到的原样）",
     '        <!-- BOSS 直聘 -->\n        <package android:name="com.hpbr.bosszhipin" />\n',
     ""),
    ("Q2 <queries> 漏掉欢友",
     '        <!-- 欢友 -->\n        <package android:name="com.pangdaishu.huanyou" />\n',
     ""),
    ("Q3 去掉 MAIN + LAUNCHER 兜底（手填包名打不开）",
     '        <intent>\n'
     '            <action android:name="android.intent.action.MAIN" />\n'
     '            <category android:name="android.intent.category.LAUNCHER" />\n'
     '        </intent>\n',
     ""),
    ("Q4 整个 <queries> 块删掉（所有平台都看不见）",
     None,
     "remove_queries"),
    ("Q5 <queries> 漏掉 Soul（2026-12-18 新接平台）",
     '        <!-- Soul -->\n        <package android:name="cn.soulapp.android" />\n',
     ""),
]


def newline_of(p):
    with open(p, "rb") as f:
        return "\r\n" if b"\r\n" in f.read() else "\n"


def run_verify(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, VERIFY)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_manifest_queries_")
    try:
        for rel in (VERIFY, PROF, MAN):
            to = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(os.path.join(ROOT, rel), to)

        # 还原后必须通过
        rc, red = run_verify(dst)
        if rc != 0:
            print("[x] 未变异时判据就没通过：", red[:3])
            return 1

        bad = 0
        man = os.path.join(dst, MAN)
        nl = newline_of(man)
        orig = open(man, encoding="utf-8", newline="").read()
        for name, old, new in CASES:
            with open(man, "w", encoding="utf-8", newline="") as f:
                if new == "remove_queries":
                    f.write(re.sub(r"<queries>.*?</queries>\n?", "", orig, flags=re.S).replace("\r\n", nl))
                else:
                    if old.replace("\n", nl) not in orig:
                        print(f"{name} → MISS（镜像里找不到要改的那段）")
                        bad += 1
                        continue
                    f.write(orig.replace(old.replace("\n", nl), new.replace("\n", nl), 1))
            rc, red = run_verify(dst)
            if rc != 0 and red:
                print(f"{name} → ✓ 变红：{red[0][:80]}")
            else:
                print(f"{name} → ✗ 仍然绿（判据没咬住）")
                bad += 1
        with open(man, "w", encoding="utf-8", newline="") as f:
            f.write(orig)

        rc, red = run_verify(dst)
        if rc == 0:
            print("还原后：✓ 通过")
        else:
            print("还原后：✗ 失败", red[:3])
            bad += 1
        return 1 if bad else 0
    finally:
        shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
