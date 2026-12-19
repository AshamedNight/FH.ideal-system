#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「打招呼模式」判据的反向验证（临时镜像树，不动真文件）。

每一处都改回「会出事」的写法，确认 verify_greet_only.py 会变红：
  R1  他趣不再是 readFallback（平台清单与判据前提脱节）
  R2  ReplyEngine 的 greetOnly 分支被短路掉（打招呼走回普通回复）
  R3  打招呼不再 single（整句被拆成多段/多发）
  R4  开场白库全填不上时退回模型句而不是拦下
  R5  打招呼分支混进「多发开场白」（连发多条，风控最敏感形态）
  R6  「没有对话消息」那道路门不给 greetOnly 放行
  R7  final 里精力判断不再给 greetOnly 例外
  R8  ReplyFlow 不再把 greetOnly 透传给 ReplyEngine
  R9  ReplyRunner 不查已招呼账本就生成
  R10 交付判据写成恒 true（没填进去也记账）
  R11 打招呼路径混进了发送动作（tapAt）
  R12 已招呼窗口改坏：有昵称的 TTL 缩到 1 小时
  R13 读不到昵称的冷却改到 60 秒（换人被卡）
  R14 面板不再区分读降级平台（读降级平台看不到「打招呼」）
  R15 panelSig 不带 boundPkg（切 App 后按钮留从上一位平台）
  R16 面板同时显示「打招呼」与「用开场白」（两条入口并存）
  R17 面板调 runOnce 时不传 greetOnly
