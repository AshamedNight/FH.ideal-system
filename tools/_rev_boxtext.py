# -*- coding: utf-8 -*-
"""反向验证：逐条把「框里有没有字」这条判据改坏，确认 verify_demo_boxtext.py 会变红。"""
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
    ('R1 读不到内容就默认有字（720 的原始病根）', C,
     '        return demoDraftText.isNotBlank() || demoSkippedDraft.isNotBlank()',
     '        return true'),

    ('R2 确认发出后不销账', C,
     '        demoDraftText = ""\n        // 已经发出去了',
     '        // 已经发出去了'),

    ('R3 切会话前改回「!= NO_SEND 就算有字」', C,
     '            if (demoBoxHasText(root, profile) &&\n'
     '                demoSendWhatIsThere("切下一个会话之前，输入框里还留着字")\n'
     '            ) return',
     '            if (NodeQuery.inputRowTail(root, profile) != NodeQuery.InputRowTail.NO_SEND &&\n'
     '                demoSendWhatIsThere("切下一个会话之前，输入框里还留着字")\n'
     '            ) return'),

    ('R4 把界线调大去凑 720（会顺手把 1080 有字判反）', N,
     'RIGHT_EDGE_RATIO = 0.10f', 'RIGHT_EDGE_RATIO = 0.25f'),

    ('R5 只认「跳过的那句」，丢掉当前草稿', C,
     '        return demoDraftText.isNotBlank() || demoSkippedDraft.isNotBlank()',
     '        return demoSkippedDraft.isNotBlank()'),
]


def judge():
    p = subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'verify_demo_boxtext.py')],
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
