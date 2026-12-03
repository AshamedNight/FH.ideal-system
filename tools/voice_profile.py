#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""人设「声音指纹」：把「像不像人」拆成六个能数的数，再拿它跟**代码真实生效的规则**对照。

## 为什么需要它

女娲那套方法论里，只有「表达 DNA」这一层对得上我们的场景 —— 而且那一层真正可搬的
不是文风形容词，是「量化」。因为形容词没法验收：「说话要松弛」到底做到了没有？
但「示范句均长 13 字 / 37% 带问句 / 4% 带表情」是能对的。

更要紧的是第二半：**人设里声明的数字，和示范句实际的声音，经常不是一回事**。
模型学的是示范（few_shot / dialogues 里的 `self` 行），不是那几个 0~100 的整数。
两者打架时，示范永远赢 —— 于是「声明了 occasional emoji」的人设，实际输出一个表情都没有，
而改那个人设的人会以为是自己 emoji 填得不够高。

## 六维

    句长 L   均 / 中位 / p90 —— p90 超过代码的字数上限 = 示范句会被截断，语气全丢
    分段 P   单发占比、最长连发 —— 真人是一句「嗯」接着一句三十字，均匀的长短最像 AI
    问句 Q   带问句的样本比例 —— 这是「接得住话」和「查户口」的分界线
    语气词 M 每百字个数 + 高频词 —— 「呀/唉/呗/嘛」是口语指纹，书面人设一个都没有
    表情 E   带表情样本比例
    标点 T   叹号 / 波浪 / 省略 / 句号收尾 —— 真人几乎不打句号，AI 几乎每条都打

## 三条硬规矩

1. **常量从源码正则抽，不手抄**（与 tools/verify_ratchet.py 同一套做法）。
   字数上限、emoji 档位、情绪阈值改了 Kotlin，这里立刻跟着变；抽不到就报错，
   不静默退回一个"看起来合理"的默认值 —— 那正是打分器最坏的失效方式。
2. **不调模型**。六维全是确定性统计，同一份人设跑一百次结果一样。
3. **只用它验证"声明与示范是否一致"，不用它验证"回复好不好"**。
   后者是 tools/persona_ratchet.py 的活（那才需要真模型跑）。

用法：
    python tools/voice_profile.py                    # 体检 assets/personas/*.json
    python tools/voice_profile.py 某人设.json         # 只体检一份
    python tools/voice_profile.py --text chat.txt    # 体检「真实发出去的话」
                                                     # 格式同棘轮：> 对方 / < 我回
    python tools/voice_profile.py --strict           # 出现必现降质问题时非零退出
