#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「来自缘分小助手」这类平台代发招呼：必须读进来，不能整条丢掉。

## 踩了什么（2026-12-05 复发）

2026-11-22 的处理是把命中 `SYSTEM_SENDERS` 的文本**一律丢**，理由是
「已聊过，小助手又发一句招呼，程序回了一句开场白」。那个根因其实在演练模式
查表（DrillReplier 只拿最后一句话查 few_shot），同一次一起修掉了。

丢掉之后代价才显出来：同城夜聊这类平台**新会话的入口几乎全是代发招呼**，
整条丢掉 = 这个会话永远读空 = 界面上永远只有「没读到消息」。
用户真机截图里那条白气泡明明挂着头像、就在正中间。

现在的做法（NodeQuery.assistantGreetingOf）：把它读成**一句归一后的招呼**
（只留 `来自缘分小助手`，卡片上的平台推销文案一律不带），标 fromAssistant。
下游 ReplyEngine 的 isJustGreeting 认这个标签 —— 没聊过走开场白，
聊过了走「刚看到」，不会去回「消息未读，回复领金币」。

## 这个脚本钉住四件事

1. 归一判据只认**开头**：真人说的「你刚才说的那个缘分小助手是啥」不能被改写成招呼。
2. 读取只有一份判据（readableMessage），且代发招呼必须**在 exclude 之前**判定 ——
   同城的 exclude 曾经就配着「来自缘分小助手」，顺序反了等于没改。
3. profiles.json 里不许再出现与标签**完全相同**的 exclude 词（两处判据打架）。
4. 三处接缝：读空诊断 / 上滑补救 / 提示词，都得知道这种消息的语义，
   否则读到了也会被当成「只有系统提示，上滑找真实消息」，或者被模型回一句
   「你也是小助手吗」。

## 用法

    python tools/verify_assistant_greeting.py

全绿 0，任何一条不符 1。
"""

import io
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JAVA = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")
NODE_QUERY = os.path.join(JAVA, "platform", "NodeQuery.kt")
REPLY_RUNNER = os.path.join(JAVA, "platform", "ReplyRunner.kt")
REPLY_ENGINE = os.path.join(JAVA, "core", "llm", "ReplyEngine.kt")
PROFILES = os.path.join(ROOT, "app", "src", "main", "assets", "profiles.json")


def read(path):
    with io.open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def strip_comments(src):
    """去掉注释，只留代码 —— **字符串和 char 字面量要跳过**。

    这条不是洁癖：接缝检查是纯文本搜索，注释里写着「老写法 xxx 会怎样」，
    判据会被自己的说明文喂饱（verify_studio_sync / verify_refs 都栽过）。
    但也不能像最早的版本那样见 `//` 就切：`'"'` 会把状态搞乱，
    后面 60 多个块注释一个都剥不掉，判据时假红时假绿。
    """
    out = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        if c in ('"', "'"):
            # 三引号串要整段跳过（项目里正则都用 """…"""）
            if src[i:i + 3] == '"""':
                j = src.find('"""', i + 3)
                i = n if j < 0 else j + 3
                out.append('""')
                continue
            quote = c
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == quote:
                    j += 1
                    break
                # char 字面量不会跨行；普通字符串也不该跨行，跨了就是没闭合
                if src[j] == "\n":
                    break
                j += 1
            out.append(src[i:j])
            i = j
            continue
        if src[i:i + 2] == "//":
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if src[i:i + 2] == "/*":
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def match_brace(src, i):
    """src[i] 是 '{'，返回配对的 '}' 下标（跳过字符串）。"""
    depth = 0
    n = len(src)
    while i < n:
        c = src[i]
        if c in ('"', "'"):
            if src[i:i + 3] == '"""':
                j = src.find('"""', i + 3)
                i = n if j < 0 else j + 3
                continue
            quote = c
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == quote:
                    j += 1
                    break
                if src[j] == "\n":
                    break
                j += 1
            i = j
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def func_body(code, name):
    """按函数名取函数体（含花括号内的全部内容），找不到返回 None。"""
    m = re.search(r"\bfun\s+" + re.escape(name) + r"\s*\(", code)
    if not m:
        return None
    brace = code.find("{", m.end())
    if brace < 0:
        return None
    end = match_brace(code, brace)
    if end < 0:
        return None
    return code[brace + 1:end]


