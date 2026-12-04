#!/usr/bin/env python3
"""
三项编码/语法卫生检查，CU 要跑几分钟才发现的问题，本地零点几秒。

## 1. 乱码字符（U+FFFD）
批量替换文本时最容易留下这个：某个中文字被截断成半个码点，
写回去就成了 `光���`。编译能过，运行时界面上就是个问号方块，
而且只在那一屏某一行出现，很容易一直没人发现。

## 2. 字符串没闭合就换行
```kotlin
"一行字
" +
```
Kotlin 报 `Expecting '"'`，而且一报就是四五条，位置还都对不上真实原因。
成因几乎都是**脚本里写 `\\n` 忘了转义** —— Python 三引号里的 `\\n` 是真换行，
写进 .kt 就把字符串劈成了两半。

## 3. 块注释里出现了 `/*`（Kotlin 的块注释可嵌套）
文档里写 "assets/*.json 是否合法" 这种句子，那个 `/*` 会**再开一层注释**，
后面整个文件都被吞掉，编译器报：
```
AppConfig.kt:19:65 Missing '}'
AppConfig.kt:484:1 Unclosed comment
+ 所有调用点满屏 Unresolved reference
```
真实原因在第 26 行的一句说明文字里，离报错位置几百行。
（这个坑真踩过：先怀疑括号、再怀疑重复声明，都不是。）

只做这三件事，不做 Kotlin 语法分析（那件事用 Python 做不可靠，会淹没在误报里）。
"""
import os
import re
import sys

ROOTS = ["app/src/main"]
SUFFIXES = (".kt", ".xml", ".json")


def scan_comments(raw):
    """按 Kotlin 规则扫块注释：`/*` 可嵌套；注释内的引号和 // 不生效，代码字符串里的 /* */ 不算。"""
    problems = []
    depth = 0
    in_str = in_raw = in_line = False
    i = 0
    line = 1
    while i < len(raw):
        ch = raw[i]
        nxt = raw[i + 1] if i + 1 < len(raw) else ""
        if ch == "\n":
            line += 1
            in_line = False
            i += 1
            continue
        if depth > 0:
            # 块注释内部没有字符串字面量也没有行注释：
            # 哪怕写成 "*/*"，其中的 */ 也会立刻把块注释提前截断（2026-12-01 PersonaActivity:476）。
            if ch == "/" and nxt == "*":
                depth += 1
                snippet = raw[max(0, i - 24):i + 24].replace("\n", " ").strip()
                problems.append(f"{line} 注释里又出现 /*（嵌套）→ …{snippet}…")
                i += 2
                continue
            if ch == "*" and nxt == "/":
                depth -= 1
                i += 2
                continue
            i += 1
            continue
        if in_line:
            i += 1
            continue
        if in_raw:
            if raw[i:i + 3] == '"""':
                in_raw = False
                i += 3
            else:
                i += 1
            continue
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if raw[i:i + 3] == '"""':
            in_raw = True
            i += 3
            continue
        if ch == "'":
            # 跳过字符字面量（如 '"' 或 '\''），避免误把单引号里的 " 当成字符串起点
            if i + 2 < len(raw) and raw[i + 1] == "\\" and i + 3 < len(raw) and raw[i + 3] == "'":
                i += 4
                continue
            if i + 2 < len(raw) and raw[i + 2] == "'":
                i += 3
                continue
            i += 1
            continue
        if ch == '"':
            in_str = True
            i += 1
            continue
        if ch == "/" and nxt == "/":
            in_line = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            depth += 1
            i += 2
            continue
        if ch == "*" and nxt == "/":
            problems.append(f"{line} 多余的 */（前面没有 /*，多半是注释内提前出现 */）")
            i += 2
            continue
        i += 1
    if depth > 0:
        problems.append(f"文件结束还有 {depth} 层 /* 没关闭")
    return problems


def scan_continuation(raw):
    """上一行以 `}` / `)` 收尾、下一行却以二元运算符开头 —— Kotlin 不允许。

    `?.use { it.write(bytes) }` 换行再接 `!= null` 时，`}` 就结束了这条表达式，
    下一行的 `!=` 成了语法错误的起点，编译器报 `Expecting an element`，
    连着一条 `Type mismatch: inferred type is Boolean? but Boolean was expected`。

    只查 `!=` `==` `&&` `||` 四种：`?:` 在行首是**合法**的（Elvis 例外，
    项目里已经这么写了很多处），不能误报。
    """
    problems = []
    prev_line = ""
    prev_no = 0
    for no, line in enumerate(raw.splitlines(), 1):
        s = line.strip()
        if not s:
            continue
        # KDoc / 块注释里的内容（以 * 开头）不参与判断
        if s.startswith("*") or s.startswith("//"):
            prev_line = line
            prev_no = no
            continue
        if prev_line.rstrip().endswith(("}", ")")) and s.startswith(("!=", "==", "&&", "||")):
            problems.append(
                f"{no} 以运算符开头（上一行第 {prev_no} 行以括号收尾）→ {s[:40]}"
            )
        prev_line = line
        prev_no = no
    return problems


