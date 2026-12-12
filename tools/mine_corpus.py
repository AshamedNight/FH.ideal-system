#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从真实聊天记录里挖人设语料，每天跑一次。

## 为什么是「挖」而不是「攒」

这个 App 每天晚上都在产生最有价值的语料：**对方说了一句什么，这个人设回了什么，
对方有没有接住**。这些数据已经落在手机的 ChatLogStore 里了，但从没回流到人设 ——
人设里的 few_shot 还是手写的 30 多条，而真机上跑过的对话一条都没进去。

直接后果就是「模仿程度一般」：模型模仿的是我们**想象**这个人怎么说话，
不是他**真的**怎么说话。

所以这个脚本做的唯一一件事：把日志里「对方 X → 我 Y」的配对捞出来，
按质量打分，够格的写回人设的 few_shot。

## 输入从哪来

    手机：设置 → 「导出为 txt（选择保存位置）」→ 存到「下载」
    电脑：把文件拷到 dumps/logs/ 下（或任意目录，用 --source 指定）

也支持 --from-dumps：扫 dumps/*.txt 里各平台的**对方**消息。
那条路只用于统计「对方开场白都说什么」，**不产生 few_shot** ——
因为 dump 里的「我」是测试时手打的（"是真人吗？"），不是人设说的话。
把它当语料喂进去，模型会学成测试员的口吻。

## 每天的命令

    python tools/mine_corpus.py                 # 只看报告，不动人设
    python tools/mine_corpus.py --apply         # 够格的写回人设（幂等）
    python tools/mine_corpus.py --apply --min-score 80

## 幂等怎么保证

按「对方问的话」去重，不按「我回的话」：同一个问题在不同场合会有不同答法，
那是好事（同一个问题只有一个标准答案，才是模板感）。所以同一个 q 只留分最高的一条。
跑一百次和跑一次结果一样。
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PERSONAS = ROOT / "app/src/main/assets/personas"
OUT_DIR = ROOT / "corpus"

# ---------------------------------------------------------------- 解析

# ChatLogStore.append 写的两种行：
#   [13:45] 装潢设计 对方：你好
#   [13:46] 装潢设计 我：在的，你也做装修？
# 昵称里理论上可能有空格，所以用非贪婪 + 锚定标记。
RE_LINE = re.compile(r"^\[(\d{2}:\d{2})\]\s+(.+?)\s+(对方|我)：(.*)$")
# 人设分段线，见 ChatLogStore.markPersona：
#   # ---- 人设：小张 #1234-abcd（此后的回复来自这一版）----
RE_PERSONA = re.compile(r"^#\s*-+\s*人设：(.+?)\s*#\S+")
# 草稿行。**刻意不采信**：草稿是生成但未必发出去的，
# 拿它当语料等于把"没经过对方检验的话"当成了好话。
RE_DRAFT = re.compile(r"^\[(\d{2}:\d{2})\]\s+(.+?)\s+草稿（")


def parse_log(text: str):
    """→ [{persona, peer, turns:[(from_other, text)]}]，按 (人设, 对象) 分段。"""
    blocks = []
    cur = None
    persona = ""

    def flush():
        nonlocal cur
        if cur and cur["turns"]:
            blocks.append(cur)
        cur = None

    for raw in text.splitlines():
        line = raw.rstrip()
        if not line:
            continue
        m = RE_PERSONA.match(line)
        if m:
            flush()
            persona = m.group(1).strip()
            continue
        if RE_DRAFT.match(line):
            continue
        m = RE_LINE.match(line)
        if not m:
            continue
        peer = m.group(2).strip()
        if cur is None or cur["persona"] != persona or cur["peer"] != peer:
            flush()
            cur = {"persona": persona, "peer": peer, "turns": []}
        cur["turns"].append((m.group(3) == "对方", m.group(4).strip()))
    flush()
    return blocks


# ---------------------------------------------------------------- 质量判据

# 我方这句话本身没有信息量，做样例只会教模型敷衍。
# **不是**说这些话不能说 —— 真实聊天里「嗯嗯」很常见。但它们当 few_shot
# 会让模型学成"一句话接一句嗯"，所以从语料里排除，不进训练样例。
EMPTY_REPLY = {
    "嗯", "嗯嗯", "哦", "哦哦", "啊", "好吧", "行", "行吧", "可以", "好的",
    "哈哈", "哈哈哈", "呵呵", "在", "在的", "你好", "你好啊", "在吗", "在不在",
    "是啊", "对啊", "是的", "对", "是", "没有", "有", "好", "嗯呢", "嗨",
}

# 平台风控提示、礼物提示混进日志时不能当语料。
JUNK = [
    "刷单", "做任务", "抢单", "点赞", "兼职", "加微信", "下载其他软件",
    "丘比特", "缘分天使", "爱聊猫", "金币", "认证", "实名", "视频通话",
    "上拉加载", "下拉可以刷新", "下一个未读", "消息发出", "亲密度",
    "解锁联系方式", "秒回", "已读", "未读", "系统消息",
]

# 对方这几句是"没有内容"的开场白，不能当 q —— 拿它配对出来的 a 没有场景价值。
# 注意：这里排的是**对方的问句**，不是我方回答（回答由 EMPTY_REPLY 管）。
EMPTY_ASK = {
    "你好", "你好啊", "嗨", "hi", "hello", "在吗", "在不在", "在么", "在",
    "在干嘛", "干嘛呢", "忙吗", "有空吗", "？", "?", "。。。", "哈喽",
}


def has_junk(s: str) -> bool:
    return any(j in s for j in JUNK)


def cjk_ratio(s: str) -> float:
    if not s:
        return 0.0
    n = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fa5")
    return n / len(s)


LIMIT_MAX = 40


def score_pair(q: str, a: str, followed: bool, catchphrases) -> tuple[int, str]:
    """→ (分数, 理由)。低于 60 不进候选，低于 75 不写回人设。

    权重设计的依据只有一条：**这句回复有没有在真实对话里起作用**。
    起作用最强的信号不是"写得好"，是"对方接着说了下一句"。

    [LIMIT_MAX] 不是拍的：现有两个人设的 few_shot 一共 66 条，
    答案长度中位数 14 字、最长 37 字、**没有一条超过 40 字**。
    收进一条 56 字的回复，等于在 66 条短句里插了一条长段 ——
    模型会把它当"这个人也会这么说"的证据，然后开始长篇。
    """
    q, a = q.strip(), a.strip()
    if not a or not q:
        return 0, "空"
    if a in EMPTY_REPLY or q in EMPTY_ASK:
        return 0, "无信息量"
    if has_junk(a) or has_junk(q):
        return 0, "平台提示词"
    if cjk_ratio(a) < 0.5:
        return 0, "非中文"
    n = len(a)
    if n < 4:
        return 0, f"太短({n}字)"
    if n > LIMIT_MAX:
        return 0, f"太长({n}字，现有语料最长 37)"

    s = 40
    why = []
    if 8 <= n <= 40:
        s += 20
        why.append("长度正常")
    else:
        s += 10
    # 最强信号：对方在我方这句话之后还有下文 —— 说明被接住了，不是句号式终结。
    if followed:
        s += 15
        why.append("对方接了")
    # 带问题的回复能推进对话，但整句都是问号是查户口。
    if "？" in a or "?" in a:
        if len(a) > 12:
            s += 5
            why.append("有追问")
        else:
            s -= 10
            why.append("纯追问")
    # 具体信息（数字、地名、时间）比空泛的表态更像真人。
    if re.search(r"\d", a):
        s += 5
        why.append("有细节")
    # 命中这个人自己的口头禅 —— 说明这句确实是他的语气，而不是通用回复。
    hit = [c for c in catchphrases if c and c in a]
    if hit:
        s += 10
        why.append("带口头禅")
    # 整句都在附和，没有新信息。
    if re.fullmatch(r"[嗯哦啊哈是对好行可以吧呀的呢嘛，。！？…\s]+", a):
        return 0, "纯附和"
    return min(s, 100), "+".join(why) or "基础"


def norm(s: str) -> str:
    """去重用的归一：去掉标点和空白，只比字。"""
    return re.sub(r"[\s，。！？、…~～,.!?\"'“”‘’（）()]+", "", s)


# ---------------------------------------------------------------- 人设 IO

def load_persona(path: Path):
    obj = json.loads(path.read_text(encoding="utf-8"))
    arts = [x.get("a", "") for x in (obj.get("few_shot") or []) if isinstance(x, dict)]
    arts += [t.get("text", "") for d in (obj.get("dialogues") or [])
             for t in (d.get("turns") or []) if (t.get("role") or "") == "self"]
    tone = obj.get("tone") or {}
    return obj, arts, [c for c in (tone.get("catchphrases") or []) if c]


def existing_questions(obj):
    return {norm(x.get("q", "")) for x in (obj.get("few_shot") or []) if isinstance(x, dict)}


def append_few_shot(path: Path, items):
    """文本级插入，**不** json.dump 重排整个文件。

    为什么不 dump：这个 JSON 是手写维护的（注释性的字段顺序、空行都有意义），
    重排一次会产生几百行假 diff，之后谁也不敢看 git log。
    """
    raw = path.read_text(encoding="utf-8")
    head = '"few_shot": ['
    i = raw.find(head)
    if i < 0:
        raise RuntimeError(f"{path.name} 里没有 few_shot 字段")
    j = i + len(head)
    # 找到数组第一个元素的位置，把新条目插在它前面（保持现有顺序不动）
    add = "".join(
        '    {\n      "q": %s,\n      "a": %s\n    },\n'
        % (json.dumps(x["q"], ensure_ascii=False), json.dumps(x["a"], ensure_ascii=False))
        for x in items
    )
    rest = raw[j:].lstrip("\n")
    # newline="\n" 不能省：Windows 上默认会把 \n 翻成 \r\n，
    # 结果是整个文件的行尾被改掉 —— 内容看着对，git diff 却是全文件重写，
    # 而且 Kotlin/Gradle 那边对行尾敏感（tools/check_encoding.py 会报）。
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(raw[:j] + "\n" + add + rest)


# ---------------------------------------------------------------- 主流程

def scan(sources):
    blocks = []
    for p in sources:
        try:
            blocks += parse_log(Path(p).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    return blocks


def mine(blocks, persona_objs, default_persona=None):
    """→ 候选列表。persona_objs: {人设名: (obj, arts, catchphrases)}

    [default_persona] 是日志里没画人设线时的兜底归属。
    为什么要它：`ChatLogStore.markPersona` 只在 personaJson 非空时写标记，
    内置人设不写 —— 于是新手第一次导出的日志前半段全是没有归属的。
    没有归属就没法写回（写回哪个文件？），只能猜，而猜错等于污染另一个人设。
    所以这里不猜：要么用参数指定，要么留空让人看见。
    """
    cands = []
    for b in blocks:
        turns = b["turns"]
        name = b["persona"] or default_persona
        obj = persona_objs.get(name)
        if obj is not None:
            arts, catch = obj[1], obj[2]
            owner = name if name in persona_objs else None
        else:
            # 没归属时用所有人设的并集：只为了让打分里的「带口头禅」还能起作用，
            # 不用于写回（owner 保持 None）。
            catch = set()
            arts = []
            for o in persona_objs.values():
                catch |= set(o[2])
                arts += o[1]
            owner = None

        for i, (from_other, text) in enumerate(turns):
            if from_other:
                continue
            # 往上找最近的一条对方消息，往下找有没有后续
            q = None
            for k in range(i - 1, max(i - 4, -1), -1):
                if turns[k][0]:
                    q = turns[k][1]
                    break
            if not q:
                continue
            followed = any(t[0] for t in turns[i + 1:i + 3])
            sc, why = score_pair(q, text, followed, catch)
            if sc < 60:
                continue
            # 和已有语料高度重复的不要 —— 重复的样例占比过高，模型会往这句上坍缩
            if any(norm(text) == norm(x) for x in arts if x):
                why += "+已存在"
                sc = min(sc, 59)  # 已有就不写回，但报告里看得到
            cands.append({
                "persona": owner,
                "peer": b["peer"],
                "q": q,
                "a": text,
                "score": sc,
                "why": why,
            })
    # 同一个 q 只留分最高的一条：一问一答不该有标准答案，
    # 但同一句问话配 8 种回答会让 prompt 变肥而收益递减。
    best = {}
    for c in cands:
        k = norm(c["q"])
        if k not in best or c["score"] > best[k]["score"]:
            best[k] = c
    return sorted(best.values(), key=lambda x: -x["score"])


def from_dumps():
    """扫 dumps/*.txt 里对方的开场白，只做分布统计。

    **不产 few_shot**：dump 里的「我」是测试时手打的（"是真人吗？"），
    不是人设说的话。把它当语料喂进去，模型会学成测试员的口吻。
    """
    RE_TV = re.compile(r'TextView\s+(#[A-Za-z0-9_]+)?\s*(desc="([^"]*)")?\s*"([^"]*)"')
    picked = {}
    for p in sorted(glob.glob(str(ROOT / "dumps" / "*.txt"))):
        try:
            txt = Path(p).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in RE_TV.findall(txt):
            t = m[3].strip()
            if not (2 <= len(t) <= 20) or has_junk(t) or cjk_ratio(t) < 0.5:
                continue
            if t in EMPTY_ASK or re.fullmatch(r"[上下]拉.*|.*km|.*°C|.*金币", t):
                picked[t] = picked.get(t, 0) + 1
    return sorted(picked.items(), key=lambda x: -x[1])


SELFCHECK_CASES = [
    # (说明, 对方的话, 我回的话, 对方有没有接, 期望最小分, 期望被过滤)
    ("正常一问一答且对方接了", "你是本地人吗", "算是吧，我在淄博待了六七年了，你呢", True, 75, False),
    ("答得不错但对方没接", "你是本地人吗", "算是吧，我在淄博待了六七年了，你呢", False, 60, False),
    ("对方只是打招呼", "在吗", "在", True, 0, True),
    ("我方纯附和", "我今天好累", "嗯嗯好的呀", True, 0, True),
    ("平台风控提示", "刷单做任务日结三百", "这个我不做，谢谢", True, 0, True),
    ("我方太短", "你在干嘛", "忙", True, 0, True),
    ("我方太长", "你平时喜欢做什么",
     "我平时下班回家就是做饭然后看会电视周末有时候会跟朋友出去爬山或者逛街偶尔也去周边玩一趟这样比较放松", True, 0, True),
]


def selfcheck():
    """脚本自己坏了要能喊出来。它每天被跑，却没人看它的源码。"""
    bad = 0
    for desc, q, a, followed, min_score, expect_filter in SELFCHECK_CASES:
        sc, why = score_pair(q, a, followed, [])
        filtered = sc == 0
        good = (filtered == expect_filter) and (sc >= min_score)
        print(("  ✓ " if good else "  ✗ ") + f"{desc} → {sc} 分（{why}）")
        if not good:
            bad += 1
    # 解析器：人设线前后的归属必须分开
    log = (
        "[10:00] 甲 对方：你好\n"
        "[10:00] 甲 我：你好呀，你是做什么的\n"
        "# ---- 人设：乙 #1-2（此后的回复来自这一版）----\n"
        "[11:00] 丙 对方：你多大\n"
        "[11:01] 丙 我：三十出头了，你呢\n"
    )
    blocks = parse_log(log)
    got = [(b["persona"], b["peer"], len(b["turns"])) for b in blocks]
    want = [("", "甲", 2), ("乙", "丙", 2)]
    good = got == want
    print(("  ✓ " if good else "  ✗ ") + f"解析与人设分段 → {got}")
    if not good:
        bad += 1
    # 归一化去重：同一个问句带不同标点要算同一个
    good = norm("你是本地人吗？") == norm("你是本地人吗")
    print(("  ✓ " if good else "  ✗ ") + "问句归一化（标点不影响去重）")
    if not good:
        bad += 1
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser(description="从真实聊天记录里挖人设语料")
    ap.add_argument("--source", action="append", default=[], help="日志 txt，可多次指定")
    ap.add_argument("--apply", action="store_true", help="够格的写回人设（幂等）")
    ap.add_argument("--min-score", type=int, default=75, help="写回阈值，默认 75")
    ap.add_argument("--max-add", type=int, default=20, help="单次每人最多加几条，默认 20")
    ap.add_argument("--from-dumps", action="store_true", help="顺带统计 dump 里对方的开场白")
    ap.add_argument("--persona", default="", help="日志没画人设线时的默认归属（人设名）")
    ap.add_argument("--selfcheck", action="store_true", help="跑内置用例，验脚本本身没坏")
    args = ap.parse_args()

    if args.selfcheck:
        print("== mine_corpus 自检 ==")
        code = selfcheck()
        print("\n通过" if code == 0 else "\n未通过")
        return code

    sources = args.source
    if not sources:
        for pat in ("dumps/logs/*.txt", "logs/*.txt", "*.txt"):
            sources += sorted(glob.glob(str(ROOT / pat)))
    sources = [s for s in sources if Path(s).is_file()]
    if not sources:
        print("没有找到日志文件。先从手机导出聊天记录，放到 dumps/logs/ 下。")
        print("  手机：设置 → 导出为 txt（选择保存位置）")
        return 1

    persona_objs, persona_path = {}, {}
    for p in sorted(PERSONAS.glob("*.json")):
        try:
            obj, arts, catch = load_persona(p)
        except Exception as e:
            print(f"  ✗ {p.name} 读不了：{e}")
            continue
        name = obj.get("name") or p.stem
        persona_objs[name] = (obj, arts, catch)
        persona_path[name] = p
        persona_objs[p.stem] = persona_objs[name]
        persona_path[p.stem] = p

    blocks = scan(sources)
    print(f"扫了 {len(sources)} 份日志，{len(blocks)} 段会话，"
          f"{sum(len(b['turns']) for b in blocks)} 条消息")
    if not blocks:
        print("日志里没有解析出对话行。格式应为：[13:45] 昵称 对方：内容")
        return 1

    if args.persona and args.persona not in persona_objs:
        # 人设全名是「小张-淄博」这种带后缀的，用户记不住全名很正常 ——
        # 唯一前缀命中就认，命中多个才报错（宁可不猜，也不能写到错的人设上）。
        stems = sorted({p.stem for p in PERSONAS.glob("*.json")})
        hit = [s for s in stems if args.persona in s]
        if len(hit) == 1:
            args.persona = hit[0]
        else:
            print(f"✗ 没有人设叫「{args.persona}」。现有：" + "、".join(stems))
            return 1

    cands = mine(blocks, persona_objs, args.persona or None)
    good = [c for c in cands if c["score"] >= args.min_score]

    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / "mined.jsonl").write_text(
        "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cands), encoding="utf-8")

    print(f"\n候选 {len(cands)} 条，其中 ≥{args.min_score} 分 {len(good)} 条")
    for c in cands[:15]:
        tag = c["persona"] or "未归属"
        print(f"  {c['score']:3d} [{tag}] 问：{c['q'][:18]}")
        print(f"        答：{c['a'][:34]}   ({c['why']})")
    if len(cands) > 15:
        print(f"  …… 其余见 corpus/mined.jsonl")

    if args.from_dumps:
        top = from_dumps()
        if top:
            print("\n对方真实开场白分布（dump 统计，只作参考，不进 few_shot）：")
            for t, n in top[:12]:
                print(f"  {n:3d}× {t}")

    if not args.apply:
        print("\n（只看了报告。要写回人设加 --apply）")
        return 0

    # ---- 写回 ----
    added_total = 0
    by_persona = {}
    for c in good:
        by_persona.setdefault(c["persona"], []).append(c)
    if None in by_persona and len(persona_objs) > 2:
        print("\n✗ 有候选没归属到人设（日志里没有人设标记）。"
              "用 --persona 指定，或先在人设切换后重新导出。")
        by_persona.pop(None)

    for name, items in by_persona.items():
        path = persona_path.get(name)
        if path is None:
            print(f"  ✗ 找不到人设文件：{name}")
            continue
        obj, _arts, _catch = persona_objs[name]
        seen = existing_questions(obj)
        picked = []
        for c in items:
            k = norm(c["q"])
            if k in seen:
                continue
            seen.add(k)
            picked.append(c)
            if len(picked) >= args.max_add:
                break
        if not picked:
            print(f"  = {name}：没有新东西可加")
            continue
        append_few_shot(path, picked)
        added_total += len(picked)
        print(f"  ✓ {name}：加了 {len(picked)} 条")

    if added_total == 0:
        print("\n没有任何改动。")
    else:
        print(f"\n共加 {added_total} 条。跑 python tools/check_persona_richness.py 复核。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
