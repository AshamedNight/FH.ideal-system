# -*- coding: utf-8 -*-
"""验算开场白的「槽位 + 游标轮换」行为。

本机没有 JDK，跑不了 Kotlin 单测。这里的做法是：
直接从 GreetingHooks.kt 里把 DEFAULT 那 20 条字符串读出来（不手抄，避免两份走偏），
再按 GreetingHooks.fill 和 ReplyEngine 里那段游标逻辑复刻一遍，看：

  1. 轮换是不是真的走完 20 条（旧实现按对方消息 hashCode 取模，只会用同一组）
  2. 昵称/原话填不上时，是不是跳过而不是发出字面的 {昵称}
  3. 昵称是纯数字（系统号）时会不会被拒
"""

import re
import pathlib

SRC = pathlib.Path(__file__).resolve().parents[1] / (
    "app/src/main/java/com/autoreply/app/core/llm/GreetingHooks.kt"
)

text = SRC.read_text(encoding="utf-8")
block = text.split("val DEFAULT: List<String> = listOf(", 1)[1].split("\n    )", 1)[0]
# 只取被双引号包起来的整行字符串，注释里的引号会带别的内容但不会单独成行
HOOKS = [m.group(1) for m in re.finditer(r'^\s*"([^"]*)",\s*$', block, re.M)]

SLOT_NAME, SLOT_ECHO, SLOT_TIME = "{昵称}", "{原话}", "{时段}"


def fill(line, name, echo, time_word):
    s = line
    if SLOT_NAME in s:
        n = name.strip()
        if not n or len(n) > 12 or n.isdigit():
            return None
        s = s.replace(SLOT_NAME, n)
    if SLOT_ECHO in s:
        e = echo.strip()
        if not e or len(e) > 12:
            return None
        s = s.replace(SLOT_ECHO, e)
    if SLOT_TIME in s:
        if not time_word:
            return None
        s = s.replace(SLOT_TIME, time_word)
    return s.strip() or None


def run(name, echo, time_word, sends, cursor=0, show=False):
    used, out = [], []
    for _ in range(sends):
        start = cursor
        picked = None
        for offset in range(len(HOOKS)):
            i = (start + offset) % len(HOOKS)
            got = fill(HOOKS[i], name, echo, time_word)
            if got is None:
                continue
            cursor = (i + 1) % len(HOOKS)
            picked = (i, got)
            break
        if picked is None:
            out.append(None)
            continue
        used.append(picked[0])
        out.append(picked[1])
    if show:
        for i, s in enumerate(out, 1):
            print(f"  {i:>2}. {s}")
    return used, out


print(f"从源码读到 {len(HOOKS)} 条钩子\n")

print("【1】正常情况：昵称=小雅 / 原话=你好 / 时段=深夜，连发 25 次")
used, out = run("小雅", "你好", "深夜", 25, show=True)
print(f"  用到过的库下标：{sorted(set(used))}  → 共 {len(set(used))} 条不同")
assert len(set(used)) == len(HOOKS), "轮换没走完全库"
assert all("{" not in s for s in out if s), "有花括号漏出来了"

print("\n【2】昵称读不到：带 {昵称} 的那几条应当被跳过，不报错")
used2, out2 = run("", "你好", "晚上", 40)
print(f"  用到的下标：{sorted(set(used2))}")
print(f"  被跳过的下标：{sorted(set(range(len(HOOKS))) - set(used2))}")
for idx in sorted(set(range(len(HOOKS))) - set(used2)):
    print(f"    [{idx}] {HOOKS[idx]}")
assert all("{" not in s for s in out2 if s), "有花括号漏出来了"

print("\n【3】昵称是系统号（纯数字）→ 同样跳过")
used3, _ = run("8823", "你好", "晚上", 40)
print(f"  跳过：{sorted(set(range(len(HOOKS))) - set(used3))}")

print("\n【4】对方原话太长（>12 字）→ 引用型那几条跳过，不硬引用")
long_echo = "你好，我看了你的资料觉得挺有意思的"
used4, _ = run("小雅", long_echo, "晚上", 40)
print(f"  跳过：{sorted(set(range(len(HOOKS))) - set(used4))}")
for idx in sorted(set(range(len(HOOKS))) - set(used4)):
    print(f"    [{idx}] {HOOKS[idx]}")

print("\n【5】多发开场白：留空保留位置、填不上跳过、只剩一条不拆")


