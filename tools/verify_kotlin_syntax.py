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

## 为什么是这六条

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
6. `return@X` 指向不存在的标签 —— 报的是「'return' is not allowed here」+
                             类型不匹配，一个字都不提标签。

刻意不收的：smart cast 失败、类型不匹配、未解析引用 —— 那些要类型信息，
正则假装能查就是自欺，真查要靠 CI。本轮另外两个错（`addView` 不在 ViewGroup
作用域里、`lineSpacingExtra` 是 val）都属于这一类，脚本查不出来，只能看日志。

## 判定

有命中就非零退出。这是**语法**错误，编译一定失败，不存在"要不要卡"的问题。
"""

import bisect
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

# ---- 第 6 条：return@标签 指向一个不存在的标签 ----
#
# `return@X` 的 X 只有一个来源：**外层那个 lambda 的标签**。
# 标签有两种写法 —— 显式 `X@{ … }`，或隐式「把 lambda 传给谁就叫谁」
# （`list.forEach { … }` 里能写 `return@forEach`，与 inline 无关，
#   非 inline 的 `setOnClickListener { return@setOnClickListener }` 也合法）。
#
# 名字对不上时，Kotlin 不会说「标签不存在」，而是把它读成"从名为 X 的函数
# 返回"，于是报的是：
#
#     'return' is not allowed here
#     inferred type is HelpActivity.Knob but String was expected
#
# 两条都不提「标签」，光看日志猜不到根因。
#
# 2026-12-04 真实踩过：`return@boolKnob` 写在一个**传给 Knob(...) 的** lambda
# 里，因为「这段代码本来就在 boolKnob 函数里」就想当然地归它管。
#
# 实现要点：唯一可靠的判据是**花括号嵌套栈** —— 一个 `return@X` 只能指向
# 当前还开着的某一层 lambda。所以这里不查"X 这个名字在文件里出现过没有"
# （`boolKnob(` 当然出现过，那样就漏了），而是扫一遍代码区，给每层 `{`
# 记下它的标签，再看 `return@X` 的 X 在不在栈里。
RE_RETURN_LABEL = re.compile(r"return@(\w+)")

# 这些词后面跟 `{` 是控制块 / 声明块，不是 lambda，没有标签。
KW_NOT_LAMBDA = {
    "if", "else", "when", "try", "catch", "finally", "do", "while", "for",
    "fun", "class", "object", "interface", "init", "constructor", "get", "set",
}
# 这些词后面跟 `(` 不是函数调用（`if (` / `return (` …），拿不到 lambda 标签。
KW_NOT_CALL = {
    "if", "while", "for", "when", "catch", "return", "throw", "is", "as", "in",
}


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
                stack.append("brace")   # 这是 `${…}` 里**真的**花括号，要和 `}` 配对
            i += 1
            out.append("{")
            continue
        if raw[i] == "}":
            if top == "brace":
                stack.pop()
                out.append("}")
            elif top == "expr":
                stack.pop()             # 关掉 `${`。它没有对应的 `{`，不能补一个 `}`
            else:
                out.append("}")
            i += 1
            continue
        out.append(raw[i])
        i += 1
    return "".join(out), stack


def _ident_before(text, pos):
    """从 pos 往前跳过空白读一个标识符，返回 (名字, 起始位置)。"""
    j = pos
    while j > 0 and text[j - 1] in " \t\r\n":
        j -= 1
    end = j
    while j > 0 and (text[j - 1].isalnum() or text[j - 1] == "_"):
        j -= 1
    return text[j:end], j


def _match_open(text, close_pos, open_ch, close_ch):
    """close_pos 指向右括号，返回与之配对的左括号位置（找不到返回 -1）。"""
    depth = 0
    j = close_pos
    while j >= 0:
        c = text[j]
        if c == close_ch:
            depth += 1
        elif c == open_ch:
            depth -= 1
            if depth == 0:
                return j
        j -= 1
    return -1


def _callee_before_paren(text, pos):
    """`(` 前面那个名字 —— 即 lambda 的隐式标签。不是调用就返回 None。"""
    name, start = _ident_before(text, pos)
    if not name or name[0].isdigit() or name in KW_NOT_CALL:
        return None
    prev, _ = _ident_before(text, start)
    if prev == "fun":
        # `fun f() {` 是函数体，不是 lambda —— `return@f` 在这里本来就不合法。
        return None
    return name


def _label_of_brace(text, pos, parens):
    """`text[pos]` 这个 `{` 作为 lambda 时的标签；不是带标签的 lambda 就返回 None。

    None 不会造成漏报 —— 栈里某层是 None 只意味着"这层不能当 return@ 的目标"，
    该报的照样会报。
    """
    j = pos
    while j > 0 and text[j - 1] in " \t\r\n":
        j -= 1
    if j == 0:
        return None
    c = text[j - 1]
    if c == "@":                                   # 显式标签 X@{ … }
        name, _ = _ident_before(text, j - 1)
        return name or None
    if c == ")":                                   # foo(…) { … }
        op = _match_open(text, j - 1, "(", ")")
        return _callee_before_paren(text, op) if op >= 0 else None
    if c == "=":                                   # 命名实参 exec = { … }
        return parens[-1] if parens else None      # 隐式标签是外层调用的名字
    if c in "(,":                                  # postDelayed({ … }) —— 当参数传的
        return parens[-1] if parens else None
    if c.isalnum() or c == "_":                    # foo { … } / else { … }
        name, _ = _ident_before(text, j)
        if not name or name[0].isdigit() or name in KW_NOT_LAMBDA:
            return None
        return name
    return None                                    # `-> {`、`}{` 之类，没有标签


def check_return_labels(text, line_starts):
    """扫一遍代码区，找出指向不存在标签的 `return@X`。返回 [(行号, 标签名)]。"""
    hits = []
    labels = []   # 每层 `{` 的标签（None = 这层不是可命名的 lambda）
    parens = []   # 每层 `(` 的调用名
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "r":
            m = RE_RETURN_LABEL.match(text, i)
            if m and (i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")):
                name = m.group(1)
                if name not in labels:
                    hits.append((bisect.bisect_right(line_starts, i), name))
                i = m.end()
                continue
        if c == "{":
            labels.append(_label_of_brace(text, i, parens))
        elif c == "}":
            if labels:
                labels.pop()
        elif c == "(":
            parens.append(_callee_before_paren(text, i))
        elif c == ")":
            if parens:
                parens.pop()
        i += 1
    return hits


def check_source(text, rel):
    hits = []
    stack = []
    pieces = []
    line_starts = []
    off = 0
    for lineno, raw in enumerate(text.splitlines(), 1):
        sink = []
        code, stack = strip_line(raw, stack, sink)
        line_starts.append(off)
        pieces.append(code)
        off += len(code) + 1
        if not code.strip() and not sink:
            continue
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

    # 标签检查要看跨行结构（lambda 可能跨十几行），所以拼成整段再扫。
    for lineno, name in check_return_labels("\n".join(pieces), line_starts):
        hits.append((rel, lineno, "return@%s 指向的标签不存在 —— 只看外层 lambda 的"
                                  "显式标签（X@{）或调用名（list.foo { … } → foo）" % name))
    return hits


def check_file(path):
    return check_source(read(path), os.path.relpath(path, ROOT))


# ---- 自检 ----
#
# 为什么把自检写进脚本而不是另开一个 verify：这五条全是启发式，改一行就可能
# 从"抓不到"变成"到处报"（或者反过来安静地失效）。真出问题时的表现是
# **0 处命中**，跟"代码很干净"长得一模一样，没人会去看。
# 所以让它每次跑都自己验一遍：每条判据都得有红的例子和绿的例子。
#
# 全部用真实踩过的写法，不要为了好写而简化。
SELFTEST = [
    ("真 bug：return@ 指向本来就写不出标签的函数", """
