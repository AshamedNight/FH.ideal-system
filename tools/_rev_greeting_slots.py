#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""开场白槽位判据的反向验证：把源码改回"只做一半"的几种写法，看它是否真的变红。

只查"名字存在"的判据在这五种改法下全绿 —— 而它们的症状都是同一个：
用户填了五条，实际只发得出去前三条（或往对话框里推空白）。
"""
import io
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")
C = os.path.join(J, "core", "AppConfig.kt")
S = os.path.join(J, "ui", "SettingsActivity.kt")
E = os.path.join(J, "core", "llm", "ReplyEngine.kt")

CASES = [
    ('R1 槽位数又退回 3', C,
     "const val GREETING_MULTI_SLOTS = 5",
     "const val GREETING_MULTI_SLOTS = 3"),

    ('R2 getter 漏读第 5 格', C,
     '            sp.getString(KEY_GREETING_M5, "") ?: "",\n',
     ''),

    ('R3 setter 只写前四格', C,
     '                .putString(KEY_GREETING_M5, v.getOrElse(4) { "" })\n',
     ''),

    ('R4 设置页保存写死后三条', S,
     '        config.greetingMultiLines =\n'
     '            (1..AppConfig.GREETING_MULTI_SLOTS).map { textOf("greetingM$it") }',
     '        config.greetingMultiLines = listOf(\n'
     '            textOf("greetingM1"),\n'
     '            textOf("greetingM2"),\n'
     '            textOf("greetingM3"),\n'
     '        )'),
    ('R5 multiFilled 按 3 条切片', E,
     '        config.greetingMultiLines\n'
     '            .map { it.trim() }',
     '        config.greetingMultiLines.take(3)\n'
     '            .map { it.trim() }'),

    ('R6 multiFilled 不滤空行', E,
     "            .filter { it.isNotEmpty() }\n"
     "            .mapNotNull { GreetingHooks.fill(it, peer, echo, timeWord()) }",
     "            .mapNotNull { GreetingHooks.fill(it, peer, echo, timeWord()) }"),
]


def judge():
    p = subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'verify_greeting_slots.py')],
                       capture_output=True, text=True, encoding='utf-8')
    out = (p.stdout or '') + (p.stderr or '')
    red = [l.strip() for l in out.splitlines() if l.strip().startswith('FAIL')]
    return p.returncode, red


def main():
    for name, path, old, new in CASES:
        # **按文本读**：SettingsActivity.kt 是 CRLF（全文件 1581 对 CRLF），
        # 二进制读出来是 `\r\n`，和判据里的 `\n` 对不上 —— 直接 MISS，
        # 然后"全部变红"看起来像判据没咬住，其实是替换根本没发生（踩过一次）。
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


if __name__ == '__main__':
    main()