def multi_decide(lines, name, echo, time_word):
    """复刻 ReplyEngine 里 greetingMulti 那段：返回 (text, parts)。"""
    filled = []
    for raw in lines:
        s = raw.strip()
        if not s:
            continue
        v = fill(s, name, echo, time_word)
        if v:
            filled.append(v)
    if not filled:
        return None, []
    return "\n".join(filled), (filled if len(filled) > 1 else [])


t, parts = multi_decide(["第一条", "", "第三条"], "小雅", "你好", "晚上")
assert t == "第一条\n第三条", t
assert parts == ["第一条", "第三条"], parts
print(f"  · 三条里填两条 → text={t!r} parts={parts}")

t2, parts2 = multi_decide(["只填这一条", "", ""], "小雅", "你好", "晚上")
assert t2 == "只填这一条" and parts2 == [], (t2, parts2)
print("  · 只填第一条 → single，parts 为空（走单条老路）")

t3, _ = multi_decide(["", "", "只填第三条"], "小雅", "你好", "晚上")
assert t3 == "只填第三条", "第三条不该被顶到第一条"
print("  · 只填第三条 → 保留位置，只发第三条")

t4, _ = multi_decide(["{昵称}，在吗", "", ""], "", "你好", "晚上")
assert t4 is None, "昵称读不到时应整条跳过并回退到库"
print("  · 昵称缺失 → 整条跳过，返回 None（调用方回退到库/模型）")

t5, parts5 = multi_decide(["{昵称}在吗", "你在{时段}忙什么"], "小雅", "你好", "深夜")
assert t5 == "小雅在吗\n你在深夜忙什么", t5
assert all("{" not in s for s in parts5), "有花括号漏出来了"
print(f"  · 带槽位两条 → {t5!r}（花括号都已替换）")

print("\n【6】二次招呼（含缘分小助手识别、独立游标轮换、留空走模型、不走多发三条）")
rejoin_block = text.split("val REJOIN_DEFAULT: List<String> = listOf(", 1)[1].split("\n    )", 1)[0]
REJOIN_HOOKS = [m.group(1) for m in re.finditer(r'^\s*"([^"]*)",\s*$', rejoin_block, re.M)]
assert len(REJOIN_HOOKS) >= 6, f"REJOIN_DEFAULT 条数过少：{len(REJOIN_HOOKS)}"

ENGINE_SRC = pathlib.Path(__file__).resolve().parents[1] / (
    "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt"
)
NQ_SRC = pathlib.Path(__file__).resolve().parents[1] / (
    "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt"
)
engine_text = ENGINE_SRC.read_text(encoding="utf-8")
nq_text = NQ_SRC.read_text(encoding="utf-8")


def read_kotlin_list(src, name):
    blk = src.split(f"val {name} = listOf(", 1)[1].split("\n    )", 1)[0]
    return re.findall(r'"([^"]+)"', blk)


ASSISTANT_WORDS = read_kotlin_list(engine_text, "ASSISTANT_GREETING_WORDS")
GREETING_WORDS = read_kotlin_list(engine_text, "GREETING_WORDS")
ATTRIB_TAGS = read_kotlin_list(nq_text, "ASSISTANT_ATTRIBUTION_TAGS")
ASCII_GREETING = re.compile(r"(?<![a-z])(hello|hi|hey)(?![a-z])")


def is_just_greeting(t):
    s = t.strip()
    if not s:
        return False
    if any(w in s for w in ASSISTANT_WORDS):
        return True
    if len(s) > 12:
        return False
    low = s.lower()
    return any(w in low for w in GREETING_WORDS) or bool(ASCII_GREETING.search(low))


def is_assistant_attrib_tag(t):
    s = t.strip()
    return 3 <= len(s) <= 18 and any(w in s for w in ATTRIB_TAGS)


# 6a. 词表与来源标签识别
for sample, want in [
    ("你好", True),
    ("Hi", True),
    ("Hello呀", True),
    ("this is good", False),
    ("很高兴认识你", True),
    ("来自缘分小助手：有缘刷到你，认识一下吗", True),
    ("缘分小助手帮你打了个招呼，快来聊聊吧", True),
    ("你好，我想问问你平时周末都喜欢干嘛", False),
    ("晚安", False),
]:
    got = is_just_greeting(sample)
    assert got == want, f"is_just_greeting({sample!r})={got}, want={want}"

