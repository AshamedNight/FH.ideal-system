#!/usr/bin/env python3
"""
验证「提问模式判定」与「破功检测器 oocOf」。

两件事都直接决定回复像不像人，而且都能用纯规则复现，所以放本地跑：

1. `askMode`：对方说了有信息量的话 → ON_TOPIC（只许顺着追问，**不给题库**）；
   对方只回「嗯/好的」→ CHANGE_TOPIC（才给 3 条换题钩子）。
   上一版最严重的 bug 就是不分模式，一律塞 6 条随机题库，
   于是"聊着体检突然问你几点睡"。

2. `oocOf`：抓 AI 套话 / 波浪号表情 / 复述对方 / 小作文。
   命中就重写一次；**误伤比漏判更糟**（正常口语被改坏），所以每条都要有反例。

对应 Kotlin 里的 `ReplyEngine.oocOf` 与 `askMode` 的 when 分支。
"""
import re
import sys

FILLER_REPLIES = {
    "嗯", "嗯嗯", "哦", "哦哦", "好", "好的", "行", "行吧",
    "哈哈", "哈哈哈", "还行", "还好", "可以", "可以的",
    "没事", "随便", "不知道", "是啊", "对啊",
}

PUNCT = re.compile(r"[\s!-/:-@\[-`{-~，。！？、～~…]")
NEGATION_FRAME = re.compile(r"不是[^。！？\n]{1,14}[，,]\s*而是")
LIST_MARKER = re.compile(r"(?m)^\s*[1-3][.、]")
EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
EMOJI_STRIP = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0E\uFE0F\u200D\\s]+")
BRACKET_EMOJI_ONLY = re.compile(r"^(\[[^\[\]]{1,8}\]\s*)+$")
BIG_LAUGH = re.compile(r"哈{4,}")
BOT_SELF_EXPOSE = re.compile(r"(我是|是个|当成|像个|AI|人工智能|自动回复)\s*机器人")


def is_emoji_only(text: str) -> bool:
    t = (text or "").strip()
    if not t or t in ("[语音]", "[视频]", "[红包]", "[通话]"):
        return False
    if t == "[表情]" or BRACKET_EMOJI_ONLY.match(t):
        return True
    if not EMOJI.search(t):
        return False
    return EMOJI_STRIP.sub("", t) == ""

TAGS = ["总之", "一句话说", "说到底", "综上所述", "总结一下",
        "希望对你有帮助", "如果你想的话", "我还可以帮你", "需要的话我",
        "理解你的感受", "确实不容易", "加油哦", "祝你",
        "值得注意的是", "总的来说", "听起来很不错", "很有意思呢"]


def ask_mode(last_other: str, followup: str = "") -> str:
    if followup:
        return "FOLLOWUP"
    bare = PUNCT.sub("", last_other or "")
    if len(bare) >= 5 and bare not in FILLER_REPLIES:
        return "ON_TOPIC"
    return "CHANGE_TOPIC"


def ooc_of(text: str, last_other: str, burst: bool = False, emoji: int = 0) -> str | None:
    if NEGATION_FRAME.search(text):
        return "不是…而是…这种总结腔"
    for t in TAGS:
        if t in text:
            return f"像客服套话「{t}」"
    if LIST_MARKER.search(text):
        return "分点罗列"
    if "~" in text or "～" in text:
        return "用了波浪号"
    if emoji <= 10 and not is_emoji_only(last_other) and EMOJI.search(text):
        return "用了表情符号"
    if "!!" in text or "！！" in text:
        return "连用感叹号"
    if BIG_LAUGH.search(text):
        return "刷「哈哈哈哈」"
    mine = PUNCT.sub("", text)
    hers = PUNCT.sub("", last_other or "")
    if len(hers) >= 8 and len(mine) >= 10:
        for i in range(len(hers) - 7):
            if hers[i:i + 8] in mine:
                return "复述了对方的话"
    if not burst and len(last_other or "") <= 4 and len(text) > 48:
        return "对方只回了几个字，你写得太长"
    return None


