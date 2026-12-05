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
        (cfg, "独立 Key 的兜底 getter", "val helpEffectiveBaseUrl: String"),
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

    print()
    print("== 3. 回退链是三级：设置页 → 出包内置 → 主模型配置 ==")
    # 只查"getter 存在"会漏掉后面两级被删：那时它会静默变成
    # "没填就是空串"，用户看到的是"还没配模型"，而设置页明明填了主配置。
    for name, bc, fallback in [
        ("helpEffectiveBaseUrl", "BuildConfig.HELP_BASE_URL", "llmBaseUrl"),
        ("helpEffectiveKey", "BuildConfig.HELP_API_KEY", "llmApiKey"),
        ("helpEffectiveModel", "BuildConfig.HELP_MODEL", "llmModel"),
    ]:
        i = cfg.find("val " + name)
        if i < 0:
            fails.append(f"{name} 不见了")
            continue
        # 只取这个属性的定义（到下一个 val 或文件尾），别看整份文件 ——
        # 同一个词在别的 getter 里出现，会让这条判据变成永远绿。
        j = cfg.find("\n    val ", i + 5)
        body = cfg[i:j if j > i else i + 400]
        if bc in body and fallback in body and "ifBlank" in body:
            print(f"  ✓ {name}：填了用填的，没填用内置，再没有才回退")
        else:
            fails.append(f"{name} 的回退链缺一环（内置 {bc} 或回退 {fallback}）")

    print()
    print("== 4. 出包注入口：buildConfigField 真的生成了 ==")
    # 这几项错了不是"接缝断"，是**编译不过**（Unresolved reference BuildConfig），
    # 但那要等一轮 CI。buildConfig 开关在 AGP 8 默认是关的，最容易漏。
    gradle = read(os.path.join(HERE, "..", "app", "build.gradle.kts"))
    if re.search(r"buildConfig\s*=\s*true", gradle):
        print("  ✓ buildFeatures { buildConfig = true }")
    else:
        fails.append("build.gradle.kts 没开 buildConfig（AGP 8 默认关，三处 buildConfigField 会被静默忽略）")
    for name in ("HELP_BASE_URL", "HELP_API_KEY", "HELP_MODEL"):
        # 必须逐项查 localSecret("{name}")。只查"文件里有 localSecret" 是不够的：
        # 其中一个被改成写字面量（真 Key）时，另外两个还在调 localSecret，
        # 那条判据照样绿 —— 而这一处正好是最不该写死的地方。
        if f'buildConfigField("String", "{name}", "\\"${{localSecret("{name}")}}\\"")' in gradle:
            print(f"  ✓ 注入了 {name}（值来自 localSecret）")
        elif f'buildConfigField("String", "{name}"' in gradle:
            fails.append(f"{name} 没有走 localSecret —— 值可能被写死在 build.gradle.kts 里")
        else:
            fails.append(f"build.gradle.kts 没有 buildConfigField {name}")
    if "localSecret(" in gradle:
        print("  ✓ 值来自 local.properties / 环境变量，不写在仓库里")
    else:
        fails.append("没有 localSecret()：值会变成写死在 build.gradle.kts 里（公开仓库 + 明文 APK）")

    # Gradle Kotlin DSL 里 `java` 是 java 插件注册的**扩展访问器**，不是包名。
    # 写 `java.util.Properties()` 会报 `Unresolved reference: util`，连带 `load`
    # 也解析不了 —— CI #151 就这么红的，而本地没 JDK 看不见。要写 import。
    #
    # 必须先剥注释：这条判据的解释文字里就写着 `java.util.Properties()`，
    # 不剥的话它会被自己的说明文喂饱，永远是红的（这个坑这已经是第 N 次）。
    code = "\n".join(l for l in gradle.splitlines() if not l.strip().startswith("import "))
    code = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
    code = re.sub(r"(?<!:)//[^\n]*", "", code)
    if re.search(r"(?<![\w.$])java\.(util|io|net|text|time|nio)\b", code):
        fails.append("build.gradle.kts 里用了 java.xxx 前缀（撞 Gradle 的 java 扩展，编译报 Unresolved reference）")
    else:
        print("  ✓ 脚本里没有裸的 java.xxx 前缀（要写 import）")

    print()
    print("== 5. 助手能看见现场（不然它只能背通用排查顺序） ==")
    # 这一段查的是"有没有真的把现场喂进去"。断掉不会报错，只会让回答
    # 悄悄退回"可能是设置问题，请检查一下"那种话术 —— 最难发现的一类退化。
    cap = read(os.path.join(HERE, "..", "app", "src", "main", "java", "com",
                            "autoreply", "app", "capture", "CaptureService.kt"))
    if "private const val LOG_RING" in cap:
        print("  ✓ 日志缓冲有独立容量（界面 4 条、助手 30 条）")
    else:
        fails.append("CaptureService 没有 LOG_RING：缓冲还是只留 4 条，助手看不到历史")
    if "autoLog.take(4)" in cap:
        print("  ✓ 界面那 4 条没被改多（多了会挤掉面板）")
    else:
        fails.append("recentNotes() 不再只取 4 条 —— 首页面板会被日志撑开")
    if "fun noteHistory(" in cap and "fun liveSnapshot(" in cap:
        print("  ✓ 对外给了 noteHistory / liveSnapshot")
    else:
        fails.append("CaptureService 没给 noteHistory / liveSnapshot")
    for token in ("demoActive", "batchActive", "lastFillAt"):
        if token not in cap[cap.find("fun liveSnapshot("):cap.find("fun liveSnapshot(") + 900]:
            fails.append(f"liveSnapshot 没带 {token}（现场就少一块）")
    if "svc.noteHistory(" in help_src and "svc.liveSnapshot()" in help_src:
        print("  ✓ 提示词里真的读了现场")
    else:
        fails.append("HelpActivity 没把 noteHistory / liveSnapshot 拼进提示词（接口给了但没用）")
    # 开关数量必须数出来。写死数字的代价是：新增一项后它还在说"14 个"，
    # 然后照着 14 条去回答 —— 这正是这轮发现的那个过时知识。
    if "${Feature.values().size} 个插件开关" in help_src:
        print("  ✓ 开关数量是数出来的，不是抄的")
    else:
        fails.append("提示词里的开关数量写死了（新增开关后它会答错）")
    # 「永远不会替你点发送」在加了演示之后就是假的，模型会自相矛盾。
    if "永远不会替你点发送" in help_src:
        fails.append("提示词还写着「永远不会替你点发送」，但有「全自动演示」了")
    elif "全自动演示" in help_src:
        print("  ✓ 提示词承认「全自动演示」这个例外")
    else:
        fails.append("提示词没提「全自动演示」—— 用户问到它，模型只能说不知道")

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
