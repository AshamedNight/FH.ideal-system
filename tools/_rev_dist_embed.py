#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
verify_dist_embed.py 的反向验证。

每一向都把代码弄成"真机上会出现的那个样子"，然后要求判据**必须**变红。
某一向是绿的，说明那条判据恒真（本项目已经抓到过四种：读注释、拿单字符当
锚点、只查子串不查条件、查函数名却不查它在哪个分支）。

跑法：python tools/_rev_dist_embed.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERIFY = os.path.join(ROOT, "tools", "verify_dist_embed.py")

FILES = [
    "app/src/main/java/com/autoreply/app/core/DistBlob.kt",
    "app/src/main/java/com/autoreply/app/core/AppConfig.kt",
    "app/src/main/java/com/autoreply/app/core/update/UpdateChecker.kt",
    "app/src/main/assets/distribution.json",
    "app/src/eval/assets/distribution.json",
    "app/build.gradle.kts",
    "tools/app_version.py",
    "tools/encode_dist.py",
    ".github/workflows/build.yml",
    ".vscode/tasks.json",
]


def make_copy():
    tmp = tempfile.mkdtemp(prefix="revdist_")
    for rel in FILES:
        src = os.path.join(ROOT, rel)
        dst = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
    return tmp


def rd(p):
    with open(p, "rb") as f:
        return f.read()


def wr(p, raw):
    with open(p, "wb") as f:
        f.write(raw)


def sub(path, old, new, must=True):
    raw = rd(path)
    if must and old not in raw:
        raise AssertionError("MISS 锚点 %r in %s" % (old[:70], os.path.basename(path)))
    if not must and old not in raw:
        return
    wr(path, raw.replace(old, new, 1))


def run_verify(tmp):
    env = dict(os.environ)
    env["AR_ROOT"] = tmp
    p = subprocess.run([sys.executable, VERIFY], env=env, capture_output=True, text=True, errors="replace")
    return p.returncode, (p.stdout or "") + (p.stderr or "")


CASES = []


def case(name):
    def deco(fn):
        CASES.append((name, fn))
        return fn
    return deco


@case("R1 资产里又写回明文 sharedKey（扫包一扫就中，混淆白做）")
def r1(tmp):
    sub(os.path.join(tmp, "app/src/main/assets/distribution.json"),
        b'"enabled": true,', b'"enabled": true,\n  "sharedKey": "GBY5kwKL1ShVfdOfxOn4wWCvLFqZOsl4",')


@case("R2 decode 改用 android.util.Base64（判据与手机两套算法）")
def r2(tmp):
    p = os.path.join(tmp, "app/src/main/java/com/autoreply/app/core/DistBlob.kt")
    sub(p, b"val hex = blob.trim()", b"val hex = android.util.Base64.decode(blob, 0).decodeToString().trim()")


@case("R3 分发模式不检查 relayUrl（漏填地址也隐藏设置页 → 用户卡死）")
def r3(tmp):
    sub(os.path.join(tmp, "app/src/main/java/com/autoreply/app/core/AppConfig.kt"),
        b'(dist?.optString("relayUrl", "") ?: "").isNotBlank() &&',
        b'true &&')


@case("R4 更新包地址拼回父目录（/v1/v1/update/apk，直连 404）")
def r4(tmp):
    p = os.path.join(tmp, "app/src/main/java/com/autoreply/app/core/update/UpdateChecker.kt")
    sub(p, b'if (raw.startsWith("/")) {', b'if (false) {')
    sub(p, b'val base = if (raw.isEmpty()) "apk" else raw',
        b'val base = if (raw.isEmpty()) "apk" else raw.trimStart(\'/\')')


@case("R5 release job 改回只认 tag（推一版不产生 Release，设备永远说已最新）")
def r5(tmp):
    sub(os.path.join(tmp, ".github/workflows/build.yml"),
        b"(github.ref == 'refs/heads/main' || startsWith(github.ref, 'refs/tags/v'))",
        b"startsWith(github.ref, 'refs/tags/v')")


