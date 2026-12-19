#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每日 50 招呼硬上限 + BOSS/58 自动互切 判据的反向验证（临时镜像树）。

每一处都改回「会出事」的写法，确认 verify_greet_quota.py 变红：
  R1  每日上限改成 60（多打 10 个）
  R2  刷新时间改成 0 点
  R3  isQuotaPkg 漏掉 58
  R4  窗口不按 9 点算（按 0 点切天）
  R5  exhausted 用 > 50（第 50 个不拦，允许第 51 个）
  R6  计数不落盘（重启清零）
  R7  BOSS 点完立即沟通不记每日账
  R8  58 看到投递成功页不记每日账
  R9  batchStep 满额时只 return 不写原因/不停（静默卡住）
  R10 startBatch 满 50 还继续开连点
  R11 BOSS 搜索不看每日 50（只看 demoLimit）
  R12 58 搜索不看每日 50
  R13 自动互切函数直接禁用
  R14 自动互切映射写反（BOSS 切 BOSS）
  R15 两个包名只检查 BOSS（填一个也自动切）
  R16 demoPreflight 不排除满额平台
  R17 自动互切里混进发送配置
  R18 切换到已满 50 的另一个平台
  R19 满额提示文案丢掉「今天 9:00 / 明天 9:00」
"""

import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUOTA = "app/src/main/java/com/autoreply/app/core/guard/GreetQuota.kt"
CAP = "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"
REL = [QUOTA, CAP, "tools/verify_greet_quota.py"]

CASES = [
    ("R1  每日上限改成 60", QUOTA,
     "const val DAILY_LIMIT = 50", "const val DAILY_LIMIT = 60"),
    ("R2  刷新时间改成 0 点", QUOTA,
     "const val RESET_HOUR = 9", "const val RESET_HOUR = 0"),
    ("R3  isQuotaPkg 漏掉 58", QUOTA,
     "fun isQuotaPkg(pkg: String?): Boolean = pkg == BOSS_PKG || pkg == WUBA_PKG",
     "fun isQuotaPkg(pkg: String?): Boolean = pkg == BOSS_PKG"),
    ("R4  窗口不按 9 点算", QUOTA,
     "return f.format(Date(nowMs - RESET_HOUR * HOUR_MS))",
     "return f.format(Date(nowMs))"),
    ("R5  exhausted 用 > 50", QUOTA,
     "isQuotaPkg(pkg) && used(ctx, pkg, nowMs) >= DAILY_LIMIT",
     "isQuotaPkg(pkg) && used(ctx, pkg, nowMs) > DAILY_LIMIT"),
    ("R6  计数不落盘", QUOTA,
     "        val e = sp.edit().putInt(key, next)\n",
     "        val e = sp.edit()\n"),
    ("R7  BOSS 立即沟通不记每日账", CAP,
     "                bossSearchGreeted++\n"
     "                bossSearchMarkDone()\n"
     "                // 每日 50 硬上限账本：点出去成功才记（跳过/按钮认不出不记），跨重启/跨场次累计。\n"
     "                GreetQuota.record(this, profile.pkg)",
     "                bossSearchGreeted++\n"
     "                bossSearchMarkDone()"),
    ("R8  58 投递成功页不记每日账", CAP,
     "                wubaApplied++\n"
     "                // 每日 50 硬上限账本：看到「投递成功」页才算，跳过/超时没确认的不记。\n"
     "                GreetQuota.record(this, profile.pkg)",
     "                wubaApplied++"),
    ("R9  batchStep 满额不写原因不停", CAP,
     '            stopWork("$msg —— 今天禁止再运行全自动/半自动")\n            return',
     "            return"),
    ("R10 startBatch 满 50 还继续开连点", CAP,
     '            if (!switchToQuotaPeer(herePkg, msg)) {\n'
     '                logAuto("连点没有开始：$msg —— 今天禁止再运行全自动/半自动")\n'
     "                return\n"
     "            }",
     '            if (!switchToQuotaPeer(herePkg, msg)) {\n'
     '                logAuto("连点没有开始：$msg —— 今天禁止再运行全自动/半自动")\n'
     "            }"),
    ("R11 BOSS 搜索不看每日 50", CAP,
     "        val quotaHit = GreetQuota.exhausted(this, profile.pkg)\n"
     "        if (bossSearchGreeted >= demoLimit || quotaHit) {",
     "        val quotaHit = false\n"
     "        if (bossSearchGreeted >= demoLimit || quotaHit) {"),
    ("R12 58 搜索不看每日 50", CAP,
     "        // 每日 50 硬上限（58 同城，和 BOSS 一样）：今天投满 50 个就不再点下一个岗位；\n"
     "        // 先看能不能自动切到另一个已填包名的平台（BOSS），切不了就停。\n"
     "        val quotaHit = GreetQuota.exhausted(this, profile.pkg)\n",
     "        // 每日 50 硬上限（58 同城，和 BOSS 一样）：今天投满 50 个就不再点下一个岗位；\n"
     "        // 先看能不能自动切到另一个已填包名的平台（BOSS），切不了就停。\n"
     "        val quotaHit = false\n"),
    ("R13 自动互切函数直接禁用", CAP,
     "        if (!bothQuotaPkgsConfigured(cfg)) return false",
     "        if (true) return false"),
    ("R14 自动互切映射写反", CAP,
     "            GreetQuota.BOSS_PKG -> GreetQuota.WUBA_PKG",
     "            GreetQuota.BOSS_PKG -> GreetQuota.BOSS_PKG"),
    ("R15 两个包名只检查 BOSS", CAP,
     "        return pkgs.contains(GreetQuota.BOSS_PKG) && pkgs.contains(GreetQuota.WUBA_PKG)",
     "        return pkgs.contains(GreetQuota.BOSS_PKG)"),
    ("R16 demoPreflight 不排除满额平台", CAP,
     "                !GreetQuota.exhausted(this, it.pkg)",
     "                true"),
    ("R17 自动互切里混进发送配置", CAP,
     "        val err = bringTargetToFront(peer)",
     "        if (pf.send.isEmpty()) return false\n        val err = bringTargetToFront(peer)"),
    ("R18 切换到已满 50 的另一个平台", CAP,
     "        if (GreetQuota.exhausted(this, peer)) {\n"
     '            logAuto("${GreetQuota.labelOf(peer)} 今天也打满了 ${GreetQuota.DAILY_LIMIT} 个，不再切换")\n'
     "            return false\n"
     "        }",
     "        if (false) {\n"
     "            return false\n"
     "        }"),
    ("R19 刷新提示丢掉 9:00", QUOTA,
     'return if (sameDay) "今天 9:00" else "明天 9:00"',
     'return if (sameDay) "今天 0:00" else "明天 0:00"'),
]


def newline_of(path):
    data = open(path, "rb").read()
    return "\r\n" if b"\r\n" in data else "\n"


def run(dst):
    p = subprocess.run(
        [sys.executable, os.path.join(dst, "tools", "verify_greet_quota.py")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("✗")]
    return p.returncode, red, out


def main():
    dst = tempfile.mkdtemp(prefix="rev_greet_quota_")
    try:
        for rel in REL:
            src = os.path.join(ROOT, rel)
            to = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(src, to)

        code, red, out = run(dst)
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
            code, red, _ = run(dst)
            hit = code != 0 and red
            print("%s → %s%s" % (
                name, "✓ 变红" if hit else "✗ 仍然绿（判据没咬住）",
                ("：" + red[0]) if red else "",
            ))
            if not hit:
                misses += 1
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(orig)

        code, red, _ = run(dst)
        print("\n全部还原后复跑：%s" % ("通过" if code == 0 else "仍有 %d 项红" % len(red)))
        return 1 if (code != 0 or misses) else 0
    finally:
        shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
