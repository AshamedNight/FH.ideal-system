#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
应用内更新：设备自己去中转问、自己下、自己弹系统安装。

## 为什么是这条路

发版一直是「push → CI 出包 → 电脑上下载 → 一台一台 adb 装」。换到第三台设备之后，
最贵的已经不是写代码，是**把包送到那台手机上**。

三条通道各自的问题：

  · 设备直连 GitHub Releases —— 手机能不能连 GitHub 是不确定的（国内网络、没挂代理）。
    而"更新功能有时候连不上"的结局是：用户回到手动装包，功能等于没做；
  · 自己搭个下载站 —— 又多一个要维护的东西，而且它和已有的中转重复；
  · **走已有的中转** —— 中转本来就天天在连（不连就生成不了回复）。
    于是「能生成回复」和「能拿到新版本」合成同一个前提，少一个变量。
    中转那台机器（Termux / 电脑）连一次就够，所有手机都不用连。

## 判据守什么

1. 更新地址**不新增配置项**：从 `reportUrl`（`.../v1/beat`）推同目录的
   `.../v1/update`，分发版再兜到 relayUrl。多一个手填地址就多一处
   「心跳通了、更新 404」，而且只在升级那一刻才发现；
2. 下载**先写 `.part`、校验通过才改名**：半包留在正式文件名上，
   安装时报「解析包时出现问题」，而那个报错完全不提"文件是残缺的"；
3. 校验**三个都要**：字节数、SHA-256、文件非空。只对 sha256 的话，
   服务端没给 sha256 时（手放的包）就等于不校验；
4. 安装走 **content:// + 一次授权**，不许 `file://`（Android 7 起直接抛异常）；
   provider 只肯递 `filesDir/update` 下的 `.apk`，且拒绝路径穿越；
5. **"自动点安装"三层闸**：用户开关（默认关）+ 刚发起过安装的 3 分钟窗口 +
   安装器包名；按钮白名单里**绝不能有「取消」**；
6. 这道分支必须排在 `isTarget` **之前** —— 安装器的包名永远不是目标平台，
   放后面等于永远不执行，而症状和"开关没开"一模一样；
7. 中转：`/v1/update` 给完整信息、`/v1/update/apk` 流式发文件；
   缓存键要含 `update.json` 的戳，否则改完说明一直读到旧的；
8. CI 每次构建都出 `update.json`，并且**与 APK 一起上传** ——
   漏了它 Release 页面上只有 APK，中转永远拉不到版本信息。
"""
import os
import re

ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")
CFG = os.path.join(J, "core", "AppConfig.kt")
UPD = os.path.join(J, "core", "update", "UpdateChecker.kt")
PROV = os.path.join(J, "core", "update", "ApkProvider.kt")
CS = os.path.join(J, "capture", "CaptureService.kt")
SET = os.path.join(J, "ui", "SettingsActivity.kt")
MAN = os.path.join(ROOT, "app", "src", "main", "AndroidManifest.xml")
RELAY = os.path.join(ROOT, "relay", "relay.js")
CI = os.path.join(ROOT, ".github", "workflows", "build.yml")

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


def strip_comments(src):
    """去掉 // 与 /* */（保留字符串里的 `//`，例如 URL）。"""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for line in src.splitlines():
        i = line.find("//")
        # URL 里的 `//` 前面必有 `:`（http://），不是注释
        if i > 0 and line[i - 1] == ":":
            i = -1
        out.append(line if i < 0 else line[:i])
    return "\n".join(out)


def block_after(text, anchor, opener="{", closer="}"):
    """从 anchor 之后第一处 opener 起，按配对切出整块（含括号）。"""
    i = text.find(anchor)
    if i < 0:
        return ""
    j = text.find(opener, i + len(anchor))
    if j < 0:
        return ""
    depth = 0
    k = j
    while k < len(text):
        if text[k] == opener:
            depth += 1
        elif text[k] == closer:
            depth -= 1
            if depth == 0:
                return text[j:k + 1]
        k += 1
    return ""


def func_body(src, name):
    """按 `fun name(` 定位函数体（只认带名字的，表达式体返回空）。

    **起点必须从匹配的末尾开始找 `{`**，不能像旧写法那样把单字符当 anchor：
    `block_after(src, "a")` 里那个 "a" 会在文件最前面的 `package` 里就命中，
    于是切出来的是"从 package 那一行到某处"的一大块 —— 里面什么都有，
    所有判据都恒真（U11 反向验证抓到的）。
    """
    m = re.search(r"(?:private\s+)?fun\s+" + re.escape(name) + r"\s*\(", src)
    if not m:
        return ""
    j = src.find("{", m.end())
    if j < 0:
        return ""
    depth = 0
    k = j
    while k < len(src):
        if src[k] == "{":
            depth += 1
        elif src[k] == "}":
            depth -= 1
            if depth == 0:
                return src[j:k + 1]
        k += 1
    return ""


