#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
人设工坊「装进 App」这条链路的接线检查。

## 为什么需要它

网页打进 APK 之后，有四处是**编译能过、运行不报错、只是什么都不发生**的接缝：

1. 网页调 `AndroidStudio.saveText(...)`，Kotlin 侧方法名改了
   → JS 抛 TypeError，被网页的 try 吞掉 → 点「下载」没反应。
2. WebView 没 addJavascriptInterface("AndroidStudio")
   → `window.AndroidStudio` 是 undefined，网页走浏览器分支，
     而 blob 下载在 WebView 里同样是死的 → 还是没反应。
3. build.gradle 的 copy task 路径写错 → assets 里没有页面 →
   App 里打开是一片白，而构建日志全绿。
4. Manifest 没注册 StudioActivity → startActivity 抛 ActivityNotFoundException，
   被 runCatching 接住 → 只看到一个 toast。

这四种都不会让 CI 变红，也不会在日志里留痕迹。所以在这里逐条对一遍名字。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(ROOT, "tools", "persona_studio.html")
ACT = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app", "ui", "StudioActivity.kt")
PERSONA = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app", "ui", "PersonaActivity.kt")
MANIFEST = os.path.join(ROOT, "app", "src", "main", "AndroidManifest.xml")
GRADLE = os.path.join(ROOT, "app", "build.gradle.kts")

fail = 0


def bad(msg):
    global fail
    fail += 1
    print("  FAIL " + msg)


def ok(msg):
    print("  ok   " + msg)


def read(p):
    if not os.path.exists(p):
        bad("文件不存在：" + os.path.relpath(p, ROOT))
        return ""
    with open(p, encoding="utf-8") as f:
        return f.read()


html = read(HTML)
act = read(ACT)
persona = read(PERSONA)
manifest = read(MANIFEST)
gradle = read(GRADLE)

# ---- 1. 桥的名字两边必须一致 ------------------------------------------------
# 网页调用的对象名 / 方法名
js_obj = re.findall(r"\.?AndroidStudio\.(\w+)\s*\(", html)
js_iface = re.findall(r'typeof\s+window\.AndroidStudio\s*&&\s*typeof\s+window\.AndroidStudio\.(\w+)', html)
kt_iface = re.findall(r'addJavascriptInterface\([^,]+,\s*"(\w+)"\)', act)
# 只认 @JavascriptInterface 标注的方法 —— 它们才是网页能调到的边界。
# 不用 "fun xxx(name: String?)" 这种按参数匹配：无参方法（loadCurrent）会漏，
# 而漏掉的表现是"网页调了、原生没有"，正是这条检查要拦的东西。
kt_methods = re.findall(r'@JavascriptInterface\s*\n\s*fun\s+(\w+)\s*\(', act)

if not kt_iface:
    bad("StudioActivity 里没有 addJavascriptInterface —— 网页拿不到原生桥，点保存没反应")
elif kt_iface[0] != "AndroidStudio":
    bad("JS 接口名是「%s」，网页里用的是 AndroidStudio → 对不上" % kt_iface[0])
else:
    ok('JS 接口名一致：AndroidStudio')

if not kt_methods:
    bad("Bridge 里找不到 @JavascriptInterface 方法 —— 网页会调到一个不存在的方法")
else:
    ok("原生方法：%s" % "、".join(kt_methods))

for m in set(js_obj) | set(js_iface):
    if m not in kt_methods:
        bad("网页调了 AndroidStudio.%s()，但 StudioActivity 里没有这个方法" % m)
if js_obj or js_iface:
    ok("网页侧调用：%s" % "、".join(sorted(set(js_obj) | set(js_iface))))

# ---- 2. 网页必须先判方法存在 ------------------------------------------------
# 直接调不存在的桥方法会抛，而外面裹了 try 就静默 —— 必须先 typeof 判
if "typeof window.AndroidStudio" not in html:
    bad("download() 没有先判 window.AndroidStudio 是否存在 —— 在浏览器里会抛异常，下载直接失效")
else:
    ok("网页先判桥是否存在，浏览器里不受影响")

