#!/usr/bin/env python3
"""
验证「治敷衍与高聊欲防线」四项改造（precheck 第 69 步）：

1. shortTurn 收紧：仅在非初识(newbie)、非问句、非情绪句、对方消息 ≤6 字时允许 10% 概率触发；
2. 软钩子（Soft Hook）中间档 + 默认提问冷却降至 3 分钟：
   不提问且对方积极互动时在 user 端注入非问号递球引导（绝不进 buildSystem，保护 Prefix Cache）；
3. oocOf 实质消息纯敷衍拦截 + 专属重写指令：
   对方认真发 ≥8 字实质内容时，拦下「挺好的 / 嗯嗯 / 是这样的」等句号终结者，
   同时豁免道别/先去忙、情绪安抚、冷淡词与 VoiceCheck(lastOtherText="")；
4. adaptiveMaxChars 放宽积极互动空间：对方发 ≥6 字或提问时保留完整 base 上限。
"""
from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
REPLY_ENGINE = ROOT / "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt"
APP_CONFIG = ROOT / "app/src/main/java/com/autoreply/app/core/AppConfig.kt"
GROUNDING = ROOT / "app/src/main/java/com/autoreply/app/core/llm/Grounding.kt"

PUNCT = re.compile(r"[\s!-/:-@\[-`{-~，。！？、～~…]")


def read(p: pathlib.Path) -> str:
    return p.read_text(encoding="utf-8")


def extract_str_set(src: str, name: str) -> list[str]:
    m = re.search(rf"\b{name}\s*=\s*(?:setOf|listOf)\(([\s\S]*?)\n\s*\)", src)
    assert m, f"找不到 {name} 定义"
    return re.findall(r'"([^"]+)"', m.group(1))


