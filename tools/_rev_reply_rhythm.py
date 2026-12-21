#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""反向验证 verify_reply_rhythm.py：逐条把「按真实语料收口」的改动改坏，判据必须变红；还原后变绿。"""

import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
VERIFY = os.path.join(HERE, "verify_reply_rhythm.py")

FILES = [
    "app/src/main/java/com/autoreply/app/core/persona/Persona.kt",
    "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt",
    "app/src/main/java/com/autoreply/app/core/persona/Emotion.kt",
    "app/src/main/java/com/autoreply/app/core/AppConfig.kt",
    "app/src/main/java/com/autoreply/app/ui/SettingsActivity.kt",
    "app/src/main/java/com/autoreply/app/ui/HelpActivity.kt",
    "app/src/main/assets/personas/小陈同学.json",
    "app/src/main/assets/personas/小张-淄博.json",
    "tools/verify_reply_rhythm.py",
]


def run(verify_path):
    p = subprocess.run([sys.executable, verify_path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return p.returncode, p.stdout.decode("utf-8", "replace")


def mutate(tree, rel, old, new, count=1):
    p = os.path.join(tree, rel)
    s = open(p, encoding="utf-8", newline="").read()
    if old not in s:
        raise SystemExit("锚点不存在：%s :: %s" % (rel, old[:70]))
    s2 = s.replace(old, new, count)
    open(p, "w", encoding="utf-8", newline="").write(s2)
    return p, s


CASES = [
    ("R1 fromJson 不读 rhythm 段",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/persona/Persona.kt",
                      "rhythm = o.optJSONObject(\"rhythm\").toRhythm(),", "")),
    ("R2 effectiveMaxChars 改成 maxOf（人设可以放大上限）",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/persona/Persona.kt",
                      "minOf(configCap, rhythm.maxChars)", "maxOf(configCap, rhythm.maxChars)")),
    ("R3 effectiveBurstChance：设置页 0 锁不住（人设能把分条打开）",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/persona/Persona.kt",
                      "configPct <= 0 -> 0", "configPct <= 0 -> rhythm.burstPct")),
    ("R4 burst_pct 缺省从 -1 变 0（不写就是关闭）",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/persona/Persona.kt",
                      'optInt("burst_pct", -1)', 'optInt("burst_pct", 0)')),
    ("R5 adaptiveMaxChars 恢复 18 字地板",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt",
                      "else -> (base * 0.75).toInt().coerceAtLeast(minOf(base, 6))",
                      "else -> (base * 0.75).toInt().coerceAtLeast(18)")),
    ("R6 超长不再进重写条件",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt",
                      "(needAsk || slop != null || jargon != null || overlong > 0) && !reinforced",
                      "(needAsk || slop != null || jargon != null) && !reinforced")),
    ("R7 stripPeriods 退回只 trim（句中句号不换成逗号）",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt",
                      'var t = raw.trim().replace(Regex("。+"), "，")', "var t = raw.trim()")),
    ("R8 buildUser 恢复提问 +12 字",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt",
                      "val cap = adaptiveMaxChars(turns, baseCap)",
                      "val cap = adaptiveMaxChars(turns, baseCap).let { if (askMode == AskMode.NONE) it else maxOf(it + 12, 26) }")),
    ("R9 分条掷骰退回裸 config.burstChance",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt",
                      "burstPct > 0 && Random.nextInt(100) < burstPct",
                      "config.burstChance > 0 && Random.nextInt(100) < config.burstChance")),
    ("R10 burstChance 默认退回 30",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/AppConfig.kt",
                      "sp.getInt(KEY_BURST_CHANCE, 55)", "sp.getInt(KEY_BURST_CHANCE, 30)")),
    ("R11 askChance 默认退回 45",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/AppConfig.kt",
                      "sp.getInt(KEY_ASK_CHANCE, 25)", "sp.getInt(KEY_ASK_CHANCE, 45)")),
    ("R12 Emotion 去掉反应词密度约束",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/persona/Emotion.kt",
                      'appendLine("  这些词是留着接情绪的，不是每句的句首装饰：十条消息里顶多一两条用得上，对方只是平常说件事就别硬套")',
                      "// 密度约束被删")),
    ("R13 styleRules 口头禅退回「偶尔可以用」",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/persona/Persona.kt",
                      '"- 口头禅极少用：下面这些词十条里顶多露一两次，别当句首口头禅、别连着用："',
                      '"- 偶尔可以用这些口头禅："')),
    ("R14 小陈样板把「呀」加回第 4 条",
     lambda t: mutate(t, "app/src/main/assets/personas/小陈同学.json",
                      '"a": "就打王者"', '"a": "就打王者呀"')),
    ("R15 小张 max_chars 放到 35（超出语料 p90+5）",
     lambda t: mutate(t, "app/src/main/assets/personas/小张-淄博.json",
                      '"max_chars": 18', '"max_chars": 35')),
    ("R16 styleRules 不渲染 rhythm.note",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/persona/Persona.kt",
                      "if (rhythm.note.isNotBlank()) {", "if (false) {")),
    ("R17 非 burst 超长重写又叫它「拆成两行」",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt",
                      '"这次只发一条，不要分行：只留最要紧的那一句，次要的半句直接砍掉，"',
                      '"能拆成两条短的就拆成两行，"')),
    ("R18 burst 提示退回「2~3 条」不限三条",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt",
                      "拆成 2~3 条（多数是两条，真有三件事才三行）", "拆成 2~3 条")),
    ("R19 Emotion 语气词只禁不带（去掉「什么时候自然带」）",
     lambda t: mutate(t, "app/src/main/java/com/autoreply/app/core/persona/Emotion.kt",
                      "）只是偶尔：十条里两三条句尾带一个就够，一条最多一个；轻松的接话、答应、打招呼时自然地带一个，别每条都缀，也别给普通陈述句硬加「呢」「呀」。",
                      "）只是偶尔：十条里两三条句尾带一个就够，一条最多一个；别每条都缀，也别给普通陈述句硬加「呢」「呀」。")),
]


def main():
    tmp = tempfile.mkdtemp(prefix="rev_rhythm_")
    try:
        for rel in FILES:
            s = os.path.join(ROOT, rel)
            d = os.path.join(tmp, rel)
            os.makedirs(os.path.dirname(d), exist_ok=True)
            shutil.copyfile(s, d)
        rc, out = run(os.path.join(tmp, "tools", "verify_reply_rhythm.py"))
        if rc != 0:
            print("原始镜像就不过：\n" + out[-1500:])
            return 1
        print("原始镜像：绿（rc=0）")
        ok = True
        for name, fn in CASES:
            try:
                fn(tmp)
                rc, out = run(os.path.join(tmp, "tools", "verify_reply_rhythm.py"))
                red = rc != 0 and "✗" in out
                print(("  红 " if red else "  仍然绿 ✗ ") + name)
                if not red:
                    ok = False
            finally:
                for rel in FILES:
                    shutil.copyfile(os.path.join(ROOT, rel), os.path.join(tmp, rel))
        rc, out = run(os.path.join(tmp, "tools", "verify_reply_rhythm.py"))
        print("还原后：" + ("绿（rc=0）" if rc == 0 else "红！\n" + out[-800:]))
        ok = ok and rc == 0
        return 0 if ok else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