cfg = strip_comments(read(CFG))
upd = strip_comments(read(UPD))
prov = strip_comments(read(PROV))
cs = strip_comments(read(CS))
sett = strip_comments(read(SET))
man = read(MAN)
relay = strip_comments(read(RELAY))
ci = read(CI)

# ---------------------------------------------------------------- 1. 地址推导
print("== 1. 更新地址从已有的上报地址推，不新增一个手填项 ==")
m = re.search(r"val\s+updateUrl\s*:\s*String", cfg)
if not m:
    bad("AppConfig 里没有 updateUrl：设备不知道该去哪儿问版本")
else:
    # anchor 必须是**完整的声明**，不能是单个字符：
    # block_after 内部是「从 anchor 第一次出现处往后找 {」，
    # 传 "v" 会从文件开头随便一个 v 开始找，切出来的块跟这个 getter 无关 ——
    # 那条判据就变成恒真的（U1 反向验证抓到的）。
    body = block_after(cfg, "val updateUrl: String", "{", "}")
    if 'endsWith("/v1/beat")' not in body:
        bad("updateUrl 不是从 `.../v1/beat` 推的：分发方要多填一个地址，"
            "必然出现「心跳通了、更新 404」")
    elif "removeSuffix(\"beat\")" not in body:
        bad("updateUrl 没把 beat 换成 update（拼出来的还是心跳地址）")
    elif "relayUrl" not in body and "activeRelayUrl" not in body:
        bad("updateUrl 没有从 relayUrl 兜底：分发版一旦不开上报，就永远没有更新源")
    else:
        ok("updateUrl = 上报口的邻居，分发版再兜到 relayUrl（activeRelayUrl）")

if "if (!distributionEnabled && explicit.isNotEmpty()) return explicit" not in cfg:
    bad("开发版手填的更新地址没有被优先采用（本机联调没法指向别的机器）")
else:
    ok("开发版可以手填更新地址，分发版忽略")

# ---------------------------------------------------------------- 2. 下载原子性
print("== 2. 下载：.part + 三重校验 + 才改名 ==")
dl = func_body(upd, "download")
if not dl:
    bad("没有 download()：检查得到新版却下不下来，等于没做")
else:
    if ".apk.part" not in dl:
        bad("直接往正式文件名里写：下到一半断了，下一次安装报「解析包时出现问题」，"
            "而且那个错完全不提文件是残缺的")
    elif "renameTo(apk)" not in dl:
        bad("下完没有改名这一步（.part 永远装不了）")
    else:
        ok("先写 .part、校验通过才 rename")
    for token, why in (
        ("written != latest.size", "字节数与服务端给的大小不一致"),
        ("written <= 0L", "下到 0 字节"),
    ):
        if token not in dl:
            bad("download 没查「%s」：坏包会一路走到安装，报错却说不出原因" % why)
    # SHA-256 这条要查**完整条件**，不许只查子串：
    # `if (false && digest != sha)` 里那个子串照样在，判据会绿（U3 抓到过）。
    if not re.search(
        r"if\s*\(\s*latest\.sha256\.isNotEmpty\(\)\s*&&\s*"
        r"digest\.lowercase\(\)\s*!=\s*latest\.sha256\s*\)", dl
    ):
        bad("download 没有「服务端给了 sha256 就核一遍」的判断：内容被换过也照装")
    if all(t in dl for t in ("written != latest.size", "written <= 0L")) and re.search(
        r"if\s*\(\s*latest\.sha256\.isNotEmpty\(\)\s*&&\s*"
        r"digest\.lowercase\(\)\s*!=\s*latest\.sha256\s*\)", dl
    ):
        ok("大小 / SHA-256 / 非空 三个都校验")
    if "latest.sha256.isNotEmpty()" not in dl:
        bad("没有「服务端没给 sha256 就跳过校验」的分支：手放的包（没有 json）"
            "会被判成校验失败，永远装不上")
    elif "latest.size > 0" not in dl:
        bad("没有「服务端没给 size 就不比对」的分支（同上）")
    else:
        ok("服务端没给 size/sha256 时不会误判成坏包")

# ---------------------------------------------------------------- 3. 安装通道
print("== 3. 安装：content:// + 一次性授权，不碰 file:// ==")
inst = func_body(upd, "install")
if not inst:
    bad("没有 install()")
