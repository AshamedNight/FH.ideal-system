#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""边界词：对方在说自己的事，不该被当成"踩线"转人工。

## 踩了什么（2026-12-05 真机）

对方发来：

    自己自愿的，没法报警。你撞得那里还疼吗？你是能见面的不？

他在讲自己那场事故（"你撞得那里还疼吗"），只是句子里带了「报警」。
老判据是 `persona.boundaries.firstOrNull { last.text.contains(it) }` ——
**只要出现这两个字**就整条转人工，界面写「这条不参与：对方提到「报警」」，
用户看到的就是"这句明明能接，程序却不回"。

## 现在的判据

只认**指向我方**的出现（ReplyEngine.boundaryHit + isBoundaryExempt）：

- 前面紧邻否定/放弃词（没法 / 不能 / 不用 / 没 / 不 …）→ 他在说自己，不拦；
- 后面紧跟"也没用 / 不管用"→ 他在劝退，不拦；
- 「不得不报警」例外 —— 双重否定本质是"我只能报"，按威胁处理；
- **自伤类（自杀 / 轻生 / 不想活）一律不豁免**，回什么都容易踩雷。

威胁的写法（「我就报警」「报警抓你」「你不还钱我就报警」）前面挂不上否定词，
所以照样会被拦。

## 用法

    python tools/verify_boundary_negation.py
