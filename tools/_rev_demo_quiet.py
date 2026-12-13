#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「静默计时被告警自己清零」判据的反向验证。

在**临时镜像树**里跑，不原地改真文件。每一处都改回真机上那个写法
（编译得过、行为退回「每 30 秒喊一句、45 秒的兜底永不触发」）。
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL = [
    ("tools/verify_demo_quiet.py", None),
    ("app/src/main/java/com/autoreply/app/capture/CaptureService.kt", None),
]
CS = "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"

CASES = [
    # ── 回到真机那个写法：静默计时用「多久没写日志」 ──
    ("Q1 idle 退回 now - lastLogAt",
     CS,
     '                val idle = if (demoQuietSince == 0L) 0L else now - demoQuietSince\n',
     '                val idle = now - lastLogAt\n'),

    # 有事在等时不归零 → 冷却结束后带着旧静默直接触发兜底
    ("Q2 waiting 不归零静默起点",
     CS,
     '                if (waiting) {\n'
     '                    demoQuietSince = 0L\n'
     '                } else if (demoQuietSince == 0L) {\n',
     '                if (waiting) {\n'
     '                } else if (demoQuietSince == 0L) {\n'),

    # 告警又写死「没有在等发送确认」→ 真机截图会把人带偏
    ("Q3 告警写死「没有在等发送确认」",
     CS,
     '"演示：${idle / 1000} 秒没有任何动作（心跳自己 ${beatGap / 1000} 秒才跳一次，" +',
     '"演示：${idle / 1000} 秒没有任何动作（这次没有在等发送确认，" +'),

    # 兜底不排除「等手动粘贴」→ 等粘贴期间被拉去 batchStep，这一页丢下
    ("Q4 兜底不排除等粘贴",
     CS,
     '                if (demoPasteUntil == 0L && demoCoolStart == 0L && demoCoolTask == null &&\n'
     '                    !planned && !generating && !stepFresh && idle > DEMO_STALL_RECOVER_MS\n',
     '                if (demoCoolStart == 0L && demoCoolTask == null &&\n'
     '                    !planned && !generating && !stepFresh && idle > DEMO_STALL_RECOVER_MS\n'),

    # 不销 autoRunning → 卡在「上一步没回来」时接上也白接
    ("Q5 兜底不销 autoRunning",
     CS,
     '                    if (stuckAuto) autoRunning = false\n',
     '                    if (stuckAuto && false) autoRunning = false\n'),

    # 不销 demoPendingSend → 待确认卡死时主循环永远不接手
    ("Q6 兜底不销 demoPendingSend",
     CS,
     '                    if (wasPending) demoPendingSend = false\n',
     '                    if (wasPending && false) demoPendingSend = false\n'),

    # 按场不清零 → 新一场第一条就是假告警 + 假接上
    ("Q7 按场不清静默起点",
     CS,
     '        demoQuietSince = 0L\n'
     '        demoStallRecoveries = 0\n',
     '        demoQuietSince = 0L\n'),

    # 落盘那行丢了 quiet → 「日志在滚、业务没动」看不出来
    ("Q8 落盘只写 idle",
     CS,
     '"[$hhmm] 心跳 idle=${idleMs / 1000}s quiet=${quietMs / 1000}s planned=$planned batch=$batchActive " +',
     '"[$hhmm] 心跳 idle=${idleMs / 1000}s planned=$planned batch=$batchActive " +'),

    # 「在等上一步」又静默 → 面板上和「没人排下一步」分不开
    ("Q9 runAuto 挡住时不留痕",
     CS,
     '                noteStepWait("等上一步的生成回来", SystemClock.elapsedRealtime() - autoStartedAt)\n',
     ''),

    # 配置读不到时裸 return → 演示停在「生成」，一个字都不说
    ("Q10 配置读不到不留痕",
     CS,
     '                logAuto("演示停在「生成」这一步：配置读不到（App 可能刚被系统重建，重开一次「开始演示」）")\n',
     ''),
]


def newline_of(path):
    with open(path, "rb") as f:
        raw = f.read()
    return "\r\n" if b"\r\n" in raw else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_demo_quiet.py")],
                       capture_output=True, text=True, encoding="utf-8")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_demo_quiet_")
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