else:
    if "content://${ctx.packageName}.apk/update/" not in inst:
        bad("安装用的不是 content://（Android 7 起 file:// 直接抛 FileUriExposedException）")
    elif "FLAG_GRANT_READ_URI_PERMISSION" not in inst:
        bad("没给读权限：安装器打开时报「无法读取安装包」，看着像包坏了")
    elif "application/vnd.android.package-archive" not in inst:
        bad("MIME 类型不对：系统会拿别的应用去「打开」这个文件")
    else:
        ok("content:// + 读权限 + package-archive")
    if "canInstall(ctx)" not in inst:
        bad("安装前没问「允许安装未知应用」：没授权时 startActivity 什么都不会发生，"
            "用户只会看到「点了没反应」")
    else:
        ok("先问可不可以装，再跳")
    if "installStartedAt" not in inst:
        bad("安装前没记时间窗：读屏那边没法判断这个安装界面是不是我们要的")

if "canRequestPackageInstalls()" not in upd:
    bad("canInstall 没查 canRequestPackageInstalls：Android 8+ 每台机器都要单独授权")
else:
    ok("canInstall 查的是 canRequestPackageInstalls")

print("== 4. provider：只递 update/ 下的 .apk，拒绝穿越 ==")
if "filesDir, \"update\"" not in prov:
    bad("provider 没限定在 filesDir/update：等于给了个通用文件外泄通道")
elif 'endsWith(".apk"' not in prov:
    bad("provider 没限定 .apk 后缀")
elif "canonicalPath" not in prov:
    bad("provider 没做路径穿越判断（`..` 能穿出目录）")
elif "MODE_READ_ONLY" not in prov:
    bad("provider 不是只读打开")
else:
    ok("provider：目录 + 后缀 + canonicalPath + 只读，四道都有")

if "content://${ctx.packageName}.apk/update/" in inst and 'authorities="${applicationId}.apk"' not in man:
    bad("manifest 里的 provider authorities 和代码拼的 URI 对不上 —— 安装器会报"
        "「找不到数据源」")
elif 'android:grantUriPermissions="true"' in man and 'android:exported="false"' in man:
    ok("manifest：authorities 用 ${applicationId}，exported=false + grantUriPermissions")
else:
    bad("provider 的 exported / grantUriPermissions 没设：要么别的 App 读得到，"
        "要么我们递出去也读不到")

if "REQUEST_INSTALL_PACKAGES" not in man:
    bad("缺 REQUEST_INSTALL_PACKAGES：连「允许安装未知应用」那一页都打不开")
else:
    ok("声明了 REQUEST_INSTALL_PACKAGES")

# ---------------------------------------------------------------- 5. 自动点安装
print("== 5. 自动点「安装」：三层闸，且白名单里没有「取消」==")
m = re.search(r"INSTALL_BUTTON_TEXTS\s*=\s*listOf\(([^)]*)\)", upd)
if not m:
    bad("没有按钮白名单（INSTALL_BUTTON_TEXTS）")
else:
    bag = m.group(1)
    if "取消" in bag:
        bad("白名单里有「取消」：认错窗口时会把用户刚点的那次安装整个作废")
    elif "安装" not in bag:
        bad("白名单里没有「安装」")
    else:
        ok("白名单只有前进方向的词，没有「取消」")

# 默认值必须是 false：去点**别人的界面**这件事，要用户自己打开才发生
if "KEY_UPDATE_AUTO_INSTALL, false" not in cfg:
    bad("「装的时候自动点安装」默认不是 false：去点别人的界面必须用户自己开")
else:
    ok("自动点安装默认关")

tap = func_body(cs, "tryTapInstallerOnce")
if not tap:
    bad("CaptureService 里没有 tryTapInstallerOnce")
else:
    if "shouldTapInstaller" not in tap:
        bad("没有时间窗：系统任何一次弹框都会被当成安装界面去点")
    if "isInstallerPackage" not in tap:
        bad("没验安装器包名")
    if "ACTION_CLICK" not in tap:
        bad("没有节点点击")
    if "tapAt" not in tap:
        bad("节点不响应点击时没有退路（有些 ROM 的按钮不吃 ACTION_CLICK）")
    if "markInstallerTapped" not in tap:
        bad("没有「只点一次」的标记：等着的时候会一直点")
    if all(t in tap for t in ("shouldTapInstaller", "isInstallerPackage",
                              "ACTION_CLICK", "markInstallerTapped")):
        ok("安装界面：时间窗 + 包名 + 节点点击/坐标退路 + 只点一次")