@case("R6 Release 资产里不带 update.json（拉包脚本没有 code 和 sha256）")
def r6(tmp):
    # 只删那一行；不写死 \r\n —— build.yml 是 LF，写死 CRLF 的锚点会 MISS，
    # 而 MISS 会被记成"反向没做成"，看起来像判据的问题（本项目踩过）。
    sub(os.path.join(tmp, ".github/workflows/build.yml"),
        b"            dist/**/update.json\n", b"")


@case("R7 默认任务改回只起中转（门户不起，模型全挂）")
def r7(tmp):
    sub(os.path.join(tmp, ".vscode/tasks.json"),
        b'"args": ["/d", "/c", "tools\\\\start-all.bat"]',
        b'"args": ["/d", "/c", "relay\\\\start-windows.bat"]')


@case("R8 编码器去掉自检（解回来不比对，写进去就是乱码）")
def r8(tmp):
    sub(os.path.join(tmp, "tools/encode_dist.py"),
        b'    assert json.loads(decode(blob, mask)) == payload, "\xe7\xbc\x96\xe8\xa7\xa3\xe7\xa0\x81\xe4\xb8\x8d\xe4\xb8\x80\xe8\x87\xb4"',
        b"    pass")


@case("R9 debug 源集又塞回 enabled=false 的 distribution.json（#232/#233 回归）")
def r9(tmp):
    p = os.path.join(tmp, "app/src/debug/assets/distribution.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    wr(p, b'{"enabled": false}\n')


@case("R10 评测覆盖不再受 EVAL_BUILD 控制（默认 debug 也带上）")
def r10(tmp):
    sub(os.path.join(tmp, "app/build.gradle.kts"),
        b"    if (evalBuild) {", b"    if (true) {")


@case("R11 评测专用 distribution.json 被打开分发")
def r11(tmp):
    sub(os.path.join(tmp, "app/src/eval/assets/distribution.json"),
        b'"enabled": false', b'"enabled": true')


@case("R12 publish 不验 APK 内分发配置（评测包能直接发出去）")
def r12(tmp):
    sub(os.path.join(tmp, "tools/app_version.py"),
        b"    verify_apk_distribution(APK_SRC)\n", b"")


@case("R13 publish 校验恒通过（enabled=false 也放行）")
def r13(tmp):
    sub(os.path.join(tmp, "tools/app_version.py"),
        b'    if dist.get("enabled") is not True or not str(dist.get("blob", "")).strip():',
        b"    if False:")


@case("R14 校验放在复制之后（坏包已经进 relay/apk）")
def r14(tmp):
    p = os.path.join(tmp, "tools/app_version.py")
    s = rd(p)
    # 删掉 publish 里先验那一行，改到 copy 之后才调用
    s = s.replace(b"    verify_apk_distribution(APK_SRC)\n", b"", 1)
    s = s.replace(b"    raw = dst.read_bytes()\n",
                  b"    verify_apk_distribution(APK_SRC)\n    raw = dst.read_bytes()\n", 1)
    wr(p, s)


def main():
    if not os.path.isfile(VERIFY):
        print("找不到 %s" % VERIFY)
        return 2
    rc0, out0 = run_verify(make_copy())
    if rc0 != 0:
        print("基线就是红的，先修 verify：\n" + out0[-1200:])
        return 2

    bad = 0
    for name, fn in CASES:
        tmp = make_copy()
        try:
            fn(tmp)
        except AssertionError as e:
            print("  MISS " + name + "  (" + str(e) + ")")
            bad += 1
            continue
        rc, out = run_verify(tmp)
        if rc == 0:
            print("  GREEN " + name + "  ← 判据恒真，抓不到")
            bad += 1
        else:
            first = ""
            for ln in out.splitlines():
                if "FAIL" in ln:
                    first = ln.strip()
                    break
            print("  red   " + name + "   [" + first + "]")
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    if bad:
        print("[rev_dist_embed] %d 向没变红" % bad)
        return 1
    print("[rev_dist_embed] %d 向全部变红 —— 判据会拦" % len(CASES))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
