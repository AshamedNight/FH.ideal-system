#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
verify_device_token_and_panel.py 的反向验证。

每一向都把代码弄成"真机上会出现的那个样子"，然后要求判据**必须**变红。
全红说明判据真的会拦；某一向是绿的，那条判据就是恒真（本项目已经抓到过四种）。

跑法：python tools/_rev_device_token_and_panel.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERIFY = os.path.join(ROOT, "tools", "verify_device_token_and_panel.py")

FILES = [
    "app/src/main/java/com/autoreply/app/core/diag/Diag.kt",
    "relay/relay.js",
    "relay/start-windows.bat",
    ".vscode/tasks.json",
]


def make_copy():
    tmp = tempfile.mkdtemp(prefix="revtoken_")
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
        raise AssertionError("MISS 锚点 %r in %s" % (old[:60], os.path.basename(path)))
    if not must and old not in raw:
        return
    wr(path, raw.replace(old, new, 1))


def drop_last_token_call(path):
    """把最后一处 reportToken 调用换回旧写法（模拟"只改了一半"）。"""
    raw = rd(path)
    old = b"val token = reportToken(cfg)"
    i = raw.rfind(old)
    if i < 0:
        raise AssertionError("MISS 锚点 val token = reportToken(cfg)")
    legacy = b"val token = if (cfg.distributionEnabled) cfg.llmApiKey else cfg.deviceId"
    wr(path, raw[:i] + legacy + raw[i + len(old):])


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


@case("R1 分发版不再优先 llmApiKey（分发模式发裸 id → 401）")
def r1(tmp):
    sub(os.path.join(tmp, "app/src/main/java/com/autoreply/app/core/diag/Diag.kt"),
        b"if (cfg.distributionEnabled) return cfg.llmApiKey", b"if (false) return cfg.llmApiKey")


@case("R2 secret 门槛放宽到 3 位（带点的第三方 key 会被发出去）")
def r2(tmp):
    sub(os.path.join(tmp, "app/src/main/java/com/autoreply/app/core/diag/Diag.kt"),
        b"secret.length >= 16", b"secret.length >= 3")


@case("R3 只改一半：最后一处上报还在用旧写法")
def r3(tmp):
    drop_last_token_call(os.path.join(tmp, "app/src/main/java/com/autoreply/app/core/diag/Diag.kt"))


@case("R4 TOKEN_ID 规则与 relay 不一致")
def r4(tmp):
    sub(os.path.join(tmp, "app/src/main/java/com/autoreply/app/core/diag/Diag.kt"),
        b'Regex("^[A-Za-z0-9_-]{6,32}$")', b'Regex("^[A-Za-z0-9]{1,99}$")')


@case("R5 401 文案退回「令牌不对」（现场无法自救）")
def r5(tmp):
    p = os.path.join(tmp, "app/src/main/java/com/autoreply/app/core/diag/Diag.kt")
    # 两半都要去掉：只改前半的话，后半那句「AUTH_MODE 改 open」还留着，
    # 判据照样绿 —— 第一版反向就是这么写的，结果测的是构造不彻底，不是判据。
    sub(p, "令牌不对：开发版把接口 Key 填成「设备ID.中转假KEY」（如 phone720.xxxxxxxx），".encode("utf-8"),
        "令牌不对".encode("utf-8"))
    sub(p, '                        "或中转的 AUTH_MODE 改 open"'.encode("utf-8"),
        b'                        ""')


@case("R6 面板在 listen 之前就打开（必然 ERR_CONNECTION_REFUSED）")
def r6(tmp):
    p = os.path.join(tmp, "relay/relay.js")
    sub(p, b"    openAdminPage();\n", b"")
    sub(p, b"  server.on('error'", b"  openAdminPage(); // open before listen\n  server.on('error'")


@case("R7 启动脚本不再设 OPEN_ADMIN（双击 bat 不开面板）")
def r7(tmp):
    sub(os.path.join(tmp, "relay/start-windows.bat"),
        b'if not defined OPEN_ADMIN set "OPEN_ADMIN=1"\r\n\r\n', b"")


@case("R8 没有认 EADDRINUSE（双击两次一屏异常栈）")
def r8(tmp):
    p = os.path.join(tmp, "relay/relay.js")
    sub(p, b"  server.on('error', (e) => {", b"  server.onNothing((e) => {")


@case("R9 tasks.json 去掉 isDefault（Ctrl+Shift+B 会问你要跑哪个）")
def r9(tmp):
    sub(os.path.join(tmp, ".vscode/tasks.json"),
        b'"isDefault": true', b'"isDefault": false')


def main():
    if not os.path.isfile(VERIFY):
        print("找不到 %s" % VERIFY)
        return 2
    rc0, out0 = run_verify(make_copy())
    if rc0 != 0:
        print("基线就是红的，先修 verify：\n" + out0[-800:])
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
        print("[rev_device_token_and_panel] %d 向没变红" % bad)
        return 1
    print("[rev_device_token_and_panel] %d 向全部变红 —— 判据会拦" % len(CASES))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
