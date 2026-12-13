#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
verify_relay_launcher.py 的反向验证。

每一向都是「把启动脚本/模板悄悄弄坏成真机上会出现的那个样子」，
然后要求判据**必须**变红。全红说明判据真的会拦；任何一向是绿的，
就说明那条判据恒真（这一轮 app_update 已经抓到过四种恒真写法）。

跑法：python tools/_rev_relay_launcher.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERIFY = os.path.join(ROOT, "tools", "verify_relay_launcher.py")

FILES = [
    "relay/start-windows.bat",
    "relay/relay.env.example",
    "relay/relay.js",
    ".gitignore",
]


def make_copy():
    tmp = tempfile.mkdtemp(prefix="revrelay_")
    for rel in FILES:
        src = os.path.join(ROOT, rel)
        dst = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
    return tmp


def sub(path, old, new, count=1, must=True):
    with open(path, "rb") as f:
        raw = f.read()
    if must and old not in raw:
        raise AssertionError("MISS 锚点 %r in %s" % (old[:50], os.path.basename(path)))
    raw = raw.replace(old, new, count)
    with open(path, "wb") as f:
        f.write(raw)


def bare(path, old):
    """删掉一段（不许留空行，否则等于没删干净）。"""
    sub(path, old, b"")


# ---------------- 每一向 ----------------

def q1_bat_lf(tmp):
    """Q1 启动脚本被编辑器存成 LF（真机上就会报 '/f' 不是内部命令）。"""
    p = os.path.join(tmp, "relay", "start-windows.bat")
    with open(p, "rb") as f:
        raw = f.read()
    with open(p, "wb") as f:
        f.write(raw.replace(b"\r\n", b"\n"))


def q2_hardcoded_key(tmp):
    """Q2 有人嫌 copy 麻烦，把真 Key 直接写进启动脚本。"""
    p = os.path.join(tmp, "relay", "start-windows.bat")
    sub(p, b"if not defined UPSTREAM_KEY",
        b'set "UPSTREAM_KEY=sk-abcdefghijklmnop"\r\nif not defined UPSTREAM_KEY')


def q3_percent_form(tmp):
    """Q3 告警退回 `%VAR%` 判断（同一括号块里读到展开前的空值，告警永远不响）。"""
    p = os.path.join(tmp, "relay", "start-windows.bat")
    sub(p, b"if not defined UPSTREAM_KEY",
        b'if not "%UPSTREAM_KEY%"=="" echo skip %0')


def q4_no_noenv(tmp):
    """Q4 去掉 noenv 分支：缺配置时带着空 Key 直接把服务起起来。"""
    p = os.path.join(tmp, "relay", "start-windows.bat")
    sub(p, b"if not exist \"relay.env\" goto :noenv", b"rem no check")


def q5_wrong_target(tmp):
    """Q5 起的不是 relay.js（改个文件名/写错）。"""
    p = os.path.join(tmp, "relay", "start-windows.bat")
    sub(p, b"node relay.js\r\n", b"node relay-main.js\r\n")


def q6_example_lf(tmp):
    """Q6 模板被存成 LF：copy 成 relay.env 之后第一行数据被 for /f 吞掉。"""
    p = os.path.join(tmp, "relay", "relay.env.example")
    with open(p, "rb") as f:
        raw = f.read()
    with open(p, "wb") as f:
        f.write(raw.replace(b"\r\n", b"\n"))


def q7_typo_key(tmp):
    """Q7 模板里的键名打错一个字（不报错，那一项永远不生效）。"""
    p = os.path.join(tmp, "relay", "relay.env.example")
    sub(p, b"\r\nUPSTREAM_KEY=", b"\r\nUPSTREAM_KEYE=")


def q8_gitignore_missing(tmp):
    """Q8 .gitignore 没挡 relay.env：一次 git add -A 就把真 Key 带走。

    锚点不能写死 CRLF：.gitignore 本身是 LF（git 不在乎），
    写死 \r\n 会变成 MISS（第一次跑就撞上了）。
    """
    p = os.path.join(tmp, ".gitignore")
    with open(p, "rb") as f:
        raw = f.read()
    for pat in (b"/relay/relay.env\r\n", b"/relay/relay.env\n", b"/relay/relay.env"):
        if pat in raw:
            raw = raw.replace(pat, b"", 1)
            break
    else:
        raise AssertionError("MISS .gitignore 里没有 /relay/relay.env 那条")
    with open(p, "wb") as f:
        f.write(raw)


def q9_non_ascii(tmp):
    """Q9 脚本里加了中文注释：中文代码页下那几行读成乱码，命令不执行。"""
    p = os.path.join(tmp, "relay", "start-windows.bat")
    with open(p, "rb") as f:
        raw = f.read()
    raw = raw.replace(b"@echo off\r\n",
                      "@echo off\r\nrem 启动中转\r\n".encode("utf-8"), 1)
    with open(p, "wb") as f:
        f.write(raw)


def q10_no_rc(tmp):
    """Q10 退出码没留住：node 崩了窗口一闪而过，用户只说「它没反应」。"""
    p = os.path.join(tmp, "relay", "start-windows.bat")
    sub(p, b'set "RC=%ERRORLEVEL%"\r\n', b"")


def q11_real_key_in_template(tmp):
    """Q11 模板里填了真的上游 Key（模板是要入库的）。"""
    p = os.path.join(tmp, "relay", "relay.env.example")
    sub(p, b"sk-xxxxxxxxxxxxxxxx", b"sk-abcdefghijklmnopqrstuvwx")


CASES = [
    ("Q1 启动脚本存成 LF", q1_bat_lf),
    ("Q2 真 Key 写进启动脚本", q2_hardcoded_key),
    ("Q3 告警退回 %VAR% 形式", q3_percent_form),
    ("Q4 去掉 noenv 分支", q4_no_noenv),
    ("Q5 起的不是 relay.js", q5_wrong_target),
    ("Q6 模板存成 LF", q6_example_lf),
    ("Q7 模板键名打错", q7_typo_key),
    ("Q8 gitignore 没挡 relay.env", q8_gitignore_missing),
    ("Q9 脚本里有中文", q9_non_ascii),
    ("Q10 退出码没留住", q10_no_rc),
    ("Q11 模板填了真 Key", q11_real_key_in_template),
]


def main():
    green = 0
    for label, fn in CASES:
        tmp = make_copy()
        try:
            fn(tmp)
        except AssertionError as e:
            print("  MISS %s —— %s" % (label, e))
            green += 1
            shutil.rmtree(tmp, ignore_errors=True)
            continue
        env = dict(os.environ)
        env["AR_ROOT"] = tmp
        r = subprocess.run([sys.executable, VERIFY], env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = r.stdout.decode("utf-8", errors="replace")
        hit = [ln.strip() for ln in out.splitlines() if "FAIL" in ln]
        if r.returncode == 0:
            print("  ✗ 变绿 %s —— 判据没拦住" % label)
            green += 1
        else:
            print("  ✓ 变红 %s（%s）" % (label, hit[0][6:60] if hit else "SUMMARY"))
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    if green:
        print("反向验证未通过：%d 向没变红" % green)
        raise SystemExit(1)
    print("反向验证全部变红（%d 向）" % len(CASES))


if __name__ == "__main__":
    main()
