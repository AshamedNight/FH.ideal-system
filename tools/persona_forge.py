#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
女娲第 6 件：素材 → 人设（persona_forge）。

## 它做什么

把你手上一堆素材（自述、备忘录、聊天日志）搬成一份 persona.json 草稿，
并**告诉你哪几句被扔了、为什么**。

## 它刻意不做什么

三条都来自这个项目踩过的坑：

1. **不改写**。原文怎么写的就怎么进，不润色、不总结、不"让语句更通顺"。
   改写过一次，那份人设就不是你了 —— 而且改出来的句子没有任何语料支撑。
2. **不编**。素材里没有的字段一律留空。空的 `few_shot` 就是空的，
   不会拿"通用好句子"填满 —— 那正是让回复变假的最快办法。
3. **不自动挑口头禅**。它只报"这几个词在你的语料里出现得最多"，写不写由你决定。
   我们踩过：声明了 10 条口头禅，其中 4 条在 57 条示范里一次都没出现，
   模型于是去追一个它没见过的口癖，追出来就是"好好好""这样玩是吧"。

## 判据只有一份

分类直接 import [lint_persona_increment]，和网页工坊、App 里的声音体检
用的是同一套五分类。抄一份的话，三处的口径必然漂 —— 而"漂了"的表现是
同一句话在工坊里是红的、在命令行里是绿的。

## 用法

    # 自述/备忘录（一行一句）
    python tools/persona_forge.py --name 小陈 --text 素材.txt --out draft.json

    # 聊天日志（App 导出的那种，自动抽「我：」的句子进 few_shot）
    python tools/persona_forge.py --name 小陈 --chat chatlog.txt --out draft.json

    # 看一眼它会怎么分，不写文件
    python tools/persona_forge.py --name 试 --text 素材.txt --dry-run