private fun boolKnob(cfg: Config, read: (Config) -> Boolean) = Knob(
    "k", "l", "开/关", "why", "段",
    now = { if (read(cfg)) "开" else "关" },
    exec = { c, raw ->
        val v = if (raw == "1") true else return@boolKnob "不是开或关"
        null
    },
)
""", 1),

    ("修法：显式标签", """
private fun boolKnob(cfg: Config) = Knob(
    "k", "l", "开/关", "why", "段",
    exec = mk@{ c, raw ->
        val v = if (raw == "1") true else return@mk "不是开或关"
        null
    },
)
""", 0),

    ("调用名当隐式标签", """
fun f() {
    xs.forEach { if (it) return@forEach }
    xs.forEach { run { return@forEach } }
}
""", 0),

    ("接收者名字不是标签（要标签得显式写 out@）", """
fun f() {
    a.forEach { if (it) return@a }
    a.forEach out@{ b.forEach { if (it) return@out } }
}
""", 1),

    ("lambda 当参数传（postDelayed({…})）", """
fun f() {
    h.postDelayed({
        if (!batchActive) return@postDelayed
        runOnUiThread { return@runOnUiThread }
    }, 800)
}
""", 0),

    ("命名实参的 lambda", """
fun f() = Knob(
    "k",
    exec = { c, raw -> if (raw.isEmpty()) return@Knob "空" else null },
)
""", 0),

    ("字符串模板不影响花括号配对（${…} 里还嵌字符串）", """
fun f() {
    h.postDelayed({
        val t = "共 ${n} 条（${m.ifEmpty { "无" }}）：" + xs.joinToString("；")
        val b = buildString { append(t) }
        if (!batchActive) return@postDelayed
    }, 800)
}
""", 0),

    ("控制块没有标签", """
fun f() = when (x) {
    1 -> { return@when 0 }
    else -> 1
}
""", 1),

    ("函数体不是 lambda", """
fun f() {
    if (x) return@f
}
""", 1),

    ("注释和字符串里的 return@ 不算", """
fun f() {
    // return@nope 这里只是说明
    /* return@nope 也是说明 */
    val s = "return@nope"
    val c = '"'
}
""", 0),
]


def selftest():
    bad = 0
    for name, src, want in SELFTEST:
        got = len(check_source(src, "<selftest>"))
        if got != want:
            bad += 1
            print("  ✗ 自检失败：%s —— 期望 %d 处，实际 %d 处" % (name, want, got))
            for rel, lineno, why in check_source(src, "<selftest>"):
                print("      %d: %s" % (lineno, why))
    return bad


def main():
    if selftest():
        print()
        print("判据自身坏了（不是代码坏了）—— 先修 tools/verify_kotlin_syntax.py，别急着改业务代码。")
        return 1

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
        print("  Kotlin 语法陷阱：%d 个文件，0 处（vararg / for 冒号 / if 赋值 / 全角标点 / 插值汉字 / return@标签）"
              % len(files))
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
