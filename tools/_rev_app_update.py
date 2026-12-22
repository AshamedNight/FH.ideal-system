#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「应用内更新」判据的反向验证。

在**临时镜像树**里跑，不原地改真文件。每一处都改回"看起来能跑、其实退回错做法"的写法，
要求 verify_app_update.py 逐条变红 —— 一条不红就说明那条判据是恒真的，等于没写。
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CFG = "app/src/main/java/com/autoreply/app/core/AppConfig.kt"
UPD = "app/src/main/java/com/autoreply/app/core/update/UpdateChecker.kt"
PROV = "app/src/main/java/com/autoreply/app/core/update/ApkProvider.kt"
CS = "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"
SET = "app/src/main/java/com/autoreply/app/ui/SettingsActivity.kt"
MAN = "app/src/main/AndroidManifest.xml"
RELAY = "relay/relay.js"
CI = ".github/workflows/build.yml"

REL = [
    ("tools/verify_app_update.py", None),
    (CFG, None),
    (UPD, None),
    (PROV, None),
    (CS, None),
    (SET, None),
    (MAN, None),
    (RELAY, None),
    (CI, None),
]

CASES = [
    # ── 更新地址不再从上报口推：分发方要多填一个地址 ──
    ("U1 更新地址不从 /v1/beat 推",
     CFG,
     '            if (beat.endsWith("/v1/beat")) return beat.removeSuffix("beat") + "update"\n',
     "            // 反向：不走上报口推导\n"),

    # ── 直接往正式文件名里写：断线留下半包，安装时报「解析包时出现问题」 ──
    ("U2 下载不写 .part",
     UPD,
     '        val part = File(target, "app-${latest.code}.apk.part")\n',
     '        val part = File(target, "app-${latest.code}.apk")\n'),

    # ── 不校验 SHA-256：内容被换过也照装 ──
    ("U3 不校验 SHA-256",
     UPD,
     "            if (latest.sha256.isNotEmpty() && digest.lowercase() != latest.sha256) {\n",
     "            if (false && digest.lowercase() != latest.sha256) {\n"),

    # ── 用 file:// 递包：Android 7 起直接 FileUriExposedException ──
    ("U4 安装走 file://",
     UPD,
     '            val uri = Uri.parse("content://${ctx.packageName}.apk/update/${apk.name}")\n',
     "            val uri = Uri.fromFile(apk)\n"),

    # ── provider 不再限定 .apk：变成通用文件出口 ──
    ("U5 provider 不判后缀",
     PROV,
     '        if (name.isEmpty() || !name.endsWith(".apk", ignoreCase = true)) return null\n',
     "        if (name.isEmpty()) return null\n"),

    # ── 白名单里加「取消」：认错窗口时把用户刚点的那次安装作废 ──
    ("U6 白名单加「取消」",
     UPD,
     '    val INSTALL_BUTTON_TEXTS = listOf("安装", "继续安装", "更新", "确定", "继续", "下一步")\n',
     '    val INSTALL_BUTTON_TEXTS = listOf("安装", "继续安装", "更新", "确定", "继续", "下一步", "取消")\n'),

    # ── 安装器分支排到 isTarget 之后：永远不执行，症状=开关没开 ──
    ("U7 安装器分支排在 isTarget 之后",
     CS,
     "        if (UpdateChecker.isInstallerPackage(pkg)) {\n",
     "        if (!isTarget(pkg)) return\n        if (UpdateChecker.isInstallerPackage(pkg)) {\n"),

    # ── 缓存键不含 update.json 的戳：改完说明一直读旧的 ──
    ("U8 缓存键不含 json 戳",
     RELAY,
     "  const key = local.file + '|' + local.size + '|' + Math.round(local.mtime) + '|' + apkJsonStamp();\n",
     "  const key = local.file + '|' + local.size + '|' + Math.round(local.mtime);\n"),

    # ── artifact 里不带 update.json：Release 上只有 APK，中转永远拉不到版本信息 ──
    ("U9 artifact 不带 update.json",
     CI,
     "            app/build/outputs/apk/release/update.json\n",
     ""),

    # ── 去掉「装已下好的包」入口：装失败一次就只剩重走检查（而那时会被告知已是最新） ──
    ("U10 没有装已下好的包入口",
     SET,
     "        UpdateChecker.pendingApk(this@SettingsActivity)?.let { apk ->\n",
     "        (null as java.io.File?)?.let { apk ->\n"),

    # ── 自动检查没接线：服务起来了也不会查，等于还是要人点 ──
    ("U11 自动检查没接进 attachAsConnected",
     CS,
     "        maybeCheckUpdate()\n        // 已经接过一次就只补心跳",
     "        // 反向：不接\n        // 已经接过一次就只补心跳"),

    # ── runOnce 少写一句失败：那一步坏了，日志是空白 ──
    ("U12 runOnce 不写「下载失败」",
     UPD,
     '            got.onFailure { e ->\n'
     '                step("下载失败：${e.message.orEmpty().ifBlank { e.javaClass.simpleName }}")\n'
     "            }\n",
     ""),

    # ── APK 响应不再按附件下发：下载页点按钮变成「打开」已装旧版 ──
    ("U13 APK 响应去掉 Content-Disposition",
     RELAY,
     "    'Content-Disposition': `attachment; filename=\"${dlName}\"`,\n",
     ""),

    # ── 用 inline：浏览器直接在页面里处理 APK ──
    ("U14 Content-Disposition 改 inline",
     RELAY,
     "'Content-Disposition': `attachment; filename=\"${dlName}\"`",
     "'Content-Disposition': `inline; filename=\"${dlName}\"`"),

    # ── 文件名不带 .apk（浏览器沿用旧文件名/无法识别安装包） ──
    ("U15 Content-Disposition 文件名写死成不带后缀的 update",
     RELAY,
     "    'Content-Disposition': `attachment; filename=\"${dlName}\"`,\n",
     "    'Content-Disposition': 'attachment; filename=\"update\"',\n"),

    # ── 去掉 no-store：换包后还读缓存里的旧 APK（装上旧版→显示打开） ──
    ("U16 APK 响应去掉 Cache-Control: no-store",
     RELAY,
     "    'Cache-Control': 'no-store',\n",
     ""),
]


