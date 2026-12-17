#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""签名一致性判据的反向验证（临时镜像树，不动真文件）。

每一处都改回「平时看起来没事、真装时手机只报签名不一致/应用未安装」的写法：
R1  signing.json 指纹被改成别的：还按它校验，当前包应立刻红
R2  apk_signature 不真算证书哈希（返回固定值）：指纹核对失去意义
R3  publish 删掉验签调用：错签包直接进 relay/apk
R4  publish 先拷贝再验签：被拒包仍残留（下一次更新会发出去）
R5  local-dev 指纹不符只提示不 return 1：错密钥继续编
R6  local-dev 密钥不存在时现场重新生成：又悄悄多出一把密钥
R7  CI 删掉指纹比对条件：错密钥包照发 Release
R8  CI 恢复「没 Secret 就临时生成密钥」：每次包签名都不同
R9  CI 缺 KEYSTORE_B64 的判断被短路：仍会走解密钥失败/兜底路径
R10 README 不再写明唯一指纹与同步要求：下一个人又混着发
R11 CI 不清洗 Secret 空白：CRLF 又让 base64 -d 静默失败（只剩 3 条连带 annotation）
R12 CI 解码失败吞掉 ::error::: 失败页看不出是签名步骤挂了
R13 CI 口令文案写回错口令：用户照着填又变成 CI=读不出
R14 CI 吞掉 keytool 密钥打不开的诊断：分不清口令错还是指纹错
R15 CI 不再查 base64 字符集：粘贴带引号要到后面才笼统报错
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL = [
    "signing.json",
    "version.json",
    "relay/apk/update.json",
    "relay/README.md",
    "tools/apk_signature.py",
    "tools/app_version.py",
    "tools/verify_signing.py",
    "tools/local-dev.sh",
    ".github/workflows/build.yml",
]
CFG = "signing.json"
SIG = "tools/apk_signature.py"
AV = "tools/app_version.py"
LD = "tools/local-dev.sh"
WF = ".github/workflows/build.yml"
RM = "relay/README.md"
JSON = "relay/apk/update.json"


def current_apk():
    u = json.load(open(os.path.join(ROOT, JSON), encoding="utf-8"))
    rel = "relay/apk/" + str(u.get("file") or f"app-{u.get('code')}.apk")
    return rel if os.path.exists(os.path.join(ROOT, rel)) else None


APK = current_apk()

_ld_src = open(os.path.join(ROOT, "tools/local-dev.sh"), encoding="utf-8").read()
_PW = [l.split("=", 1)[1].strip() for l in _ld_src.splitlines()
       if l.strip().startswith("export KEYSTORE_PASS=")][0]