"""

import glob
import io
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PERSONA_DIR = os.path.join(ROOT, "app", "src", "main", "assets", "personas")
KT_SRC = os.path.join(ROOT, "app", "src", "main", "java")
APP_CONFIG = os.path.join(KT_SRC, "com", "autoreply", "app", "core", "AppConfig.kt")
PERSONA_KT = os.path.join(KT_SRC, "com", "autoreply", "app", "core", "persona", "Persona.kt")
EMOTION_KT = os.path.join(KT_SRC, "com", "autoreply", "app", "core", "persona", "Emotion.kt")
REPLY_ENGINE = os.path.join(KT_SRC, "com", "autoreply", "app", "core", "llm", "ReplyEngine.kt")

# 表情：基础表情 + 颜文字常用符号 + 变体选择符
RE_EMOJI = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\u2190-\u21FF\uFE0F\u2764]")
RE_INVISIBLE = re.compile(r"[\u200B\u200C\uFEFF]")

# 语气词：只收真人打字真会用的那些。收多了会把「呀」在「哎呀」里重复计数 ——
# 这里不做去重，密度指标看的是相对高低，不是精确次数。
MOOD_WORDS = ["呀", "唉", "诶", "欸", "呗", "嘛", "啦", "哈", "嘿", "哦", "噢", "喔", "嗯", "唔"]

# 问句：中文问句常常不带问号（「你哪年的」），所以疑问词也要算。
# 弱疑问词（吧/呢）只认句末 —— 「他吧」几乎不会出现，但「来吧」会，位置能把它分开。
RE_Q_STRONG = re.compile(r"(吗|嘛|么|啥|咋|怎么|怎么样|什么|哪[里儿个]?|多少|几点|多久|为什么|为啥|是不是|有没有|行不行|好不好)\s*[?？]?\s*$")
RE_Q_END = re.compile(r"[?？]\s*$")
RE_Q_WEAK = re.compile(r"(呢|吧)\s*[?？]?\s*$")

# App 导出的聊天记录行：`[11:02] 小王 我：你好呀`（格式见 core/log/ChatLogStore.kt）。
# 与 tools/persona_ratchet.py 用的是同一条正则 —— 改一处要改两处，
# 因为两边吃的是**同一个文件**：一次导出，质量（棘轮）和声音（这里）都能量。
RE_LOG_LINE = re.compile(r"^\[\d{1,2}:\d{2}\]\s*(.*?)\s*(对方|我)[：:]\s*(.*)$")


def read(path):
    with io.open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


RE_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
RE_LINE_COMMENT = re.compile(r"//[^\n]*")


def strip_comments(src):
    """去掉 Kotlin 注释，只留真代码。

    **必须去注释**：这条检查第一次跑就抓了假阳性 —— Persona.kt 里我刚写的那段
    Kdoc 提到了 `tone.length`，检查就以为它被读取了。注释里出现一个词
    和代码里读一个字段，是两件完全不同的事。
    """
    return RE_LINE_COMMENT.sub("", RE_BLOCK_COMMENT.sub("", src))


def find_length_uses():
    """`tone.length` 在**真代码**里出现在哪（文件:行 + 原行）。"""
    hits = []
    for path in glob.glob(os.path.join(KT_SRC, "**", "*.kt"), recursive=True):
        src = read(path)
        stripped = strip_comments(src)
        if "tone.length" not in stripped:
            continue
        # 行号按「去掉注释后仍在同一行」近似定位：块注释会把行合并，
        # 所以这里只在**行注释**剥离后的原文里找，够用且不会指错太远。
        marked = RE_LINE_COMMENT.sub("", src)
        for i, line in enumerate(marked.splitlines(), 1):
            if "tone.length" in line and not line.strip().startswith("*"):
                hits.append((os.path.relpath(path, ROOT), i, line.strip()))
    return hits


# ---------------------------------------------------------------- 源码常量

def load_rules():
    """从 Kotlin 源码抽出「真实生效」的那几个数。抽不到直接抛，不猜。"""
    app = read(APP_CONFIG)
    per = read(PERSONA_KT)

    m = re.search(r"if \(v == Int\.MIN_VALUE\) return (\d+)", app)
    if not m:
        raise SystemExit("AppConfig.kt 里找不到 maxReplyChars 的默认值（源码结构变了？）")
    max_chars = int(m.group(1))

    emoji_bands = sorted(int(x) for x in re.findall(r"tone\.emoji <= (\d+)", per))
    if len(emoji_bands) < 2:
        raise SystemExit("Persona.kt 里找不到 tone.emoji 的分档（源码结构变了？）")

    # 感叹号阈值：2026-12-03 从 styleRules 里抽出来做成了 Persona.allowsExclaim()，
    # 因为「声音体检」也要判同一件事 —— 判据只留一个地方，这里跟着改。
    m = re.search(r"tone\.emotion > (\d+)", per)
    if not m:
        raise SystemExit("Persona.kt 里找不到 tone.emotion 的阈值（源码结构变了？）")
    emotion_cut = int(m.group(1))

    length_uses = find_length_uses()

    return {
        "max_chars": max_chars,
        "emoji_bands": emoji_bands,
        "emotion_cut": emotion_cut,
        "length_uses": length_uses,
        "moods": load_moods(),
        "ooc": load_ooc(),
    }


def emoji_band_text(bands, value):
    """把 0~100 的 emoji 值翻译成提示词里真正会出现的那句话。"""
    if not bands:
        return "?"
    if value <= bands[0]:
        return "不用表情符号"
    if len(bands) > 1 and value <= bands[1]:
        return "偶尔可以带一两个基础表情（别堆砌）"
    return "可以自然带点基础表情"


# ---------------------------------------------------------------- 情绪词表

RE_KT_STR = re.compile(r'"([^"]*)"')


def load_moods():
    """从 Emotion.kt 抽出情绪词表，**复刻 moodOf 的判定顺序**。

    为什么值得复刻：补示范句的时候，人本能补的是「爱好 / 工作 / 边界」这些信息点，
    情绪句一条不加。但 Emotion 段要求「她喊累时必须先接住」，而 few_shot 里
    没有任何一条喊累的示范 —— 模型只能照 Emotion 段给的通用句走，
    于是五个人设的回复听起来是同一个人。

    判序必须和 Kotlin 一模一样（SAD > ANNOYED > TIRED > HAPPY > COLD），
    否则这里报「已覆盖」、真机走的是另一个分支，检查就白做了。
    """
    src = strip_comments(read(EMOTION_KT))

    def words(name):
        m = re.search(r"\b" + name + r"\s*=\s*(?:listOf|setOf)\(([\s\S]*?)\)", src)
        if not m:
            raise SystemExit("Emotion.kt 里找不到 %s（源码结构变了？）" % name)
        return RE_KT_STR.findall(m.group(1))

    table = {n: words(n) for n in ("SAD_WORDS", "ANNOYED_WORDS", "TIRED_WORDS", "HAPPY_WORDS")}
    cold = set(words("COLD_WHOLE"))

    m = re.search(r"bare\.length <= (\d+)", src)
    if not m:
        raise SystemExit("Emotion.kt 里找不到冷淡判据的长度阈值（源码结构变了？）")
    cold_max = int(m.group(1))

    # 哪几种情绪「不能给建议、不能提问」。从 needsComfort 函数体里抽，
    # 不硬编码 —— 以后加一种情绪，这里自动跟着变。
    # 函数体是换行写的（`=\n        mood == ...`），所以取到下一个空行，不能只取一行。
    m = re.search(r"fun needsComfort\(mood: Mood\): Boolean\s*=([\s\S]*?)\n\n", src)
    if not m:
        raise SystemExit("Emotion.kt 里找不到 needsComfort（源码结构变了？）")
    needs_comfort = re.findall(r"Mood\.(\w+)", m.group(1))
    if not needs_comfort:
        raise SystemExit("needsComfort 里没解析出任何 Mood 分支（源码结构变了？）")

    return {
        "table": table,
        "cold": cold,
        "cold_max": cold_max,
        "needs_comfort": needs_comfort,
    }


def mood_of(text, moods):
    """复刻 Emotion.moodOf。判序与 Kotlin 一致，改一处必须改两处。"""
    t = (text or "").strip()
    if not t:
        return "NEUTRAL"
    for name, label in (
        ("SAD_WORDS", "SAD"),
        ("ANNOYED_WORDS", "ANNOYED"),
        ("TIRED_WORDS", "TIRED"),
        ("HAPPY_WORDS", "HAPPY"),
    ):
        if any(w in t for w in moods["table"][name]):
            return label
    bare = t.strip("，。！？、～~… \t\n")
    if len(bare) <= moods["cold_max"] and bare in moods["cold"]:
        return "COLD"
    return "NEUTRAL"


# ---------------------------------------------------------------- 破功检测

def load_ooc():
    """从 ReplyEngine.kt 抽出 oocOf 的判据。

    这件事比它看起来重要：**示范句是模型模仿的对象**。示范里写了波浪号，
    模型就会学着写波浪号 —— 而 `oocOf` 见到波浪号无条件判破功，于是每一条
    生成都要多花一次重写调用，重写后的版本还往往更拘谨（因为提示词里那句话是
    「别用波浪号」，模型顺手把整句的语气一起收了）。

    所以示范句必须**过得了这套系统自己的质检**，否则等于教模型一个会被打回的写法。

    只抽「无条件拦」的那几条：波浪号、不是…而是…、套话词表、堆感叹号、刷哈、
    分点罗列。表情符号那条是条件拦（tone.emoji <= 10 且对方没发表情才算），
    不在这里判 —— 它会误伤「声明了偶尔带表情」的人设。
    """
    src = strip_comments(read(REPLY_ENGINE))

    def rx(name):
        # 两种写法都有：块注释那种长正则用三引号，短的正则用普通双引号
        # （`Regex("[!！]{3,}")`）。只认一种会漏掉一半，而且报出来的话
        # 看起来像"源码结构变了"，实际是我自己抽错了。
        m = re.search(r"\b" + name + r'\s*=\s*Regex\("""([\s\S]*?)"""\)', src)
        if m:
            return m.group(1)
        m = re.search(r"\b" + name + r'\s*=\s*Regex\("((?:[^"\\\n]|\\.)*)"\)', src)
        if m:
            return m.group(1)
        raise SystemExit("ReplyEngine.kt 里找不到 %s 的正则（源码结构变了？）" % name)

    # tags 是 oocOf 里的局部 listOf。取到第一个「单独一行的右括号」为止 ——
    # 列表项全是字符串字面量，内部没有括号，所以非贪婪够用。
    m = re.search(r"val tags = listOf\(([\s\S]*?)\n\s*\)", src)
    if not m:
        raise SystemExit("ReplyEngine.kt 里找不到 oocOf 的 tags 词表（源码结构变了？）")
    tags = RE_KT_STR.findall(m.group(1))
    if len(tags) < 10:
        raise SystemExit("oocOf 的 tags 只抽到 %d 条，看起来解析错了" % len(tags))

    # 波浪号是硬写在 if 里的，不是正则，抽不到就报错 —— 不能静默当成"没有这条规则"。
    if "contains('~')" not in src:
        raise SystemExit("ReplyEngine.kt 里找不到波浪号的判据（源码结构变了？）")

    return {
        "negation": rx("NEGATION_FRAME"),
        "parallel": rx("PARALLEL_FRAME"),
        "big_exclaim": rx("BIG_EXCLAIM"),
        "big_laugh": rx("BIG_LAUGH"),
        "list_marker": rx("LIST_MARKER"),
        "tags": tags,
    }


def ooc_reasons(text, ooc):
    """这条示范句会被 oocOf 判成什么破功（返回原因列表，空 = 干净）。"""
    out = []
    if re.search(ooc["negation"], text):
        out.append("不是…而是…这种总结腔")
    if re.search(ooc["parallel"], text):
        out.append("对偶句式（在组织答案，不是在说话）")
    for t in ooc["tags"]:
        if t in text:
            out.append("客服套话「%s」" % t)
            break
    if "~" in text or "～" in text:
        out.append("波浪号（无条件拦）")
    if re.search(ooc["big_exclaim"], text):
        out.append("堆感叹号")
    if re.search(ooc["big_laugh"], text):
        out.append("刷「哈哈哈哈」")
    if re.search(ooc["list_marker"], text):
        out.append("分点罗列")
    return out


# ---------------------------------------------------------------- 取样

def samples_of(persona):
    """人设里的「我方输出样本」—— few_shot 的答案 + dialogues 里 role=self 的每一条。

    只取我方：对方的句子是输入不是声音，混进去会把句长和问句率一起带偏
    （对方往往在提问，我方往往在回答）。
    """
    out = []
    for e in persona.get("few_shot") or []:
        a = (e.get("a") or "").strip()
        if a:
            out.append(a)
    for dl in persona.get("dialogues") or []:
        for t in dl.get("turns") or []:
            if (t.get("role") or "") == "self":
                s = (t.get("text") or "").strip()
                if s:
                    out.append(s)
    return out


def burst_stats(persona):
    """连发习惯：dialogue 里「我方连续说了几条」。

    这是最容易被忽略的一维 —— 一份示范全是「一问一答」的人设，模型就永远不会
    自己补一句，而真人聊天经常是「嗯」「今天加班到九点」拆两条发。
    """
    runs = []
    for dl in persona.get("dialogues") or []:
        run = 0
        for t in dl.get("turns") or []:
            if (t.get("role") or "") == "self":
                run += 1
            else:
                if run:
                    runs.append(run)
                run = 0
        if run:
            runs.append(run)
    if not runs:
        return None
    single = sum(1 for r in runs if r == 1)
    return {
        "runs": len(runs),
        "single_pct": 100.0 * single / len(runs),
        "max_run": max(runs),
        "avg_run": sum(runs) / float(len(runs)),
    }


# ---------------------------------------------------------------- 六维

def klen(s):
    """按 **UTF-16 code unit** 数字数 —— 这是 Kotlin `String.length` 的口径。

    差在哪：Python 的 `len()` 数 code point，`😀` 算 1；Kotlin 和 JavaScript 数
    UTF-16 单元，`😀` 算 2（代理对）。中文在 BMP 里没有区别，所以一直没暴露，
    直到拿网页（JS）和这里（Python）对同一份人设比数，均长差了 0.1 ——
    追下去是两条示范各带一个表情。

    为什么必须跟 Kotlin 而不是跟 Python：C1 判的是「示范句会不会被
    App 的字数上限截断」，而截断用的是 Kotlin 的 length。用 len() 会**漏报** ——
    一句带三个表情的示范在这里算 32 字、在 App 眼里 38 字，实际会被截，
    而检查说它装得下。
    """
    return len(s.encode("utf-16-le")) // 2


def six_dims(lines):
    n = len(lines)
    if n == 0:
        return None
    lens = [klen(x) for x in lines]
    lens_sorted = sorted(lens)
    p90 = lens_sorted[min(n - 1, max(0, int(round(n * 0.9)) - 1))]

    emoji_hits = sum(1 for x in lines if RE_EMOJI.search(x))
    exclaim = sum(1 for x in lines if "！" in x or "!" in x)
    wave = sum(1 for x in lines if "~" in x or "～" in x)
    ellipsis = sum(1 for x in lines if "…" in x or "..." in x)
    period_end = sum(1 for x in lines if x.rstrip().endswith(("。",)))
    q = sum(1 for x in lines if RE_Q_END.search(x) or RE_Q_STRONG.search(x) or RE_Q_WEAK.search(x))

    total_chars = sum(lens) or 1
    mood_count = {w: sum(x.count(w) for x in lines) for w in MOOD_WORDS}
    mood_total = sum(mood_count.values())
    top_mood = sorted(((c, w) for w, c in mood_count.items() if c), reverse=True)[:3]

    return {
        "n": n,
        "len_mean": sum(lens) / float(n),
        "len_median": sorted(lens)[n // 2],
        "len_p90": p90,
        "len_max": max(lens),
        "q_pct": 100.0 * q / n,
        "mood_per100": 100.0 * mood_total / total_chars,
        "top_mood": top_mood,
        "emoji_pct": 100.0 * emoji_hits / n,
        "exclaim_pct": 100.0 * exclaim / n,
        "wave_pct": 100.0 * wave / n,
        "ellipsis_pct": 100.0 * ellipsis / n,
        "period_end_pct": 100.0 * period_end / n,
    }


# ---------------------------------------------------------------- 体检

def check_one(name, persona, rules):
    """返回 (必现降质数, 提示数)。

    **只有「示范句超过字数上限」算必现降质** —— 超了就会被截断，每次生成都掉语气。
    其余不一致只是提示：它们取决于语境，不该拿来卡提交（一卡，人就会去改考卷）。
    """
    lines = samples_of(persona)
    print("== %s ==" % name)
    if not lines:
        print("  bad  没有我方样本（few_shot 的 a / dialogues 的 self 都是空的）")
        return 1, 0

    d = six_dims(lines)
    burst = burst_stats(persona)
    tone = persona.get("tone") or {}

    print("[1] 六维（样本 %d 条）" % d["n"])
    print("  句长      均 %.1f / 中位 %d / p90 %d / 最长 %d"
          % (d["len_mean"], d["len_median"], d["len_p90"], d["len_max"]))
    if burst:
        print("  分段      单发 %.0f%%，平均 %.1f 条/轮，最长连发 %d 条"
              % (burst["single_pct"], burst["avg_run"], burst["max_run"]))
    else:
        print("  分段      （没有 dialogues，量不到）")
    print("  问句      %.0f%%" % d["q_pct"])
    mood_desc = "、".join("%s×%d" % (w, c) for c, w in d["top_mood"]) or "一个都没有"
    print("  语气词    %.1f 个/百字（%s）" % (d["mood_per100"], mood_desc))
    print("  表情      %.0f%%" % d["emoji_pct"])
    print("  标点      叹号 %.0f%% / 波浪 %.0f%% / 省略 %.0f%% / 句号收尾 %.0f%%"
          % (d["exclaim_pct"], d["wave_pct"], d["ellipsis_pct"], d["period_end_pct"]))

    fails = 0
    warns = 0
    print("[2] 声明 vs 示范")

    # C1 示范句超过字数上限 —— 最硬的一条：超了就会被 ReplyEngine 截断，
    # 截掉的多半是尾句的语气词和追问，这正是"回复变正经"的机制之一。
    cap = rules["max_chars"]
    if d["len_p90"] > cap:
        print("  bad   示范句 p90 %d 字 > 上限 %d 字：模型学会的长句会被截断（语气先丢）"
              % (d["len_p90"], cap))
        fails += 1
    else:
        print("  ok    字数上限 %d 字：示范 p90 %d 字，装得下" % (cap, d["len_p90"]))

    # C2 表情的声明档位 vs 示范率。区间是刻意放松的：说"偶尔一两个"的人
    # 样本里 3%~35% 都算说得到做得到；声明"可以自然带点"却一条都没有才是问题。
    emoji_v = int(tone.get("emoji", 0) or 0)
    band = emoji_band_text(rules["emoji_bands"], emoji_v)
    lo, hi = (0, 0) if "不用" in band else ((3, 35) if "偶尔" in band else (15, 100))
    ok_band = (d["emoji_pct"] <= hi) and (d["emoji_pct"] >= lo or emoji_v <= rules["emoji_bands"][0])
    if ok_band:
        print("  ok    表情：声明「%s」（%d），示范 %.0f%%" % (band, emoji_v, d["emoji_pct"]))
    else:
        print("  warn  表情：声明「%s」（%d），示范 %.0f%% —— 模型照抄示范，声明落不了地"
              % (band, emoji_v, d["emoji_pct"]))
        warns += 1

    # C3 情绪档位开了、示范里却一条情绪标记都没有。不算错（Emotion 段自带五类反应示范），
    # 但如果连一个感叹号都没有，情绪就只能靠通用示范兜着，人设自己的语气是缺的。
    if int(tone.get("emotion", 0) or 0) > rules["emotion_cut"] and d["exclaim_pct"] == 0:
        print("  warn  情绪：emotion=%s 允许夸张，但示范里 0 条带感叹号（靠 Emotion 段兜底）"
              % tone.get("emotion"))
        warns += 1
    else:
        print("  ok    情绪：emotion=%s，示范带感叹号 %.0f%%"
              % (tone.get("emotion"), d["exclaim_pct"]))

    # C4 口头禅写了却几乎不出现 —— 口头禅是声音的锚点，示范里没有就学不到。
    catch = [c for c in (tone.get("catchphrases") or []) if c]
    if catch:
        hit = sum(1 for x in lines if any(c in x for c in catch))
        pct = 100.0 * hit / len(lines)
        if pct < 10:
            print("  warn  口头禅：声明 %d 条，示范只覆盖 %.0f%%（模型会当成没用的话）"
                  % (len(catch), pct))
            warns += 1
        else:
            print("  ok    口头禅：声明 %d 条，示范覆盖 %.0f%%" % (len(catch), pct))

    # C5 真人在微信里几乎不打句号；句号收尾比例高是"AI 味"最直接的来源之一。
    if d["period_end_pct"] > 25:
        print("  warn  句末句号 %.0f%% —— 真人聊天很少这么整齐" % d["period_end_pct"])
        warns += 1
    else:
        print("  ok    句末句号 %.0f%%（像人打的字）" % d["period_end_pct"])

    # [3] 情绪覆盖：对方这句话带什么情绪，有没有一条示范教怎么接。
    #
    # 这一节的存在理由，是补完示范之后发现的：原来的 few_shot 全是「信息类」
    # （你是哪里人 / 喜欢吃什么 / 加个微信吧），对方哪天真喊累了，模型手上
    # 没有一条"喊累时这个人是怎么接的"示范，只能照 Emotion 段那五句通用反应走。
    # 于是同一套 Prompt 下，五个人设在"接情绪"这件事上听起来是同一个人。
    print("[3] 情绪覆盖（对方这句话的情绪，有没有一条示范教怎么接）")
    fs = persona.get("few_shot") or []
    if len(fs) < 8:
        print("  info  只有 %d 条 few_shot，样本太少，覆盖检查跳过" % len(fs))
    else:
        buckets = {}
        for e in fs:
            buckets.setdefault(mood_of(e.get("q", ""), rules["moods"]), []).append(e)
        missing = 0
        for key, human in (("TIRED", "累/忙"), ("ANNOYED", "烦/气"),
                           ("SAD", "难受/委屈"), ("HAPPY", "高兴"), ("COLD", "回得很淡")):
            got = buckets.get(key, [])
            # 「必须有一条」的档位跟 needsComfort 走，另加 HAPPY：
            # 光会接坏情绪、不会跟着高兴，是另一种不像人。
            must = (key in rules["moods"]["needs_comfort"]) or key == "HAPPY"
            if got:
                eg = "、".join("「%s」" % x["q"] for x in got[:2])
                print("  ok    %-9s %-9s %d 条  例：%s" % (key, human, len(got), eg))
            elif must:
                print("  warn  %-9s %-9s 0 条 —— Emotion 要求这种时候先接住，但没有一条示范"
                      % (key, human))
                missing += 1
            else:
                print("  info  %-9s %-9s 0 条（可选）" % (key, human))
        print("        %-9s %-9s %d 条（信息类，正常，不用补）"
              % ("NEUTRAL", "陈述/提问", len(buckets.get("NEUTRAL", []))))
        warns += missing

        # 该接住的时候，示范却在盘问。
        #
        # 这一条是补完情绪示范才看清的：小陈原来两条 TIRED 示范是
        # 「刚加完班，累死了还没吃饭」→「准备回家做饭还是什么呀？不吃了吗？」
        # 对方在最需要被接一下的时候，收到的是一张问卷 —— 而 needsComfort 的语义
        # 恰恰是「不能给建议、不能提问」。示范和机制直接相反，模型学示范。
        for key in rules["moods"]["needs_comfort"]:
            for e in buckets.get(key, []):
                a = e.get("a", "")
                if a.count("？") + a.count("?") >= 2:
                    print("  warn  %-9s 示范「%s」→「%s」：这种时候连问 %d 个问题"
                          % (key, e.get("q", ""), a, a.count("？") + a.count("?")))
                    warns += 1

    print("[4] 代码接线")
    uses = rules["length_uses"]
    if uses:
        where, line_no, code = uses[0]
        print("  ok    tone.length 被代码读取（%s:%d  %s）" % (where, line_no, code[:60]))
    else:
        print("  info  tone.length 声明 %s，但代码从不读它 —— 改它不生效"
              % tone.get("length"))
        print("        （长度由设置页「回复最长字数」%d 字控制；见 Persona.kt 的 Kdoc）" % cap)

    # [5] 示范句 vs App 自己的破功检测。
    #
    # 这一节的因果链容易被忽略：示范句不是直接发给对方的，它是**模型模仿的对象**。
    # 示范里写波浪号，模型就学波浪号；而 oocOf 见波浪号无条件打回，于是每条生成
    # 都要多花一次重写调用，重写那一版还更拘谨。等于用示范句教了模型一个
    # 会被自己质检拦下的写法 —— 而单看示范句本身，它读起来完全正常。
    print("[5] 示范句 vs App 自己的破功检测")
    dirty = 0
    for x in lines:
        why = ooc_reasons(x, rules["ooc"])
        if why:
            print("  warn  「%s」：%s —— 示范教了这个写法，真机每条都要多花一次重写" % (x, " / ".join(why)))
            dirty += 1
    if dirty:
        warns += dirty
    else:
        print("  ok    %d 条示范都过得了 oocOf" % len(lines))

    print()
    return fails, warns


def main(argv):
    strict = "--strict" in argv
    argv = [a for a in argv if a != "--strict"]

    rules = load_rules()

    # --text：量"真实发出去的话"。同一份统计口径，只是样本从人设换成实战记录，
    # 这才是「声音漂移」——人设说 13 字，实际发出去 25 字，就是在漂。
    if "--text" in argv:
        idx = argv.index("--text")
        if idx + 1 >= len(argv):
            raise SystemExit("--text 后面要跟一个文件")
        path = argv[idx + 1]
        lines = []
        for raw in read(path).splitlines():
            s = raw.strip()
            if s.startswith("<"):
                s = s[1:].strip()
                if s and not s.startswith("我回"):
                    lines.append(RE_INVISIBLE.sub("", s))
                continue
            # 也直接吃 App 导出的聊天记录（`[11:02] 小王 我：你好呀`）。
            # 和 persona_ratchet 同一份文件、同一套口径 —— 导出一次，两个工具都能量。
            m = RE_LOG_LINE.match(s)
            if m and m.group(2) == "我" and m.group(3).strip():
                lines.append(RE_INVISIBLE.sub("", m.group(3).strip()))
        if not lines:
            raise SystemExit("%s 里没有我方消息（< 开头，或 App 导出的「我：」行）" % path)
        d = six_dims(lines)
        print("== %s（真实发出的 %d 条）==" % (os.path.basename(path), d["n"]))
        print("  句长      均 %.1f / 中位 %d / p90 %d"
              % (d["len_mean"], d["len_median"], d["len_p90"]))
        print("  问句      %.0f%%" % d["q_pct"])
        print("  语气词    %.1f 个/百字" % d["mood_per100"])
        print("  表情      %.0f%%" % d["emoji_pct"])
        print("  标点      叹号 %.0f%% / 句号收尾 %.0f%%"
              % (d["exclaim_pct"], d["period_end_pct"]))
        if d["len_p90"] > rules["max_chars"]:
            print("  bad   p90 %d 字 > 上限 %d：说明有句子是被截断的（或用户手改过）"
                  % (d["len_p90"], rules["max_chars"]))
            return 1 if strict else 0
        return 0

    targets = [a for a in argv if a.endswith(".json")]
    if not targets:
        targets = sorted(glob.glob(os.path.join(PERSONA_DIR, "*.json")))
    if not targets:
        raise SystemExit("没有找到人设 JSON：%s" % PERSONA_DIR)

    fails = 0
    warns = 0
    for path in targets:
        try:
            persona = json.loads(read(path))
        except Exception as e:
            print("== %s ==\n  bad  JSON 解析失败：%s" % (os.path.basename(path), e))
            fails += 1
            continue
        f, w = check_one(os.path.splitext(os.path.basename(path))[0], persona, rules)
        fails += f
        warns += w

    if fails:
        print("声音体检：%d 处必现降质（示范句超过字数上限，生成时会被截断）。" % fails)
        return 1
    if warns:
        print("声音体检通过，另有 %d 处提示（不阻断：要靠改示范句解决，不是改数字）。" % warns)
    else:
        print("声音体检通过：声明与示范一致，示范句装得进字数上限。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
