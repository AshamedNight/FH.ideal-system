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
EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B50]")
EMOJI_STRIP = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B50\uFE0E\uFE0F\u200D\\s]+")
BRACKET_EMOJI_ONLY = re.compile(r"^(\[[^\[\]]{1,8}\]\s*)+$")
BIG_LAUGH = re.compile(r"哈{6,}")
BIG_EXCLAIM = re.compile(r"[!！]{3,}")
BOT_SELF_EXPOSE = re.compile(r"(我是|是个|当成|像个|AI|人工智能|自动回复)\s*机器人")
CJK_CHAR = re.compile(r"[\u4E00-\u9FFF]")
DELIMITED_SHORTCODE = re.compile(r"(?::([a-zA-Z0-9_+]{2,20}):|\[([a-zA-Z0-9_+]{2,20})\]|/:([a-zA-Z0-9_+]{2,20})(?![a-zA-Z0-9_]))")

SHORTCODE_TO_EMOJI = {
    "moon": "🌙", "crescent_moon": "🌙", "full_moon": "🌕", "new_moon": "🌑",
    "sun": "☀️", "sunny": "☀️", "star": "⭐", "star2": "🌟",
    "heart": "❤️", "red_heart": "❤️", "broken_heart": "💔", "rose": "🌹",
    "smile": "😊", "blush": "😊", "grin": "😁", "joy": "😂",
    "laugh": "😂", "laughing": "😆", "rofl": "🤣", "wink": "😉",
    "kiss": "😘", "kissing_heart": "😘", "hug": "🤗", "cry": "😢",
    "sob": "😭", "sweat_smile": "😅", "thinking": "🤔", "angry": "😠",
    "rage": "😡", "sleepy": "😪", "zzz": "💤", "wave": "👋",
    "ok": "👌", "ok_hand": "👌", "thumbsup": "👍", "+1": "👍",
    "clap": "👏", "fire": "🔥", "coffee": "☕", "beer": "🍺",
    "cake": "🎂", "gift": "🎁", "100": "💯",
}

EMOJI_WORD_GROUPS = [
    (["🌙", "🌕", "🌖", "🌗", "🌘", "🌑", "🌒", "🌓", "🌔", "🌛", "🌜", "🌝", "🌚"], ["moon"]),
    (["☀️", "🌞"], ["sun", "sunny"]),
    (["⭐", "🌟"], ["star"]),
    (["❤️", "❤", "💕", "💗", "💖", "💘", "💓"], ["heart"]),
    (["🌹"], ["rose"]),
    (["😂", "🤣"], ["laugh", "joy"]),
    (["😊", "🙂", "😁", "😄"], ["smile"]),
    (["😭", "😢"], ["cry", "sob"]),
    (["😘"], ["kiss"]),
    (["🤗"], ["hug"]),
    (["👋"], ["wave"]),
    (["🔥"], ["fire"]),
    (["👍"], ["thumbsup"]),
    (["😴", "😪", "💤"], ["sleepy", "zzz"]),
]


def normalize_emoji_shortcodes(text: str) -> str:
    if not text:
        return text
    def repl(m):
        raw = (m.group(1) or m.group(2) or m.group(3)).lower()
        if raw.startswith("emoji_"):
            raw = raw[len("emoji_"):]
        return SHORTCODE_TO_EMOJI.get(raw, m.group(0))
    return DELIMITED_SHORTCODE.sub(repl, text)


def contains_emoji(text: str) -> bool:
    return bool(text) and ("[表情]" in text or bool(EMOJI.search(text)))


def restore_peer_emoji_words(reply: str, peer_recent: str) -> str:
    out = normalize_emoji_shortcodes(reply)
    if not out or not peer_recent or not CJK_CHAR.search(out):
        return out
    for emojis, words in EMOJI_WORD_GROUPS:
        peer_emoji = next((e for e in emojis if e in peer_recent), None)
        if not peer_emoji:
            continue
        for w in words:
            pat = re.compile(r"(?<![A-Za-z])" + re.escape(w) + r"(?![A-Za-z])", re.IGNORECASE)
            if pat.search(peer_recent):
                continue
            if pat.search(out):
                out = pat.sub(lambda _: peer_emoji, out)
    return out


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


