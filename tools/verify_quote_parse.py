#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""引用气泡取哪一段：把「取第一个子节点」这个 bug 钉住。

## 踩了什么

爱聊的引用气泡，容器里有多段文字：**引用框（昵称 + 被引用的原话/缩略图）在前，
真正的正文在后**。`textOf()` 原来直接 `childTexts.first()`，于是：

- 引用的是文字 → 拿到被引用的原话（可能是**我方**刚说过的那句）；
- 引用的是图片/表情 → 拿到引用框顶上那行昵称「你」（连原话都没有）。

两种都会变成"对方的最后一句"，下游要么拿它去生成（答非所问），
要么方向判成我方 → `ReplyFlow` 走到「对方还没回（最后一句是你发的）」
→ 真机现象是**一出现引用框就生成不出回复**（2026-12-04 用户第二轮反馈）。

## 为什么用 Python 复刻

本机没有 JDK，Kotlin 跑不起来。判据全是字符串/列表操作，可以一比一复刻；
常量仍从 `.kt` 里 regex 读，不手抄 —— 改了 Kotlin 忘了改这里会当场红。

## 判定

- 语义用例全过 + 接缝齐全 → 0
- 任何一条不符 → 1
"""

import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE_QUERY = os.path.join(
    ROOT, "app", "src", "main", "java", "com", "autoreply", "app", "platform", "NodeQuery.kt"
)
REPLY_RUNNER = os.path.join(
    ROOT, "app", "src", "main", "java", "com", "autoreply", "app", "platform", "ReplyRunner.kt"
)
MAIN_ACTIVITY = os.path.join(
    ROOT, "app", "src", "main", "java", "com", "autoreply", "app", "ui", "MainActivity.kt"
)


def read(path):
    with io.open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def kotlin_string_regex(pattern, literal):
    """从 Kotlin 里把 `val X = Regex(\"...\")` 的字面量抠出来，还原成正则源。

    只处理这两种写法：普通双引号串（`\\\\s` 转义要还原成 `\\s`）和三引号串（原样）。
    找不到就抛 —— 常量改名比"静悄悄校验通过"好得多。
    """
    head = r"\b" + pattern + r"\s*=\s*Regex\("
    tri = re.search(head + r'"""(.*?)"""\)', literal, re.S)
    if tri:
        return tri.group(1)
    plain = re.search(head + r'"((?:[^"\\]|\\.)*)"\)', literal)
    if not plain:
        raise AssertionError("找不到常量 %s 的 Regex(...) 定义" % pattern)
    return re.sub(r"\\(.)", r"\1", plain.group(1))


def load_constants():
    src = read(NODE_QUERY)
    quote_marker = kotlin_string_regex("QUOTE_MARKER", src)
    quote_nick = kotlin_string_regex("QUOTE_NICK", src)
    # 已读/未读那一串字面量：只在 isBubbleDecoration 的函数体里找，
    # 且把这一行里**所有**引号串都当装饰词 —— 第一版只抓了 `t == "…"` 后面的，
    # 漏掉行首那个「已读」，于是用例里「正文后面挂已读」直接判错。
    # （同一类坑：只查名字存在、不查它是不是真的盖住了全部元素。）
    body = function_body(src, "private fun isBubbleDecoration")
    line = re.search(r'if \(t == .*?\) return true', body)
    if not line:
        raise AssertionError("找不到 isBubbleDecoration 里的「已读/未读」字面量行")
    chrome = re.findall(r'"([^"]*)"', line.group(0))
    return quote_marker, quote_nick, chrome


def function_body(src, signature):
    """截出一个函数的函数体（到下一个同缩进的 `}` 为止），用来做函数级断言。"""
    start = src.index(signature)
    end = src.index("\n    }", start)
    return src[start:end]


def strip_comments(src):
    """去掉行注释和块注释，只留代码。

    这一步不是洁癖：第一版接缝检查直接在原文里找 `childTexts.first()`，
    结果**命中的是注释里那句"老写法 childTexts.first() 会拿到你"**——
    判据被自己的说明文喂饱了，改坏了也照样绿。
    """
    out = []
    i = 0
    n = len(src)
    while i < n:
        if src[i:i + 2] == "//":
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if src[i:i + 2] == "/*":
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        out.append(src[i])
        i += 1
    return "".join(out)


# ---------------- 复刻 textOf 的多段选法 ----------------

class Judge:
    """复刻 isBubbleDecoration + 多段选法。

    装饰判据里还有 TIME_ONLY / DATE_ONLY / PLUS_POINTS / BARE_REWARD /
    isAssistantAttributionTag，这里是它们的**最小等价**（够覆盖用例即可，
    不复刻整份正则 —— 那些各自有自己的用例，抄一份只会两处一起错）。
    """

    def __init__(self, quote_marker, quote_nick, chrome):
        self.quote_marker = re.compile(quote_marker)
        self.quote_nick = re.compile(quote_nick)
        self.chrome = set(chrome)

    def is_decoration(self, text):
        t = (text or "").strip()
        if not t:
            return True
        if t in self.chrome:                       # 已读 / 未读 / 送达
            return True
        if re.match(r"^\s*\+?\d+(?:\.\d+)?\s*(?:积分|金币)\s*$", t):   # 积分角标
            return True
        if re.match(r"^\d{1,2}:\d{2}$", t):        # 时间戳
            return True
        if t.startswith("来自") and "小助手" in t:   # 小助手来源标签
            return True
        if self.quote_nick.match(t):               # 引用框顶上那行「你」
            return True
        return False

    def pick(self, child_texts, echo=None):
        """等价于 textOf 里 childTexts 收齐之后的整段逻辑。"""
        echo = echo or (lambda s: False)
        if not child_texts:
            return ""
        # 1) 有 `[引用…]` 占位符 → 取标记之后那段
        idx = next((i for i, t in enumerate(child_texts) if self.quote_marker.search(t)), -1)
        if idx >= 0:
            body = "\n".join(child_texts[idx + 1:]).strip()
            if body:
                return body
            return self._strip_wrapper(child_texts[idx])
        # 2) 只有一段 → 就是它
        if len(child_texts) == 1:
            return child_texts[0]
        # 3) 多段且没有占位符 → 从后往前挑，跳过装饰，回声排后面
        candidates = [t for t in reversed(child_texts) if not self.is_decoration(t)]
        if not candidates:
            return child_texts[-1]
        for t in candidates:
            if not echo(t):
                return t
        return candidates[0]

    def _strip_wrapper(self, text):
        m = self.quote_marker.search(text)
        if not m:
            return text
        after = text[m.end():].strip()
        return after        # 空串 = 只有引用没正文，调用方会丢掉这条


CASES = [
    # (说明, 子文本, 期望, 回声判定)
    ("引用图片：引用框只剩昵称「你」，正文在后",
     ["你", "哈哈哈 你也太逗了"], "哈哈哈 你也太逗了", None),
    ("昵称带冒号",
     ["你：", "在吗"], "在吗", None),
    ("引用文字：引用框里是我方原话（回声）",
     ["我也想去海边", "那就周末去呗"], "那就周末去呗",
     lambda t: t == "我也想去海边"),
    ("引用文字但回声表没记到（退回最后一段）",
     ["我也想去海边", "那就周末去呗"], "那就周末去呗", None),
    ("引用框在正文后面（回声兜底）",
     ["那就周末去呗", "我也想去海边"], "那就周末去呗",
     lambda t: t == "我也想去海边"),
    ("旧的占位符路径没被破坏",
     ["[引用内容不存在]", "你说得对"], "你说得对", None),
    ("只有引用壳、对方没打字 → 丢掉这条",
     ["[引用内容不存在]"], "", None),
    ("普通单段消息原样返回",
     ["在干嘛"], "在干嘛", None),
    ("正文后面挂「已读」",
     ["在干嘛", "已读"], "在干嘛", None),
    ("积分角标挤在同一容器",
     ["+0.8积分", "你多大"], "你多大", None),
    ("全是我方回声 → 也要给出一段，不能返回空",
     ["哈哈"], "哈哈", lambda t: True),
    ("整气泡只有装饰 → 退回最后一段（不返回空）",
     ["已读", "10:24"], "10:24", None),
    ("两段都是正文 → 取后面那段",
     ["先这样", "晚点聊"], "晚点聊", None),
]


def check_semantics(judge):
    bad = 0
    for name, texts, want, echo in CASES:
        got = judge.pick(texts, echo)
        if got != want:
            bad += 1
            print("  ✗ %s\n      期望 %r，实际 %r" % (name, want, got))
    return bad


def check_seams():
    """Kotlin 侧的接线：判据改好了，但没接上去等于没做。"""
    bad = 0
    src = strip_comments(read(NODE_QUERY))

    def need(cond, msg):
        nonlocal bad
        if not cond:
            bad += 1
            print("  ✗ " + msg)

    need("private fun textOf(" in src, "textOf 不见了（改名了？这条判据要跟着改）")
    need("childTexts.first()" not in src,
         "textOf 里还有 childTexts.first() —— 多段时会拿到引用框那段，正是要修的病")
    need("val candidates = ArrayList<String>" in src, "多段挑正文的 candidates 没找到")
    need("candidates.firstOrNull {" in src, "没有「跳过我方回声」那一步")
    need("isBubbleDecoration(childTexts[i])" in src, "挑正文时没有跳过气泡装饰")
    need("childTexts.last()" in src, "候选全被过滤掉时没有兜底（会读到空串）")

    deco = function_body(src, "private fun isBubbleDecoration")
    for token in ("TIME_ONLY", "DATE_ONLY", "PLUS_POINTS", "BARE_REWARD",
                  "isAssistantAttributionTag", "QUOTE_NICK"):
        need(token in deco, "isBubbleDecoration 没有排除 %s" % token)

    need("fun lastBubblesDump(" in src, "NodeQuery 里没有 lastBubblesDump（诊断入口）")
    need("fun appendNodeDump(" in src, "lastBubblesDump 的递归体不见了")

    rr = strip_comments(read(REPLY_RUNNER))
    need("NodeQuery.lastBubblesDump(" in rr, "自动回复的 Silent 分支没打结构（出问题时看不到树）")
    need('if (outcome.reason.contains("对方还没回")) {' in rr,
         "结构 dump 必须挂「对方还没回」这个条件里，否则每次 Silent 都刷屏")

    ma = strip_comments(read(MAIN_ACTIVITY))
    need("NodeQuery.lastBubblesDump(" in ma, "试填的 Silent 分支没打结构")
    need('if (outcome.reason.contains("对方还没回")) {' in ma,
         "试填里结构 dump 也要挂「对方还没回」")
    return bad


def main():
    try:
        quote_marker, quote_nick, chrome = load_constants()
    except AssertionError as e:
        print("  ✗ %s" % e)
        return 1
    judge = Judge(quote_marker, quote_nick, chrome)

    print("== 1. 取哪一段（Python 等价实现，%d 个用例） ==" % len(CASES))
    bad = check_semantics(judge)

    print("== 2. Kotlin 侧接缝 ==")
    bad += check_seams()

    if bad:
        print()
        print("引用气泡判据不对：会退化成「有引用框就生成不出回复」。")
        return 1
    print()
    print("✓ 引用气泡取正文：跳过昵称/已读/积分/回声，正文在后也能挑中")
    return 0


if __name__ == "__main__":
    sys.exit(main())
