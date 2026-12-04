#!/usr/bin/env python3
"""
问答助手的接缝检查。

## 为什么需要

这一页有三处「两边各写一份字符串」的地方，错了都不报错、只是静默失效：

1. **跳转段名**。助手给出的建议里带一个段标题，点「看设置」要靠它滚到那一段。
   标题写错一个字，跳转就是"点了没反应" —— 而这种错 precheck 的其它步骤看不见，
   CI 也编得过（字符串对不上不是语法错）。
2. **EXTRA_FOCUS 常量**。两个 Activity 各引一次，改名字只改一边 → 跳转永远不带参数。
3. **入口三件套**：Manifest 声明、layout 里的按钮、`findViewById` 接线。
   少任何一处，按钮要么不显示、要么点了崩。

## 判据

段名集合不写死在脚本里 —— 直接从 `SettingsActivity.kt` 的 `section("…")` 调用里读。
两边改一边就红，而不是"脚本里那份也一起忘了改"。
"""
import io
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
UI = os.path.join(HERE, "..", "app", "src", "main", "java", "com", "autoreply", "app", "ui")
MAIN = os.path.join(HERE, "..", "app", "src", "main")


def read(p):
    return io.open(p, encoding="utf-8").read()


def split_top_args(s):
    """按顶层逗号切参数：字符串里、括号里、lambda 里的逗号都不算。"""
    out, buf = [], []
    depth = 0
    in_str = in_char = esc = False
    for c in s:
        if in_str:
            buf.append(c)
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if in_char:
            buf.append(c)
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == "'":
                in_char = False
            continue
        if c == '"':
            in_str = True
            buf.append(c)
        elif c == "'":
            in_char = True
            buf.append(c)
        elif c in "([{":
            depth += 1
            buf.append(c)
        elif c in ")]}":
            depth -= 1
            buf.append(c)
        elif c == "," and depth == 0:
            out.append("".join(buf).strip())
            buf = []
        else:
            buf.append(c)
    if "".join(buf).strip():
        out.append("".join(buf).strip())
    return out


def calls(src, name):
    """取 `name(` 之后配对括号里的内容，逐处产出。**跳过 `fun name(` 的定义处**
    —— 那里第一个参数是 `key: String`，会被当成"读不出字符串"误报。"""
    res = []
    i = 0
    needle = name + "("
    while True:
        i = src.find(needle, i)
        if i < 0:
            return res
        if src[max(0, i - 4):i] == "fun ":
            i += len(needle)
            continue
        j = i + len(needle)
        depth = 1
        in_str = in_char = esc = False
        start = j
        while j < len(src) and depth > 0:
            c = src[j]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
            elif in_char:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == "'":
                    in_char = False
            elif c == '"':
                in_str = True
            elif c == "'":
                in_char = True
            elif c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
            j += 1
        res.append(src[start:j - 1])
        i = j


def section_titles(settings):
    return {m.group(1) for m in re.finditer(r'section\("([^"]+)"\)', settings)}


def extract_section_arg(args, kind):
    """
    intKnob(key, label, range, why, section, lo, hi, read, write) → 第 5 个
    boolKnob(key, label, why, section, read, write)             → 第 4 个
    位置错一位就会读到别的参数，所以这里顺便校验一下类型（应该是字符串字面量）。
    """
    idx = 4 if kind == "intKnob" else 3
    if len(args) <= idx:
        return None
    a = args[idx]
    m = re.fullmatch(r'"([^"]*)"', a)
    return m.group(1) if m else None


def main():
    fails = []
    help_src = read(os.path.join(UI, "HelpActivity.kt"))
    set_src = read(os.path.join(UI, "SettingsActivity.kt"))
    main_src = read(os.path.join(UI, "MainActivity.kt"))
    manifest = read(os.path.join(MAIN, "AndroidManifest.xml"))
    layout = read(os.path.join(MAIN, "res", "layout", "activity_main.xml"))
    cfg = read(os.path.join(HERE, "..", "app", "src", "main", "java", "com",
                            "autoreply", "app", "core", "AppConfig.kt"))

    print("== 1. 建议里的段标题，设置页里真的存在 ==")
    titles = section_titles(set_src)
    if not titles:
        fails.append("没能从 SettingsActivity 里读到任何 section(\"…\")")
    checked = 0
    for kind in ("intKnob", "boolKnob"):
        for body in calls(help_src, kind):
            args = split_top_args(body)
            sec = extract_section_arg(args, kind)
            if sec is None:
                fails.append(f"{kind} 的 section 位置读不出字符串（参数位置可能改了）")
                continue
            checked += 1
            if sec not in titles:
                fails.append(f"「{sec}」不是设置页的段标题（跳过去会滚到空白）")
    print(f"  ✓ 检查了 {checked} 个键的跳转目标" if checked else "  ✗ 一个键都没解析到")

    print()
    print("== 2. 跨页常量与入口 ==")
    # 这一项必须用词边界：`R.id.btn_help_missing` 里也含有 `R.id.btn_help`，
    # 用 `in` 判断的话，接线写错了照样绿（这个假绿当场踩过一次）。
    if re.search(r"R\.id\.btn_help\b", main_src):
        print("  ✓ 首页接线 btn_help")
    else:
        fails.append("首页接线 btn_help")

    for src, label, needle in [
        (set_src, "SettingsActivity 定义 EXTRA_FOCUS", 'const val EXTRA_FOCUS = "focus_section"'),
        (manifest, "Manifest 声明 HelpActivity", 'android:name=".ui.HelpActivity"'),
        (layout, "首页有 btn_help 按钮", 'android:id="@+id/btn_help"'),
        (main_src, "首页能打开它", "HelpActivity::class.java"),
        (cfg, "独立 Key 的兜底 getter", "val helpEffectiveBaseUrl: String get()"),
    ]:
        if needle in src:
            print(f"  ✓ {label}")
        else:
            fails.append(label)

    # 同样要词边界：`SettingsActivity.EXTRA_FOCUS_X` 里也含 `SettingsActivity.EXTRA_FOCUS`
    if re.search(r"SettingsActivity\.EXTRA_FOCUS\b", help_src):
        print("  ✓ HelpActivity 用它带参数")
    else:
        fails.append("HelpActivity 用它带参数")

    # 设置页里必须真的读 EXTRA_FOCUS，否则前面那些都是摆设
    if "getStringExtra(EXTRA_FOCUS)" not in set_src:
        fails.append("SettingsActivity 没有读 EXTRA_FOCUS（跳转参数没人接）")
    else:
        print("  ✓ 设置页真的读了 EXTRA_FOCUS")

    if fails:
        print()
        for f in fails:
            print("  ✗ " + f)
        print()
        print("✗ 问答助手的接缝断了 —— 这类错编译过得去，装上去才发现点不动。")
        return 1
    print()
    print("✓ 问答助手接线完整：段名对得上、入口三件套齐、跳转参数有人接")
    return 0


if __name__ == "__main__":
    sys.exit(main())