def ooc_of(text: str, last_other: str, burst: bool = False, emoji: int = 0, reengage: bool = False, peer_used_emoji: bool | None = None) -> str | None:
    if peer_used_emoji is None:
        peer_used_emoji = is_emoji_only(last_other) or contains_emoji(last_other)
    if NEGATION_FRAME.search(text):
        return "不是…而是…这种总结腔"
    for t in TAGS:
        if t in text:
            return f"像客服套话「{t}」"
    if LIST_MARKER.search(text):
        return "分点罗列"
    if "~" in text or "～" in text:
        return "用了波浪号"
    if emoji <= 10 and not peer_used_emoji and EMOJI.search(text):
        return "用了表情符号"
    if BIG_EXCLAIM.search(text):
        return "堆感叹号"
    if BIG_LAUGH.search(text):
        return "刷「哈哈哈哈」"
    mine = PUNCT.sub("", text)
    hers = PUNCT.sub("", last_other or "")
    if len(hers) >= 8 and len(mine) >= 10:
        for i in range(len(hers) - 7):
            if hers[i:i + 8] in mine:
                return "复述了对方的话"
    if not burst and not reengage and last_other and len(last_other) <= 4 and len(text) > 48:
        return "对方只回了几个字，你写得太长"
    return None


def adaptive_max_chars(turns: list[tuple[str, bool]], base: int) -> int:
    """与 ReplyEngine.adaptiveMaxChars 同义：只收紧、绝不越过 base（人设 rhythm 接上后 base 可小到 11）。"""
    others = [text for text, from_other in turns if from_other]
    if not others:
        return base
    last = others[-1]
    q = ("?" in last or "？" in last or last.endswith(("吗", "么"))
         or (last.endswith("呢") and len(last) <= 14)
         or any(w in last for w in ("怎么样", "咋样", "什么", "多少", "几点", "哪里", "哪儿", "哪的",
                                    "要不要", "是不是", "有没有", "能不能", "会不会")))
    if len(last) >= 6 or q:
        return base
    return max(min(base, 6), int(base * 0.75))


