#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""版本号单一真相判据的反向验证（临时镜像树，不动真文件）。

每一处都改回「平时本地看着没事、CI 出包才露馅」的写法：
R1 CI Build 步骤恢复 APP_VERSION_CODE: ${{ github.run_number }} —— CI 又比线上小
R2 Generate update.json 的 CODE 改回 ${{ github.run_number }} —— 元数据与 version.json 分裂
R3 Resolve version 不读 version.json（写死 0.1.0-dev.1）—— 版本号又回到两处真相
R4 Resolve version 不把 APP_VERSION_CODE 写进 GITHUB_ENV —— gradle / update.json 读不到
R5 Build 步骤用 workflow 表达式覆盖 APP_VERSION —— 注入值被覆盖，GITHUB_ENV 白写
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL = [
    "version.json",
    "relay/apk/update.json",
    "tools/app_version.py",
    "tools/apk_signature.py",
    "tools/local-dev.sh",
    "tools/verify_app_version.py",
    ".github/workflows/build.yml",
]
WF = ".github/workflows/build.yml"
APK = "relay/apk/app-219.apk"

CASES = [
    ("R1 CI Build 恢复 run_number 当 versionCode",
     WF,
     "      - name: Build release APK\n",
     "      - name: Build release APK\n"
     "        env:\n"
     "          APP_VERSION_CODE: ${{ github.run_number }}\n"),

    ("R2 update.json 的 CODE 改回 run_number",
     WF,
     '          CODE="${APP_VERSION_CODE:?APP_VERSION_CODE 未注入：Resolve version 步骤没跑？}"',
     '          CODE="${{ github.run_number }}"'),

    ("R3 Resolve 不读 version.json",
     WF,
     '          eval "$(python3 tools/app_version.py --env)"',
     '          APP_VERSION=0.1.0-dev.1; APP_VERSION_CODE=1'),

    ("R4 不把 versionCode 写进 GITHUB_ENV",
     WF,
     '          echo "APP_VERSION_CODE=$APP_VERSION_CODE" >> "$GITHUB_ENV"',
     '          echo "APP_VERSION_CODE=$APP_VERSION_CODE"'),

    ("R5 workflow 表达式覆盖 APP_VERSION",
     WF,
     "      - name: Build release APK\n",
     "      - name: Build release APK\n"
     "        env:\n"
     "          APP_VERSION: ${{ github.ref_name }}\n"),
]


def newline_of(path):
    data = open(path, "rb").read()
    return "\r\n" if b"\r\n" in data else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_app_version.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_app_version_")
    try:
        for rel in REL:
            src = os.path.join(ROOT, rel)
            to = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(src, to)
        if os.path.exists(os.path.join(ROOT, APK)):
            to = os.path.join(dst, APK)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(os.path.join(ROOT, APK), to)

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
