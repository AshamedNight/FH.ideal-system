# -*- coding: utf-8 -*-
"""反向验证：逐条把健康度算错的写法塞回去，确认 relay/selftest.js【18】会变红。

判据不变红的唯一原因是它只看"字段存在"，所以这里每一向都改**算法本身**，
而不是改字段名 —— 字段名改错在看 JSON 时一眼就能发现，算法错则完全看不出来。
"""
import io
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
R = os.path.join(ROOT, 'relay', 'relay.js')
S = os.path.join(ROOT, 'relay', 'selftest.js')

CASES = [
    # 最像"顺手写出来"的那种错：把重启当成计数回退，只累加正增量。
    # 症状是面板上「今天发了 9 条」，而实际发了 14 条 —— 不报错、不崩、数就是错的。
    ('R1 跨进程重启不重置（只累加正增量）', R,
     "  if (typeof prev !== 'number' || !isFinite(prev) || cur < prev) return cur;",
     "  if (typeof prev !== 'number' || !isFinite(prev)) return cur;\n"
     "  if (cur < prev) return 0;"),

    # 取最后一条 = 最常见的那版实现（"心跳里不就有 sent 吗"）
    ('R2 直接取最后一条心跳的 sent', R,
     "    sent += beatStep(b.sent, prevSent);",
     "    sent = (typeof b.sent === 'number') ? b.sent : sent;"),

    # 昨日的心跳当增量算进来 → 今日数字偏大
    ('R3 不过滤今日（昨日心跳也算进去）', R,
     "    if (at < since) {", "    if (false) {"),

    # 不按机型分组 → 只有一行「全部」，720 那台的问题永远看不出来
    ('R4 不分机型（全并成一行）', R,
     "    const model = String(d.model || '').trim() || '未知机型';",
     "    const model = '全部';"),

    # 没动过显示 0% → 读起来像"零失败，很健康"
    ('R5 没尝试时 rate 给 0 而不是 null', R,
     "    g.rate = tries > 0 ? g.fail / tries : null;",
     "    g.rate = tries > 0 ? g.fail / tries : 0;"),

    # 健康度接口不鉴权 → 谁都能看（同一个中转上还有别人的设备）
    ('R6 健康度接口去掉鉴权', R,
     "  if (p === '/admin/api/health' && req.method === 'GET') {\n"
     "    if (!adminAllowed(req)) return denyAdmin(res);",
     "  if (p === '/admin/api/health' && req.method === 'GET') {"),

    # 面板把"没动过"画成 0%，等于服务端算对了、页面又撒谎
    ('R7 面板把 null 画成 0%', R,
     "    if(g.rate===null||g.rate===undefined){",
     "    if(false){"),
]


def judge():
    p = subprocess.run([os.environ.get('NODE', 'node'), os.path.join(ROOT, 'relay', 'selftest.js')],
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
