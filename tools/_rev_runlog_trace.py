# -*- coding: utf-8 -*-
"""反向验证：逐条把「取证」改坏，确认 verify_runlog_trace.py 会变红。

六个方向都对应一次真实踩坑或一次真实误判：
  R1 轨迹挪到 isTarget 之后   ← 等于没记（这次 bug 的原始形态）
  R2 logAuto 不落盘           ← 内存环刷穿，前因全丢
  R3 记 TYPE_WINDOWS_CHANGED  ← 24 格被滚动刷穿，同样等于没记
  R4 不区分「在桌面」         ← 用户拿着「请确认目标应用在前台」无从下手
  R5 不上报 TARGET_LOST       ← 面板上只剩「这台安静了」
  R6 长按复制在主线程读盘     ← 看着有入口，实际会卡界面
"""
import io
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = os.path.join(ROOT, 'app', 'src', 'main', 'java', 'com', 'autoreply', 'app')
C = os.path.join(BASE, 'capture', 'CaptureService.kt')
M = os.path.join(BASE, 'ui', 'MainActivity.kt')

CASES = [
    ('R1 轨迹记在 isTarget 之后（等于没记）', C,
     '        if (event.eventType == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) {\n'
     '            traceWindow(pkg, event.className?.toString())\n'
     '        }\n'
     '\n'
     '        if (pkg == null) return\n',
     '        if (pkg == null) return\n'),

    ('R2 logAuto 不落盘（内存一刷穿就没了）', C,
     '        RunLog.append(this, autoLog.first())\n', ''),

    ('R3 把 TYPE_WINDOWS_CHANGED 也记（刷穿 24 格）', C,
     'if (event.eventType == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) {',
     'if (event.eventType == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED ||\n'
     '            event.eventType == AccessibilityEvent.TYPE_WINDOWS_CHANGED) {'),

    ('R4 不区分「整机在桌面」', C,
     '                val onDesk = cur == null || cur == "com.miui.home" ||',
     '                val onDesk = false ||'),

    ('R5 不上报 TARGET_LOST（面板看不到现场）', C,
     'Diag.fail(\n                            this, c, "TARGET_LOST",',
     'Diag.fail(\n                            this, c, "CRASH",'),

    ('R6 长按复制改回主线程读盘', M,
     '            Thread {\n                val lines = runCatching {\n'
     '                    com.autoreply.app.core.diag.RunLog.tail(this, 400)\n'
     '                }.getOrDefault(emptyList())\n'
     '                runOnUiThread {\n',
     '            {\n                val lines = runCatching {\n'
     '                    com.autoreply.app.core.diag.RunLog.tail(this, 400)\n'
     '                }.getOrDefault(emptyList())\n'
     '                {\n'),

    ('R7 心跳体检不接线（声明了不用）', C,
     '                traceBeat(now - lastLogAt, idle, planned)\n', ''),

    ('R8 心跳体检写进界面日志（刷掉 4 格）', C,
     '        RunLog.append(\n            this,\n            "[$hhmm] 心跳 idle=',
     '        logAuto(\n            "[$hhmm] 心跳 idle='),
]


def judge():
    p = subprocess.run(
        [sys.executable, os.path.join(ROOT, 'tools', 'verify_runlog_trace.py')],
        capture_output=True, text=True, encoding='utf-8')
    red = [l.strip() for l in (p.stdout or '').splitlines() if l.strip().startswith('\u2717')]
    return p.returncode, red


def main():
    for name, path, old, new in CASES:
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
