#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""判据：回复节奏按真实语料收口（人设 rhythm + 句号清洗 + 超长重写 + 默认值）。

为什么要有这一套：93 题首轮基线（2026-12-21）暴露四件事 ——
  1. 太长：草稿均长 18.6 vs 真实 7.5，73/93 长度不合（达标只有 20% 的主因）；
     默认 maxReplyChars=35 对两份人设都太宽，而且 adaptiveMaxChars 还会把上限翻倍。
  2. 口癖过载：小陈草稿「唉」14%（真实 3.6%）、「好家伙」10%（真实 1.8%）、带语气词 62%（真实 29%）。
  3. 句中句号：真实语料 0 个句号，草稿 13/129 条带「A。B」，stripTrailingPeriod 只管句尾。
  4. 节奏：草稿偏单条（1.39 vs 1.56）、问句偏多（38% vs 27%），burstChance=30 / askChance=45 的默认值不对。

这一轮的做法：
  - 人设新增 `rhythm`（max_chars / burst_pct / note），**只能往紧里收**：生效值 = min(设置页, 人设)；
    设置页 burstChance=0 仍是明确关闭，人设不能把它打开。
  - adaptiveMaxChars 只收紧不放宽（去掉 base*2 / 去掉提问 +12）；超长草稿走那唯一一次重写。
  - stripPeriods 去句中句号（换成逗号）；提示词写明「不打句号」「每条最多 N 字」「口头禅极少用」。
  - 模板里的口癖密度降回真实水平（小陈 few_shot 呀 16→3 条、好家伙 2→1、catchphrases 去掉唉/好家伙）。
  - 默认值：burstChance 30→55、askChance 45→25（人设 burst_pct 再把小张压回 30）。

