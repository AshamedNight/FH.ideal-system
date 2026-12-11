# -*- coding: utf-8 -*-
"""反向验证：逐条把关键判据改坏，确认 verify_incident.py 会变红。"""
import io
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
R = os.path.join(ROOT, 'relay', 'relay.js')
D = os.path.join(ROOT, 'app', 'src', 'main', 'java', 'com', 'autoreply', 'app',
                 'core', 'diag', 'Diag.kt')
C = os.path.join(ROOT, 'app', 'src', 'main', 'java', 'com', 'autoreply', 'app',
                 'capture', 'CaptureService.kt')

CASES = [
    ('R1 去掉 24h 去重判定', R,
     "  if (same >= INC_SAME_24H) {", "  if (false) {"),

    ('R2 curInc 不认显式 null', R,
     "      if (Object.prototype.hasOwnProperty.call(b, 'inc')) {",
     "      if (b.inc && b.inc.code) {"),

    ('R3 崩溃处理器吞异常', D,
     "            if (prev != null) {\n                prev.uncaughtException(t, e)",
     "            if (false) {\n                prev.uncaughtException(t, e)"),

    ('R4 上传挪到落盘之前', D,
     "        val file = try {\n            writePending(ctx, code, pack)",
     "        sendIncident(url, token, pack.toString(), cfg.llmProxy)\n        val file = try {\n            writePending(ctx, code, pack)"),

    ('R5 心跳不显式带 inc', D,
     '                put("inc", curInc ?: JSONObject.NULL)',
     '                curInc?.let { put("inc", it) }'),

    ('R6 面板详情用 innerHTML', R,
     "          pre.textContent=JSON.stringify(r.pack,null,2);",
     "          pre.innerHTML=JSON.stringify(r.pack,null,2);"),

    ('R7 崩溃处理器用 applicationContext', D,
     "        val app = ctx\n", "        val app = ctx.applicationContext\n"),

    ('R8 noteSentOk 不清当前问题', C,
     "        Diag.clearCurInc()", "        // Diag.clearCurInc()"),
]


def judge():
    p = subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'verify_incident.py')],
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
        ok = code != 0 and red
        print('%s → %s%s' % (name, '\u2713 变红' if ok else '\u2717 仍然绿（判据没咬住）',
                             ('：' + red[0]) if red else ''))
        shutil.copyfile(bak, path)
        os.remove(bak)

    code, red = judge()
    print('\n恢复后复跑：%s' % ('全部通过' if code == 0 else '仍有 %d 项红' % len(red)))


if __name__ == '__main__':
    main()