def main() -> int:
    eng = read(REPLY_ENGINE)
    cfg = read(APP_CONFIG)
    cases: list[tuple[str, bool, str]] = []

    def check(desc: str, ok: bool, detail: str = ""):
        cases.append((desc, ok, detail))

    # ---- 1. AppConfig 默认提问冷却 ----
    m_gap = re.search(r'sp\.getInt\(KEY_ASK_GAP,\s*(\d+)\)', cfg)
    gap_default = int(m_gap.group(1)) if m_gap else -1
    check("AppConfig.askGapMinutes 默认值降至 3 分钟（≤5 防连聊锁死）", 1 <= gap_default <= 5, f"实际 {gap_default}")

    # ---- 2. shortTurn 源码接线与概率 ----
    m_short_chance = re.search(r'const val SHORT_TURN_CHANCE\s*=\s*(\d+)', eng)
    short_chance = int(m_short_chance.group(1)) if m_short_chance else -1
    check("SHORT_TURN_CHANCE <= 15（原 20%）", 1 <= short_chance <= 15, f"实际 {short_chance}")
    check("shortTurn 经由 canUseShortTurn 闸门", "canUseShortTurn(reengage, askMode, lastOtherText, relationStage, mood)" in eng)
    m_short_fn = re.search(r"internal fun canUseShortTurn\([\s\S]*?\n    \}", eng)
    short_fn = m_short_fn.group(0) if m_short_fn else ""
    check("canUseShortTurn 拦截 newbie 初识阶段", 'relationStage == "newbie"' in short_fn)
    check("canUseShortTurn 拦截问句", "Grounding.isQuestion(lastOtherText)" in short_fn)
    check("canUseShortTurn 拦截长度 > 6 的实质消息", "bare.length <= 6" in short_fn)

    # ---- 3. 软钩子源码接线 & Prefix Cache 保护 ----
    m_sys = re.search(r"private fun buildSystem\([\s\S]*?\n    \}\n", eng)
    sys_fn = m_sys.group(0) if m_sys else ""
    m_usr = re.search(r"private fun buildUser\([\s\S]*?\n    \}\n", eng)
    usr_fn = m_usr.group(0) if m_usr else ""
    check("软钩子不在 buildSystem 里（保护 Prefix Cache）", "SOFT_HOOK_HINTS" not in sys_fn and "softHookMode" not in sys_fn)
    check("软钩子挂在 buildUser 里", "softHookMode in SOFT_HOOK_HINTS.indices" in usr_fn)
    check("generate() 经由 canUseSoftHook 掷骰子并传给 buildUser", "canUseSoftHook(" in eng and "recap, relationStage, softHookMode," in eng)
    soft_hints = extract_str_set(eng, "SOFT_HOOK_HINTS")
    check("SOFT_HOOK_HINTS 至少 3 种非问号递球手法", len(soft_hints) >= 3, f"实际 {len(soft_hints)}")

    # ---- 4. oocOf 纯敷衍拦截与专属重写指令 ----
    check("oocOf 调用 isPerfunctoryReply", "if (isPerfunctoryReply(text, lastOtherText, reengage))" in eng)
    check("generate() 有 PERFUNCTORY 专属重写指令", "slop.startsWith(PERFUNCTORY)" in eng)
    perfunctory_set = set(extract_str_set(eng, "PERFUNCTORY_REPLIES"))
    closing_list = extract_str_set(eng, "CLOSING_REMARKS")
    check("PERFUNCTORY_REPLIES 覆盖常见敷衍词", {"挺好的", "嗯嗯", "是这样的", "好的喔", "确实", "还行吧"}.issubset(perfunctory_set))
    check("CLOSING_REMARKS 覆盖常见道别/先去忙", {"开会", "晚安", "洗澡", "先忙", "拜拜"}.issubset(set(closing_list)))

    # ---- 5. adaptiveMaxChars 放宽积极互动空间 ----
    m_adapt = re.search(r"private fun adaptiveMaxChars\([\s\S]*?\n    \}", eng)
    adapt_fn = m_adapt.group(0) if m_adapt else ""
    check("adaptiveMaxChars 对 ≥6 字或提问保留完整 base", "len >= 6 || Grounding.isQuestion(lastOther.text) -> base" in adapt_fn)
    check("adaptiveMaxChars 只收紧不放宽：没有 base*2 / 没有 18 字地板",
          "base * 2" not in adapt_fn and "coerceAtLeast(18)" not in adapt_fn
          and "coerceAtLeast(minOf(base, 6))" in adapt_fn)

    # ---- 6. 行为语义模拟验证 ----
    # 从源码抽出的集合直接驱动本地规则验证，保证不与 Kotlin 漂移
    import verify_grounding
    import verify_emotion

    verify_grounding.load(read(GROUNDING))
    is_question = verify_grounding.is_question
    emo_src = read(ROOT / "app/src/main/java/com/autoreply/app/core/persona/Emotion.kt")
    emo_words = {
        k: verify_emotion.read_words(emo_src, k)
        for k in ("SAD_WORDS", "ANNOYED_WORDS", "TIRED_WORDS", "HAPPY_WORDS", "COLD_WHOLE")
    }
    mood_of = lambda t: verify_emotion.mood_of(t, emo_words)

    def needs_comfort(mood: str) -> bool:
        return mood in ("SAD", "ANNOYED", "TIRED")

    def is_closing(text: str) -> bool:
        return any(w in text for w in closing_list)

    def looks_like_q(text: str) -> bool:
        if "？" in text or "?" in text:
            return True
        tail = text.rstrip().splitlines()[-1].strip() if text.strip() else ""
        if not tail:
            return False
        if tail.endswith(("吗", "么")) or (tail.endswith("呢") and len(tail) <= 14):
            return True
        return any(w in tail for w in ("怎么样", "咋样", "什么", "多少", "几点", "哪里", "哪儿", "哪的", "要不要", "是不是", "有没有", "能不能", "会不会"))

    def can_short(reengage: bool, ask_mode: str, peer: str, stage: str) -> bool:
        mood = mood_of(peer)
        if reengage or ask_mode != "NONE" or stage == "newbie":
            return False
        if needs_comfort(mood) or mood == "HAPPY":
            return False
        if is_question(peer):
            return False
        bare = PUNCT.sub("", peer)
        return 0 < len(bare) <= 6

    def can_soft_hook(reengage: bool, ask_mode: str, short_turn: bool, style: str, peer: str) -> bool:
        mood = mood_of(peer)
        if reengage or ask_mode != "NONE" or short_turn or style == "cool":
            return False
        if needs_comfort(mood) or mood == "COLD":
            return False
        if is_closing(peer) or peer.strip() in ("你好", "在吗", "嗨", "哈喽"):
            return False
        bare = PUNCT.sub("", peer)
        return len(bare) >= 4 or is_question(peer)

    def is_perfunctory(reply: str, peer: str, reengage: bool = False) -> bool:
        if reengage or not peer.strip() or is_closing(peer):
            return False
        peer_bare = PUNCT.sub("", peer)
        if len(peer_bare) < 8:
            return False
        mood = mood_of(peer)
        if mood == "COLD" or needs_comfort(mood):
            return False
        my_bare = PUNCT.sub("", reply)
        if not my_bare:
            return False
        if my_bare in perfunctory_set:
            return True
        return len(peer_bare) >= 12 and len(my_bare) <= 4 and not looks_like_q(reply)

    def adaptive_cap(peer: str, base: int = 35) -> int:
        # 与 ReplyEngine.adaptiveMaxChars 同义：只收紧、不越过 base（人设节奏接上后 base 可以很小）
        if len(peer) >= 6 or is_question(peer):
            return base
        return max(min(base, 6), int(base * 0.75))

    # shortTurn 行为用例
    check("shortTurn：初识 newbie 不允许极短敷衍", not can_short(False, "NONE", "在看剧", "newbie"))
    check("shortTurn：对方发长分享禁止极短敷衍", not can_short(False, "NONE", "周末跟朋友去爬山拍了好多照片", "familiar"))
    check("shortTurn：对方在提问禁止极短敷衍", not can_short(False, "NONE", "你在哪呢", "familiar"))
    check("shortTurn：对方开心分享禁止极短敷衍", not can_short(False, "NONE", "涨工资啦", "familiar"))
    check("shortTurn：对方喊累禁止极短敷衍", not can_short(False, "NONE", "好累", "familiar"))
    check("shortTurn：熟人短平中性消息允许极短轮", can_short(False, "NONE", "在看剧", "familiar"))

    # softHook 行为用例
    check("softHook：积极日常分享且不提问时启用软钩子", can_soft_hook(False, "NONE", False, "natural", "刚刚自己炖了锅红烧肉"))
    check("softHook：已有提问时不叠加软钩子", not can_soft_hook(False, "ON_TOPIC", False, "natural", "刚刚自己炖了锅红烧肉"))
    check("softHook：高冷风格不启用软钩子", not can_soft_hook(False, "NONE", False, "cool", "刚刚自己炖了锅红烧肉"))
    check("softHook：对方冷淡回「嗯」不启用软钩子", not can_soft_hook(False, "NONE", False, "natural", "嗯"))
    check("softHook：对方喊累不启用软钩子", not can_soft_hook(False, "NONE", False, "natural", "今天加班累死了"))
    check("softHook：对方说先去开会不启用软钩子", not can_soft_hook(False, "NONE", False, "natural", "我先去开会了回头聊"))

    # perfunctory 拦截正反用例
    check("敷衍拦截：VoiceCheck 传空对方文本绝不误伤", not is_perfunctory("嗯嗯，好的喔", ""))
    check("敷衍拦截：对方认真分享却回「挺好的」→ 拦截", is_perfunctory("挺好的", "周末跟朋友去爬山拍了好多风景照"))
    check("敷衍拦截：对方认真聊观点却回「是这样的」→ 拦截", is_perfunctory("是这样的", "我觉得现在买房压力太大还是租房舒服"))
    check("敷衍拦截：对方说 19 字我方只回 4 字无问句「太羡慕了」→ 拦截", is_perfunctory("太羡慕了", "今天把拖了半个月的方案终于搞定交上去了"))
    check("敷衍拦截：对方说去开会回「嗯嗯，好的喔」→ 放行", not is_perfunctory("嗯嗯，好的喔", "我先去开会了，待会儿再跟你说"))
    check("敷衍拦截：对方长消息我方反问「真的假的？」→ 放行", not is_perfunctory("真的假的？", "今天把拖了半个月的方案终于搞定交上去了"))
    check("敷衍拦截：正常展开接话 → 放行", not is_perfunctory("红烧肉配米饭绝了，你平时自己做饭多吗", "刚刚做了顿红烧肉超香，吃撑了"))
    check("敷衍拦截：对方喊累回「辛苦了」→ 不误伤（情绪豁免）", not is_perfunctory("辛苦了", "今天加班到九点累死了还没吃晚饭"))

    # adaptiveMaxChars 行为用例
    check("字数空间：对方 6 字分享保留完整 35 字", adaptive_cap("周末去爬山了", 35) == 35, f"实际 {adaptive_cap('周末去爬山了', 35)}")
    check("字数空间：对方 4 字提问保留完整 35 字", adaptive_cap("你在哪呢", 35) == 35, f"实际 {adaptive_cap('你在哪呢', 35)}")
    check("字数空间：对方 3 字短陈述留足 26 字", adaptive_cap("在看剧", 35) == 26, f"实际 {adaptive_cap('在看剧', 35)}")
    check("字数空间：对方 50 字长文不再翻倍（保持 base）", adaptive_cap("刚" * 50, 3500 // 100) == 35,
          f"实际 {adaptive_cap('刚' * 50, 35)}")
    check("字数空间：人设 base=11 时短陈述收成 8、长消息仍是 11",
          adaptive_cap("在看剧", 11) == 8 and adaptive_cap("周末去爬山了", 11) == 11,
          f"实际 {adaptive_cap('在看剧', 11)} / {adaptive_cap('周末去爬山了', 11)}")

    ok_all = True
    for desc, ok, detail in cases:
        print(("  ✓ " if ok else "  ✗ ") + desc + ("" if ok or not detail else f"  ({detail})"))
        ok_all = ok_all and ok

    print("\n通过" if ok_all else "\n未通过")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "tools"))
    sys.exit(main())
