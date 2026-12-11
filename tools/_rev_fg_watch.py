# -*- coding: utf-8 -*-
"""反向验证：逐条把「前台轮询」改坏，确认 verify_fg_watch.py 会变红。

七个方向各对应一次真实误判或一次真实踩坑：
  R1 不数事件                ← 30 秒零事件时，分不清「没人切」和「服务没在收」
  R2 轮询挂到 attached 闸之后 ← onRebind 走的是提前 return，重新连上后出事就没取证
  R3 迟到判据恒假            ← 主线程被占 30 秒和「根本没在跑」长得一模一样
  R4 轮询不走 pkgLabel       ← 同一份轨迹里出现两种叫法
  R5 少记一个切换出口        ← 只有结果没有动作，是最难读的一种轨迹
  R6 回看里顺手停了活        ← 取证不许改行为（改了就变成"一说话就罢工"）
  R7 onDestroy 不撤轮询      ← 服务销毁后 tick 还在跨进程读窗口
"""
import io
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
C = os.path.join(ROOT, 'app', 'src', 'main', 'java', 'com', 'autoreply', 'app',
                 'capture', 'CaptureService.kt')

CASES = [
    ('R1 不数事件（事件断流看不出来）', C,
     '        evRecv++\n        val pkg = event.packageName?.toString()',
     '        val pkg = event.packageName?.toString()'),

    ('R2 轮询挂在 attached 闸之后', C,
     '        armFgWatch()\n'
     '        // 已经接过一次就只补心跳，别的都不再挂。\n'
     '        // `listeners` 是 CopyOnWriteArrayList，重复 add 同一个 hitListener 会让\n'
     '        // 一条通知被处理两遍（去重能挡住重复回复，但白烧一次模型）；有的 ROM\n'
     '        // 确实会把 onServiceConnected 连调两次。\n'
     '        if (attached) {\n'
     '            startDiagBeat()\n'
     '            return\n'
     '        }\n',
     '        // 已经接过一次就只补心跳，别的都不再挂。\n'
     '        if (attached) {\n'
     '            startDiagBeat()\n'
     '            return\n'
     '        }\n'
     '        armFgWatch()\n'),

    ('R3 迟到判据恒假（主线程被占看不出来）', C,
     'if (gap > FG_TICK_LATE_MS) {',
     'if (gap > 999_999_999L) {'),

    ('R4 轮询不走 pkgLabel（一份轨迹两种叫法）', C,
     '"[${hhmmNow()}] 轮询·${pkgLabel(cur)} $cur"',
     '"[${hhmmNow()}] 轮询·目标 $cur"'),

    ('R5 少记一个切换出口', C,
     '            traceAction("切→$pkg")\n            return try {',
     '            return try {'),

    ('R6 回看里顺手停下活（取证改了行为）', C,
     '                    if (after == null || !isTarget(after)) {\n'
     '                        logAuto(',
     '                    if (after == null || !isTarget(after)) {\n'
     '                        stopWork("切不过去")\n'
     '                        logAuto('),

    ('R7 onDestroy 不撤轮询', C,
     '        stopFgWatch()\n        stopDiagBeat()\n        super.onDestroy()',
     '        stopDiagBeat()\n        super.onDestroy()'),
]


def judge():
    p = subprocess.run(
        [sys.executable, os.path.join(ROOT, 'tools', 'verify_fg_watch.py')],
        capture_output=True, text=True, encoding='utf-8')
    red = [l.strip() for l in (p.stdout or '').splitlines() if l.strip().startswith('\u2717')]
    return p.returncode, red


def main():
    for name, path, old, new in CASES:
        if not old:
            print('%s: SKIP（用例没写好）' % name)
            continue
        bak = path + '.revbak'
        shutil.copyfile(path, bak)
        s = io.open(path, encoding='utf-8').read()
        if old not in s:
            print('%s: MISS（源码里找不到要改的那段）' % name)
            os.remove(bak)
            continue
        io.open(path, 'w', encoding='utf-8', newline='\n').write(s.replace(old, new, 1))
        code, red = judge()
        good = code != 0 and red
        print('%s → %s%s' % (
            name,
            '\u2713 变红' if good else '\u2717 仍然绿（判据没咬住）',
            ('：' + red[0]) if red else ''))
        shutil.copyfile(bak, path)
        os.remove(bak)

    code, red = judge()
    print('\n恢复后复跑：%s' % ('全部通过' if code == 0 else '仍有 %d 项红' % len(red)))


if __name__ == '__main__':
    main()