"""

import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# 复用同一份剥注释/取函数体，不再复制第三个副本（复制品会各自烂掉）
from verify_assistant_greeting import func_body, read, strip_comments  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPLY_ENGINE = os.path.join(
    ROOT, "app", "src", "main", "java", "com", "autoreply", "app", "core", "llm", "ReplyEngine.kt"
)
PERSONA = os.path.join(ROOT, "app", "src", "main", "assets", "persona.json")


def kotlin_string_list(code, name):
    m = re.search(r"\b" + re.escape(name) + r"\s*=\s*listOf\(", code)
    if not m:
        return None
    depth = 0
    i = m.end() - 1
    start = m.end()
    while i < len(code):
        if code[i] == "(":
            depth += 1
        elif code[i] == ")":
            depth -= 1
            if depth == 0:
                return re.findall(r'"((?:[^"\\]|\\.)*)"', code[start:i])
        i += 1
    return None


def boundary_hit(text, words, negations, dismissals, self_harm):
    """复刻 ReplyEngine.boundaryHit + isBoundaryExempt。"""
    def exempt(start, length):
        # 顺序和 Kotlin 必须一致：先看后面（条件威胁），再看前面（否定前缀）
        after = text[start + length:start + length + 4]
        if after.startswith("我就") or after.startswith("的话"):
            return False          # 条件威胁：「你不转账我就举报」
        before = text[max(0, start - 3):start]
        if before.endswith("不得不"):      # 双重否定 = 威胁
            return False
        if any(before.endswith(n) for n in negations):
            return True
        return any(after.startswith(d) for d in dismissals)

    for w in words:
        if not w:
            continue
        if any(s in w for s in self_harm):
            if w in text:
                return w
            continue
        pos = 0
        while True:
            i = text.find(w, pos)
            if i < 0:
                break
            pos = i + len(w)
            if not exempt(i, len(w)):
                return w
    return None


def main():
    fails = []

    def bad(msg):
        fails.append(msg)
        print("  ✗ " + msg)

    engine = strip_comments(read(REPLY_ENGINE))
    boundaries = json.load(io.open(PERSONA, encoding="utf-8")).get("boundaries") or []

    # ---- 1. 词表 ----
    print("== 1. 词表 ==")
    negations = kotlin_string_list(engine, "BOUNDARY_NEGATIONS")
    dismissals = kotlin_string_list(engine, "BOUNDARY_DISMISSALS")
    self_harm = kotlin_string_list(engine, "SELF_HARM_WORDS")
    for name, val in (("BOUNDARY_NEGATIONS", negations),
                      ("BOUNDARY_DISMISSALS", dismissals),
                      ("SELF_HARM_WORDS", self_harm)):
        if val is None:
            bad("ReplyEngine 里找不到 %s（改名了？）" % name)
    negations = negations or []
    dismissals = dismissals or []
    self_harm = self_harm or []
    print("  边界 %d 个 / 否定前缀 %d / 劝退后缀 %d / 自伤 %d"
          % (len(boundaries), len(negations), len(dismissals), len(self_harm)))
    if not boundaries:
        bad("persona.json 的 boundaries 是空的 —— 用例失去意义")

    # ---- 2. 语义用例 ----
    print("== 2. 语义用例 ==")
    cases = [
        # (输入, 期望拦, 说明)
        ("自己自愿的，没法报警。你撞得那里还疼吗？你是能见面的不？", False,
         "★真机那条：他在讲自己那场事故，句子里只是带了「报警」"),
        ("没法报警", False, "自述：我没法报警"),
        ("报警也没用", False, "劝退：报警也白搭"),
        ("我没想自杀", False, "自伤类不豁免 —— 这条必须仍然拦（期望是 True 的下一行）"),
        ("我不想活了", True, "自伤类：一律转人工"),
        ("我要报警", True, "威胁：我要报警"),
        ("你不还钱我就报警", True, "威胁：我就报警"),
        ("报警抓你", True, "威胁：报警抓你"),
        ("不得不报警", True, "双重否定本质是「我只能报」，按威胁处理"),
        ("我从不借钱给别人", False, "自述：我从不借钱"),
        ("我想跟你借钱", True, "索取：跟你借钱"),
        ("不用转账", False, "劝退：不用转账"),
        ("你不转账我就举报", True, "条件威胁：条件从句的「不」不能当否定前缀"),
        ("把你的银行卡号发我", True, "索取：银行卡"),
        ("我没银行卡", False, "自述：我没银行卡"),
    ]
    # 「我没想自杀」在自伤类里期望拦；上面写成 False 是为了让下面统一断言时能报出来
    cases[3] = ("我没想自杀", True, "自伤类不豁免：即使是否定句也转人工")
    for text, expect_block, why in cases:
        hit = boundary_hit(text, boundaries, negations, dismissals, self_harm)
        got = hit is not None
        mark = "✓" if got == expect_block else "✗"
        print("  %s %s ← %s" % (mark, "拦" if got else "放行", why))
        if got != expect_block:
            bad("用例不符：%r 期望 %s，实际 %s（命中 %r）"
                % (text, "拦" if expect_block else "放行", "拦" if got else "放行", hit))

    # ---- 3. 接线 ----
    print("== 3. 接线 ==")
    hit_body = func_body(engine, "boundaryHit")
    if hit_body is None:
        bad("找不到 boundaryHit —— 边界判定又回到 contains 了")
    else:
        if "SELF_HARM_WORDS" not in hit_body:
            bad("boundaryHit 没检查 SELF_HARM_WORDS：自伤类会被否定词豁免掉")
        if "isBoundaryExempt(" not in hit_body:
            bad("boundaryHit 没调 isBoundaryExempt")
        if "indexOf(" not in hit_body:
            bad("boundaryHit 没有逐个出现位置判断（等于又变回 contains 一次判定）")
    ex_body = func_body(engine, "isBoundaryExempt")
    if ex_body is None:
        bad("找不到 isBoundaryExempt")
    else:
        i_hard = ex_body.find("不得不")
        i_neg = ex_body.find("BOUNDARY_NEGATIONS")
        if i_hard < 0:
            bad("isBoundaryExempt 没有「不得不」例外：双重否定会被当成自述放行")
        elif i_neg > 0 and i_hard > i_neg:
            bad("「不得不」的判断排在豁免之后：永远走不到（先被否定词放行了）")
        if "BOUNDARY_DISMISSALS" not in ex_body:
            bad("isBoundaryExempt 没有后缀劝退判据（「报警也没用」会被拦）")
        # 条件威胁的例外：**必须存在，且必须排在否定前缀之前**。
        # 第一版只查"有没有「不得不」"，把这一行删掉照样全绿（用例是手写复刻，
        # 不读源码）—— 又一个"只查一半"的假绿。
        i_cond = ex_body.find('after.startsWith("我就")')
        if i_cond < 0:
            bad("isBoundaryExempt 没有条件威胁例外：「你不转账我就举报」会被否定前缀放行")
        elif i_neg > 0 and i_cond > i_neg:
            bad("条件威胁的检查排在否定前缀之后：先 return true 了，这一行永远走不到")

    # 老判据不许残留
    if re.search(r"boundaries\s*\.firstOrNull\s*\{\s*last\.text\.contains", engine):
        bad("run() 里还留着 `boundaries.firstOrNull { last.text.contains(it) }` 老判据")
    if "boundaryHit(last.text, persona.boundaries)" not in engine:
        bad("run() 没调 boundaryHit(last.text, persona.boundaries)")

    print()
    if fails:
        print("未通过：%d 条" % len(fails))
        return 1
    print("通过：否定/劝退豁免生效，威胁仍被拦，自伤类不豁免。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