for tag, want in [
    ("来自缘分小助手", True),
    ("缘分小助手", True),
    ("自动打招呼", True),
    ("缘分天使 发现你俩匹配度较高 和他聊聊看，别错过缘分哦。", False),
    ("爱聊猫发现你俩今天很有缘~ 赶快聊聊吧，别错过缘分~", False),
]:
    got = is_assistant_attrib_tag(tag)
    assert got == want, f"is_assistant_attrib_tag({tag!r})={got}, want={want}"
print("  · 纯招呼 / 大小写 Hi / 缘分小助手来源标签判定全部命中")


# 6b. 首次开场白（多发优先于库） vs 二次招呼（填了生效、留空走模型、独立游标）
def route_greeting(
    turns,
    *,
    greeting_enabled=True,
    greeting_multi=True,
    multi_lines=("多发1", "多发2", "多发3"),
    greeting_lines=("单条库1", "单条库2"),
    rejoin_lines=(),
    rejoin_cursor=0,
    reengage=False,
    peer="小雅",
    time_word="晚上",
):
    i_said = any(not from_other for _, from_other, _ in turns)
    others = [t for t in turns if t[1]]
    last_other = others[-1] if others else None
    peer_is_latest = bool(turns) and turns[-1][1]
    peer_greeted = last_other is not None and (last_other[2] or is_just_greeting(last_other[0]))
    echo = last_other[0] if last_other else ""

    if greeting_enabled and not i_said and peer_greeted:
        if greeting_multi:
            mt, mp = multi_decide(multi_lines, peer, echo, time_word)
            if mt:
                return ("multi", mt, mp, rejoin_cursor)
        for line in greeting_lines:
            v = fill(line, peer, echo, time_word)
            if v:
                return ("single_pool", v, [], rejoin_cursor)

    is_rejoin = (not reengage) and i_said and peer_is_latest and peer_greeted
    if is_rejoin and rejoin_lines:
        for offset in range(len(rejoin_lines)):
            i = (rejoin_cursor + offset) % len(rejoin_lines)
            v = fill(rejoin_lines[i], peer, echo, time_word)
            if v:
                return ("rejoin_pool", v, [], (i + 1) % len(rejoin_lines))
    return ("llm", None, [], rejoin_cursor)


# 首次打招呼 + 同时开了开场白与多发三条 → 必须优先走多发三条
src, txt, pts, _ = route_greeting([("你好", True, False)])
assert src == "multi" and pts == ["多发1", "多发2", "多发3"], (src, txt, pts)
print("  · 首次开场白同时开多发三条 → 优先走多发三条（不走上方单条库）")

# 已聊过 + 对方气泡带「来自缘分小助手」标记（哪怕正文是长句）+ 二次库已填 → 走二次招呼库轮换
c = 0
picked_rejoins = []
for _ in range(4):
    src, txt, pts, c = route_greeting(
        [("你好", True, False), ("在张店这边", False, False), ("有缘刷到你，方便认识一下吗", True, True)],
        rejoin_lines=REJOIN_HOOKS[:3],
        rejoin_cursor=c,
    )
    assert src == "rejoin_pool" and pts == [], (src, txt, pts)
    picked_rejoins.append(txt)
assert picked_rejoins == [REJOIN_HOOKS[0], REJOIN_HOOKS[1], REJOIN_HOOKS[2], REJOIN_HOOKS[0]], picked_rejoins
print(f"  · 已聊过 + 缘分小助手再次代发 → 走二次招呼库轮换：{picked_rejoins}")

# 已聊过 + 二次招呼留空 → 走模型（不发首次多发三条）
src_empty, _, _, _ = route_greeting(
    [("你好", True, False), ("在张店这边", False, False), ("你好", True, False)],
    rejoin_lines=(),
)
assert src_empty == "llm", src_empty
print("  · 二次招呼留空 → 退回模型接着聊（不走多发三条）")

# 破冰场景（最后是我方消息，虽然更早有对方招呼）→ 绝不误触发二次招呼
src_reengage, _, _, _ = route_greeting(
    [("你好", True, False), ("在张店这边", False, False)],
    rejoin_lines=REJOIN_HOOKS[:3],
    reengage=True,
)
assert src_reengage == "llm", src_reengage
print("  · 破冰模式 → 不误触发二次招呼库")

print("\n全部断言通过")
