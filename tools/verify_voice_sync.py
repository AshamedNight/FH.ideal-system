#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""三份「声音体检」实现的判据有没有漂。

现在同一个判断写在了三处：

    tools/voice_profile.py             （PC，从 .kt 源码正则抽词表再复刻判定）
    tools/persona_studio.html          （网页，JS 里手写一份）
    core/persona/VoiceCheck.kt         （App，直接调 Emotion.moodOf / ReplyEngine.oocOf）

三份必然漂，而漂了**不报错**：只会出现「手机说绿、命令行说红」，然后三边都不被信任。
治这件事的正规办法是单元测试，但本机没有 JDK，Kotlin 一行都编译不了 ——
所以退一步，至少把**会被复制的东西**机器比一遍：语气词表、三个问句正则、表情码位区间。

这不是「验证 App 算得对」（那要靠 assets/voice_golden.json 在手机上对账），
是「验证没人偷偷改了其中一份」。

用法：
    python tools/verify_voice_sync.py
"""

import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY_FILE = os.path.join(ROOT, "tools", "voice_profile.py")
JS_FILE = os.path.join(ROOT, "tools", "persona_studio.html")
KT_FILE = os.path.join(
    ROOT, "app", "src", "main", "java", "com", "autoreply", "app", "core", "persona", "VoiceCheck.kt",
)

FAIL = []

# 破功检测的正则定义在 ReplyEngine.kt 里（oocOf），不在 VoiceCheck.kt ——
# voice_profile.py 是运行时从这里抽的，所以对账要拿这一份当基准。
ENGINE_FILE = os.path.join(
    ROOT, "app", "src", "main", "java", "com", "autoreply", "app", "core", "llm", "ReplyEngine.kt",
)


def read(path):
    with io.open(path, "r", encoding="utf-8") as f:
        return f.read()


def need(label, pattern, src, flags=0):
    m = re.search(pattern, src, flags)
    if not m:
        # 解析不到就报错，不静默跳过 —— 静默跳过等于这条检查以后永远不会红
        raise SystemExit("解析不到 %s（源码结构变了？）" % label)
    return m


def words(text):
    return re.findall(r'"([^"]+)"', text)


def unescape_kt(s):
    """Kotlin 普通字符串里的 `\\\\s` 还原成 `\\s`，才能和 Python/JS 的正则原文比。"""
    return s.replace("\\\\", "\\")


# ---------------------------------------------------------------- 语气词表

def mood_words_py():
    src = read(PY_FILE)
    body = need("MOOD_WORDS", r"MOOD_WORDS = \[(.*?)\]", src, re.S).group(1)
    return words(body)


def mood_words_js():
    src = read(JS_FILE)
    body = need("MOOD_WORDS", r"const MOOD_WORDS = \[(.*?)\];", src, re.S).group(1)
    return words(body)


def mood_words_kt():
    src = read(KT_FILE)
    body = need("MOOD_WORDS", r"private val MOOD_WORDS = listOf\((.*?)\)", src, re.S).group(1)
    return words(body)


# ---------------------------------------------------------------- 问句正则

Q_PATTERNS = ("Q_STRONG", "Q_WEAK", "Q_END")


def q_py(name):
    src = read(PY_FILE)
    m = need("RE_" + name, r'RE_%s = re\.compile\(r"(.*?)"\)' % name, src, re.S)
    return m.group(1)


def q_js(name):
    src = read(JS_FILE)
    if name == "Q_END":
        # JS 里这条是内联的，没有单独常量
        return r"[?？]\s*$"
    m = need("RE_" + name, r"const RE_%s = /(.*?)/;" % name, src)
    return m.group(1)


def q_kt(name):
    src = read(KT_FILE)
    m = need(name, r'%s = Regex\(\s*"(.*?)",?\s*\)' % name, src, re.S)
    return unescape_kt(m.group(1))


# ---------------------------------------------------------------- 对偶句式正则

def parallel_kt():
    m = need("PARALLEL_FRAME", r'PARALLEL_FRAME\s*=\s*Regex\("""(.*?)"""\)',
             read(ENGINE_FILE), re.S)
    return m.group(1)


def parallel_js():
    m = need("RE_OOC_PARALLEL", r"const RE_OOC_PARALLEL = /(.*?)/;", read(JS_FILE))
    return m.group(1)


# 语义自检：正则对了不等于判得对。这四条一错，要么放走书面腔，要么把
# 「既然」「又累又饿」这种正常话打回去重写 —— 后者要白花一次调用。
PARALLEL_MUST_HIT = [
    "这家店既便宜又好吃",          # 「既」是判据
    "与其说喜欢不如说习惯了",
    "一方面想稳定另一方面又想自由",
    "看似平静实则翻江倒海",
]
PARALLEL_MUST_MISS = [
    # 这条必须带「又」，否则测不出 (?!然) 有没有生效 —— 不带「又」的正则本来就不命中，
    # 那种反例只能证明"没关系"，证明不了"排除了"。
    "既然你都这么说了又有什么好争的",
    "今天又累又饿",                # 真人说「又…又…」，不收
]


# ---------------------------------------------------------------- 表情码位

def emoji_py():
    src = read(PY_FILE)
    body = need("RE_EMOJI", r'RE_EMOJI = re\.compile\(r"(.*?)"\)', src).group(1)
    return body


def emoji_js():
    src = read(JS_FILE)
    body = need("RE_EMOJI", r"const RE_EMOJI = /(.*?)/u;", src).group(1)
    return body


def emoji_kt():
    src = read(KT_FILE)
    body = need("hasEmoji", r"private fun hasEmoji\(.*?\n    \}", src, re.S).group(0)
    return body


def ranges_from(pattern):
    """把一段正则/代码里的码位区间抠成 [(lo,hi)]，单个码位记成 (x,x)。"""
    out = []
    # \U0001F300-\U0001FAFF / \u{1F300}-\u{1FAFF} / \u2600-\u27BF
    for m in re.finditer(r"\\U([0-9A-Fa-f]{8})-\\U([0-9A-Fa-f]{8})", pattern):
        out.append((int(m.group(1), 16), int(m.group(2), 16)))
    for m in re.finditer(r"\\u\{([0-9A-Fa-f]{4,6})\}-\\u\{([0-9A-Fa-f]{4,6})\}", pattern):
        out.append((int(m.group(1), 16), int(m.group(2), 16)))
    for m in re.finditer(r"\\u([0-9A-Fa-f]{4})-\\u([0-9A-Fa-f]{4})", pattern):
        out.append((int(m.group(1), 16), int(m.group(2), 16)))
    for m in re.finditer(r"\\u([0-9A-Fa-f]{4})(?!-)", pattern):
        cp = int(m.group(1), 16)
        out.append((cp, cp))
    # Kotlin：0x1F300..0x1FAFF / cp == 0xFE0F
    for m in re.finditer(r"0x([0-9A-Fa-f]+)\.\.0x([0-9A-Fa-f]+)", pattern):
        out.append((int(m.group(1), 16), int(m.group(2), 16)))
    for m in re.finditer(r"cp == 0x([0-9A-Fa-f]+)", pattern):
        cp = int(m.group(1), 16)
        out.append((cp, cp))

    # `\u2190-\u21FF` 这种，右端点会被"单个码位"那条重复抓一次 —— 落在任何区间里
    # 的单点都丢掉，否则两边永远差两条。
    spans = [(lo, hi) for lo, hi in out if lo != hi]
    out = [r for r in out
           if r[0] != r[1] or not any(lo <= r[0] <= hi for lo, hi in spans)]
    return sorted(set(out))


# ---------------------------------------------------------------- 主流程

def check(label, a, b, who_a, who_b):
    if a != b:
        FAIL.append("%s：%s 是 %r，但 %s 是 %r" % (label, who_a, a, who_b, b))


def main():
    w_py = mood_words_py()
    check("语气词表", w_py, mood_words_js(), "voice_profile.py", "persona_studio.html")
    check("语气词表", w_py, mood_words_kt(), "voice_profile.py", "VoiceCheck.kt")

    for name in Q_PATTERNS:
        p = q_py(name)
        check(name + " 正则", p, q_js(name), "voice_profile.py", "persona_studio.html")
        check(name + " 正则", p, q_kt(name), "voice_profile.py", "VoiceCheck.kt")

    e_py = ranges_from(emoji_py())
    if not e_py:
        raise SystemExit("解析不到 voice_profile.py 的表情码位（源码结构变了？）")
    check("表情码位", e_py, ranges_from(emoji_js()), "voice_profile.py", "persona_studio.html")
    check("表情码位", e_py, ranges_from(emoji_kt()), "voice_profile.py", "VoiceCheck.kt")

    # ---- 对偶句式：三处必须逐字一致，而且真的在拦 ----
    p_kt = parallel_kt()
    check("对偶句式正则", p_kt, parallel_js(), "ReplyEngine.kt", "persona_studio.html")

    py_src = read(PY_FILE)
    # voice_profile 的正则是运行时从 kt 抽的，所以"漂移"只可能发生在两处：
    # 抽的时候漏了、或者抽到了却没用。两个都是静默失效。
    if '"parallel": rx("PARALLEL_FRAME")' not in py_src:
        FAIL.append("voice_profile.py：load_ooc() 没有抽 PARALLEL_FRAME")
    if 'ooc["parallel"]' not in py_src:
        FAIL.append("voice_profile.py：抽了 parallel 却没在 ooc_reasons() 里用")

    # 语义自检：比对的是"三份字符串一样"，但一样也可能是三份一起错。
    try:
        rx_par = re.compile(p_kt)
    except re.error as e:
        FAIL.append("对偶句式正则编译不过：%s" % e)
        rx_par = None
    if rx_par is not None:
        for s in PARALLEL_MUST_HIT:
            if not rx_par.search(s):
                FAIL.append("对偶句式该命中却没命中：%s" % s)
        for s in PARALLEL_MUST_MISS:
            if rx_par.search(s):
                FAIL.append("对偶句式误伤：%s" % s)

    if FAIL:
        print("声音判据三处不一致（改一处要改三处）：")
        for line in FAIL:
            print("  ✗ " + line)
        return 1
    print("  声音判据同步：语气词 %d 个 / 问句正则 %d 条 / 表情码位 %d 段 / 对偶句式 1 条，三处一致"
          % (len(w_py), len(Q_PATTERNS), len(e_py)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