def newline_of(path):
    with open(path, "rb") as f:
        raw = f.read()
    return "\r\n" if b"\r\n" in raw else "\n"


def run(dst):
    p = subprocess.run(
        [sys.executable, os.path.join(dst, "tools", "verify_app_update.py")],
        capture_output=True, text=True, encoding="utf-8",
    )
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_app_update_")
    try:
        for rel, _ in REL:
            src = os.path.join(ROOT, rel)
            to = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(src, to)

        code, red = run(dst)
        print("原样：%s" % ("绿（判据可跑）" if code == 0 else "红 %d 项 —— 判据本身有问题" % len(red)))
        if code != 0:
            for r in red:
                print("   " + r)
            return 1

        misses = 0
        for name, rel, old, new in CASES:
            path = os.path.join(dst, rel)
            nl = newline_of(path)
            with open(path, encoding="utf-8") as f:
                s = f.read()
            if old not in s:
                print("%s → MISS（镜像里找不到要改的那段）" % name)
                misses += 1
                continue
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(s.replace(old, new, 1))
            code, red = run(dst)
            hit = code != 0 and red
            print("%s → %s%s" % (name, "✓ 变红" if hit else "✗ 仍然绿（判据没咬住）",
                                 ("：" + red[0]) if red else ""))
            if not hit:
                misses += 1
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(s)

        code, red = run(dst)
        print("\n全部还原后复跑：%s" % ("通过" if code == 0 else "仍有 %d 项红" % len(red)))
        return 1 if (code != 0 or misses) else 0
    finally:
        shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