def can_proceed_reengage_gate(turns: list[tuple[str, bool]], reengage: bool) -> bool:
    if not turns:
        return False
    has_other = any(from_other for _, from_other in turns)
    if not has_other and not reengage:
        return False
    last_is_mine = not turns[-1][1]
    if last_is_mine and not reengage:
        return False
    return True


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
        ("刷哈（六个）", "哈哈哈哈哈哈你也太逗了", "", True),
        ("分点罗列", "1. 早点睡\n2. 多喝水", "", True),
        # 照搬对方原句里连续 8 个字（"妈明天去做体"）—— 这是最典型的机械复述
        ("复述对方 8 字", "你妈明天去做体检我陪你去吧", "我妈明天去做体检，我有点担心", True),
        ("对方四个字，这边小作文", "嗯嗯" + "，".join(["今天真的好累啊"] * 8), "嗯嗯", True),
        # ---- 不该误伤的正常口语 ----
        ("正常回一句", "刚忙完，你那边吃啥了", "你今天忙不忙", False),
        ("带口头禅", "说实话我也懒得动", "在干嘛呢", False),
        ("报自己情况", "06的，在淄博读书", "你多大啊", False),
        ("两个感叹号以内不误伤", "行啊，那就这么定", "周末去爬山吗", False),
        # ---- 情绪出口：感叹号和「哈哈」从"出现即拦"改成"刷屏才拦"（2026-12-03） ----
        # 这两条是用户反馈"说话太正经"的直接来源：全禁的结果是每条都成了陈述句。
        ("一个感叹号是情绪", "真的假的！", "我中奖了", False),
        ("两个感叹号也是情绪", "真的假的！！", "我中奖了", False),
        ("三个感叹号算刷屏", "真的假的！！！", "我中奖了", True),
        ("四个哈是正常笑", "哈哈哈哈你也太逗了", "", False),
        ("五个哈也放行", "哈哈哈哈哈真的", "", False),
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

    # ---- 跨天沉默全是我方消息 + reengage=True 场景 ----
    all_self_turns = [("干嘛呢这是", False), ("今天忙啥呢", False)]
    cases.append(("闸门：全是我方 + 普通模式仍拦截", not can_proceed_reengage_gate(all_self_turns, reengage=False), "应拦截"))
    cases.append(("闸门：全是我方 + 破冰模式放行", can_proceed_reengage_gate(all_self_turns, reengage=True), "应放行"))
    cases.append(("闸门：空对话即使破冰仍拦截", not can_proceed_reengage_gate([], reengage=True), "应拦截"))
    cases.append(("adaptiveMaxChars：全是我方不缩成0字档", adaptive_max_chars(all_self_turns, 35) == 35,
                  f"实际 {adaptive_max_chars(all_self_turns, 35)}"))
    cases.append(("adaptiveMaxChars：小 base=11 时短陈述收成 8、长文保持 11（不翻倍）",
                  adaptive_max_chars([("在看剧", True)], 11) == 8
                  and adaptive_max_chars([("刚" * 50, True)], 11) == 11,
                  f"实际 {adaptive_max_chars([('在看剧', True)], 11)} / {adaptive_max_chars([('刚' * 50, True)], 11)}"))

    long_icebreaker = "这两天降温挺明显的，我刚出门差点被风吹回来，你那边这几天是不是也挺冷的，周末打算窝家里还是出去逛逛"
    got_empty_other = ooc_of(long_icebreaker, "", reengage=True)
    cases.append(("oocOf：破冰且无对方消息时不误报「对方只回了几个字」", got_empty_other is None, f"实际 {got_empty_other!r}"))
    got_short_other_reengage = ooc_of(long_icebreaker, "嗯", reengage=True)
    cases.append(("oocOf：破冰且更早对方消息很短时不误报节奏失衡", got_short_other_reengage is None, f"实际 {got_short_other_reengage!r}"))
    got_reengage_slop = ooc_of("我理解你的感受，祝你今天开心", "", reengage=True)
    cases.append(("oocOf：破冰无对方消息时仍拦 AI 套话", got_reengage_slop is not None, f"实际 {got_reengage_slop!r}"))
    got_reengage_tilde = ooc_of("在忙啥呢~", "", reengage=True)
    cases.append(("oocOf：破冰无对方消息时仍拦波浪号", got_reengage_tilde is not None, f"实际 {got_reengage_tilde!r}"))

    # ---- 表情短码归一化 + 防模型把月亮表情写成英文 moon ----
    cases.append(("EmojiTokens：短码 [moon] 转 🌙", normalize_emoji_shortcodes("[moon]可以吗") == "🌙可以吗",
                  normalize_emoji_shortcodes("[moon]可以吗")))
    cases.append(("EmojiTokens：短码 :moon: 转 🌙", normalize_emoji_shortcodes(":moon:绿泡泡") == "🌙绿泡泡",
                  normalize_emoji_shortcodes(":moon:绿泡泡")))
    cases.append(("EmojiTokens：短码 [emoji_moon] 转 🌙", normalize_emoji_shortcodes("[emoji_moon]") == "🌙",
                  normalize_emoji_shortcodes("[emoji_moon]")))
    restored_moon = restore_peer_emoji_words("moon我可以，moon绿泡泡不行，你想先聊啥？", "🌙")
    cases.append(("EmojiTokens：对方发 🌙、模型写 moon → 还原为 🌙",
                  restored_moon == "🌙我可以，🌙绿泡泡不行，你想先聊啥？", restored_moon))
    restored_full_moon = restore_peer_emoji_words("moon不错", "🌕")
    cases.append(("EmojiTokens：保留对方具体表情 🌕", restored_full_moon == "🌕不错", restored_full_moon))
    keep_english = restore_peer_emoji_words("你也喜欢moon吗", "I like moon 🌙")
    cases.append(("EmojiTokens：对方原文含英文 moon 时不误替换", keep_english == "你也喜欢moon吗", keep_english))
    keep_compound = restore_peer_emoji_words("honeymoon去哪玩", "🌙")
    cases.append(("EmojiTokens：复合英文词 honeymoon 不误替换", keep_compound == "honeymoon去哪玩", keep_compound))
    keep_no_emoji = restore_peer_emoji_words("sailor moon小时候看过", "你爱看什么动漫")
    cases.append(("EmojiTokens：对方没发月亮表情时不误替换", keep_no_emoji == "sailor moon小时候看过", keep_no_emoji))
    got_mixed_emoji = ooc_of("🌙我可以，🌙绿泡泡不行", "🌙绿泡泡吗", emoji=0)
    cases.append(("oocOf：对方文字夹带表情时 emoji=0 也放行回表情", got_mixed_emoji is None, f"实际 {got_mixed_emoji!r}"))

    for desc, cond, detail in cases:
        print(("  ✓ " if cond else "  ✗ ") + desc + ("" if cond else f"  ({detail})"))
        ok = ok and cond

    print("\n通过" if ok else "\n未通过：先改 oocOf / askMode")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