arm = func_body(cs, "armInstallTap")
if not arm:
    bad("没有 armInstallTap：只在窗口事件里试一次的话，安装界面「先出窗口后出按钮」，"
        "必然在加载圈那一帧落空")
elif "postDelayed" not in arm:
    bad("armInstallTap 没轮询：安装器按钮是延迟画出来的")
elif "INSTALL_TAP_TRIES" not in arm:
    bad("轮询没有次数上限：会一直翻别人的界面")
else:
    ok("armInstallTap 轮询 + 有上限")

# 顺序判据：安装器分支必须在 isTarget 之前
i_inst = cs.find("if (UpdateChecker.isInstallerPackage(pkg))")
i_target = cs.find("if (!isTarget(pkg)) return")
if i_inst < 0:
    bad("onAccessibilityEvent 里没有安装器分支")
elif i_target < 0:
    bad("找不到 `if (!isTarget(pkg)) return`（判据要跟着代码改）")
elif i_inst > i_target:
    bad("安装器分支排在 isTarget 之后：安装器的包名永远不是目标平台，"
        "这段代码永远不执行 —— 症状和「开关没开」一模一样")
else:
    ok("安装器分支排在 isTarget 之前")

# ---------------------------------------------------------------- 6. 中转
print("== 6. 中转：/v1/update + /v1/update/apk ==")
if "'/v1/update'" not in relay:
    bad("relay 没有 /v1/update")
elif "'/v1/update/apk'" not in relay:
    bad("relay 没有 /v1/update/apk：设备拿到版本号却下不到包")
else:
    ok("两个路由都在")

if "sha256File(" not in relay:
    bad("relay 不给 sha256：设备端只能查「大小对不对」，查不出内容是否被换过")
else:
    ok("relay 算 sha256")

# 浏览器直开 /v1/update/apk（下载页按钮）：必须按附件 + 当前包文件名下发。
# 缺 Content-Disposition 时手机浏览器会把它当可打开内容（2026-12-22 实报：
# 点「下载最新版」弹出「打开」，点了打开已装的旧版）。
serve = block_after(relay, "function serveApk(")
serve_lines = serve.splitlines()
disp_line = next((l for l in serve_lines if "Content-Disposition" in l), "")
name_line = next((l for l in serve_lines if "const dlName" in l), "")
if not disp_line or "attachment;" not in disp_line or 'filename="${dlName}"' not in disp_line:
    bad("APK 响应没有 Content-Disposition: attachment; filename=…（手机浏览器会把下载变成打开旧版）")
elif "local.name" not in name_line or ".apk" not in name_line:
    bad("Content-Disposition 的文件名没有取当前 APK（应带 app-<code>.apk 后缀）")
elif "no-store" not in serve:
    bad("APK 响应丢了 Cache-Control: no-store（同版本重出包/换包时会读到旧缓存）")
else:
    ok("APK 按附件下发：Content-Disposition: attachment; filename=当前 app-<code>.apk + no-store")

# 查的是「**缓存键里**有没有那个戳」，不是"文件里有没有这个函数名"：
# 定义了却没用上的写法里，函数名照样在（U8 抓到过）。
if not re.search(r"const key = [^\n]*apkJsonStamp\(\)", relay):
    bad("缓存键没含 update.json 的戳：改完说明文字，设备一直读到旧的 name/notes，"
        "而重启中转才恢复 —— 最难联想到缓存")
else:
    ok("缓存键含 update.json 的戳")

if "r.headers.location" not in relay or "hops" not in relay:
    bad("GitHub 拉取不跟随 302：`releases/latest/download/x` 会跳两次，"
        "不跟就只能拿到一个空白 302 响应")
else:
    ok("GitHub 拉取跟随 302，且限制跳转次数")

if "fs.mkdirSync(APK_DIR" not in relay:
    bad("没建 APK 目录：第一次 deploy 时 syncFromGitHub 直接 ENOENT")
else:
    ok("拉之前先建目录")

# 失败不能影响转发
if "syncFromGitHub" in relay:
    m = re.search(r"function\s+syncFromGitHub\s*\(", relay)
    body = block_after(relay, relay[m.start():m.start() + 1], "{", "}") if m else ""
    if "throw" in body:
        bad("syncFromGitHub 里有 throw：这条是锦上添花，抛出来会顶掉转发")

# ---------------------------------------------------------------- 7. CI
print("== 7. CI：每次构建都出 update.json，并与 APK 一起上传 ==")
if "Generate update.json" not in ci:
    bad("CI 不生成 update.json：中转永远拉不到版本信息")
