#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
verify_send_text_button 的反向验证：每一处「删掉/改错就必须红」。

不用原地改真文件（2026-12-11 踩过：改完忘了还原，后面所有判据都在看假代码），
而是在临时目录里搭一棵只含那两个 .kt 的镜像树，用 AR_ROOT 指过去跑同一份判据。

每一向的期望都写在自己那行注释里 —— 判据"打偏"（改成任何东西都红）也算失败：
所以第一向必须是「原样复制 = 绿」。
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL_NQ = os.path.join("app", "src", "main", "java", "com", "autoreply", "app", "platform", "NodeQuery.kt")
REL_CS = os.path.join("app", "src", "main", "java", "com", "autoreply", "app", "capture", "CaptureService.kt")
VERIFY = os.path.join(ROOT, "tools", "verify_send_text_button.py")

fail = 0


def bad(msg):
    global fail
    fail += 1
    print("  FAIL " + msg)


def ok(msg):
    print("  ok   " + msg)


def mirror(tmp):
    for rel in (REL_NQ, REL_CS):
        dst = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, rel), dst)


def run(tmp):
    env = dict(os.environ)
    env["AR_ROOT"] = tmp
    p = subprocess.run([sys.executable, VERIFY], capture_output=True, text=True, env=env)
    return p.returncode, p.stdout


def mutate(tmp, rel, old, new, must="red"):
    path = os.path.join(tmp, rel)
    with open(path, "rb") as f:
        raw = f.read()
    crlf = raw.count(b"\r\n")
    text = raw.decode("utf-8")
    # 两个文件的换行风格不一样（NodeQuery.kt 是 CRLF，CaptureService.kt 是 LF）——
    # 变异串一律按 \n 写，命中不了再按文件自己的风格补上 \r，省得每次改都以为"判据没写这条"。
    if crlf and "\r\n" not in old:
        old = old.replace("\n", "\r\n")
        new = new.replace("\n", "\r\n")
    if old not in text:
        bad("变异点没找到（判据没写这条？）：" + old[:40])
        return
    with open(path, "wb") as f:
        f.write(text.replace(old, new, 1).encode("utf-8"))
    code, out = run(tmp)
    if must == "red":
        if code == 0:
            bad("改成「%s…」居然还是绿的 —— 判据没看这处" % new[:30])
        else:
            ok("红：" + first_fail(out))
    else:
        if code != 0:
            bad("原样复制却红了：" + first_fail(out))
        else:
            ok("绿：原样复制（判据本身没坏）")
    # 还原
    with open(path, "wb") as f:
        f.write(raw)
    if open(path, "rb").read().count(b"\r\n") != crlf:
        bad("还原时 CRLF 数变了（会把整个文件变成 diff）")


def first_fail(out):
    for line in out.splitlines():
        if "FAIL" in line:
            return line.strip().replace("FAIL ", "")
    return "(没有 FAIL 行)"


print("== 0. 原样复制 = 绿（判据没被改坏） ==")
tmp = tempfile.mkdtemp(prefix="rev_send_text_")
try:
    mirror(tmp)
    mutate(tmp, REL_NQ, "fun sendTextButton(", "fun sendTextButton(", must="green")

    print()
    print("== 1. 去掉「在输入框右边」 ==")
    mutate(tmp, REL_NQ, "r(n).left >= b.right", "r(n).left > 0")

    print()
    print("== 2. 去掉「必须有输入框」的闸 ==")
    mutate(
        tmp, REL_NQ,
        "val box = inputBox(root, profile) ?: return null\n        val b = r(box)\n"
        "        if (b.width() <= 0 || b.height() <= 0) return null\n"
        "        val hits = collect(root) { n ->\n            usableAsButton(n) && looksLikeSendButton(n) &&",
        "val box = inputBox(root, profile)\n        val b = box?.let { r(it) } ?: Rect()\n"
        "        val hits = collect(root) { n ->\n            usableAsButton(n) && looksLikeSendButton(n) &&",
    )

    print()
    print("== 3. sendEdgeTap 分支退回 null（文案这条路被短路） ==")
    mutate(
        tmp, REL_CS,
        "if (profile.sendEdgeTap) {\n            NodeQuery.sendTextButton(root, profile)\n        } else {",
        "if (profile.sendEdgeTap) null else {",
    )

    print()
    print("== 4. 少写一处失败现场 ==")
    # 2026-12-13：这一处现场前面多了「输入法面板顶 y」那行，原来的片段（紧接 stopDemo）
    # 已不再连续 —— 改按「现场那行 + 紧随其后的下一行」定位，否则 MISS 会让这条永远不验。
    mutate(
        tmp, REL_CS,
        'logAuto("点发送现场：${NodeQuery.sendScene(root, profile)}")\n'
        '                logAuto(\n'
        '                    "输入法面板顶 y="',
        'logAuto(\n'
        '                    "输入法面板顶 y="',
    )

    print()
    print("== 5. 诊断上传里不带 scene ==")
    mutate(tmp, REL_CS, '.put("scene", NodeQuery.sendScene(root, profile))', '.put("scene", "")')

    print()
    print("== 6. 删掉几何两档之一（文案成了唯一的路） ==")
    mutate(tmp, REL_CS, "NodeQuery.sendSlotPoint(root, profile) ?: NodeQuery.sendTarget(root, profile)",
           "NodeQuery.sendTarget(root, profile)")

    print()
    print("== 7. 同一行约束被删（气泡里那句「发送一下试试」会被点） ==")
    mutate(tmp, REL_NQ, "sameRow(r(n), b) &&", "")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print()
if fail:
    print("_rev_send_text_button: %d 向未按预期" % fail)
    raise SystemExit(1)
print("_rev_send_text_button: 7 向全部按预期（原样绿 / 变异红）")
