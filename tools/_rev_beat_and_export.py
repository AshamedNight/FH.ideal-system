#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
verify_beat_and_export 的反向验证：每一处「删掉/改错就必须红」。

在临时镜像树里改，不动真文件（AR_ROOT 指过去跑同一份判据）。
第一向必须是「原样 = 绿」，否则判据本身就成了"什么都红"的摆设。
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL_CS = os.path.join("app", "src", "main", "java", "com", "autoreply", "app", "capture", "CaptureService.kt")
REL_SA = os.path.join("app", "src", "main", "java", "com", "autoreply", "app", "ui", "SettingsActivity.kt")
VERIFY = os.path.join(ROOT, "tools", "verify_beat_and_export.py")

fail = 0


def bad(msg):
    global fail
    fail += 1
    print("  FAIL " + msg)


def ok(msg):
    print("  ok   " + msg)


def run(tmp):
    env = dict(os.environ)
    env["AR_ROOT"] = tmp
    p = subprocess.run([sys.executable, VERIFY], capture_output=True, text=True, env=env)
    return p.returncode, p.stdout


def first_fail(out):
    for line in out.splitlines():
        if "FAIL" in line:
            return line.strip().replace("FAIL ", "")
    return "(没有 FAIL 行)"


def mutate(tmp, rel, old, new, must="red"):
    path = os.path.join(tmp, rel)
    with open(path, "rb") as f:
        raw = f.read()
    crlf = raw.count(b"\r\n")
    text = raw.decode("utf-8")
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
    with open(path, "wb") as f:
        f.write(raw)
    if open(path, "rb").read().count(b"\r\n") != crlf:
        bad("还原时 CRLF 数变了")


print("== 0. 原样复制 = 绿 ==")
tmp = tempfile.mkdtemp(prefix="rev_beat_")
try:
    for rel in (REL_CS, REL_SA):
        dst = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, rel), dst)
    mutate(tmp, REL_CS, "private var lastBeatAt", "private var lastBeatAt", must="green")

    print()
    print("== 1. beatGap 改回用 lastLogAt（等于没加这个字段） ==")
    mutate(tmp, REL_CS,
           "val beatGap = if (lastBeatAt > 0L) now - lastBeatAt else 0L",
           "val beatGap = if (lastLogAt > 0L) now - lastLogAt else 0L")

    print()
    print("== 2. 不再更新 lastBeatAt（每跳算的都是累计值） ==")
    mutate(tmp, REL_CS, "                lastBeatAt = now\n", "")

    print()
    print("== 3. clearDemoState 不清 lastBeatAt（下一场假告警） ==")
    mutate(tmp, REL_CS,
           "        demoBeat?.let { mainHandler.removeCallbacks(it) }\n"
           "        // 心跳间隔按**场**算：不清的话，上一场结束到这一场开始之间的十几分钟\n"
           "        // 会被算成\"心跳晚了 600 秒\"，一开演示就先弹一行假的限速告警。\n"
           "        lastBeatAt = 0L\n",
           "        demoBeat?.let { mainHandler.removeCallbacks(it) }\n")

    print()
    print("== 4. 确认轮询退回 2.5 秒 ==")
    mutate(tmp, REL_CS, "demoAfterTap(attempt) }, 1_200L", "demoAfterTap(attempt) }, 2_500L")

    print()
    print("== 5. onActivityResult 只认聊天记录 ==")
    mutate(tmp, REL_SA,
           "if (requestCode != REQ_EXPORT_CHATLOG && requestCode != REQ_EXPORT_RUNLOG) return",
           "if (requestCode != REQ_EXPORT_CHATLOG) return")

    print()
    print("== 6. 导出入口没了（RunLog.files 又变成没人调） ==")
    mutate(tmp, REL_SA, 'root.addView(action("导出运行日志（选择保存位置）") { exportRunLog() })', "")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print()
if fail:
    print("_rev_beat_and_export: %d 向未按预期" % fail)
    raise SystemExit(1)
print("_rev_beat_and_export: 6 向全部按预期（原样绿 / 变异红）")
