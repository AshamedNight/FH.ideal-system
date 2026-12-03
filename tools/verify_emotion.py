#!/usr/bin/env python3
"""
验证情绪层（core/persona/Emotion.kt）与「你们之前聊过」的闸门。

## 为什么要单独验

情绪判定全是关键词表，**判错不报错**：把「好家伙」判成敷衍、把「积累」判成累，
出来的回复就会对着平静的一句话加油添醋 —— 屏幕上看不出是规则错了，只觉得"怪"。
和 verify_fact_extractor.py 一样，用同样几种真实会出现的句子钉住规则。

## 为什么从 .kt 源码里读词表，而不是在 Python 里抄一份

抄一份就会漂移：改了 Kotlin 忘了改脚本，这里永远是绿的（假通过）。
所以词表用正则从源码里抽，抽不到就直接失败 —— 那是脚本本身该修了。

用法：python tools/verify_emotion.py
"""
import re
import sys
from pathlib import Path

KT = Path("app/src/main/java/com/autoreply/app/core/persona/Emotion.kt")
ENGINE = Path("app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt")


def fail(msg):
    print(f"  ✗ {msg}")
    return False


def read_words(src, name):
    """从 `SAD_WORDS = listOf(...)` / `COLD_WHOLE = setOf(...)` 里抽字符串。"""
    m = re.search(rf"{name}\s*=\s*(?:listOf|setOf)\((.*?)\)\s*\n", src, re.S)
    if not m:
        return None
    return [s for s in re.findall(r'"([^"]*)"', m.group(1)) if s]


def mood_of(text, words):
    """复刻 Emotion.moodOf：顺序 SAD → ANNOYED → TIRED → HAPPY → COLD。"""
    t = text.strip()
    if not t:
        return "NEUTRAL"
    for key in ("SAD_WORDS", "ANNOYED_WORDS", "TIRED_WORDS", "HAPPY_WORDS"):
        if any(w in t for w in words[key]):
            return key.replace("_WORDS", "")
    bare = t.strip("，。！？、～~… \t\n")
    if len(bare) <= 3 and bare in words["COLD_WHOLE"]:
        return "COLD"
    return "NEUTRAL"


def ago_text(days):
    if days >= 60:
        return f"{days // 30} 个月前"
    if days >= 21:
        return "半个多月前"
    if days >= 14:
        return "两周前"
    return f"{days} 天前"


def recap_line(first_days, last_days):
    """复刻 SessionStore.recapLine 的闸门（不含 SQL 部分）。"""
    if first_days < 2 or last_days < 2:
        return ""
    return f"第一次聊是{ago_text(first_days)}，上次聊是{ago_text(last_days)}。"


def main():
    ok = True

    if not KT.is_file():
        return fail(f"找不到 {KT}")

    src = KT.read_text(encoding="utf-8")
    words = {}
    for name in ("SAD_WORDS", "ANNOYED_WORDS", "TIRED_WORDS", "HAPPY_WORDS", "COLD_WHOLE"):
        got = read_words(src, name)
        if not got:
            ok = fail(f"{name} 没从源码里抽出来（改了写法就要同步改这个脚本）")
        words[name] = got or []
    if not ok:
        print("\n未通过：先让脚本能读到词表")
        return 1

    cases = [
        ("喊累", "今天累死了，还没下班", "TIRED"),
        ("加班", "又加班到现在", "TIRED"),
        ("闷烦", "烦死了，被领导骂了一顿", "ANNOYED"),
        ("吐槽离谱", "这事也太离谱了", "ANNOYED"),
        ("难受", "我妈住院了，我好难受", "SAD"),
        ("想哭", "今天真的想哭", "SAD"),
        ("开心", "我中奖了，太开心了", "HAPPY"),
        ("笑", "哈哈这个太逗了", "HAPPY"),
        ("单字敷衍", "嗯", "COLD"),
        ("带标点敷衍", "好的。", "COLD"),
        ("空串", "   ", "NEUTRAL"),
        ("只是报事", "我今天去买菜了", "NEUTRAL"),
        ("问到哪了", "你现在在哪呢", "NEUTRAL"),
        # 回归：contains 会把「好家伙」判成敷衍（"好"在 COLD 集合里），
        # 所以冷淡只能用"整条等于"来判。小陈的口头禅就是「好家伙哈」。
        ("口头禅不算冷淡", "好家伙哈", "NEUTRAL"),
        ("高兴里带好字", "好啊太棒了", "HAPPY"),
    ]
    for desc, text, want in cases:
        got = mood_of(text, words)
        ok = (got == want) and ok
        print(("  ✓ " if got == want else "  ✗ ") + f"moodOf：{desc}" + ("" if got == want else f"（实际 {got}，应为 {want}）"))

    # ---- 关系时间线的闸门：不够就一句都不说 ----
    recaps = [
        ("今天刚认识", 0, 0, ""),
        ("昨天刚认识", 1, 1, ""),
        ("隔了三天，但今天刚聊过", 10, 0, ""),
        ("隔了几天没聊", 12, 3, "第一次聊是12 天前，上次聊是3 天前。"),
        ("认识很久", 80, 4, "第一次聊是2 个月前，上次聊是4 天前。"),
        ("半年没聊", 200, 100, "第一次聊是6 个月前，上次聊是3 个月前。"),
    ]
    for desc, first, last, want in recaps:
        got = recap_line(first, last)
        ok = (got == want) and ok
        print(("  ✓ " if got == want else "  ✗ ") + f"recap：{desc}" + ("" if got == want else f"（实际 {got!r}，应为 {want!r}）"))

    # ---- 提示词接缝：三处必须真的挂上，否则就是"写了模块没调用" ----
    eng = ENGINE.read_text(encoding="utf-8") if ENGINE.is_file() else ""
    checks = [
        ("system 里挂上情绪层", "Emotion.systemBlock" in eng),
        ("user 里挂上情绪同频", "Emotion.userHint" in eng),
        ("喊累/难受时不提问", "Emotion.needsComfort(mood)" in eng),
        ("recap 进了 buildUser", "if (recap.isNotBlank())" in eng),
        ("分档边界 35/69", ("lv <= 35" in src) and ("lv <= 69" in src)),
    ]
    for desc, cond in checks:
        ok = cond and ok
        print(("  ✓ " if cond else "  ✗ ") + "接缝：" + desc)

    # ---- 破功检测放宽：一个感叹号/四个哈不许再被判破功 ----
    style = Path("app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt").read_text(encoding="utf-8")
    for desc, cond in [
        ("BIG_EXCLAIM 是三个以上", '[!！]{3,}' in style),
        ("BIG_LAUGH 是六个以上", '哈{6,}' in style),
        ("不再有 `!!` 直接判死", 'text.contains("!!")' not in style),
    ]:
        ok = cond and ok
        print(("  ✓ " if cond else "  ✗ ") + "放宽：" + desc)

    print("\n通过" if ok else "\n未通过：先改 Emotion.kt / ReplyEngine.kt")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