CASES = [
    ("R1 signing.json 指纹被改",
     CFG,
     '"certSha256": "7907d4664336fa33978ef86efc244e9bdad849e7dbf6f620d6c1b1aad00cce2e"',
     '"certSha256": "0000000000000000000000000000000000000000000000000000000000000000"'),

    ("R2 apk_signature 返回固定哈希",
     SIG,
     '    return hashlib.sha256(cert_der).hexdigest()',
     '    return "0" * 64'),

    ("R3 publish 删掉验签调用",
     AV,
     "    verify_apk_signature(APK_SRC)\n",
     "    pass  # 不验签\n"),

    ("R4 publish 先拷贝再验签",
     AV,
     "    verify_apk_signature(APK_SRC)\n"
     "    APK_DIR.mkdir(parents=True, exist_ok=True)\n"
     "    apk_name = f\"app-{code}.apk\"\n"
     "    dst = APK_DIR / apk_name\n"
     "    shutil.copyfile(APK_SRC, dst)\n",
     "    APK_DIR.mkdir(parents=True, exist_ok=True)\n"
     "    apk_name = f\"app-{code}.apk\"\n"
     "    dst = APK_DIR / apk_name\n"
     "    shutil.copyfile(APK_SRC, dst)\n"
     "    verify_apk_signature(APK_SRC)\n"),

    ("R5 local-dev 指纹不符不退出",
     LD,
     '  if [ -z "$got" ] || [ -z "$want" ] || [ "$got" != "$want" ]; then',
     "  if false; then"),

    ("R6 local-dev 缺密钥现场生成",
     LD,
     '  if [ ! -f "$ks" ]; then\n'
     '    echo "缺少本机固定签名密钥：$ks" >&2',
     '  if [ ! -f "$ks" ]; then\n'
     '    keytool -genkeypair -keystore "$ks" -storepass "$KEYSTORE_PASS"\n'
     '    echo "缺少本机固定签名密钥：$ks" >&2'),

    ("R7 CI 关掉指纹比对",
     WF,
     '          if [ -z "$FP" ] || [ "$FP" != "$PIN" ]; then',
     "          if false; then"),

    ("R8 CI 恢复临时生成密钥",
     WF,
     "          if ! printf '%s' \"$B64\" | base64 -d > \"$RUNNER_TEMP/autoreply.p12\" 2>\"$RUNNER_TEMP/b64.err\"; then",
     '          keytool -genkeypair -keystore "$RUNNER_TEMP/autoreply.p12" -storepass "$PASS" -alias autoreply\n'
     "          if ! printf '%s' \"$B64\" | base64 -d > \"$RUNNER_TEMP/autoreply.p12\" 2>\"$RUNNER_TEMP/b64.err\"; then"),

    ("R9 CI 短路缺 Secret 判断",
     WF,
     '          if [ -z "${KEYSTORE_B64:-}" ]; then',
     "          if false; then"),

    ("R10 README 删掉唯一指纹说明",
     RM,
     "  唯一允许的证书指纹钉在仓库根 `signing.json`；本机 `local-dev.sh`、`publish`、CI",
     "  签名随便，能用就行；本机 `local-dev.sh`、`publish`、CI"),

    ("R11 CI 不清洗 Secret 空白",
     WF,
     '          B64=$(printf \'%s\' "$KEYSTORE_B64" | tr -d \'[:space:]\')',
     '          B64="$KEYSTORE_B64"'),

    ("R12 CI 解码失败吞掉 ::error:: 诊断",
     WF,
     '            echo "::error::KEYSTORE_B64 base64 解码失败：',
     '            echo "继续：'),

    ("R13 CI 口令文案写回错口令",
     WF,
     'KEYSTORE_PASS 填 ' + _PW,
     'KEYSTORE_PASS 填 wrong-pass'),


    ("R14 CI 吞掉 keytool 密钥打不开的诊断",
     WF,
     '          if ! KT_OUT=$(keytool -list -v -keystore "$RUNNER_TEMP/autoreply.p12" -storepass "$PASS" 2>&1); then',
     '          KT_OUT=$(keytool -list -v -keystore "$RUNNER_TEMP/autoreply.p12" -storepass "$PASS" 2>/dev/null || true)'),

    ("R15 CI 不再查 base64 字符集",
     WF,
     '            *[!A-Za-z0-9+/=]*)',
     '            *anything*)'),
]


def newline_of(p):
    with open(p, "rb") as f:
        return "\r\n" if b"\r\n" in f.read() else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_signing.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_signing_")
    try:
        for rel in REL:
            src = os.path.join(ROOT, rel)
            to = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(src, to)
        if APK:
            to = os.path.join(dst, APK)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(os.path.join(ROOT, APK), to)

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
                orig = f.read()
            if old not in orig:
                print("%s → MISS（镜像里找不到要改的那段）" % name)
                misses += 1
                continue
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(orig.replace(old, new, 1))
            code, red = run(dst)
            hit = code != 0 and red
            print("%s → %s%s" % (name, "✓ 变红" if hit else "✗ 仍然绿（判据没咬住）",
                                 ("：" + red[0]) if red else ""))
            if not hit:
                misses += 1
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(orig)

        code, red = run(dst)
        print("\n全部还原后复跑：%s" % ("通过" if code == 0 else "仍有 %d 项红" % len(red)))
        return 1 if (code != 0 or misses) else 0
    finally:
        shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
