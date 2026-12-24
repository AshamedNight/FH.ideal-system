#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验「聊久了会不会忘事」：上下文窗口够不够，事实回收会不会被扔掉。

## 为什么单独立一条

2026-12-07 用户报：「和 A 聊天达到 20 轮左右，会忘记之前说过的事实」。
这类问题**编译能过、日志正常、回复单看每一句都没毛病** —— 只有把
40 条消息按 `buildUser` 的规则切一遍，才知道第 1 条还在不在模型眼前。

它也是唯一能用数字钉住的"像不像人"：忘记事实是可以量化到条数的，
而"有没有情绪"不行。

## 为什么不在这里写死 32 / 16

数字从 .kt 源码正则读，读不到直接失败。抄一份的后果和 verify_emotion.py
里写的一样：改了 Kotlin 忘了改脚本，脚本永远绿（假通过）。

用法：python tools/verify_recall.py
"""
import re
import sys
from pathlib import Path

ENGINE = Path("app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt")
MEMORY = Path("app/src/main/java/com/autoreply/app/core/llm/ConversationMemory.kt")
STORE = Path("app/src/main/java/com/autoreply/app/core/memory/SessionStore.kt")


def fail(msg):
    print(f"  ✗ {msg}")
    return False


def ok_(msg):
    print(f"  ✓ {msg}")
    return True


def const(src, name):
    m = re.search(rf"const val {name}\s*=\s*(\d+)", src)
    return int(m.group(1)) if m else None


def window(turns, ctx_turns, older_turns):
    """复刻 buildUser 的切分：原样最近 ctx_turns 条 + 更早的 older_turns 条压成摘要。

    源码是 `turns.takeLast(CONTEXT_TURNS)` 与
    `turns.dropLast(shown.size).takeLast(OLDER_TURNS)`，注意第二句的
    `dropLast(shown.size)` 是关键 —— 它保证两段不重叠。
    """
    shown = turns[-ctx_turns:] if len(turns) > ctx_turns else turns[:]
    rest = turns[:len(turns) - len(shown)] if len(shown) < len(turns) else []
    older = rest[-older_turns:] if len(rest) > older_turns else rest[:]
    return shown, older


def main():
    eng = ENGINE.read_text(encoding="utf-8") if ENGINE.is_file() else ""
    mem = MEMORY.read_text(encoding="utf-8") if MEMORY.is_file() else ""
    store = STORE.read_text(encoding="utf-8") if STORE.is_file() else ""
    if not eng:
        print("  ✗ 读不到 ReplyEngine.kt")
        return 1

    ctx_n = const(eng, "CONTEXT_TURNS")
    older_n = const(eng, "OLDER_TURNS")
    older_chars = const(eng, "OLDER_CHARS")
    max_turns = const(mem, "MAX_TURNS")

    print("== 窗口参数（从源码读）==")
    missing = [n for n, v in (("CONTEXT_TURNS", ctx_n), ("OLDER_TURNS", older_n),
                              ("OLDER_CHARS", older_chars), ("MAX_TURNS", max_turns))
               if v is None]
    if missing:
        fail("这些常量没读出来（改名了？）：" + "、".join(missing))
        return 1
    for name, v in (("CONTEXT_TURNS", ctx_n), ("OLDER_TURNS", older_n),
                    ("OLDER_CHARS", older_chars), ("MAX_TURNS", max_turns)):
        print(f"  {name} = {v}")

    ok = True

    # ---- 1. 20 轮必须装得下 ----
    # 20 轮 = 40 条消息（一问一答 2 条）。这是用户实测出问题的那条线，
    # 所以它是最低标准，不是"差不多就行"。
    need = 40
    got = ctx_n + older_n
    ok = (ok_(f"窗口覆盖 {got} 条 ≥ 20 轮({need} 条)")
          if got >= need else
          fail(f"窗口只覆盖 {got} 条 < 20 轮({need} 条)：第 {got // 2} 轮之后的事实会丢")) and ok

    # ---- 2. 缓存要比窗口大 ----
    # 反了的话 takeLast 取到的永远是同一批，OLDER 段恒为空 ——
    # 表现是"更早聊过"永远不出现，且没有任何报错。
    ok = (ok_(f"缓存 {max_turns} 条 ≥ 窗口 {ctx_n + older_n} 条")
          if max_turns >= ctx_n + older_n else
          fail(f"缓存 {max_turns} < 窗口需求 {ctx_n + older_n}：OLDER 段永远是空的")) and ok

    # ---- 3. 摘要长度要装得下一个从句 ----
    # 16 字在中文里只够"我妈的血压最近又高了"这种单句，
    # 带个状语就断在半句上（实测："对方说「然后我就问你是见还」"）。
    ok = (ok_(f"摘要每条 {older_chars} 字，够装完整从句")
          if older_chars >= 24 else
          fail(f"摘要每条只有 {older_chars} 字，中文里断在半句上")) and ok

    # ---- 4. 接缝：真的用了这个常量，不是硬编码 ----
    # 上一版这里写的是 `.take(16)`，改常量不会有任何效果 ——
    # 这类"改了 A 没改 B"只有查源码能发现。
    # 2026-12-23 审阅 0-5：buildUser 里「# 更早聊过 / # 最近的对话」两段已删（历史只走
    # messages 原生多轮），所以 OLDER_CHARS 不再被 .take 使用。这里改为断言：
    #   （a）那段没了（不靠反复渲染历史）；
    #   （b）窗口常量仍被 buildHistory 用着（别把 CONTEXT/OLDER 删了）。
    # 看「渲染」而不是「提到」：注释里留着对这个段的说明（历史沿革），不算渲染。
    ok = (ok_("buildUser 不再渲染「# 更早聊过」（摘要段已删）")
          if 'appendLine("# 更早聊过' not in eng and 'appendLine("# 最近的对话' not in eng else
          fail("buildUser 又渲染「# 更早聊过 / 最近的对话」了 —— 与 messages 原生历史重复发一遍")) and ok
    ok = (ok_("buildHistory 仍按 CONTEXT_TURNS + OLDER_TURNS 取窗口")
          if "buildHistory(turns.takeLast(CONTEXT_TURNS + OLDER_TURNS))" in eng else
          fail("buildHistory 没按 CONTEXT_TURNS + OLDER_TURNS 取窗口了")) and ok

    # ---- 5. 事实不能"用过一次就扔" ----
    # SessionStore.takeDetail 原判据是 used_at=0，取出一次就永久作废。
    # 而"取出来"经常不等于"问成了"（回复被改、没发、对方没接）。
    ok = (ok_("细节池是冷却 24 小时，不是用过即废")
          if "used_at=0 OR used_at<=?" in store else
          fail("takeDetail 仍是 used_at=0：每条细节只给一次，忘了就永远想不起来")) and ok

    # ---- 6. 真拿 40 条跑一遍，看第 1 条还在不在 ----
    print("== 模拟 20 轮（40 条）==")
    turns = []
    for i in range(20):
        if i == 0:
            turns.append(("O", "我妈上周查出来高血压，医生让住院观察"))
            turns.append(("M", "那得赶紧去啊，别拖"))
        else:
            turns.append(("O", f"第{i}轮对方说的话，随便聊点什么"))
            turns.append(("M", f"第{i}轮我回的话，也随便"))
    shown, older = window(turns, ctx_n, older_n)
    all_text = " ".join(t for _, t in shown) + " ".join(t[:older_chars] for _, t in older)
    seen_plain = "高血压" in all_text
    seen_older = any("高血压" in t[:older_chars] for _, t in older)
    if seen_plain:
        where = "原样窗口" if any("高血压" in t for _, t in shown) else f"更早摘要（{older_chars} 字内）"
        ok_(f"第 1 条的事实「高血压」还在，位置：{where}")
    else:
        ok = fail("第 1 条的事实「高血压」已经完全不在上下文里 —— 这就是症状本身")

    # 25 轮（50 条）是"开始吃力"的边界：不判失败，但要让人看见极限在哪。
    # 注意这里只补 10 条 —— 25 轮 = 50 条，不是 70 条。多造会越过 MAX_TURNS，
    # 测的就不是窗口而是缓存淘汰了（那是另一回事，见 ConversationMemory.MAX_TURNS）。
    turns25 = turns + [("O" if i % 2 == 0 else "M", f"第{i}轮") for i in range(20, 30)]
    s25, o25 = window(turns25, ctx_n, older_n)
    lost = not any("高血压" in t[:older_chars] for _, t in o25 + s25)
    print(f"  {'!' if lost else '·'} 25 轮（50 条）：第 1 条事实" +
          ("已经出窗（可接受，真人也会忘了 25 轮前的细节）" if lost else "仍可见"))

    # ---- 7. 注释里的数字和代码对不上，说明改的时候漏了说明 ----
    if re.search(r"20 轮 = 40 条", eng):
        ok_( "注释里的换算和常量一致（20 轮 = 40 条）")
    else:
        ok = fail("注释里的「20 轮 = 40 条」没了：改窗口时把依据一起删了，下一个人会重新踩")

    print()
    if ok:
        print("通过")
        return 0
    print("未通过")
    return 1


if __name__ == "__main__":
    sys.exit(main())