判据分八节：人设结构/生效值语义/引擎接线/句号/超长重写/提示词/默认值/内置人设标定。
真实语料指纹（corpus/）不入库，CI 上可能没有；涉及指纹的那几条打印跳过，其余永远会跑。
"""

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

PERSONA_KT = "app/src/main/java/com/autoreply/app/core/persona/Persona.kt"
ENGINE_KT = "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt"
EMOTION_KT = "app/src/main/java/com/autoreply/app/core/persona/Emotion.kt"
CONFIG_KT = "app/src/main/java/com/autoreply/app/core/AppConfig.kt"
SETTINGS_KT = "app/src/main/java/com/autoreply/app/ui/SettingsActivity.kt"
HELP_KT = "app/src/main/java/com/autoreply/app/ui/HelpActivity.kt"
PERSONA_DIR = "app/src/main/assets/personas"
PERSONAS = ["小陈同学", "小张-淄博"]

fails = []
oks = []


def check(cond, msg):
    if cond:
        oks.append(msg)
        print("  ✓ " + msg)
    else:
        fails.append(msg)
        print("  ✗ " + msg)


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def kt(rel):
    return read(os.path.join(ROOT, rel))


def persona(name):
    return json.loads(read(os.path.join(ROOT, PERSONA_DIR, name + ".json")))


def fn_body(src, name):
    """截一个函数体：从声明行到缩进不大于声明行的第一行 `}`。

    不依赖固定缩进 —— 类成员是 4 空格、companion object 里是 8 空格，两种都要能截。
    """
    lines = src.splitlines()
    start, indent = None, 0
    pat = re.compile(r"\bfun\s+(?:[A-Za-z0-9_.<>?]+\.)?" + re.escape(name) + r"\(")
    for i, l in enumerate(lines):
        if pat.search(l):
            start = i
            indent = len(l) - len(l.lstrip())
            break
    if start is None:
        return ""
    out = []
    for j in range(start, len(lines)):
        l = lines[j]
        out.append(l)
        if j > start and l.strip() == "}" and (len(l) - len(l.lstrip())) <= indent:
            break
    return "\n".join(out)


# ---------------------------------------------------------------- 1 人设结构
print("【1】Persona：ReplyRhythm 结构 / 解析 / 只能往紧里收")
psrc = kt(PERSONA_KT)
m_rh = re.search(r"data class ReplyRhythm\([\s\S]*?\n\)", psrc)
rh = m_rh.group(0) if m_rh else ""
check(bool(rh), "Persona.kt 声明 data class ReplyRhythm")
check("val maxChars: Int = 0" in rh, "rhythm.maxChars 默认 0（不设 = 只用设置页）")
check("val burstPct: Int = -1" in rh, "rhythm.burstPct 默认 -1（不设 = 只用设置页；0 是合法上限）")
check('val note: String = ""' in rh, "rhythm.note 默认空串（不渲染节奏段）")
check("val rhythm: ReplyRhythm = ReplyRhythm()" in psrc, "Persona 带 rhythm 字段、默认空（老人设行为不变）")
check('rhythm = o.optJSONObject("rhythm").toRhythm()' in psrc, "fromJson 读 rhythm 段")
tr = fn_body(psrc, "toRhythm")
check('optInt("max_chars", 0)' in tr, "解析 max_chars（缺省 0）")
check('optInt("burst_pct", -1)' in tr, "解析 burst_pct（缺省 -1，不能被 0 吞掉）")
check('optString("note", "")' in tr and "trim()" in tr, "解析 note 并 trim")
check('"_note"' not in tr and "optString(\"_note\"" not in tr, "不下读 _note（那是给人看的注释）")

ef = fn_body(psrc, "effectiveMaxChars")
eb = fn_body(psrc, "effectiveBurstChance")
check("minOf(configCap, rhythm.maxChars)" in ef and "rhythm.maxChars > 0" in ef,
      "effectiveMaxChars = min(设置页, 人设)，且人设 0 = 不设")
check("configPct <= 0 -> 0" in eb, "effectiveBurstChance：设置页 0 = 明确关闭（人设不能把它打开）")
check("rhythm.burstPct >= 0 -> minOf(configPct, rhythm.burstPct)" in eb,
      "effectiveBurstChance：否则 min(设置页, 人设上限)")


def eff_max(cfg_cap, p_cap):
    return min(cfg_cap, p_cap) if p_cap > 0 else cfg_cap


def eff_burst(cfg_pct, p_pct):
    if cfg_pct <= 0:
        return 0
    return min(cfg_pct, p_pct) if p_pct >= 0 else cfg_pct


for desc, got, want in [
    ("设置 35 / 人设不设 → 35", eff_max(35, 0), 35),
    ("设置 35 / 小陈 11 → 11", eff_max(35, 11), 11),
    ("设置 15 / 小张 18 → 15（用户能收得更紧）", eff_max(15, 18), 15),
    ("设置 35 / 小张 18 → 18", eff_max(35, 18), 18),
    ("设置 20 / 小陈 11 → 11", eff_max(20, 11), 11),
    ("分条 55 / 不设 → 55", eff_burst(55, -1), 55),
    ("分条 55 / 小张上限 30 → 30", eff_burst(55, 30), 30),
    ("分条 55 / 小陈上限 55 → 55", eff_burst(55, 55), 55),
    ("分条 0 / 人设 55 → 0（设置页关得掉）", eff_burst(0, 55), 0),
    ("分条 15 / 人设 55 → 15（用户能收得更紧）", eff_burst(15, 55), 15),
]:
    check(got == want, "生效值：" + desc)

# ---------------------------------------------------------------- 2 引擎接线
print("【2】ReplyEngine：上限/分条/自适应都走人设节奏，且只收紧")
eng = kt(ENGINE_KT)
check("val baseCap = persona.effectiveMaxChars(config.maxReplyChars)" in eng,
      "generate 里算 baseCap = 人设节奏与设置页取小")
check("val system = buildSystem(persona, baseCap)" in eng, "system 提示词用 baseCap")
check("buildSystem(persona, persona.effectiveMaxChars(config.maxReplyChars))" in eng,
      "previewSystem 与 generate 同源（预览与真发一致）")
check("val burstPct = persona.effectiveBurstChance(config.burstChance)" in eng
      and "burstPct > 0 && Random.nextInt(100) < burstPct" in eng,
      "分条掷骰用生效概率（不是裸 config.burstChance）")
check("Random.nextInt(100) < config.burstChance" not in eng, "旧的裸 config.burstChance 掷骰已移除")

adapt = fn_body(eng, "adaptiveMaxChars")
check("len >= 6 || Grounding.isQuestion(lastOther.text) -> base" in adapt,
      "adaptiveMaxChars：≥6 字或提问按满 base")
check("base * 2" not in adapt and "coerceIn(40, 90)" not in adapt,
      "adaptiveMaxChars 不再按对方长消息翻倍（真实语料里对方再长本人也回短句）")
check("coerceAtLeast(minOf(base, 6))" in adapt and "coerceAtLeast(18)" not in adapt,
      "短消息档最多收到 base 的 0.75，且绝不反超 base（小 base 不会变成 18）")

# 行为复算：和 Kotlin 逐行同义（对方字数是 String.length，这里用 len 近似，中文/标点一致）
def adaptive(turns, base):
    others = [t[0] for t in turns if t[1]]
    if not others:
        return base
    last = others[-1]
    # Grounding.isQuestion 的宽松口径：有问号或常见疑问收尾/疑问词
    q = ("?" in last or "？" in last or last.endswith(("吗", "么"))
         or (last.endswith("呢") and len(last) <= 14)
         or any(w in last for w in ("怎么样", "咋样", "什么", "多少", "几点", "哪里", "哪儿", "哪的",
                                    "要不要", "是不是", "有没有", "能不能", "会不会")))
    if len(last) >= 6 or q:
        return base
    return max(min(base, 6), int(base * 0.75))


for desc, turns, base, want in [
    ("小陈 base 11 / 对方 9 字 → 11", [("我也在济南上班呢", True)], 11, 11),
    ("小陈 base 11 / 对方短陈述「在看剧」3 字 → 8", [("在看剧", True)], 11, 8),
    ("小陈 base 11 / 对方短问句「你呢」→ 11", [("你呢", True)], 11, 11),
    ("小张 base 18 / 对方短陈述 → 13", [("在看剧", True)], 18, 13),
    ("无节奏 base 35 / 对方 3 字短陈述 → 26（老行为不变）", [("在看剧", True)], 35, 26),
    ("无节奏 base 35 / 对方 50 字长文 → 35（不再翻倍到 70）", [("刚" + "哈" * 50, True)], 35, 35),
    ("全是我方消息 → base", [("在吗", False), ("干嘛呢", False)], 11, 11),
    ("base 4 / 短陈述 → 不低于 4", [("嗯", True)], 4, 4),
]:
    check(adaptive(turns, base) == want, "自适应：" + desc)

usr = eng[eng.find("private fun buildUser("): eng.find("private fun relationStageHint(")]
check("val baseCap = persona.effectiveMaxChars(config.maxReplyChars)" in usr,
      "buildUser 里的长度上限同样走人设节奏")
check("val cap = adaptiveMaxChars(turns, baseCap)" in usr, "buildUser 用 adaptiveMaxChars(turns, baseCap)")
check("maxOf(it + 12, 26)" not in usr and "it + 12" not in usr,
      "去掉了「要提问时 +12 字（至少 26）」—— 否则小陈 11 字上限会被翻成 26")
check("每条控制在 $cap 字以内" in usr, "长度段写明「每条控制在 N 字以内」")
check('- 每条都是能独立成立的短句，不超过 $baseCap 字' in usr,
      "分条指令里的每行上限跟着 baseCap 走（不再写死 20 字）")
check("if (t.length > config.maxReplyChars * 2)" in eng,
      "clear() 的硬截断仍按设置页（人设上限只靠提示词+重写，不在半句处硬切）")

# ---------------------------------------------------------------- 3 句号清洗
print("【3】stripPeriods：句中句号 → 逗号，行尾去掉（真实语料 0 句号）")
check("private fun stripPeriods(s: String): String" in eng, "ReplyEngine 有 stripPeriods")
check("private fun stripTrailingPeriod(" not in eng, "旧 stripTrailingPeriod 定义已移除")
check("stripPeriods(clear(ok.text))" in eng and "stripTrailingPeriod(" not in eng,
      "generate 的清洗改成 stripPeriods(clear(...))，旧函数不再被调用/定义")
sp = fn_body(eng, "stripPeriods")
check('replace(Regex("。+"), "，")' in sp and 'trimEnd(\'，\')' in sp and 'replace(Regex("，{2,}"), "，")' in sp,
      "stripPeriods 规则：连续句号→逗号、连续逗号并一个、行尾逗号去掉")
check('split(\'\\n\')' in sp and "filter { it.isNotEmpty() }" in sp, "按行处理并去掉空行")


def strip_periods(s):
    out = []
    for raw in s.split("\n"):
        t = re.sub("。+", "，", raw.strip())
        t = re.sub("，{2,}", "，", t)
        t = t.strip().rstrip("，")
        if t:
            out.append(t)
    return "\n".join(out)


for desc, src, want in [
    ("句中句号 → 逗号", "好的。我知道了", "好的，我知道了"),
    ("句尾句号去掉", "好的。", "好的"),
    ("多行各自去句尾", "A。\nB。", "A\nB"),
    ("连续句号并成一个逗号", "A。。B", "A，B"),
    ("连续逗号并成一个", "A，，B", "A，B"),
    ("问号感叹号省略号保留", "真的？太好了！等等…", "真的？太好了！等等…"),
    ("本来就干净的原样返回", "历城，你呢", "历城，你呢"),
    ("纯句号行被丢弃", "。\n你好", "你好"),
]:
    got = strip_periods(src)
    check(got == want, "stripPeriods 行为：%s → %r" % (desc, want))

# ---------------------------------------------------------------- 4 超长重写
print("【4】超长重写：超过 baseCap 走那唯一一次重写（与没提问/套话共用）")
ol = fn_body(eng, "overlongLine")
check("firstOrNull { it.isNotEmpty() && it.length > cap }" in ol, "overlongLine 逐行找第一条超长的")
check("if (cap <= 0) return 0" in ol, "cap<=0 视为不设上限")
check("val overlong = overlongLine(text, baseCap)" in eng, "generate 里用 baseCap 判超长")
check("(needAsk || slop != null || jargon != null || overlong > 0) && !reinforced" in eng,
      "超长进重写条件（且仍只重写一次）")
check('最长一行 $overlong 字，上限 $baseCap 字' in eng, "重写指令写明超长行字数与上限")
check("压到 $baseCap 字以内：能拆成两条短的就拆成两行" in eng, "burst 命中时重写指令给出压短/拆两条的改法")
check("这次只发一条，不要分行：只留最要紧的那一句" in eng,
      "未触发分条时重写指令只许压短、不许分行（分行是 burst 专用形状）")
check('if (burst) {' in eng.split('最长一行 $overlong 字')[1][:400] or 'if (burst)' in eng,
      "重写指令按 burst 分岔")


def overlong(text, cap):
    if cap <= 0:
        return 0
    for line in text.split("\n"):
        t = line.strip()
        if t and len(t) > cap:
            return len(t)
    return 0


for desc, text, cap, want in [
    ("恰好等于上限不触发", "一二三四五六七八九十甲", 11, 0),
    ("超出 1 字触发", "一二三四五六七八九十甲乙", 11, 12),
    ("多行里第二行超长 → 报那一行", "你好\n" + "一二三四五六七八九十甲乙", 11, 12),
    ("多行都不超 → 0", "你好\n今天好累", 11, 0),
    ("cap=0 不判", "很长很长很长很长很长很长很长", 0, 0),
]:
    check(overlong(text, cap) == want, "overlongLine：%s" % desc)

# ---------------------------------------------------------------- 5 提示词
print("【5】提示词：每条上限 / 不打句号 / 口头禅极少用 / 节奏段 / 反应词与语气词密度")
sr = fn_body(psrc, "styleRules")
check("每条消息最多 $maxChars 个字（连着发几条时每一条都按这个算）" in sr,
      "styleRules 把「一般控制在」改成「每条消息最多」（含连发每条）")
check("不打句号（句尾句中都不用）" in sr, "styleRules 写明不打句号（句尾句中都不用）")
check("口头禅极少用：下面这些词十条里顶多露一两次" in sr and "口头禅：" not in sr,
      "styleRules 口头禅改成「极少用、十条顶多一两次」，不是「偶尔可以用」")
check('"# 你打字的节奏"' in sr and "rhythm.note.isNotBlank()" in sr and "rhythm.note.trim()" in sr,
      "styleRules 渲染 rhythm.note（空则不渲染，老人设字节不变）")
emo = kt(EMOTION_KT)
check("这些词是留着接情绪的，不是每句的句首装饰" in emo and "十条消息里顶多一两条用得上" in emo,
      "Emotion：口头反应词写明「接情绪、十条顶多一两条」")
check("句尾语气词（" in emo and "只是偶尔：十条里两三条句尾带一个就够" in emo,
      "Emotion：句尾语气词写明「十条里两三条」")
check("一条最多一个；轻松的接话、答应、打招呼时自然地带一个，别每条都缀" in emo,
      "Emotion：语气词不只说「别带」，还给出什么时候自然带（第二轮试跑小陈 1/24 压过头）")
check("句尾可以带语气词：" not in emo, "旧的「句尾可以带语气词」已移除")
check("别给普通陈述句硬加「呢」「呀」" in emo, "Emotion：压住陈述句硬加「呢」「呀」")
check("多数是两条，真有三件事才三行" in eng,
      "burst 提示写明多数两条、三条很少（第二轮试跑小张 2/4 题写成三行）")

# ---------------------------------------------------------------- 6 默认值
print("【6】默认值：burstChance 55 / askChance 25（人设 burst_pct 再把小张压回 30）")
cfg = kt(CONFIG_KT)
check("sp.getInt(KEY_BURST_CHANCE, 55)" in cfg, "burstChance 默认 55（原 30）")
check("sp.getInt(KEY_ASK_CHANCE, 25)" in cfg, "askChance 默认 25（原 45）")
check("sp.getInt(KEY_BURST_CHANCE, 30)" not in cfg and "sp.getInt(KEY_ASK_CHANCE, 45)" not in cfg,
      "旧默认值 30 / 45 已不存在")
check("默认 25" in cfg and "[askGapMinutes]" in cfg, "askChance 的 KDoc 写明 100 仍是每次都问（不被间隔拦）")
settings = kt(SETTINGS_KT)
check("默认 55%。" in settings and "默认 30%。" not in settings, "设置页文案同步：默认 55%")
check("人设自带连发节奏时" in settings and "取两者较小的" in settings, "设置页写明人设节奏取较小")
help_kt = kt(HELP_KT)
check("人设自带节奏时每条按更短的那个算" in help_kt, "帮助页写明人设节奏会让每条上限更短")

# ---------------------------------------------------------------- 7 内置人设
print("【7】内置人设：节奏段按真实语料标定，样板口癖降回真实密度")
notes = {}
for name in PERSONAS:
    d = persona(name)
    r = d.get("rhythm") or {}
    ok_shape = (isinstance(r.get("max_chars"), int) and 1 <= r["max_chars"] <= 30
                and isinstance(r.get("burst_pct"), int) and 0 <= r["burst_pct"] <= 100
                and isinstance(r.get("note"), str) and len(r["note"].strip()) >= 20)
    check(ok_shape, "%s 带 rhythm（max_chars / burst_pct / note）" % name)
    notes[name] = r.get("note", "")
    check("不用句号" in r.get("note", ""), "%s 节奏说明写明「不用句号」" % name)
    fs = d.get("few_shot") or []
    selfs = [t.get("text", "") for dl in (d.get("dialogues") or []) for t in (dl.get("turns") or [])
             if t.get("role") == "self"]
    check(not any("。" in x for x in fs + selfs), "%s 的 few_shot/dialogues 里没有句号（真实语料 0 句号）" % name)
    cp = (d.get("tone") or {}).get("catchphrases") or []
    check(all(x not in cp for x in ("唉", "好家伙")) if name == "小陈同学" else True,
          "%s 口头禅表里没有「唉」「好家伙」（只留在 reactions，接情绪时才用）" % name)
    check("不打句号" in (d.get("voice") or {}).get("typing", ""), "%s voice.typing 写明不打句号" % name)
    typing = (d.get("voice") or {}).get("typing", "")
    check("十条里两三条" in typing or "十条里三四条" in typing,
          "%s voice.typing 写明语气词密度（十条里两三条 / 三四条）" % name)

chen = persona("小陈同学")
zhang = persona("小张-淄博")


def count_ans(d, ch):
    return sum(1 for x in (d.get("few_shot") or []) if ch in (x.get("a") or ""))


check(count_ans(chen, "呀") <= 3, "小陈 few_shot 带「呀」的答句 ≤ 3 条（首轮 16/42 把模型带成 40%% 带呀）")
check(count_ans(chen, "唉") <= 2, "小陈 few_shot 带「唉」的答句 ≤ 2 条")
check(count_ans(chen, "好家伙") <= 1, "小陈 few_shot 带「好家伙」的答句 ≤ 1 条")
check(count_ans(zhang, "呢") <= 2, "小张 few_shot 带「呢」的答句 ≤ 2 条（首轮草稿 28%% 带呢）")
check(count_ans(zhang, "呀") <= 2, "小张 few_shot 带「呀」的答句 ≤ 2 条")
check(chen["rhythm"]["burst_pct"] > zhang["rhythm"]["burst_pct"],
      "小陈连发上限 > 小张（真实一轮连发 66% vs 37%）")

# 有真实指纹就用真数据对：max_chars 落在 [中位, p90+5]，burst_pct 与真实连发率同向
fp_dir = os.path.join(ROOT, "corpus", "fingerprints")
for name in PERSONAS:
    fp_path = os.path.join(fp_dir, name + ".json")
    if not os.path.exists(fp_path):
        print("  （没有真实语料指纹，跳过 %s 的语料对账）" % name)
        continue
    fp = json.loads(read(fp_path))
    med = fp["length"]["median"]
    p90 = fp["length"]["p90"]
    mc = persona(name)["rhythm"]["max_chars"]
    check(med <= mc <= p90 + 5,
          "%s max_chars=%d 贴着真实句长（中位 %s / p90 %s）" % (name, mc, med, p90))
    multi = 100.0 - fp["burst"]["single_pct"]
    bp = persona(name)["rhythm"]["burst_pct"]
    check(multi - 25 <= bp <= multi + 5,
          "%s burst_pct=%d 跟着真实连发率（单发 %.0f%% → 连发 %.0f%%）" % (name, bp, fp["burst"]["single_pct"], multi))

print("\n通过" if not fails else "\n未通过 %d 项" % len(fails))
sys.exit(0 if not fails else 1)