def main():
    ok = True
    cases = []

    # ---- askMode ----
    for desc, last_other, want in [
        ("对方说了完整一句 → 顺着追问", "我妈明天去做体检，我有点担心", "ON_TOPIC"),
        ("对方只回「嗯」→ 换题", "嗯", "CHANGE_TOPIC"),
        ("对方回「好的」→ 换题", "好的", "CHANGE_TOPIC"),
        ("对方回「哈哈哈」→ 换题", "哈哈哈", "CHANGE_TOPIC"),
        ("有跟进项 → 只跟进", "嗯", "FOLLOWUP"),
    ]:
        got = ask_mode(last_other, "我明天要面试" if want == "FOLLOWUP" else "")
        cases.append((f"askMode：{desc}", got == want, f"实际 {got}"))

    # ---- oocOf 命中 ----
    for desc, text, last_other, want_hit in [
        ("否定式对比", "这不是钱的问题，而是信任问题", "", True),
        ("客服套话", "我理解你的感受，确实不容易", "", True),
        ("波浪号", "早点睡吧~", "", True),
        ("刷哈", "哈哈哈哈你也太逗了", "", True),
        ("分点罗列", "1. 早点睡\n2. 多喝水", "", True),
        # 照搬对方原句里连续 8 个字（"妈明天去做体"）—— 这是最典型的机械复述
        ("复述对方 8 字", "你妈明天去做体检我陪你去吧", "我妈明天去做体检，我有点担心", True),
        ("对方四个字，这边小作文", "嗯嗯" + "，".join(["今天真的好累啊"] * 8), "嗯嗯", True),
        # ---- 不该误伤的正常口语 ----
        ("正常回一句", "刚忙完，你那边吃啥了", "你今天忙不忙", False),
        ("带口头禅", "说实话我也懒得动", "在干嘛呢", False),
        ("报自己情况", "06的，在淄博读书", "你多大啊", False),
        ("两个感叹号以内不误伤", "行啊，那就这么定", "周末去爬山吗", False),
    ]:
        got = ooc_of(text, last_other)
        hit = got is not None
        cases.append((f"oocOf：{desc}", hit == want_hit, f"实际 {got!r}"))

    # ---- tone.emoji > 10 放行基础表情，但波浪号与 AI 套话照旧拦截 ----
    for desc, text, emoji_val, want_hit in [
        ("emoji=0 拦截表情", "好家伙哈😂", 0, True),
        ("emoji=18 放行基础表情", "好家伙哈😂", 18, False),
        ("emoji=18 仍拦波浪号", "早点睡吧~", 18, True),
        ("emoji=18 仍拦AI套话", "我理解你的感受😂", 18, True),
    ]:
        got = ooc_of(text, "", emoji=emoji_val)
        hit = got is not None
        cases.append((f"oocOf(emoji)：{desc}", hit == want_hit, f"实际 {got!r}"))

    # ---- 对方单发表情判定 & emoji=0 人设遇到对方发表情时放行基础表情 ----
    for desc, text, want in [
        ("占位符[表情]", "[表情]", True),
        ("平台方括号[微笑]", "[微笑]", True),
        ("纯Unicode表情😂", "😂", True),
        ("带变体符❤️", "❤️", True),
        ("文字+表情不算纯表情", "哈哈😂", False),
        ("[语音]不算表情", "[语音]", False),
    ]:
        got = is_emoji_only(text)
        cases.append((f"isEmojiOnly：{desc}", got == want, f"实际 {got}"))

    got_reply_emoji = ooc_of("😂", "[表情]", emoji=0)
    cases.append(("oocOf：对方单发表情时 emoji=0 也放行回表情", got_reply_emoji is None, f"实际 {got_reply_emoji!r}"))

    # ---- 「机器人」防误杀：聊机器人公司/扫地机器人不拦，自曝仍拦 ----
    for desc, text, want_hit in [
        ("聊机器人公司不误杀", "机器人公司听起来挺厉害啊，你们主要做什么方向的？", False),
        ("聊扫地机器人不误杀", "扫地机器人确实省事", False),
        ("自曝我是机器人必拦", "你好，我是机器人助手", True),
        ("自曝AI机器人必拦", "我只是一个AI机器人", True),
    ]:
        hit = bool(BOT_SELF_EXPOSE.search(text))
        cases.append((f"hitTaboo(机器人)：{desc}", hit == want_hit, f"实际 {hit}"))

    for desc, cond, detail in cases:
        print(("  ✓ " if cond else "  ✗ ") + desc + ("" if cond else f"  ({detail})"))
        ok = ok and cond

    print("\n通过" if ok else "\n未通过：先改 oocOf / askMode")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