def scan_unclosed_strings(raw):
    """报「行末还停在普通字符串里」的行号。

    原来用的是"这行双引号个数是奇数"，两个反例都能让它错：
    - 字符字面量 `'"'`（写 JSON 修复时满地都是）→ 假红
    - `append(" a=\\"").append('"')`（转义 + 字符字面量混写）→ 假绿

    靠运气的判据最后总会假绿或假红一次。这里按 Kotlin 的词法逐字符走一遍：
    普通字符串 / 三引号原始字符串 / 字符字面量 / 行注释 / 可嵌套块注释，
    只报"换行时还停在普通字符串里"——那才是 `Expecting '"'` 的真成因。
    """
    problems = []
    i, n, line = 0, len(raw), 1
    in_str = in_raw = in_char = in_line = False
    block = 0
    while i < n:
        c = raw[i]
        nxt = raw[i + 1] if i + 1 < n else ""
        if c == "\n":
            if in_str or in_char:
                problems.append(line)
            in_str = in_char = in_line = False
            line += 1
            i += 1
            continue
        if in_line:
            i += 1
            continue
        if block > 0:
            if c == "/" and nxt == "*":
                block += 1
                i += 2
                continue
            if c == "*" and nxt == "/":
                block -= 1
                i += 2
                continue
            i += 1
            continue
        if in_str:
            if c == "\\":
                i += 2
                continue
            if c == '"':
                in_str = False
            i += 1
            continue
        if in_raw:
            if raw[i:i + 3] == '"""':
                in_raw = False
                i += 3
                continue
            i += 1
            continue
        if in_char:
            if c == "\\":
                i += 2
                continue
            if c == "'":
                in_char = False
            i += 1
            continue
        if c == "/" and nxt == "/":
            in_line = True
            i += 2
            continue
        if c == "/" and nxt == "*":
            block = 1
            i += 2
            continue
        if raw[i:i + 3] == '"""':
            in_raw = True
            i += 3
            continue
        if c == '"':
            in_str = True
        elif c == "'":
            in_char = True
        i += 1
    if in_str or in_char:
        problems.append(line)
    return problems


def main() -> int:
    bad_chars = []
    bad_strings = []
    bad_comments = []
    bad_lines = []

    for root in ROOTS:
        for dirpath, _, files in os.walk(root):
            for name in files:
                if not name.endswith(SUFFIXES):
                    continue
                path = os.path.join(dirpath, name)
                raw = open(path, encoding="utf-8", errors="replace").read()

                for i, ln in enumerate(raw.split("\n"), 1):
                    if "\ufffd" in ln:
                        bad_chars.append(f"{path}:{i} 含乱码字符 → {ln.strip()[:70]}")

                if not name.endswith(".kt"):
                    continue
                for msg in scan_comments(raw):
                    bad_comments.append(f"{path}:{msg}")
                for msg in scan_continuation(raw):
                    bad_lines.append(f"{path}:{msg}")
                lines = raw.split("\n")
                for no in scan_unclosed_strings(raw):
                    st = lines[no - 1].strip() if 0 < no <= len(lines) else ""
                    bad_strings.append(f"{path}:{no} 这行引号没闭合 → {st[:70]}")

    ok = True
    if bad_chars:
        ok = False
        print("  ✗ 有乱码字符：")
        for b in bad_chars:
            print("     " + b)
    if bad_strings:
        ok = False
        print("  ✗ 有未闭合的字符串：")
        for b in bad_strings:
            print("     " + b)
    if bad_comments:
        ok = False
        print("  ✗ 块注释有问题（Kotlin 的 /* */ 可以嵌套，多半是文档里写了 /*）：")
        for b in bad_comments:
            print("     " + b)
    if bad_lines:
        ok = False
        print("  ✗ 续行写了二元运算符（Kotlin 不允许以 != == && || 开新行）：")
        for b in bad_lines:
            print("     " + b)
    if ok:
        print("  ✓ 通过")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
