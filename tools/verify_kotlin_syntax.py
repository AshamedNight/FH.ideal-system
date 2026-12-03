#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Kotlin「本机查不出、CI 必报」的语法陷阱静态检查。

## 为什么需要

2026-12-03 CI 红在一个字面上很蠢的地方：

    val has = { vararg kw: String -> kw.any { q.contains(it) } }

Kotlin 的 lambda 参数**不支持 vararg**（也不允许只写类型不写名字）。
编译器给的是 "Expecting an element" + 一连串 "Too many arguments for invoke"，
指向的全是后面几行的调用点，看着像别的地方坏了。

本机没有 JDK，跑不了 kotlinc，precheck 的 22 步也全是"语义/一致性"检查，
**没有一步看语法**。于是这类错误只能等 CI 跑完三轮才发现。

## 为什么是这五条

只收「零误报、且中文环境下真实高发」的：

1. `{ vararg …`          —— lambda 里写 vararg（本次踩的）。
2. `for (x : list)`      —— Java 习惯。Kotlin 的 for 只认 `in`，冒号必错。
3. `if (x = y)`          —— 赋值当判断。Kotlin 的赋值是语句不是表达式，
                             写在 if 条件里一定是手滑（`if (f(x = 1))` 命名参数不会命中，
                             因为这里要求 `if (` 后面紧邻标识符和等号）。
4. 代码区出现全角标点     —— 中文输入法下把 `(` 打成 `（`。这条只在
                             **去掉字符串和注释之后**检查，所以中文文案不会误报。
5. `$label还没发过消息`   —— 第二轮的 CI 错误。汉字是 Unicode 字母，会被当成
                             标识符的一部分，于是去找 `label还没发过消息` 这个变量。
                             `$label：` 是安全的（全角冒号不是标识符字符），
                             只有紧跟汉字才中招 —— 而它长得完全不像错误。
                             这条必须看**字符串内容**，否则注释里写一个示例都会报。

刻意不收的：smart cast 失败、类型不匹配、未解析引用 —— 那些要类型信息，
正则假装能查就是自欺，真查要靠 CI。本轮另外两个错（`addView` 不在 ViewGroup
作用域里、`lineSpacingExtra` 是 val）都属于这一类，脚本查不出来，只能看日志。

## 判定

