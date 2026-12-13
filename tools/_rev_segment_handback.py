#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「交出去之后没人接手」判据的反向验证。

在**临时镜像树**里跑，不原地改真文件。每一处都改回真机上那个写法
（编译得过、行为退回「队列一清、整场就停」）。
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL = [
    ("tools/verify_segment_handback.py", None),
    ("app/src/main/java/com/autoreply/app/capture/CaptureService.kt", None),
]
CS = "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"

CASES = [
    # ── 回到真机那个写法：队列空了就原地撒手 ──
    ("Q1 队列空了只置 null",
     CS,
     '                    nextSegmentTask = null\n'
     '                    demoHandBack("分条的队列在别处被清掉了（多半是对方插话 / 换了会话）")\n',
     '                    nextSegmentTask = null\n'),

    # 兜底超时也撒手 → 5 分钟后整场停
    ("Q2 超时也撒手",
     CS,
     '                    demoHandBack("分条兜底等够 ${NEXT_SEGMENT_MAX_WAIT_MS / 60_000} 分钟也没等到输入框空")\n',
     ''),

    # 填不进去也撒手 → 最后一段永远不出现
    ("Q3 填不进去也撒手",
     CS,
     '                demoHandBack("框已经空了，可下一段填不进去")\n',
     ''),

    # 「对方插话」清完就走 → 打招呼三条只发一条、对方回一句就卡住
    ("Q4 对方插话后不交回主循环",
     CS,
     '            demoHandBack("对方插进了新话，没发完的分段作废")\n',
     ''),

    # demoHandBack 不看「已经排上了」→ 两个出口叠成两个 batchStep
    ("Q5 不挡重复排",
     CS,
     '        if (demoHandBackTask != null) {\n',
     '        if (false) {\n'),

    # 不看正在算的那一代 → 把别人正在跑的 runAuto 抢掉（对话框里两句话）
    ("Q6 不排除生成中",
     CS,
     '        if (demoPendingSend || autoRunning) return\n',
     '        if (demoPendingSend) return\n'),

    # 不看「分条轮询还活着」→ 二次 batchStep 把还没发的分段丢掉
    ("Q7 不排除分条轮询",
     CS,
     '        if (demoSendTask != null || demoRestTask != null || nextSegmentTask != null) return\n',
     '        if (demoSendTask != null || demoRestTask != null) return\n'),

    # 心跳不把分条轮询算成「排着」→ 5 分钟的合法等待被兜底抢走
    ("Q8 planned 不含分条轮询",
     CS,
     '                val planned = demoRestTask != null || demoSendTask != null ||\n'
     '                    nextSegmentTask != null\n',
     '                val planned = demoRestTask != null || demoSendTask != null\n'),

    # 第一拍又退回 8 秒 → 三条开场白 30 秒
    ("Q9 第一拍退回轮询间隔",
     CS,
     '            scheduleNextSegment(DEMO_SEGMENT_AFTER_SEND_MS)\n',
     '            scheduleNextSegment()\n'),

    # 算出 first 却不用它排程 → 改了等于没改
    ("Q10 第一拍没用上",
     CS,
     '        mainHandler.postDelayed(task, first)\n',
     '        mainHandler.postDelayed(task, gap)\n'),

    # 按场不撤那一拍 → 上一场拖着的那一下插进新一场
    ("Q11 按场不撤那一拍",
     CS,
     '        demoHandBackTask?.let { mainHandler.removeCallbacks(it) }\n'
     '        demoHandBackTask = null\n',
     '        demoHandBackTask = null\n'),
]


def newline_of(path):
    with open(path, "rb") as f:
        raw = f.read()
    return "\r\n" if b"\r\n" in raw else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_segment_handback.py")],
                       capture_output=True, text=True, encoding="utf-8")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_seg_handback_")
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
