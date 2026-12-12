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

    # ---- [11] 按 code 看影响几台：这三种是最容易被"顺手改掉"的写法 ----

    # 这一条是全节命门：把条数当台数。改完页面照样渲染、数字照样不是 0，
    # 只是「一台坏 3 次」变成了「3 台坏了」—— 不响、不崩、不报错。
    ('R6 「影响几台」直接用条数', R,
     '        devices: devs.length,',
     '        devices: c.count,'),

    ('R7 面板「影响」绑 count', R,
     "    txt(td(tr,'影响'),x.devices+' 台'",
     "    txt(td(tr,'影响'),x.count+' 台'"),

    ('R8 没有设备号的行也进桶（凭空多一台 undefined）', R,
     "      if (at < since || !code || !row.dev) continue;",
     "      if (at < since || !code) continue;"),

    # 点短号不带 code：页面照常打开，只是点 CRASH 的 #01 会把这台所有错一起列出来
    # （CRASH 3 条里混着 TARGET_LOST 1 条），用户看不出"这一种错在这台发生过几次"。
    ('R9 点短号不按 code 过滤（点 CRASH 看见 TARGET_LOST）', R,
     "      a.onclick=function(){openDetail({id:d.id,no:d.no,note:d.note,code:x.code});};",
     "      a.onclick=function(){openDetail({id:d.id,no:d.no,note:d.note});};"),

    # CURCODE 不收：同一个短号换一个 code 点，会走「收起」分支，等于点不动。
    ('R10 收起不清 CURCODE（换 code 点同一个短号点不动）', R,
     "function closeDetail(){\n  CURDEV=null;\n  CURCODE='';",
     "function closeDetail(){\n  CURDEV=null;"),

    # 时窗写着能切、请求里写死 days=1：点「最近 7 天」表格纹丝不动，人会读成「7 天内没别的事」。
    ('R11 时限入口在、请求写死 days=1', R,
     "  fetch('/admin/api/codes?days='+codeDays,",
     "  fetch('/admin/api/codes?days=1',"),

    # ---- [12] 每日汇总：错的都是"看起来正常"，早上打开看不出来 ----

    # 只判起点不判终点：今天的现场包会被算进昨天，早上看到的数字永远偏大。
    ('R12 汇总窗口只夹起点（今天的算进昨天）', R,
     '    if (at < dayStart || at >= dayEnd || !row.dev) continue;',
     '    if (at < dayStart || !row.dev) continue;'),

    # 邮件没接却写"已开通"：用户填完等一上午，比没有这个入口更糟。
    ('R13 邮件通道谎报已接通', R,
     '      connected: false,',
     '      connected: true,'),

    # 横幅绑条数：一台连报 3 次显示成"3 台有错"，人会去找一台不存在的机器。
    ('R14 横幅「台」绑条数', R,
     "  var n=d.badDevices||0;",
     "  var n=d.inc||0;"),

    # 邮箱不校验：随便一串字符存进去，将来真接 SMTP 时每封信都退。
    ('R15 邮箱不校验格式', R,
     "      if (email.length > 120 || (email && !/^[^\\s@]+@[^\\s@]+\\.[^\\s@]{2,}$/.test(email))) {",
     "      if (email.length > 500) {"),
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