有命中就非零退出。这是**语法**错误，编译一定失败，不存在"要不要卡"的问题。
"""

import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KT_SRC = os.path.join(ROOT, "app", "src", "main", "java")

RE_VARARG_LAMBDA = re.compile(r"\{\s*vararg\b")
RE_FOR_COLON = re.compile(r"\bfor\s*\([^)]*:[^)]*\)")
RE_IF_ASSIGN = re.compile(r"\bif\s*\(\s*[A-Za-z_]\w*\s*=\s*[^=]")
# `$label还没发过消息`：Kotlin 会把**汉字**当成标识符的一部分（Unicode 字母），
# 于是去找一个叫 `label还没发过消息` 的变量 —— Unresolved reference。
# `$label：` 反而是安全的（全角冒号不是标识符字符），所以只有"紧跟汉字"才中招。
# 中文项目里这个坑几乎必踩，而它长得完全不像错误。
RE_INTERP_CJK = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*[\u4e00-\u9fff]")
FULLWIDTH = "（）；，：？【】｛｝“”！"


def read(path):
    with io.open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def strip_line(raw, stack, sink=None):
    """把一行里「字符串」和「注释」抹掉，只留会参与编译的字符。

    stack 是跨行的状态栈，由调用方持有。四种状态：
        str   普通双引号字符串      block  三引号字符串
        char  Char 字面量           cmt    块注释
        expr  `${…}` 模板表达式 —— 它里面可以**再嵌字符串**：
              `"…${peer.ifEmpty { "（读不到昵称）" }}"` 是合法的 Kotlin。

    sink 收到的是**字符串字面量的纯文本部分**（不含 `${}` 里的代码）。
    `$label还没发过消息` 这条检查必须看字符串内容，但又不能看注释 ——
    注释里写一个错误示例不该被判成错误。

    前两版都在这上面栽过：
      ① 只剥 `//` 行注释 → Kdoc 里的中文标点全被当成代码里的全角符号，一个文件上百条；
      ② 剥了块注释但没处理模板嵌套 → 字符串里的「（」「；」被报成手滑。
    误报比漏报危险：这条检查一旦吵起来，第一个动作就是把它关掉。
    """
    out = []
    i = 0
    n = len(raw)
    while i < n:
        top = stack[-1] if stack else None

        if top == "block":
            at = raw.find('"""', i)
            if at < 0:
                return "".join(out), stack
            i = at + 3
            stack.pop()
            continue
        if top == "cmt":
            at = raw.find("*/", i)
            if at < 0:
                return "".join(out), stack
            i = at + 2
            stack.pop()
            continue
        if top == "char":
            if raw[i] == "\\":
                i += 2
                continue
            if raw[i] == "'":
                stack.pop()
            i += 1
            continue
        if top == "str":
            if raw[i] == "\\":
                i += 2
                continue
            if raw[i] == '"':
                stack.pop()
                i += 1
                continue
            if raw[i:i + 2] == "${":
                stack.append("expr")
                i += 2
                continue
            if sink is not None:
                sink.append(raw[i])
            i += 1
            continue

        # 代码区 / expr 内部
        if raw[i:i + 2] == "//":
            break  # 行注释，后面都不算代码
        if raw[i:i + 2] == "/*":
            stack.append("cmt")
            i += 2
            continue
        if raw[i] == '"':
            if raw[i:i + 3] == '"""':
                stack.append("block")
                i += 3
            else:
                stack.append("str")
                i += 1
            continue
        if raw[i] == "'":
            # Char 字面量：`'，'` 是**合法**的（中文逗号当字符用），别报成手滑。
            stack.append("char")
            i += 1
            continue
        if raw[i] == "{":
            if top == "expr":
                stack.append("expr")
            i += 1
            out.append("{")
            continue
        if raw[i] == "}":
            if top == "expr":
                stack.pop()
            i += 1
            out.append("}")
            continue
        out.append(raw[i])
        i += 1
    return "".join(out), stack


def check_file(path):
    hits = []
    stack = []
    for lineno, raw in enumerate(read(path).splitlines(), 1):
        sink = []
        code, stack = strip_line(raw, stack, sink)
        if not code.strip() and not sink:
            continue
        rel = os.path.relpath(path, ROOT)
        if RE_VARARG_LAMBDA.search(code):
            hits.append((rel, lineno, "lambda 参数不支持 vararg —— 改成局部函数 fun f(vararg x: T)"))
        if RE_FOR_COLON.search(code):
            hits.append((rel, lineno, "for 循环用冒号了 —— Kotlin 是 for (x in list)"))
        if RE_IF_ASSIGN.search(code):
            hits.append((rel, lineno, "if 条件里用了单个 = —— 赋值是语句，不是判断"))
        bad = [c for c in code if c in FULLWIDTH]
        if bad:
            hits.append((rel, lineno, "代码里出现全角 %s（中文输入法手滑）" % "".join(sorted(set(bad)))))
        lit = "".join(sink)
        m = RE_INTERP_CJK.search(lit)
        if m:
            hits.append((rel, lineno, "字符串模板 %s 后面紧跟汉字 —— 汉字会被当成变量名的一部分，"
                                      "要写成 ${…}" % m.group(0)))
    return hits


def main():
    if not os.path.isdir(KT_SRC):
        print("找不到 %s" % KT_SRC)
        return 1

    files = []
    for dirpath, _, names in os.walk(KT_SRC):
        for nm in names:
            if nm.endswith(".kt"):
                files.append(os.path.join(dirpath, nm))

    hits = []
    for p in sorted(files):
        hits.extend(check_file(p))

    if not hits:
        print("  Kotlin 语法陷阱：%d 个文件，0 处（vararg / for 冒号 / if 赋值 / 全角标点 / 插值汉字）" % len(files))
        return 0

    seen = set()
    for rel, lineno, why in hits:
        key = (rel, lineno, why)
        if key in seen:
            continue
        seen.add(key)
        print("  ✗ %s:%d  %s" % (rel, lineno, why))
    print()
    print("语法错误：编译一定失败，修掉再 push。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
