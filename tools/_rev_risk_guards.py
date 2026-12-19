#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_risk_guards.py 的反向验证：19 项定向破坏全部变红，还原后全绿。"""

import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TW = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/platform/TextWriter.kt")
CAP = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
GUARD = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/guard/ChatRiskGuard.kt")
PACER = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/guard/PacerGuard.kt")
FLOW = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/guard/ReplyFlow.kt")
RUNNER = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/platform/ReplyRunner.kt")
NQ = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt")
STRINGS = os.path.join(ROOT, "app/src/main/res/values/strings.xml")
VERIFY = os.path.join(ROOT, "tools/verify_risk_guards.py")


def run_verify():
    r = subprocess.run([sys.executable, VERIFY], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.returncode


MUTATIONS = [
    ("R1 tapAt 退回恒定 60ms", TW,
     ".addStroke(GestureDescription.StrokeDescription(path, 0, holdMs))",
     ".addStroke(GestureDescription.StrokeDescription(path, 0, 60))"),
    ("R2 tapNode 退回精确中心点", TW,
     "return tapAt(service, x, y, jitterPx = 0f)",
     "return tapAt(service, r.exactCenterX(), r.exactCenterY())"),
    ("R3 swipeUpIn 退回直线", TW,
     "quadTo(ctrlX, ctrlY, endX, endY)",
     "lineTo(endX, endY)"),
    ("R4 DEMO_GAP_MIN_MS 退回 4 秒", CAP,
     "private const val DEMO_GAP_MIN_MS = 35_000L",
     "private const val DEMO_GAP_MIN_MS = 4_000L"),
    ("R5 armDemoSend 删掉 demoDraftText 兜底", CAP,
     "?.takeIf { it.isNotBlank() } ?: demoDraftText.takeIf { it.isNotBlank() }",
     ""),
    ("R6 demoConfirmSent 删掉 ChatRiskGuard.record", CAP,
     "ChatRiskGuard.record(this, curPkg, nowWall)",
     ""),
    ("R7 scheduleNextDemoRound 删掉小时上限拦截", CAP,
     "if (st.usedThisHour >= st.hourlyCap) {",
     "if (false) {"),
    ("R8 scheduleNextDemoRound 删掉长冷却等待", CAP,
     "if (st.coolingUntil > nowWall) {",
     "if (false) {"),
    ("R9 demoPreflight 删掉夜间静默检查", CAP,
     "ChatRiskGuard.quietBlockReason()?.let { problems.add(it) }",
     ""),
    ("R10 demoGuardOk 删掉夜间静默检查", CAP,
     "stopDemo(\"演示停下：$it\")",
     "logAuto(it)"),
    ("R11 batchStep 删掉每日上限检查", CAP,
     "if (demoActive && !cfg.drillMode && ChatRiskGuard.exhausted(this, profile.pkg)) {",
     "if (false) {"),
    ("R12 ChatRiskGuard 高敏上限改为 400", GUARD,
     "const val HIGH_RISK_DAILY_LIMIT = 40",
     "const val HIGH_RISK_DAILY_LIMIT = 400"),
    ("R13 riskBanner 删掉 strongAlert", NQ,
     "if (packed in exact || strongAlert.any { packed.contains(it) }) hit = t",
     "if (packed in exact) hit = t"),
    ("R14 strings.xml 还原 AutoReply 服务名", STRINGS,
     '<string name="service_label">简助 界面辅助</string>',
     '<string name="service_label">AutoReply 界面读取</string>'),
    ("R15 PacerGuard.check 删掉 respectHourlyCap 闸门", PACER,
     "if (respectHourlyCap) {",
     "if (true) {"),
    ("R16 ReplyFlow.decide 不透传 respectHourlyCap", FLOW,
     "pacer.check(now, respectCooldown, respectHourlyCap)",
     "pacer.check(now, respectCooldown)"),
    ("R17 ReplyRunner.runOnce 退回全员限每小时条数", RUNNER,
     "respectHourlyCap = (!manual || service.demoActive) && !config.drillMode,",
     "respectHourlyCap = !config.drillMode,"),
    ("R18 ReplyRunner.runGreetOnly 删掉放行每小时上限", RUNNER,
     "respectHourlyCap = false,",
     "respectHourlyCap = true,"),
    ("R19 demoPreflight 删掉演示每小时上限检查", CAP,
     "if (!cfg.drillMode && !allMock && pacerSt.usedThisHour >= pacerSt.hourlyCap) {",
     "if (false) {"),
]

def write_text(path, content):
    for i in range(6):
        try:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(content)
            return
        except OSError:
            if i == 5:
                raise
            time.sleep(0.08 * (i + 1))


assert run_verify() == 0, "基线未通过，先修正向！"
bad = 0
for name, path, old, new in MUTATIONS:
    with open(path, encoding="utf-8") as f:
        orig = f.read()
    if old not in orig:
        print("  ✗ %s：锚点未找到" % name)
        bad += 1
        continue
    mutated = orig.replace(old, new, 1)
    try:
        write_text(path, mutated)
        rc = run_verify()
        if rc != 0:
            print("  ✓ %s → 判红 (rc=%d)" % (name, rc))
        else:
            print("  ✗ %s → 仍判绿（漏检！）" % name)
            bad += 1
    finally:
        write_text(path, orig)

rc_final = run_verify()
if rc_final != 0:
    print("  ✗ 还原后基线未绿 (rc=%d)" % rc_final)
    bad += 1
else:
    print("  ✓ 全部还原后基线绿 (rc=0)")

print("\n反向验证汇总：%d/%d 达标" % (len(MUTATIONS) - bad, len(MUTATIONS)))
sys.exit(1 if bad else 0)