# ---- 3. 构建时确实复制进 assets ---------------------------------------------
if "syncStudioHtml" not in gradle:
    bad("build.gradle.kts 里没有 syncStudioHtml —— assets 里不会有网页，App 打开是白屏")
else:
    ok("build.gradle.kts 有 syncStudioHtml")
    if "preBuild" not in gradle:
        bad("syncStudioHtml 没有挂到 preBuild —— 只有手动跑才会复制")
    else:
        ok("已挂到 preBuild")
    # 复制源必须真的存在，且指向 tools 里那份
    if not re.search(r'tools[/\\]persona_studio\.html', gradle):
        bad("syncStudioHtml 的源路径看起来不是 tools/persona_studio.html")
    else:
        ok("复制源：tools/persona_studio.html")
if not os.path.exists(HTML):
    bad("tools/persona_studio.html 不存在 —— 构建会失败")

# ---- 4. 页面真的被加载 ------------------------------------------------------
if "file:///android_asset/persona_studio.html" not in act:
    bad("StudioActivity 没有 loadUrl(file:///android_asset/persona_studio.html) —— 打开是白页")
else:
    ok("加载路径：file:///android_asset/persona_studio.html")

if "domStorageEnabled = true" not in act:
    bad("没开 domStorageEnabled —— 网页的 localStorage 失效，改一半退出就全丢")
else:
    ok("domStorageEnabled 已开（localStorage 可用）")

# ---- 5. 三处「静默失效」的接管 ----------------------------------------------
for name, hint in [
    ("onShowFileChooser", "网页「导入 JSON」的 file input 点了没反应"),
    ("onJsAlert", "网页所有 alert 静默消失（比如导入失败的提示）"),
    ("onJsConfirm", "网页的 confirm 永远返回 false，「会覆盖当前内容」点确定也没用"),
]:
    if name not in act:
        bad("StudioActivity 没有实现 %s —— %s" % (name, hint))
    else:
        ok("已实现 %s" % name)

# ---- 6. 预填只看「工坊里有没有内容」，键名必须两边一致 ----------------------
# StudioActivity 里硬编码了网页的 STORE_KEY，用来判断要不要拿当前人设预填。
# 网页改了键名而 Kotlin 没跟上 → 永远判成"没有内容" → **每次打开都覆盖**
# 用户改到一半的草稿；反过来则是永远不预填。两种都不报错。
js_key = re.findall(r'STORE_KEY\s*=\s*"([^"]+)"', html)
kt_key = re.findall(r'getItem\(\\"(\w+)\\"\)', act)
if not js_key:
    bad("网页里找不到 STORE_KEY —— 预填的判据会失效")
elif not kt_key:
    bad("StudioActivity 没有读 localStorage 判断有没有草稿 —— 会每次覆盖用户改到一半的内容")
elif kt_key[0] != js_key[0]:
    bad("STORE_KEY 不一致：网页是「%s」，StudioActivity 里是「%s」→ 预填会覆盖或永不触发"
        % (js_key[0], kt_key[0]))
else:
    ok("预填判据的 STORE_KEY 一致：%s" % js_key[0])

# 预填只在没有草稿时发生，但用户点「载入当前人设」要能强制覆盖
if "if(had)return" not in act:
    bad("预填没有「已有草稿就跳过」的分支 —— 每次打开工坊都会覆盖未保存的编辑")
elif 'val skip = if (force) ""' not in act:
    bad("「载入 App 里正在用的那份」没有强制覆盖分支 —— 用户点了也换不掉旧内容")
else:
    ok("已有草稿时不预填；用户主动点载入时强制覆盖")

# ---- 7. 注册与入口 ----------------------------------------------------------
if "StudioActivity" not in manifest:
    bad("AndroidManifest 没注册 .ui.StudioActivity —— startActivity 直接抛异常")
else:
    ok("Manifest 已注册")

if "StudioActivity::class.java" not in persona:
    bad("PersonaActivity 里没有打开工坊的入口 —— 用户找不到这一页")
else:
    ok("入口在人设页")

print()
if fail:
    print("人设工坊接线：%d 处问题" % fail)
    sys.exit(1)
print("人设工坊接线：网页 ↔ 原生桥 ↔ 构建 ↔ 入口，四处一致")