def kotlin_string_list(code, name):
    """抽 `val NAME = listOf("a", "b")`。"""
    m = re.search(r"\b" + re.escape(name) + r"\s*=\s*listOf\(", code)
    if not m:
        return None
    depth = 0
    i = m.end() - 1
    start = m.end()
    while i < len(code):
        if code[i] == "(":
            depth += 1
        elif code[i] == ")":
            depth -= 1
            if depth == 0:
                return re.findall(r'"((?:[^"\\]|\\.)*)"', code[start:i])
        i += 1
    return None


class Judge:
    """复刻 NodeQuery.assistantGreetingOf。

    只复刻这一个函数：normalizeMessageText 的语义（去零宽/不换行空格、trim）
    在用例里手工给干净文本，抄整份只会两处一起错。
    """

    def __init__(self, tags):
        self.tags = list(tags)

    def normalize(self, text):
        t = (text or "").replace("\u00a0", " ")
        t = re.sub(r"[\u200B\u200C\uFEFF]+", "", t)
        return t.strip()

    def greeting_of(self, text):
        t = self.normalize(text)
        if not t:
            return None
        for tag in self.tags:
            if t.startswith(tag):
                return tag
        return None


def main():
    fails = []

    def bad(msg):
        fails.append(msg)
        print("  ✗ " + msg)

    node_raw = read(NODE_QUERY)
    node = strip_comments(node_raw)
    runner = strip_comments(read(REPLY_RUNNER))
    engine = strip_comments(read(REPLY_ENGINE))

    # ---- 1. 词表 ----
    print("== 1. 来源标签词表 ==")
    tags = kotlin_string_list(node, "ASSISTANT_ATTRIBUTION_TAGS")
    if not tags:
        bad("NodeQuery 里找不到 ASSISTANT_ATTRIBUTION_TAGS 列表（改名了？）")
        tags = []
    else:
        print("  词表 %d 条：%s" % (len(tags), " / ".join(tags)))
    for need in ("来自缘分小助手", "缘分小助手"):
        if tags and need not in tags:
            bad("词表里没有「%s」—— 同城夜聊的代发招呼正是这一条" % need)

    # ---- 2. 归一判据（只认开头）----
    print("== 2. 归一判据（只认开头）==")
    # 下面的用例是**手写的复刻**，它证明的是「这样写对」，不是「源码这样写」。
    # 必须单独钉住源码用的是 startsWith —— 第一版漏了这条，把 Kotlin 改成
    # contains 之后用例照样全绿（假绿，教训见 memory 里 verify 的通病）。
    greet_body = func_body(node, "assistantGreetingOf")
    if greet_body is None:
        bad("找不到 assistantGreetingOf")
    else:
        if not re.search(r"firstOrNull\s*\{\s*t\.startsWith\(it\)\s*\}", greet_body):
            bad("assistantGreetingOf 不是「只认开头」（startsWith）：真人说「缘分小助手推荐的还行」"
                " 会被改写成一句招呼，正文被吞")
        if re.search(r"t\.contains\(it\)", greet_body):
            bad("assistantGreetingOf 里出现了 contains 判据 —— 只有开头才算代发招呼")
    judge = Judge(tags)
    cases = [
        # (输入, 期望命中, 说明)
        ("来自缘分小助手", True, "纯标签：必须读出来，否则会话永远读空"),
        ("来自缘分小助手\n消息未读，回复领金币", True, "标签 + 平台文案：归一成标签，正文一律不要"),
        ("缘分小助手给你打招呼", True, "变体（不带「来自」）：也该认"),
        ("来自丘比特", True, "其它平台的同一类招呼"),
        ("系统消息：你的账号存在异常", False, "真系统通知，不是招呼"),
        ("消息未读，回复领金币", False, "平台广告，没有标签"),
        ("你刚才说的那个缘分小助手是啥", False, "★真人提这件事：不能被改写成招呼（会吞掉他的正文）"),
        ("", False, "空"),
    ]
    for text, expect, why in cases:
        got = judge.greeting_of(text) is not None
        mark = "✓" if got == expect else "✗"
        print("  %s %s ← %s" % (mark, "命中" if got else "不命中", why))
        if got != expect:
            bad("归一判据与用例不符：%r 期望 %s" % (text, "命中" if expect else "不命中"))

    # ---- 3. 读取只有一份判据 ----
    print("== 3. 读取判据（readableMessage）==")
    readable = func_body(node, "readableMessage")
    if readable is None:
        bad("找不到 readableMessage（读取/诊断/上滑三处共用的那份判据）")
    else:
        if "assistantGreetingOf(" not in readable:
            bad("readableMessage 里没调 assistantGreetingOf —— 代发招呼还是会被丢")
        i_greet = readable.find("assistantGreetingOf(")
        i_exclude = readable.find("profile.exclude")
        if i_exclude < 0:
            bad("readableMessage 里没有 profile.exclude —— 平台广告会变成消息")
        elif i_greet > i_exclude:
            bad("assistantGreetingOf 排在 exclude **之后**：同城 exclude 配着「来自缘分小助手」，"
                "顺序反了等于没改")
        if "isRealMessage(" not in readable:
            bad("readableMessage 里没调 isRealMessage —— 时间戳/积分行会混进来")

    # extractMessages 不许再自己拼一份判据
    extract = func_body(node, "extractMessages")
    if extract is None:
        bad("找不到 extractMessages")
    else:
        if "readableMessage(" not in extract:
            bad("extractMessages 没有走 readableMessage：判据又分成两份了")
        if "stripQuoteWrapper(normalizeMessageText(textOf(n)))" in extract:
            bad("extractMessages 里还留着老的裸解析（判据两份，早晚走偏）")
        if "profile.exclude.any" in extract:
            bad("extractMessages 里还有自己的 exclude 判断 —— 会和 readableMessage 打架")
        if not re.search(r"fromAssistant\s*=\s*assistantGreeting\s*\|\|", extract):
            bad("fromAssistant 没带上 assistantGreeting：读到了也不会被当招呼")
        if not re.search(r"fromOther\s*=\s*if\s*\(\s*assistantGreeting\s*\)\s*true", extract):
            bad("代发招呼没有强制判成对方：全宽卡片会落到「双边留白」被判成我方，反而不会回")

    # 滚到底以后只剩招呼卡 → 必须回退到滚之前那份（否则把整段对话顶掉）
    read_msgs = func_body(node, "readMessages")
    if read_msgs is None:
        bad("找不到 readMessages")
    elif not re.search(r"afterScroll\.all\s*\{\s*it\.fromAssistant\s*\}\s*&&\s*beforeScroll\.any", read_msgs):
        bad("readMessages 滚到底后还是「非空即采用」：底部塞一张招呼卡就会把上面的真实对话顶掉")

    # hasOnlyExcludedMessages / emptyDiagnosis 与读取同源
    for fn in ("hasOnlyExcludedMessages", "emptyDiagnosis"):
        body = func_body(node, fn)
        if body is None:
            bad("找不到 %s" % fn)
        elif "readableMessage(" not in body:
            bad("%s 没走 readableMessage：诊断会说「全被排掉」，实际是能读的" % fn)
    diag = func_body(node, "emptyDiagnosis")
    if diag is not None:
        if "messageScope(" not in diag:
            bad("emptyDiagnosis 没用 messageScope —— 诊断和读取看的不是同一个作用域，"
                "会出现「诊断说命中、读的时候没有」")
        if re.search(r"collect\(\s*root\s*\)", diag):
            bad("emptyDiagnosis 还在整棵树上数：和 readMessages 不同源")

    # ---- 4. 配置里不许有两处判据 ----
    print("== 4. profiles.json 的 exclude ==")
    prof = json.load(io.open(PROFILES, encoding="utf-8"))
    clash = []
    if tags:
        for pkg, p in prof.items():
            if not isinstance(p, dict):
                continue
            for word in p.get("exclude", []) or []:
                if word in tags:
                    clash.append("%s: %s" % (pkg, word))
    if clash:
        for c in clash:
            bad("exclude 里有与标签完全相同的词，会先一步把整条吃掉：%s" % c)
    else:
        print("  ✓ 没有与来源标签相同的 exclude 词")

    # ---- 5. 三处接缝 ----
    print("== 5. 下游接缝 ==")
    if "onlyAssistantGreeting" not in runner:
        bad("ReplyRunner 没有 onlyAssistantGreeting：只看到一张招呼卡就收工，"
            "真实消息在上面一屏也不去找")
    else:
        # 只查名字存在等于没查 —— 第一版就是这么假绿的：把赋值改成 `= false`，
        # 变量名还在、判据照样绿，而上滑已经不发生了。
        # 所以查**完整条件**：给谁赋值、又被谁用来触发。
        if not re.search(
            r"val\s+onlyAssistantGreeting\s*=\s*messages\.isNotEmpty\(\)\s*&&\s*messages\.all\s*\{\s*it\.fromAssistant\s*\}",
            runner,
        ):
            bad("onlyAssistantGreeting 的赋值不是「非空且全是代发招呼」—— 条件被改窄/改没了")
        if not re.search(r"messages\.isEmpty\(\)\s*\|\|\s*onlyAssistantGreeting", runner):
            bad("onlyAssistantGreeting 没进上滑的触发条件（定义了但没用 = 没做）")
        if not re.search(r"again\.count\s*\{\s*it\.fromOther\s*&&\s*!it\.fromAssistant\s*\}\s*>\s*0",
                         node):
            bad("翻页找人的「救回来了」判据不是「有真人说的话」（fromOther && !fromAssistant）："
                "空读数或只有我方气泡时会顶掉原读数")
        if "只看到平台代发招呼" not in runner:
            bad("上滑日志没有「只看到平台代发招呼」这一句 —— 真机上分不清滑没滑对")
    # 2026-12-12：只写一句「别评论这句话本身」压不住 —— 真机上模型回的是
    # 「在呢，缘分小助手是给你派对象的那种吗」（用户截图）。它必须先把对方说了什么
    # 读进上下文，而上下文里原样摆着 `对方：来自缘分小助手`。
    # 所以判据改成查**源头中性化**：这类 turn 在模型可见的每个位置都渲染成
    # ASSISTANT_TURN_TEXT，平台的名字一次都不进上下文。
    if "ASSISTANT_TURN_TEXT" not in engine or "ctxText" not in engine:
        bad("ReplyEngine 没把代发招呼中性化（ASSISTANT_TURN_TEXT / ctxText）："
            "平台的名字会原样进上下文，模型就开始跟「小助手」聊天"
            "（真机原话：「在呢，缘分小助手是给你派对象的那种吗」）")
    if "isJustGreeting" not in engine:
        bad("ReplyEngine 里找不到 isJustGreeting —— 招呼判定没了，代发招呼会被当正文回")

    print()
    if fails:
        print("未通过：%d 条" % len(fails))
        return 1
    print("通过：归一判据 / 单一读取判据 / 配置无冲突 / 三处下游接缝都在。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
