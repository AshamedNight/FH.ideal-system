#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Soul 空会话打招呼 + 回列表/下一位 判据的反向验证（临时镜像树）。

每一处都改回「会出事」的写法，确认 verify_soul_hop.py 变红：
  R1  Soul proactiveGreet 关掉（空会话没「打招呼」入口）
  R2  Soul convList 删掉（半自动按钮消失）
  R3  Selector 不解析 convList（写了字段是摆设）
  R4  面板 greetMode 不认 proactiveGreet（Soul 回到「用开场白」）
  R5  切换按钮不看配置（所有平台都出现回列表/下一位）
  R6  「下一位」按钮传 advance=false（点不到人）
  R7  rowsOf 不过滤可见行（广场预加载隐藏行被当会话）
  R8  rowsOf 不过滤行高（卡片/小控件被盲点）
  R9  rowsOf 不过滤可点（点了没反应的节点也算行）
  R10 游标不推进（永远点同一行）
  R11 「回列表」也继续点行（advance 判断失效）
  R12 hop 里混进 profile.send（切换逻辑越界到发送配置）
  R13 hopList 被接进 generate（变成程序自己在会话间跳）
  R14 hop 改用系统返回（GLOBAL_ACTION_BACK）
"""

import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEL = "app/src/main/java/com/autoreply/app/platform/Selector.kt"
HOPPER = "app/src/main/java/com/autoreply/app/platform/ListHopper.kt"
IME = "app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt"
PROFILES = "app/src/main/assets/profiles.json"
DUMPS = [
    "dumps/soul消息列表.txt",
    "dumps/soul首页-广场.txt",
    "dumps/soul聊天页-有消息.txt",
    "dumps/soul聊天页-普通聊天.txt",
    "dumps/soul聊天页-空会话.txt",
]
REL = [SEL, HOPPER, IME, PROFILES, "tools/verify_soul_hop.py"] + DUMPS

CASES = [
    ("R1  Soul proactiveGreet 关掉", PROFILES,
     '"proactiveGreet": true,', '"proactiveGreet": false,'),
    ("R2  Soul convList 删掉", PROFILES,
     '    ],\n    "convList": [\n      {\n        "by": "viewId",\n        "value": "recycler_view"\n      }\n    ]\n  }',
     '    ]\n  }'),
    ("R3  Selector 不解析 convList", SEL,
     '                    convList = o.selectors("convList"),\n', ''),
    ("R4  面板不认 proactiveGreet", IME,
     '?.let { it.readFallback || it.proactiveGreet } == true',
     '?.let { it.readFallback } == true'),
    ("R5  切换按钮不看配置", IME,
     'if (hopProfile != null && hopProfile.chatBack.isNotEmpty() && hopProfile.convList.isNotEmpty()) {',
     'if (hopProfile != null) {'),
    ("R6  「下一位」传 advance=false", IME,
     'panelCard("下一位") { hopList(advance = true) }',
     'panelCard("下一位") { hopList(advance = false) }'),
    ("R7  rowsOf 不过滤可见", HOPPER,
     '            if (!c.isVisibleToUser) continue\n', ''),
    ("R8  rowsOf 不过滤行高", HOPPER,
     '            if (r.height() !in ROW_MIN_HEIGHT..ROW_MAX_HEIGHT) continue',
     '            if (false) continue'),
    ("R9  rowsOf 不过滤可点", HOPPER,
     '            if (!c.isClickable) continue\n', ''),
    ("R10 游标不推进", HOPPER,
     '        cursor = (idx + 1) % rows.size', '        cursor = idx'),
    ("R11 「回列表」也继续点行", HOPPER,
     '        if (!advance) {\n            service.logAuto("列表切换：已回到消息列表")',
     '        if (false) {\n            service.logAuto("列表切换：已回到消息列表")'),
    ("R12 hop 里碰 profile.send", HOPPER,
     '        val back = findVisible(root, profile.chatBack)',
     '        if (profile.send.isEmpty()) return "x"\n        val back = findVisible(root, profile.chatBack)'),
    ("R13 hopList 接进 generate", IME,
     '        val cfg = AppConfig(this)\n        com.autoreply.app.platform.ReplyRunner(svc, cfg)\n            .runOnce(manual = true, reengage = reengage, greetOnly = greetOnly) { r ->',
     '        hopList(true)\n        val cfg = AppConfig(this)\n        com.autoreply.app.platform.ReplyRunner(svc, cfg)\n            .runOnce(manual = true, reengage = reengage, greetOnly = greetOnly) { r ->'),
    ("R14 hop 改用系统返回", HOPPER,
     '            if (!TextWriter.tapNode(service, back)) return "点返回键失败（手势没派发出去）"',
     '            performGlobalAction(android.accessibilityservice.AccessibilityService.GLOBAL_ACTION_BACK)\n            if (!TextWriter.tapNode(service, back)) return "点返回键失败（手势没派发出去）"'),
]


def newline_of(path):
    data = open(path, "rb").read()
    return "\r\n" if b"\r\n" in data else "\n"


def run(dst):
    p = subprocess.run(
        [sys.executable, os.path.join(dst, "tools", "verify_soul_hop.py")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("✗")]
    return p.returncode, red, out


def main():
    dst = tempfile.mkdtemp(prefix="rev_soul_hop_")
    try:
        for rel in REL:
            src = os.path.join(ROOT, rel)
            to = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(src, to)

        code, red, out = run(dst)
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
            code, red, _ = run(dst)
            hit = code != 0 and red
            print("%s → %s%s" % (
                name, "✓ 变红" if hit else "✗ 仍然绿（判据没咬住）",
                ("：" + red[0]) if red else "",
            ))
            if not hit:
                misses += 1
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(orig)

        code, red, _ = run(dst)
        print("\n全部还原后复跑：%s" % ("通过" if code == 0 else "仍有 %d 项红" % len(red)))
        return 1 if (code != 0 or misses) else 0
    finally:
        shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
