#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""爱聊灰框判据的反向验证：把四道接缝逐条改回"只做一半"的写法，看判据是否真变红。

这四种改法的共同点：编译过、CI 绿、只是行为回到"自动回复撞上灰框就报读不到消息"。
"""
import io
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")
ASSET = os.path.join(ROOT, "app", "src", "main", "assets", "profiles.json")
NQ = os.path.join(J, "platform", "NodeQuery.kt")
RR = os.path.join(J, "platform", "ReplyRunner.kt")
SEL = os.path.join(J, "platform", "Selector.kt")

CASES = [
    # 没有配置 → 数不出来
    ('R1 爱聊没登记 notice', ASSET,
     '    "notice": [\n'
     '      {\n'
     '        "by": "viewId",\n'
     '        "value": "system_info"\n'
     '      }\n'
     '    ],\n',
     ''),

    # JSON 里有、代码里没读 → 静默失效
    ('R2 解析漏掉 notice', SEL,
     '                    notice = o.selectors("notice"),\n',
     ''),

    # 救援只给手动 → 自动回复照样读空（这次要修的就是它）
    ('R3 救援又挂回 manual', RR,
     '        if (messages.isEmpty() || onlyAssistantGreeting || covered) {\n'
     '            val onlyExcluded = NodeQuery.hasOnlyExcludedMessages(root, profile)',
     '        if ((messages.isEmpty() || onlyAssistantGreeting || covered) && manual) {\n'
     '            val onlyExcluded = NodeQuery.hasOnlyExcludedMessages(root, profile)'),

    # 判据退化成"非空" → 滑一页捞到另一张卡（或旧的我方气泡）也采用
    ('R4 救回来只要求非空', NQ,
     '            if (again.count { it.fromOther && !it.fromAssistant } > 0) {',
     '            if (again.isNotEmpty()) {'),

    # 灰框判在启发式之后 → 先命中别的卡就 return，等于没用
    ('R5 灰框判在启发式之后', NQ,
     '        val exact = noticeNodes(root, profile)\n'
     '        if (exact.isNotEmpty()) {\n'
     '            val t = normalizeMessageText(textOf(exact.first()))\n'
     '            return if (t.isEmpty()) "系统灰框 ${exact.size} 条"\n'
     '            else "「${t.take(16)}…」等 ${exact.size} 条系统灰框"\n'
     '        }\n'
     '        val minWidth = (rootRect.width() * 0.6f).toInt()',
     '        val minWidth = (rootRect.width() * 0.6f).toInt()'),

    # 诊断里不说话 → 用户还是只看到"选择器一个都没命中"
    ('R6 诊断不提灰框条数', NQ,
     '                noticeCount(root, profile).takeIf { it > 0 }?.let {\n'
     '                    append("；另有 $it 条系统灰框占着消息区")\n'
     '                }\n',
     ''),
]


def judge():
    p = subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'verify_ailiao_notice.py')],
                       capture_output=True, text=True, encoding='utf-8')
    out = (p.stdout or '') + (p.stderr or '')
    red = [l.strip() for l in out.splitlines() if l.strip().startswith('FAIL')]
    return p.returncode, red


def main():
    for name, path, old, new in CASES:
        with open(path, encoding='utf-8') as f:
            s = f.read()
        nl = '\r\n' if '\r\n' in open(path, 'rb').read().decode('utf-8') else '\n'
        if old not in s:
            print('%s: MISS（源码里找不到要改的那段）' % name)
            continue
        with open(path, 'w', encoding='utf-8', newline=nl) as f:
            f.write(s.replace(old, new, 1))
        code, red = judge()
        ok = code != 0 and red
        print('%s → %s%s' % (name, '✓ 变红' if ok else '✗ 仍然绿（判据没咬住）',
                             ('：' + red[0]) if red else ''))
        with open(path, 'w', encoding='utf-8', newline=nl) as f:
            f.write(s)

    code, red = judge()
    print('\n恢复后复跑：%s' % ('全部通过' if code == 0 else '仍有 %d 项红' % len(red)))
    # JSON 被改坏时语法检查会兜住，这里顺手确认一下第四种改动的文件仍合法
    try:
        with open(ASSET, encoding='utf-8') as f:
            json.load(f)
    except Exception as e:
        print('profiles.json 被改坏了：%s' % e)


if __name__ == '__main__':
    main()
