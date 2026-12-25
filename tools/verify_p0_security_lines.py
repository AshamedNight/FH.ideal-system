#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
方案稿 P0 安全线（2026-12-24 拍板后落地的 4 条静态面）。

## 守什么（每条对应代码改动；行为面在 relay/selftest.js【P0-安全线】）

1. `ChatLogStore.kt` 落盘必须走 Keystore AES-GCM，不许退回到明文 appendText；
   `exportText` 要解回明文（导出文件仍由用户决定，所以导出文本本身可以明文）。
2. `AndroidManifest.xml` 的 `android:allowBackup` 必须是 `false`。
3. `relay.js` 的 `HOST` 默认必须是 `127.0.0.1`（不是 `0.0.0.0`）；绑定非回环地址时
   未设 `AUTH_MODE` 或 `ADMIN_TOKEN` 必须 `process.exit(1)`（行为在 selftest 验）。
4. `start-termux.sh` / `start-windows.bat` 显式 `HOST=0.0.0.0`（它们要对外），
   否则脚本入口本身会因新闸拒启。

## 判据口径（按项目规矩：剥注释、查完整分支体）

- Kotlin 文件：先 `strip_js_comments` 式的 // 与 /* */ 剥离，只对**代码本体**断言；
- relay.js 启动段：找 `if (!cli())` 后的 loopback 判定块，必须同时看到
  `AUTH_MODE` 与 `ADMIN_TOKEN` 两条 `process.exit(1)`；
- 不许只搜名字：例如只搜 `AUTH_MODE` 会命中注释里的说明，所以必须落到
  `process.exit(1)` 或具体常量赋值上。
"""
import os
import re

ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")
CHATLOG = os.path.join(J, "core", "log", "ChatLogStore.kt")
MANIFEST = os.path.join(ROOT, "app", "src", "main", "AndroidManifest.xml")
RELAY = os.path.join(ROOT, "relay", "relay.js")
TERMUX = os.path.join(ROOT, "relay", "start-termux.sh")
BAT = os.path.join(ROOT, "relay", "start-windows.bat")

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
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for line in src.splitlines():
        i = line.find("//")
        if i >= 0 and not (i > 0 and line[i - 1] == ":"):
            line = line[:i]
        out.append(line)
    return "\n".join(out)


print("== 1. ChatLogStore：Keystore AES-GCM 加密落盘 ==")
chat = read(CHATLOG)
cc = strip_comments(chat)
if "AndroidKeyStore" not in cc or "AES/GCM/NoPadding" not in cc:
    bad("ChatLogStore 没走 AndroidKeyStore + AES/GCM/NoPadding：等于明文落盘")
else:
    ok("Keystore + AES/GCM/NoPadding 都在")
if "KeyGenParameterSpec" not in cc or "BLOCK_MODE_GCM" not in cc:
    bad("没建 Keystore 密钥（KeyGenParameterSpec/BLOCK_MODE_GCM）")
else:
    ok("KeyGenParameterSpec + GCM 模式")
if "ENC_PREFIX" not in cc or "enc:v1:" not in chat:
    bad("没有密文前缀 `enc:v1:`：老明文行与密文行分不开")
else:
    ok("密文行带 enc:v1: 前缀")
# 关键：不得再明文 appendText(line) —— 先剥注释再查代码本体
if re.search(r"appendText\((?!\s*encryptLine)", cc):
    bad("还有明文 appendText 落盘路径（不是 encryptLine）")
else:
    ok("所有 appendText 前都过 encryptLine")
if "appendText" not in cc:
    bad("没有 appendText：记录根本没写文件了？")
else:
    ok("appendText 仍在（只是加密后写）")
if "decrypt" not in cc and "decodeLine" not in cc and "decodeText" not in cc:
    bad("没有解密路径：导出出来的都是密文")
else:
    ok("导出时解密回明文（decodeText/decodeLine）")
if "exportText" not in cc:
    bad("exportText 不见了")
elif "decodeText" not in strip_comments(cc.split("fun exportText")[1].split("fun clear")[0]):
    bad("exportText 没调用 decodeText：导出仍是密文")
else:
    ok("exportText 调 decodeText")
# 文件头必须带换行：否则第一条 append 会和文件头粘成一行，
# decodeLine 整行 base64 解出来是两个 IV+密文，GCM 失败后原样吐出 enc:v1:。
if re.search(r"writeText\(\s*encryptLine\(head\)\s*\)", cc) and "encryptLine(head) + \"\\n\"" not in cc:
    bad("文件头 writeText 没带换行：第一条 append 会粘在同一行，导出解不开")
elif "encryptLine(head) + \"\\n\"" in cc:
    ok("文件头密文带换行（不会和第一条记录粘连）")
else:
    bad("找不到文件头加密写入（encryptLine(head)）")

print("== 2. AndroidManifest allowBackup=false ==")
man = read(MANIFEST)
if re.search(r'android:allowBackup="false"', man):
    ok("allowBackup=false")
elif re.search(r'android:allowBackup="true"', man):
    bad("allowBackup 还是 true：adb backup / 云备份可读 chatlog 与配置")
else:
    bad("manifest 里找不到 allowBackup（缺了就默认 true）")

print("== 3. relay.js：HOST 默认回环 + 非回环且未设 AUTH_MODE/ADMIN_TOKEN 拒绝启动 ==")
rel = read(RELAY)
rc = strip_comments(rel)
if re.search(r"const HOST = process\.env\.HOST \|\| '127\.0\.0\.1'", rc):
    ok("HOST 默认 127.0.0.1")
else:
    bad("HOST 默认不是 127.0.0.1（还是 0.0.0.0？）")
start = rc.find("if (!cli())")
if start < 0:
    bad("找不到 `if (!cli())` 启动段")
else:
    seg = rc[start:]
    # 必须在启动段看到 loopback 判定 + 两处 process.exit(1)
    if "loopback" not in seg:
        bad("启动段没做 loopback 判定")
    else:
        ok("启动段有 loopback 判定")
    # AUTH_MODE 的拒绝分支：从 loopback 判定块里找 AUTH_MODE + process.exit(1)
    block = seg[: seg.find("loadStoreOrExit()")] if "loadStoreOrExit()" in seg else seg
    if "AUTH_MODE" not in block:
        bad("启动段没在拒绝分支里判 AUTH_MODE")
    else:
        ok("拒绝分支判 AUTH_MODE")
    if "ADMIN_TOKEN" not in block:
        bad("拒绝分支没判 ADMIN_TOKEN（第 5 条）")
    else:
        ok("拒绝分支判 ADMIN_TOKEN")
    if block.count("process.exit(1)") < 2:
        bad("拒绝分支的 process.exit(1) 少于 2 处（AUTH_MODE / ADMIN_TOKEN 各一）")
    else:
        ok("两处 process.exit(1)")

print("== 4. 启动脚本显式 HOST=0.0.0.0（对外入口，否则被新闸拒启） ==")
tx = read(TERMUX)
if re.search(r"^\s*export HOST=0\.0\.0\.0", tx, re.M):
    ok("start-termux.sh 有 export HOST=0.0.0.0")
else:
    bad("start-termux.sh 没设 HOST=0.0.0.0：新闸会拒绝启动（它要对外）")
bt = read(BAT)
if 'set "HOST=0.0.0.0"' in bt:
    ok("start-windows.bat 有 set HOST=0.0.0.0")
else:
    bad("start-windows.bat 没设 HOST=0.0.0.0：新闸会拒绝启动")

print()
if fail:
    print("SUMMARY: %d 项不通过" % fail)
    raise SystemExit(1)
print("SUMMARY: 全部通过（4 节）")
