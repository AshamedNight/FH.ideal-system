#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「地址发现」判据的反向验证（临时镜像树，不动真文件）。

每一处都改回"能编译、平时看起来没事、域名一变就全体 404"的写法：

R1  引导文件写 http：缓存/中间人可改，且和分发校验口径不一致
R2  模型地址直读 dist.relayUrl：发现到新地址也不跟着走（回复仍连旧域名）
R3  更新地址直读 dist.relayUrl：域名变了检查更新仍 404
R4  心跳地址直读 dist.relayUrl：域名变了设备从后台消失
R5  bootstrapUrls 不筛 https：脏/明文引导地址直接进请求
R6  refresh 不限频：每条失败心跳都去拉引导，打爆自己
R7  normalizeRelay 不要求 https：http 地址也能写进缓存
R8  withCacheBust 不加桶：CDN 缓存 12 小时，改完引导要等半天
R9  refreshAsync 不开 daemon：启动挂住进程退出
R10 App.onCreate 不启动发现：只有心跳失败才拉，冷启动延迟恢复
R11 Diag.beat 失败后不刷新：旧域名失败永远不换地址
R12 Diag.beat 刷新后不重试：白拉一次，还要等下一轮心跳
R13 UpdateChecker.check 不重试：一次 404 直接报失败
R14 UpdateChecker.attempt 不用传入的 url：重试打的还是旧地址
R15 分发源丢了 bootstrap：重新编码后包内没有引导地址
R16 set_public_relay 不清 CDN：改完域名最长 12 小时才生效
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL = [
    "bootstrap.json",
    "app/src/main/assets/distribution.json",
    "relay/dist-source.json",
    "app/src/main/java/com/autoreply/app/core/DistBlob.kt",
    "app/src/main/java/com/autoreply/app/core/AppConfig.kt",
    "app/src/main/java/com/autoreply/app/core/AddressDiscovery.kt",
    "app/src/main/java/com/autoreply/app/core/update/UpdateChecker.kt",
    "app/src/main/java/com/autoreply/app/core/diag/Diag.kt",
    "app/src/main/java/com/autoreply/app/App.kt",
    "tools/encode_dist.py",
    "tools/set_public_relay.py",
]
CFG = "app/src/main/java/com/autoreply/app/core/AppConfig.kt"
DISC = "app/src/main/java/com/autoreply/app/core/AddressDiscovery.kt"
UPD = "app/src/main/java/com/autoreply/app/core/update/UpdateChecker.kt"
DIAG = "app/src/main/java/com/autoreply/app/core/diag/Diag.kt"
APP = "app/src/main/java/com/autoreply/app/App.kt"
SRC = "relay/dist-source.json"
ENC = "tools/encode_dist.py"
TOOL = "tools/set_public_relay.py"
BOOT = "bootstrap.json"

