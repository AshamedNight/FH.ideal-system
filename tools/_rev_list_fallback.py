# -*- coding: utf-8 -*-
"""反向验证：逐条把「列表页兜底」改坏，确认 verify_list_fallback.py 会变红。

每一向都是**这台设备上真的会发生的坏法**，不是随便改个字符：
  a. 兜底不限定演示      → 连点也会自己进会话（连点的语义是"绝不自己进"）
  b. 去掉次数上限        → 列表第一行是已读时，无限"点开→不用回→回来→再点"
  c. 去掉判重            → 同上，只是换了个说法先撞上
  d. 发出后不清零        → 额度用光，这台机器发完 3 条就再也不自己进会话
  e. listFirstRow 判红点 → 720 上恒 null，等于没修（回到用户报的那个症状）
"""
import io
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
C = os.path.join(ROOT, 'app', 'src', 'main', 'java', 'com', 'autoreply', 'app',
                 'capture', 'CaptureService.kt')
N = os.path.join(ROOT, 'app', 'src', 'main', 'java', 'com', 'autoreply', 'app',
                 'platform', 'NodeQuery.kt')

CASES = [
    ('R1 兜底不限定演示（连点会自己进会话）', C,
     '        if (!demoActive) return null\n        if (profile.listItem.isEmpty()) return null',
     '        if (profile.listItem.isEmpty()) return null'),

    ('R2 去掉次数上限（会无限兜底）', C,
     '        if (listFallbackTry >= LIST_FALLBACK_MAX) return null\n',
     ''),

    ('R3 去掉判重（原地空转）', C,
     '        if (name.isNotEmpty() && name == listFallbackPeer) return null\n',
     ''),

    ('R4 发出去了不清零（额度用光就再也不进）', C,
     '        demoPendingSend = false\n'
     '        // 真的发出去一条 = 「按最上面一行进去」这条路确实找到了待回会话，\n'
     '        // 兜底计数清零。不清的话：这台设备前两次兜底用掉之后，后面即使\n'
     '        // 列表里全是未读，也再不会自己进去（只会停）。\n'
     '        listFallbackTry = 0\n'
     '        listFallbackPeer = ""\n',
     '        demoPendingSend = false\n'),

    ('R5 listFirstRow 也判红点（720 上恒 null）', N,
     'val rows = collect(root) { n -> profile.listItem.any { it.matches(n) } }\n'
     '        if (rows.isEmpty()) return null\n'
     '        return rows.minByOrNull { n ->',
     'val rows = collect(root) { n -> profile.listItem.any { it.matches(n) } && rowHasUnreadMark(n, profile) }\n'
     '        if (rows.isEmpty()) return null\n'
     '        return rows.minByOrNull { n ->'),
]


def judge():
    p = subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'verify_list_fallback.py')],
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