"""
import argparse
import io
import json
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lint_persona_increment as lint  # noqa: E402  判据只有一份

# 聊天日志里我方 / 对方行。兼容 ChatLogStore 写出来的格式：
#   [11:02] 小王 对方：你好呀
#   [11:02] 小王 我：你好呀
# 也兼容无时间戳/无昵称的简化格式（对方：… / 我：…），支持昵称含空格或长昵称。
RE_CHAT_LINE = re.compile(
    r"^(?:\[?\d{1,2}:\d{2}(?::\d{2})?\]?\s*)?(?:(?P<who>.+?)\s+)?(?P<role>我|对方|她|他)[：:]\s*(?P<text>.+)$"
)

# 只做**提示**，不写进 JSON —— 所以不怕和 App 里那份语气词表漂。
CATCH_CANDIDATES = [
    "唉", "呀", "哈", "呢", "吧", "嘛", "哦", "喔", "呗",
    "真的假的", "不是吧", "好家伙", "行吧", "对呀", "可以的",
    "话说", "嗯嗯", "是吗", "咋", "啥", "得嘞",
]

MAX_IDENTITY = 12
MAX_STORIES = 8
MAX_RULES = 12
MAX_FEWSHOT = 24


def read_text(path):
    with io.open(path, encoding="utf-8") as f:
        return f.read()


def sentences(text):
    """按换行/句号/分号切，保留原句（不 strip 掉内容里的标点，只去首尾空白）。"""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        # 一行的前后可能带 markdown 记号，去掉但不改内容
        line = re.sub(r"^[-*·•]\s*", "", line)
        for p in re.split(r"[。；]", line):
            p = p.strip()
            if len(p) >= 6:
                out.append(p)
    return out


def parse_chat(text):
    """从聊天日志里抽 (对方上一句, 我方这一句)。

    - 按对方昵称隔离上下文，避免 A 说的话串给回 B 的那句；
    - 连续多条「对方：」合并为一句问话（斜杠/空格拼），免得只留最后半句；
    - 草稿行不算（那是模型写的）；
    - 没有对应对方问句的我方消息（如我方连续第二句、主动起头）不编造 q="你好"，直接跳过。
    """
    pairs = []
    prev_other_by_peer = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("==="):
            continue
        if "草稿" in line:
            continue
        m = RE_CHAT_LINE.match(line)
        if not m:
            continue
        who = (m.group("who") or "__default__").strip()
        role = m.group("role")
        body = m.group("text").strip()
        if not body:
            continue
        if role == "我":
            q = prev_other_by_peer.pop(who, "").strip()
            if q and 3 <= len(body) <= 60:
                pairs.append((q, body))
        else:
            prev = prev_other_by_peer.get(who, "")
            prev_other_by_peer[who] = (prev + " " + body).strip() if prev else body
    return pairs


def place(line):
    """一句话该去哪。返回 (字段, 说明)；字段为 None 表示不用。

    **好恶先判**：classify 里「不」字是守则标记，于是「受不了别人吃饭吧唧嘴」
    会被判成行为守则 —— 而它其实是一条立场，进 rules 会变成"命令自己"，
    写进 never_say 又不对（那不是说话方式）。这正是 opinions 存在的理由。
    """
    if re.search(r"(不喜欢|受不了|讨厌|烦死|最怕)", line):
        return "opinions", "明确好恶"

    kind, ev = lint.classify(line)
    if kind == "行为守则":
        return "rules", kind
    if kind == "具体设定":
        if "我" in line:
            return "identity", kind
        return "stories", kind
    if kind == "混合句":
        return None, "混合句（形容词 + 禁令挤一句，建议自己拆成两条）"
    if kind == "空泛形容":
        return None, "空泛形容（换成具体的事，或删掉）"
    return None, ""


def forge(name, desc, text, chat_text):
    lines = sentences(text) if text else []
    pools = {"identity": [], "stories": [], "rules": [], "opinions": []}
    dropped = []

    for s in lines:
        field, why = place(s)
        if field:
            pools[field].append(s)
        elif why:
            dropped.append((s, why))

    # 类目内去重（同一句话写了两遍很常见）
    for k in pools:
        seen, uniq = set(), []
        for s in pools[k]:
            key = re.sub(r"\s+", "", s)
            if key in seen:
                continue
            seen.add(key)
            uniq.append(s)
        pools[k] = uniq

    # 超额的挪走而不是丢：identity 太长会挤爆提示词预算
    overflow = []
    for k, cap in (("identity", MAX_IDENTITY), ("stories", MAX_STORIES), ("rules", MAX_RULES)):
        if len(pools[k]) > cap:
            overflow += [(s, k) for s in pools[k][cap:]]
            pools[k] = pools[k][:cap]

    pairs = parse_chat(chat_text) if chat_text else []
    # 同一个答句只留一条（按出现次数排序，多的说明是她的常用说法）
    counter = Counter(a for _, a in pairs)
    few = []
    for a, _n in counter.most_common():
        q = next((qq for qq, aa in pairs if aa == a and qq), "")
        if not q:
            continue
        few.append({"q": q, "a": a})
        if len(few) >= MAX_FEWSHOT:
            break

    identity = desc.strip()
    if pools["identity"]:
        identity = (identity + "。" if identity and not identity.endswith("。") else identity) \
            + "。".join(pools["identity"]) + "。"

    persona = {
        "name": name,
        "identity": identity,
        "tone": {
            "formal": 25,
            "length": 22,
            "emoji": 15,
            "catchphrases": [],   # 刻意留空，见文件头第 3 条
            "temperature": 0.8,
            "frequency_penalty": 0.25,
            "emotion": 65,
        },
        "knowledge": [],
        "boundaries": [],
        "taboo_words": [],
        "few_shot": few,
        "rules": pools["rules"],
        "never_say": [],
        "opinions": pools["opinions"],
        "stories": pools["stories"],
        "humor": [],
        "dialogues": [],
        "_note": "persona_forge 生成：只搬运不写入的原文。空字段是真的没有素材，"
                 "别拿通用句子填 —— 填了就是编。",
    }
    return persona, dropped, overflow, pairs


def report(persona, dropped, overflow, pairs, path_note):
    out = []
    out.append("=" * 62)
    out.append("人设草稿：%s" % persona["name"])
    out.append("=" * 62)

    out.append("\n【进了哪些】")
    for k, label in (("identity", "身份锚点"), ("stories", "生活碎片"),
                     ("rules", "行为守则"), ("opinions", "明确好恶")):
        # identity 是一整段，按句号数条数（末句没句号时 split 会多出一个空串，过滤掉）
        n = len([x for x in persona["identity"].split("。") if x.strip()]) \
            if k == "identity" else len(persona[k])
        out.append("  %-6s %2d 条" % (label, n))
    out.append("  %-6s %2d 条（从聊天日志里抽的「我」）" % ("问答样例", len(persona["few_shot"])))

    if dropped:
        out.append("\n【没写进去的】—— 这些不是不重要，是**改写**它才需要判断")
        for s, why in dropped:
            out.append("  · %s" % s[:40])
            out.append("      %s" % why)

    if overflow:
        out.append("\n【超额的】—— 一个字段塞太多会挤掉别的，先挑最像你的那几条")
        for s, k in overflow:
            out.append("  · [%s] %s" % (k, s[:40]))

    if pairs:
        cnt = Counter(a for _, a in pairs)
        out.append("\n【口头禅候选】—— 只报频次，**没有写进 JSON**")
        out.append("  为什么不自作主张：声明了却没示范的口癖，模型会去追一个它没见过的说法，")
        out.append("  追出来就是「好好好」「这样玩是吧」这种。要写就先把对应的示范补上。")
        for w in CATCH_CANDIDATES:
            n = sum(c for a, c in cnt.items() if w in a)
            if n:
                out.append("    %-6s 出现在 %2d 条答句里（共 %d 条）" % (w, n, len(cnt)))

    if not persona["few_shot"]:
        out.append("\n【提醒】没有 few_shot。单靠身份和守则，模型学不到「这句话她会怎么说」。")
        out.append("  用 --chat 传一份 App 导出的聊天日志，比手写十条示范管用。")

    out.append("\n【下一步】")
    out.append("  1. 打开 tools/persona_studio.html，把这份 json 导进去看一眼得分和覆盖率")
    out.append("  2. 空泛/混合那几句按提示改完再导一次 —— 那几句是「像不像人」的主要漏点")
    out.append("  3. 存成正式文件后，在 App 人设页「从文件导入 JSON」")
    if path_note:
        out.append("\n已写入：%s" % path_note)
    return "\n".join(out)


def selfcheck():
    """不改文件、不联网，只验分类落位对不对。"""
    cases = [
        ("我在济南的中心医院做护士，上了 6 年夜班", "identity"),
        ("家里养了只橘猫叫馒头，特别能吃", "stories"),
        ("受不了别人吃饭吧唧嘴", "opinions"),
        ("对方一上来就要微信，就用玩笑把话岔开", "rules"),
        ("性格开朗活泼，很健谈", None),          # 空泛 → 不写
        ("松弛自然、接地气，但绝不发嗲", None),   # 混合 → 不写
    ]
    bad = 0
    for s, want in cases:
        got, _ = place(s)
        flag = "ok " if got == want else "FAIL"
        if got != want:
            bad += 1
        print("  %s %-6s %s" % (flag, str(got), s))

    # 真实格式来自 ChatLogStore.record：`[11:02] 小王 对方：你好呀` / `... 我：你好呀`
    # 同时验证：① 多会话交错不串话；② 昵称含空格可匹配；③ 我方连发第二句不编造 q="你好"
    chat = "\n".join([
        "[11:01] 小王 对方：你好呀",
        "[11:02] 小李 同学 对方：今天好累啊",
        "[11:03] 小王 我：在吗，今天上班累不累呀",
        "[11:04] 小王 我：刚忙完这阵儿",
        "[11:05] 小李 同学 我：这么惨，先别硬撑了",
        "[11:06] 小张 草稿（已填入）：这句是模型写的，不能算",
    ])
    pairs = parse_chat(chat)
    if len(pairs) != 2:
        print("  FAIL 聊天解析应得 2 对，实得 %d（%r）" % (len(pairs), pairs))
        bad += 1
    elif pairs[0] != ("你好呀", "在吗，今天上班累不累呀") or pairs[1] != ("今天好累啊", "这么惨，先别硬撑了"):
        print("  FAIL 多会话隔离或配对不对（拿到 %r）" % (pairs,))
        bad += 1
    else:
        print("  ok   聊天解析 %d 对（多会话隔离、带空格昵称、草稿与连发处理均正确）" % len(pairs))

    if bad:
        print("\n  persona_forge 自检 %d 处不对" % bad)
        raise SystemExit(1)
    print("\n  persona_forge 自检通过")


def main():
    ap = argparse.ArgumentParser(description="素材 → persona.json 草稿（只搬运，不改写）")
    ap.add_argument("--name", help="人设名")
    ap.add_argument("--desc", default="", help="一句话概述（进 identity 开头）")
    ap.add_argument("--text", help="自述/备忘录文件，一行一句")
    ap.add_argument("--chat", help="聊天日志文件（App 导出的 txt），抽「我：」当样例")
    ap.add_argument("--out", help="输出 json 路径")
    ap.add_argument("--dry-run", action="store_true", help="只打印报告，不写文件")
    ap.add_argument("--selfcheck", action="store_true", help="跑内置用例")
    args = ap.parse_args()

    if args.selfcheck:
        selfcheck()
        return
    if not args.name:
        ap.error("要 --name")
    if not args.text and not args.chat:
        ap.error("至少给一个 --text 或 --chat")

    text = read_text(args.text) if args.text else ""
    chat = read_text(args.chat) if args.chat else ""
    persona, dropped, overflow, pairs = forge(args.name, args.desc, text, chat)

    written = None
    if not args.dry_run:
        out = args.out or ("%s.json" % args.name)
        with io.open(out, "w", encoding="utf-8") as f:
            f.write(json.dumps(persona, ensure_ascii=False, indent=2) + "\n")
        written = os.path.abspath(out)

    print(report(persona, dropped, overflow, pairs, written))


if __name__ == "__main__":
    main()
