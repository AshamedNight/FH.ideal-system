#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
引用完整性体检（搬自达尔文 3.0 的 `darwin.py check`，四条里我们缺的那条）。

## 为什么这条值得单独做

别的检查验的是"逻辑对不对"，这条验的是**"被引用的东西还在不在"**。
它坏掉时没有任何症状：

- 脚本改名 → precheck 里那一步变成"文件不存在"，但如果写成 `[ -f ] && python`，
  它会安静地跳过。你以为检查过了，其实那一步早就没了。
- assets 里的文件改名 → 编译全过，装到手机上一点才崩，日志里只有 `FileNotFoundException`。
- 工具之间互相 import → 改名后 `ImportError`，而平时根本不会跑到那个分支。

达尔文的表述是「引用的文件在不在」。它自己是给 skill 做体检，我们这边
对应的三类接缝是：precheck → 脚本、Kotlin → assets、脚本 → 脚本。

## 只查"能不能找到"，不查"内容对不对"

内容对不对是各个 verify_* 的事。这条只管"路径还在不在"——
管得越窄越不会误报，而误报一次就没人再看它了。
"""
import ast
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
PRECHECK = os.path.join(TOOLS, "precheck.sh")
ASSETS = os.path.join(ROOT, "app", "src", "main", "assets")
MAIN = os.path.join(ROOT, "app", "src", "main", "java")

# 构建期才生成的东西。仓库里没有是正常的，不能报。
GENERATED = {
    "persona_studio.html",   # build.gradle.kts 的 syncStudioHtml 从 tools/ 复制
}

fail = 0


def bad(msg):
    global fail
    fail += 1
    print("  FAIL " + msg)


def ok(msg):
    print("  ok   " + msg)


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


# ---- 1. precheck 里点名的每个脚本都得在 ------------------------------------
refs = sorted(set(re.findall(
    r"(?:python\s+|bash\s+)?(tools/[A-Za-z0-9_./-]+\.(?:py|sh|json|html))", read(PRECHECK))))
missing = [r for r in refs if not os.path.exists(os.path.join(ROOT, r))]
if missing:
    for m in missing:
        bad("precheck 引用了 %s，但文件不在 —— 这一步会静默跳过" % m)
else:
    ok("precheck 引用的 %d 个文件都在" % len(refs))

# ---- 2. Kotlin 里 assets.open("字面量") 必须在 assets 下 ---------------------
lit = set()
for dirpath, _dirs, files in os.walk(MAIN):
    for fn in files:
        if not fn.endswith(".kt"):
            continue
        src = read(os.path.join(dirpath, fn))
        # 只取纯字面量：含 $ 的是运行时拼的，静态查不到，跳过
        for m in re.findall(r'assets\.open\("([^"$]+)"\)', src):
            lit.add((m, fn))
if not lit:
    bad("一个 assets.open 字面量都没扫到 —— 解析规则和源码对不上了")
else:
    miss = [(p, f) for p, f in lit if not os.path.exists(os.path.join(ASSETS, p))]
    if miss:
        for p, f in miss:
            bad("%s 里 assets.open(\"%s\")，但 assets 下没有这个文件" % (f, p))
    else:
        ok("Kotlin 里 %d 处 assets 引用都在" % len(lit))

# ---- 3. 脚本里的 HERE / "xxx" 路径 -----------------------------------------
# 必须走 AST，不能拿正则扫源码：这个脚本自己第一版就栽在这上面 ——
# 文档字符串里那句示例 `HERE / "xxx"` 被当成了真实引用，报了一个不存在的路径。
# 字符串里的路径是给人看的，只有代码里的 `HERE / "x"` 才会在运行时去找文件。
hits = []
for fn in sorted(os.listdir(TOOLS)):
    if not fn.endswith(".py"):
        continue
    try:
        tree = ast.parse(read(os.path.join(TOOLS, fn)))
    except SyntaxError:
        continue
    for node in ast.walk(tree):
        if not isinstance(node, ast.BinOp) or not isinstance(node.op, ast.Div):
            continue
        left, right = node.left, node.right
        if isinstance(left, ast.Name) and left.id == "HERE" and isinstance(right, ast.Constant) \
                and isinstance(right.value, str):
            hits.append((fn, right.value))
if hits:
    miss = [(f, p) for f, p in hits if not os.path.exists(os.path.join(TOOLS, p))]
    if miss:
        for f, p in miss:
            bad("%s 里 HERE / \"%s\"，但那个文件/目录不在" % (f, p))
    else:
        ok("脚本里的 %d 处 HERE 路径都在" % len(hits))

# ---- 4. 脚本之间 import 的本地模块 ----------------------------------------
local = {fn[:-3] for fn in os.listdir(TOOLS) if fn.endswith(".py")}
stdlib = getattr(__import__("sys"), "stdlib_module_names", frozenset())
bad_imports = []
for fn in sorted(os.listdir(TOOLS)):
    if not fn.endswith(".py"):
        continue
    try:
        tree = ast.parse(read(os.path.join(TOOLS, fn)))
    except SyntaxError as e:
        bad("%s 有语法错误：%s" % (fn, e))
        continue
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names = [node.module.split(".")[0]]
        for n in names:
            if n in local or n in stdlib or n in ("__future__",):
                continue
            # 项目外的一律当第三方——本项目 tools 只用标准库，出现了就是打错字
            bad_imports.append((fn, n))
if bad_imports:
    for f, n in bad_imports:
        bad("%s 里 import %s —— 既不是标准库，也不是 tools/ 下的模块" % (f, n))
else:
    ok("脚本之间 import 的模块都在（tools/ 内或标准库）")

print()
if fail:
    print("  引用体检：%d 处指向不存在的东西" % fail)
    raise SystemExit(1)
print("  引用体检：全部路径存在的")
