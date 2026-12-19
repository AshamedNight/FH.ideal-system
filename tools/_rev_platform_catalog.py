#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""内置平台自动检测判据的反向验证（临时镜像树）。

  R1  isReal 不排除沙盒假平台
  R2  builtIn 写死平台清单、不走 Profiles.supported()
  R3  labelOf 不看 profiles.json 的 label
  R4  canLaunch 改用 getPackageInfo（停用的也算装了）
  R5  mergeSelection 不去重
  R6  设置页不自动检测已装平台（不渲染勾选框）
  R7  设置页保存忽略勾选框（取消勾选无效）
  R8  设置页手填框混入已装平台（取消勾选又被写回）
  R9  首页装了多个也不弹窗（直接自动选第一个）
  R10 首页「运行一个」不用单选列表
  R11 首页「运行多个」不按勾选过滤（全选）
  R12 首页不自动检测已装平台
  R13 首页弹窗选完不写回目标配置
  R14 isTarget 退回 || configured（只运行一个失效）
  R15 设置页保存不取勾选框选中项
  R16 profiles.json 抖音缺 label
"""
import os, shutil, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAT = "app/src/main/java/com/autoreply/app/platform/PlatformCatalog.kt"
SET = "app/src/main/java/com/autoreply/app/ui/SettingsActivity.kt"
MAIN = "app/src/main/java/com/autoreply/app/ui/MainActivity.kt"
CAP = "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"
PROF = "app/src/main/assets/profiles.json"
REL = [CAT, SET, MAIN, CAP, PROF, "app/src/main/AndroidManifest.xml", "tools/verify_platform_catalog.py"]

CASES = [
    ("R1  isReal 不排除沙盒假平台", CAT,
     "        pkg.isNotEmpty() && !pkg.startsWith(MOCK_PREFIX) && Profiles.forPackage(pkg) != null",
     "        pkg.isNotEmpty() && Profiles.forPackage(pkg) != null"),
    ("R2  builtIn 写死清单不走 Profiles.supported()", CAT,
     "        return Profiles.supported()\n            .filter { isReal(it) }\n            .map { it to labelOf(context, it) }",
     '        return listOf("cn.soulapp.android" to "Soul")'),
    ("R3  labelOf 不看 profiles 的 label", CAT,
     "        val fromProfile = Profiles.forPackage(pkg)?.label?.trim().orEmpty()",
     '        val fromProfile = ""'),
    ("R4  canLaunch 改用 getPackageInfo", CAT,
     "            context.packageManager.getLaunchIntentForPackage(pkg) != null",
     "            context.packageManager.getPackageInfo(pkg, 0) != null"),
    ("R5  mergeSelection 不去重", CAT,
     "        (checked + manual)\n            .map { it.trim() }\n            .filter { it.isNotEmpty() }\n            .distinct()",
     "        (checked + manual)\n            .map { it.trim() }\n            .filter { it.isNotEmpty() }"),
    ("R6  设置页不自动检测已装平台", SET,
     "        val installedPlatforms = PlatformCatalog.installed(this)",
     "        val installedPlatforms = emptyList<PlatformCatalog.Entry>()"),
    ("R7  设置页保存忽略勾选框", SET,
     "        config.targetPackages = PlatformCatalog.mergeSelection(checkedPlatforms, manualPackages)",
     "        config.targetPackages = manualPackages"),
    ("R8  设置页手填框混入已装平台", SET,
     "        val manualTargets = config.targetPackages.filter { it !in installedPkgSet }",
     "        val manualTargets = config.targetPackages"),
    ("R9  首页装了多个也不弹窗", MAIN,
     "        if (installed.size == 1) {",
     "        if (installed.size >= 1) {"),
    ("R10 首页「运行一个」不用单选列表", MAIN,
     "                    .setSingleChoiceItems(labels, 0) { d, which ->",
     "                    .setItems(labels) { d, which ->"),
    ("R11 首页「运行多个」不按勾选过滤", MAIN,
     "                        val picked = installed.filterIndexed { i, _ -> checked[i] }.map { it.pkg }",
     "                        val picked = installed.map { it.pkg }"),
    ("R12 首页不自动检测已装平台", MAIN,
     "        val installed = PlatformCatalog.installed(this)",
     "        val installed = emptyList<PlatformCatalog.Entry>()"),
    ("R13 首页弹窗选完不写回配置", MAIN,
     "            config.targetPackages = picked",
     "            Unit"),
    ("R14 isTarget 退回 || configured", CAP,
     "        return list.contains(pkg)",
     "        return list.contains(pkg) || Profiles.forPackage(pkg) != null"),
    ("R15 设置页保存不取勾选框选中项", SET,
     "        val checkedPlatforms = platformChecks.filterValues { it.isChecked }.keys.toList()",
     "        val checkedPlatforms = emptyList<String>()"),
    ("R16 profiles.json 抖音缺 label", PROF,
     '  "com.ss.android.ugc.aweme": {\n    "label": "抖音",',
     '  "com.ss.android.ugc.aweme": {'),
]


def newline_of(path):
    data = open(path, "rb").read()
    return "\r\n" if b"\r\n" in data else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_platform_catalog.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("✗")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_platform_catalog_")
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