else:
    ok("CI 有 Generate update.json")
if "app/build/outputs/apk/release/update.json" not in ci:
    bad("update.json 没有跟着 artifact 一起上传：Release 页面上只有 APK，"
        "中转那边一直说「没有 APK」或版本永远停在上一次")
else:
    ok("update.json 与 APK 一起进 artifact")
if "APP_VERSION=$APP_VERSION" not in ci or 'VER="${APP_VERSION:-' not in ci:
    bad("update.json 里的 name 自己又算了一遍版本号：两处会漂，"
        "而漂出来的是「设备说 dev.41、Release 写 dev.42」这种最难解释的错")
else:
    ok("name 取自 Build 那步导出的 APP_VERSION，不重复算")

# ---------------------------------------------------------------- 8. 界面
print("== 8. 设置页：两个按钮 + 两个开关，地址框只在开发版 ==")
for label, why in (
    ("检查并下载新版本", "只查不下"),
    ("检查、下载并让系统安装", "一步到位"),
):
    if label not in sett:
        bad("设置页没有「%s」按钮（%s）" % (label, why))
if "检查并下载新版本" in sett and "检查、下载并让系统安装" in sett:
    ok("两个入口：只下 / 下并装")

if "updateAutoCheck" not in sett:
    bad("设置页没有「自动检查」开关：装完旧包就再没人会去点那个按钮")
else:
    ok("有自动检查开关")

if "if (!config.distributionEnabled)" in sett and 'field(' in sett and '"updateUrl"' in sett:
    ok("更新地址框只在开发版出现")
else:
    bad("更新地址框的可见性没判（分发版不该让成员改更新源）")

if "pendingApk" not in sett:
    bad("没有「装已下好的包」入口：装失败一次之后，用户只能重走检查，"
        "而那时会被告知「已是最新」")
else:
    ok("已下好但没装成的包有单独入口")

# ---------------------------------------------------------------- 9. 时机
print("== 9. 检查时机：6 小时一次，只查不下 ==")
sc = func_body(upd, "shouldAutoCheck")
if not sc:
    bad("没有 shouldAutoCheck")
else:
    if "updateAutoCheck" not in sc:
        bad("不看开关")
    if "updateUrl.isBlank()" not in sc:
        bad("没判「没有更新源」，会拿空地址去请求")
    if "AUTO_CHECK_GAP_MS" not in sc:
        bad("没有间隔闸：每次重连都查一遍")
    if all(t in sc for t in ("updateAutoCheck", "updateUrl.isBlank()", "AUTO_CHECK_GAP_MS")):
        ok("开关 + 有源 + 6 小时间隔，三样都判")

mc = func_body(cs, "maybeCheckUpdate")
if not mc:
    bad("CaptureService 里没有 maybeCheckUpdate：只有设置页能查，等于还是要人点")
elif "download(" in mc or "install(" in mc:
    bad("自动检查顺手下载/安装了：会和演示抢网抢 CPU，用户看到的是「又卡了」")
else:
    ok("自动检查只查不下")

ac = func_body(cs, "attachAsConnected")
if "maybeCheckUpdate()" not in ac:
    bad("没接进 attachAsConnected：服务起来了也不会查")
else:
    i_att = ac.find("if (attached)")
    i_call = ac.find("maybeCheckUpdate()")
    if 0 <= i_att < i_call:
        bad("maybeCheckUpdate 排在 `if (attached) return` 之后：系统 unbind 之后重连"
            "走 onRebind，那时 attached 已是 true —— 重连那次永远不查，"
            "而这恰恰是手机重启后的唯一一次机会")
    else:
        ok("排在 attached 闸之前，重连也会查")

# ---------------------------------------------------------------- 10. 一次运行
print("== 10. runOnce：每一步都留痕 ==")
ro = func_body(upd, "runOnce")
if not ro:
    bad("没有 runOnce")
else:
    for token, why in (
        ("开始检查", "开始"),
        ("检查失败", "查的失败"),
        ("已是最新", "判断没新版"),
        ("开始下载", "开始下"),
        ("下载失败", "下的失败"),
        ("下载完成", "下完"),
    ):
        if token not in ro:
            bad("runOnce 里少写「%s」：%s这一步失败了，日志是空白" % (token, why))
    if ro.count('step(') >= 6:
        ok("查/下/装每一步都有一行日志")

print()
if fail:
    print("有 %d 项没过 —— 更新这条路会在真机上以「什么都没发生」的样子失败。" % fail)
    raise SystemExit(1)
print("全部通过。")