"""

import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt"
FLOW = "app/src/main/java/com/autoreply/app/core/guard/ReplyFlow.kt"
RUNNER = "app/src/main/java/com/autoreply/app/platform/ReplyRunner.kt"
STORE = "app/src/main/java/com/autoreply/app/core/guard/GreetedStore.kt"
IME = "app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt"
PROFILES = "app/src/main/assets/profiles.json"
REL = [ENGINE, FLOW, RUNNER, STORE, IME, PROFILES, "tools/verify_greet_only.py"]

CASES = [
    ("R1  他趣不再是 readFallback", PROFILES,
     '"com.xingjiabi.shengsheng": {\n    "_note": "他趣。',
     '"com.xingjiabi.shengsheng": {\n    "_note": "他趣。'),  # 下面单独改，这里占位不生效
]

# 用精确片段構造，避免 JSON 长文本锚点受换行/转义影响
CASES = [
    ("R2  greetOnly 分支被短路", ENGINE,
     "        if (greetOnly) {\n            pickGreeting(greetings, peer, echo)?.let {",
     "        if (false) { // greetOnly\n            pickGreeting(greetings, peer, echo)?.let {"),

    ("R3  打招呼不再 single", ENGINE,
     '                return Result.Draft(it, 1, 0, 0, 0, single = true, source = "开场白库")',
     '                return Result.Draft(it, 1, 0, 0, 0, single = false, source = "开场白库")'),

    ("R4  库全填不上时不再 Blocked（退回模型句）", ENGINE,
     '            return Result.Blocked("开场白库里没有填得上的句子（都带 {昵称}/{原话}，而这里读不到）")',
     '            return Result.Draft("在吗", 1, 0, 0, 0, single = true, source = "开场白库")'),

    ("R5  打招呼分支混进多发开场白", ENGINE,
     '        if (greetOnly) {\n            pickGreeting(greetings, peer, echo)?.let {',
     '        if (greetOnly && config.greetingMulti) {\n            return Result.Draft("多段", 1, 0, 0, 0, single = true, source = "开场白（多条）")\n        }\n        if (greetOnly) {\n            pickGreeting(greetings, peer, echo)?.let {'),

    ("R6  「没有对话消息」不给 greetOnly 放行", ENGINE,
     '        if (turns.isEmpty() && !greetOnly) {\n            return Result.Blocked("没有对话消息")',
     '        if (turns.isEmpty()) {\n            return Result.Blocked("没有对话消息")'),

    ("R7  精力判断不给 greetOnly 例外", FLOW,
     '        if (tired && respectEnergy && !greetOnly) {\n            step("③ 精力：$energyNow 偏低，稍等一下")',
     '        if (tired && respectEnergy) {\n            step("③ 精力：$energyNow 偏低，稍等一下")'),

    ("R8  ReplyFlow 不把 greetOnly 传给 engine", FLOW,
     '            reengage = reengage,\n            greetOnly = greetOnly,\n            detail = detail,',
     '            reengage = reengage,\n            detail = detail,'),

    ("R9  ReplyRunner 不查已招呼账本", RUNNER,
     '        GreetedStore.check(service, pkg, peer, now)?.let { hit ->',
     '        (null as GreetedStore.Hit?)?.let { hit ->'),

    ("R10 交付判据恒 true（没填进去也记账）", RUNNER,
     '                    val delivered = r.filled || r.pending || r.copied',
     '                    val delivered = true'),

    ("R11 打招呼路径混进发送动作", RUNNER,
     '                        service.logAuto("打招呼：$state · ${text.take(20)}")',
     '                        service.logAuto("打招呼：$state · ${text.take(20)}")\n                        com.autoreply.app.platform.TextWriter.tapAt(service, 1f, 1f)'),

    ("R12 有昵称的 TTL 缩到 1 小时", STORE,
     '    const val KNOWN_TTL_MS = 3 * 24 * 3_600_000L',
     '    const val KNOWN_TTL_MS = 1 * 3_600_000L'),

    ("R13 读不到昵称的冷却放到 60 秒", STORE,
     '    const val UNKNOWN_COOLDOWN_MS = 6_000L',
     '    const val UNKNOWN_COOLDOWN_MS = 60_000L'),

    ("R14 面板不再区分打招呼平台", IME,
     '            val greetMode = com.autoreply.app.platform.Profiles.forPackage(boundPkg)\n                ?.let { it.readFallback || it.proactiveGreet } == true',
     '            val greetMode = false'),

    ("R15 panelSig 不带 boundPkg", IME,
     '        return "$boundPkg\\u241E$phrases\\u241E$feats"',
     '        return "$phrases\\u241E$feats"'),

    ("R16 打招呼与用开场白并存", IME,
     '            } else if (cfg.feature(com.autoreply.app.core.Feature.GREETING)) {\n                actionCells += panelCard("用开场白") { useGreetingHook() }',
     '            }\n            if (cfg.feature(com.autoreply.app.core.Feature.GREETING)) {\n                actionCells += panelCard("用开场白") { useGreetingHook() }'),

    ("R17 面板 runOnce 不传 greetOnly", IME,
     '            .runOnce(manual = true, reengage = reengage, greetOnly = greetOnly) { r ->',
     '            .runOnce(manual = true, reengage = reengage) { r ->'),
]


def newline_of(path):
    data = open(path, "rb").read()
    return "\r\n" if b"\r\n" in data else "\n"


def run(dst):
    p = subprocess.run(
        [sys.executable, os.path.join(dst, "tools", "verify_greet_only.py")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("✗")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_greet_only_")
    try:
        for rel in REL:
            src = os.path.join(ROOT, rel)
            to = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(src, to)

        code, red = run(dst)
        print("原样：%s" % ("绿（判据可跑）" if code == 0 else "红 %d 项 —— 判据本身有问题" % len(red)))
        if code != 0:
            for r in red:
                print("   " + r)
            return 1

        cases = list(CASES)
        # R1 单独做 JSON 文本替换（去掉他趣 readFallback 字段）
        cases.insert(0, (
            "R1  他趣不再是 readFallback", PROFILES,
            '"readFallback": true,',
            '"readFallback": false,',
        ))

        misses = 0
        for name, rel, old, new in cases:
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
            print("%s → %s%s" % (
                name, "✓ 变红" if hit else "✗ 仍然绿（判据没咬住）",
                ("：" + red[0]) if red else "",
            ))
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