CASES = [
    ("R1 引导地址写 http",
     BOOT,
     '"relayUrl": "https://60a5064d.r71.cpolar.top/v1"',
     '"relayUrl": "http://60a5064d.r71.cpolar.top/v1"'),

    ("R2 llmBaseUrl 直读 dist.relayUrl",
     CFG,
     "        get() = if (distributionEnabled) {\n            activeRelayUrl\n        } else {",
     '        get() = if (distributionEnabled) {\n            dist!!.optString("relayUrl").trim()\n        } else {'),

    ("R3 updateUrl 直读 dist.relayUrl",
     CFG,
     '            if (distributionEnabled) {\n                val relay = activeRelayUrl.trimEnd(\'/\')\n                val root = if (relay.endsWith("/v1")) relay.dropLast(3) else relay\n                return "$root/v1/update"',
     '            if (distributionEnabled) {\n                val relay = dist!!.optString("relayUrl").trim().trimEnd(\'/\')\n                val root = if (relay.endsWith("/v1")) relay.dropLast(3) else relay\n                return "$root/v1/update"'),

    ("R4 reportUrl 直读 dist.relayUrl",
     CFG,
     '                val relay = activeRelayUrl.trimEnd(\'/\')\n                val root = if (relay.endsWith("/v1")) relay.dropLast(3) else relay\n                return "$root/v1/beat"',
     '                val relay = dist!!.optString("relayUrl").trim().trimEnd(\'/\')\n                val root = if (relay.endsWith("/v1")) relay.dropLast(3) else relay\n                return "$root/v1/beat"'),

    ("R5 bootstrapUrls 不筛 https",
     CFG,
     '                    if (s.startsWith("https://")) out.add(s)',
     '                    out.add(s)'),

    ("R6 refresh 不限频",
     DISC,
     "            if (!force && last > 0L && now - last in 0L until RETRY_GAP_MS) return null",
     "            if (false && last > 0L) return null"),

    ("R7 normalizeRelay 允许 http",
     DISC,
     '        if (!s.startsWith("https://")) return null',
     '        if (!s.startsWith("http")) return null'),

    ("R8 withCacheBust 不加桶",
     DISC,
     '        return base + sep + "_=" + (now / 600_000L)',
     "        return base"),

    ("R9 refreshAsync 不开 daemon",
     DISC,
     '        }.apply { name = "addr-discovery"; isDaemon = true }.start()',
     '        }.apply { name = "addr-discovery"; isDaemon = false }.start()'),

    ("R10 App.onCreate 不启动发现",
     APP,
     "        AddressDiscovery.refreshAsync(cfg)\n",
     ""),

    ("R11 Diag.beat 失败后不刷新",
     DIAG,
     "                val fresh = runCatching { AddressDiscovery.refresh(cfg) }.getOrNull()",
     "                val fresh: String? = null"),

    ("R12 Diag.beat 刷新后不重试",
     DIAG,
     "                if (!fresh.isNullOrEmpty() && next.isNotBlank() && next != target) {",
     "                if (false) {"),

    ("R13 UpdateChecker.check 不重试",
     UPD,
     "            if (!discovered.isNullOrEmpty() && next.isNotEmpty() && next != first) {",
     "            if (false) {"),

    ("R14 attempt 不用传入的 url",
     UPD,
     "            conn = Net.open(URL(url), config.llmProxy).apply {\n                requestMethod = \"GET\"",
     "            conn = Net.open(URL(config.updateUrl), config.llmProxy).apply {\n                requestMethod = \"GET\""),

    ("R15 分发源丢了 bootstrap",
     SRC,
     '  "bootstrap": [\n    "https://cdn.jsdelivr.net/gh/AshamedNight/FH.ideal-system@main/bootstrap.json",\n    "https://fastly.jsdelivr.net/gh/AshamedNight/FH.ideal-system@main/bootstrap.json",\n    "https://raw.githubusercontent.com/AshamedNight/FH.ideal-system/main/bootstrap.json"\n  ]',
     '  "bootstrap": []'),

    ("R16 换域名工具不清 CDN",
     TOOL,
     '"https://purge.jsdelivr.net/gh/AshamedNight/FH.ideal-system@main/bootstrap.json",\n    "https://purge.jsdelivr.net/gh/AshamedNight/FH.ideal-system@main/bootstrap.json",',
     '"https://purge.example.com/x",'),

    ("R17 编码器不写 bootstrap 进包",
     ENC,
     '        payload["bootstrap"] = [x.strip() for x in bootstrap if x.strip()]',
     '        payload["bootstrap_urls"] = [x.strip() for x in bootstrap if x.strip()]'),
]


def newline_of(p):
    with open(p, "rb") as f:
        return "\r\n" if b"\r\n" in f.read() else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_address_discovery.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_addr_disc_")
    try:
        for rel in REL:
            src = os.path.join(ROOT, rel)
            to = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(src, to)
        os.makedirs(os.path.join(dst, "tools"), exist_ok=True)
        shutil.copyfile(os.path.join(ROOT, "tools/verify_address_discovery.py"),
                        os.path.join(dst, "tools/verify_address_discovery.py"))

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
    sys.exit(main())
