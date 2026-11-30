#!/usr/bin/env python3
"""
查 SQLite 的 selectionArgs 里混进了 Long。

为什么要单独一步：`db.delete(table, where, arrayOf(pkg, peer, now - 86_400_000L))`
在 Kotlin 里是 **Array<Any>**，而签名要 `Array<String>` —— 编译期报
`inferred type is Long but String! was expected`。本机不编译，precheck 前 13 步也看不见，
只能等 CI 白跑一轮（2026-11-30 就这么来的）。

判据（只查这三个方法的 selectionArgs，宁可漏报不误报）：
- `db.delete / db.update / db.query` 调用里最后的 `arrayOf(...)`；
- 参数里出现 `123L` 这种 Long 字面量，或者裸的 `now` / `ts` / `at`（没接 .toString()）。
"""
import os
import re
import sys

CALL = re.compile(r'\bdb\.(?:delete|update|query)\s*\(')
ARRAY = re.compile(r'arrayOf\s*\(')
LONG_LIT = re.compile(r'(?<![\w.])\d+[lL]\b')
BARE_TIME = re.compile(r'(?<![\w.])[a-zA-Z_]\w*\s*(?=[,)])')


def match_paren(s, open_idx):
    """从 '(' 开始配对到对应的 ')'，返回引号内不算。"""
    depth = 0
    i = open_idx
    in_str = False
    while i < len(s):
        c = s[i]
        if in_str:
            if c == '\\':
                i += 2
                continue
            if c == '"':
                in_str = False
        else:
            if c == '"':
                in_str = True
            elif c == '(':
                depth += 1
            elif c == ')':
                depth -= 1
                if depth == 0:
                    return i
        i += 1
    return -1


def check_file(path):
    src = open(path, encoding='utf-8', errors='replace').read()
    problems = []
    for m in CALL.finditer(src):
        open_idx = src.index('(', m.start())
        close_idx = match_paren(src, open_idx)
        if close_idx < 0:
            continue
        body = src[open_idx + 1: close_idx]
        for a in ARRAY.finditer(body):
            a_open = a.end() - 1
            a_close = match_paren(body, a_open)
            if a_close < 0:
                continue
            args = body[a_open + 1: a_close]
            line = src.count('\n', 0, m.start()) + 1
            # 按最外层逗号切成一个个参数（不处理嵌套括号内部的逗号：
            # 这里只判断"整个参数是不是 Long"，嵌套里的逗号切出来也是碎片，不影响结论）
            for arg in args.split(','):
                a_trim = arg.strip()
                if not a_trim:
                    continue
                # 已经显式转过字符串的，放过
                if 'toString' in a_trim or 'valueOf' in a_trim or a_trim.startswith('"'):
                    continue
                if LONG_LIT.search(a_trim):
                    problems.append((line, 'Long 未转 String', a_trim[:60]))
                    break
                if re.fullmatch(r'(now|ts|at|time|since|until)', a_trim):
                    problems.append((line, f'裸变量 {a_trim}', a_trim[:60]))
                    break
    return problems


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else 'app/src/main/java'
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            if not f.endswith('.kt'):
                continue
            p = os.path.join(dirpath, f)
            for line, why, snippet in check_file(p):
                print(f'  ✗ {p.replace(os.sep, "/")}:{line} selectionArgs 里有 {why}：{snippet}')
                total += 1
    if total == 0:
        print('  ✓ 通过')
        return 0
    print('  提示：selectionArgs 是 Array<String>，Long 要 .toString()')
    return 1


if __name__ == '__main__':
    sys.exit(main())
