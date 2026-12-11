# -*- coding: utf-8 -*-
"""反向验证：把 adminPage 模板字符串的几个「一个字符就让整页报废」的坑塞回去，
确认 verify_admin_panel.py 的 [9] / [10] 会变红。

为什么值得单开一个脚本：这类错的症状是**页面空白但服务器 200、控制台不报错**，
不靠判据拦住，下次还会再踩（2026-12-11 一天之内踩了两次：
`'\n'` 变真换行、CSS 注释里一个反引号把模板提前截断）。
"""
import io
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
R = os.path.join(ROOT, 'relay', 'relay.js')

CASES = [
    ('R1 模板里多一个反引号（CSS 注释里随手写 `x`）', R,
     '    td{border:none;padding:2px 12px;display:block;',
     '    /* 顺手写了 `min-width:0` */\n    td{border:none;padding:2px 12px;display:block;'),

    ('R2 模板里的 JS 写单个 \\n（会被解析成真换行）', R,
     "function pct(v){return (Math.round(v*1000)/10)+'%';}",
     "function pct(v){return 'x\\n'+v;}"),

    ('R3 rate 没尝试时给 0', R,
     '    g.rate = tries > 0 ? g.fail / tries : null;',
     '    g.rate = tries > 0 ? g.fail / tries : 0;'),

    ('R4 今日已发取最后一条心跳', R,
     '    sent += beatStep(b.sent, prevSent);',
     '    sent = (typeof b.sent === \'number\') ? b.sent : sent;'),

    ('R5 健康度接口不鉴权', R,
     "  if (p === '/admin/api/health' && req.method === 'GET') {\n"
     "    if (!adminAllowed(req)) return denyAdmin(res);",
     "  if (p === '/admin/api/health' && req.method === 'GET') {"),
]


def judge():
    p = subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'verify_admin_panel.py')],
                       capture_output=True, text=True, encoding='utf-8')
    out = (p.stdout or '') + (p.stderr or '')
    red = [l.strip() for l in out.splitlines() if l.strip().startswith('\u2717')]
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
