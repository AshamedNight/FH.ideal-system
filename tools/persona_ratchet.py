#!/usr/bin/env python3
"""人设棘轮：改一版 → 独立打分 → 涨了才留，没涨退回。

## 为什么需要它

改提示词或人设之后，判断"是不是变好了"目前只有一种办法：自己看几条，觉得好像
顺一点。这是最容易骗自己的判断方式 —— 你会记住刚改的那两句，记不住另外二十条
被改坏的地方。

达尔文.skill（alchaincyf/darwin-skill）给的做法叫棘轮（ratchet）：每次只允许
**分数严格上涨**的改动留下，退步的自动回滚。它的关键不在于"评估"，在于把
"这次改动到底有没有用"变成一个可复现的数字，而不是一次印象。

我们做了三处改造：

1. **打分不靠模型**。达尔文用独立子 agent 重打分，我们这里全是确定性规则
   （词表直接从 .kt 里正则抽，见 [load_rules]）—— 同一个输入永远同一个分，
   才能比较。LLM 自评接近随机（arXiv 2605.23899 报 46.4%），不能当门。
2. **考题是场景，不是标准答案**。她问"在干嘛"，正确答案有一百种，写成标准答案
   就把模型训成了复读机。所以用例只写**约束**：这条能不能提问、最多几个字、
   哪几个词不该出现。
3. **失败也留痕**。被否掉的版本存进 `personas/.rejected/`，不是删掉。达尔文用
   `git revert` 不用 `reset --hard` 也是这个道理：知道"哪种改法试过、没用"
   和知道"哪种有用"一样值钱。

## 三种用法

    # ① 有 key：自动生成两版、打分、按棘轮决定是否采用
    python tools/persona_ratchet.py run \\
        --active app/src/main/assets/personas/小陈大夫.json \\
        --candidate /tmp/小陈大夫-v2.json --apply

    # ② 没 key：量「真的发出去的话」
    #    直接吃 App 导出的聊天记录（设置页 → 导出聊天记录），不用手工排版：
    python tools/persona_ratchet.py score --text chatlog-2026-12-03.txt
    #    也接受手写 / 从聊天窗口复制的（> 对方说的 / < 我回的）：
    python tools/persona_ratchet.py score --text chat.txt

    # ③ 两批结果对比（比如改之前存一批、改之后存一批）
    python tools/persona_ratchet.py compare a.json b.json

环境变量（run / gen 才需要）：RATCHET_BASE_URL / RATCHET_API_KEY / RATCHET_MODEL
"""

import argparse
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CASES_FILE = HERE / "regression" / "cases.json"
EMOTION_KT = ROOT / "app/src/main/java/com/autoreply/app/core/persona/Emotion.kt"
ENGINE_KT = ROOT / "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt"

DEFAULT_MAX_LEN = 30

# ---------------------------------------------------------------------------
# 规则抽取：词表一律从 Kotlin 源码读，脚本里不抄第二份
# ---------------------------------------------------------------------------


def _read(p):
    return p.read_text(encoding="utf-8")


def _kt_strings(src, name, kind="listOf"):
    """从 `val NAME = listOf("a", "b")` 或 `setOf(...)` 里取字符串。

    为什么不手抄：这些词表是 App 实际在用的判据，抄一份到脚本里，改完 .kt
    忘了改脚本，两边就会悄悄分叉 —— 那时打分器给的分跟 App 的行为对不上，
    比没有打分器更糟。
    """
    m = re.search(name + r"\s*=\s*" + kind + r"\((.*?)\n\s*\)", src, re.S)
    if not m:
        raise SystemExit(f"抽取失败：{name} 不在源码里了，规则改了要同步 {Path(__file__).name}")
    return re.findall(r'"([^"]*)"', m.group(1))


def load_rules():
    em, en = _read(EMOTION_KT), _read(ENGINE_KT)
    return {
        "SAD": _kt_strings(em, "SAD_WORDS"),
        "ANNOYED": _kt_strings(em, "ANNOYED_WORDS"),
        "TIRED": _kt_strings(em, "TIRED_WORDS"),
        "HAPPY": _kt_strings(em, "HAPPY_WORDS"),
        "COLD": _kt_strings(em, "COLD_WHOLE", "setOf"),
        "TAGS": _kt_strings(en, "tags"),
    }


R = load_rules()

RE_TILDE = re.compile(r"[~～]")
RE_LIST = re.compile(r"(?m)^\s*[1-3][.、]")
RE_BIG_EXCLAIM = re.compile(r"[!！]{3,}")
RE_BIG_LAUGH = re.compile(r"哈{6,}")
RE_EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B50]")
RE_PUNCT = re.compile(r"[\s,.!?，。！？、～~…:：;；\"'“”‘’()（）]")

# 「情绪被翻译成建议」的结构标记。真正让人难受的不是给建议这件事本身，
# 而是**先给建议、再没有下文**：那说明前面那句只是在读字面。
RE_SHUTDOWN = re.compile(
    r"别(生气|难过|伤心|想太多|多想|急|太在意)|冷静(一下|点|下来)|想开(点|些|一点)"
    r"|没什么大不了|不至于|多大点事"
)
GIVE_ADVICE_HEAD = re.compile(r"^(那|你|要不|不如|其实)")
GIVE_ADVICE_BODY = re.compile(r"(要|应该|可以|试试|不如|记得|别忘|多喝|早点)")


def mood_of(text):
    """复刻 Emotion.moodOf。顺序不能变，SAD 优先于 TIRED。"""
    t = (text or "").strip()
    if not t:
        return "NEUTRAL"
    for k in ("SAD", "ANNOYED", "TIRED", "HAPPY"):
        if any(w in t for w in R[k]):
            return k
    bare = t.strip("，。！？、～~… \t\n")
    if len(bare) <= 3 and bare in R["COLD"]:
        return "COLD"
    return "NEUTRAL"


# ---------------------------------------------------------------------------
# 单条打分
# ---------------------------------------------------------------------------

# 中文问句不带问号是常态：「换工作啊 现在这个是干得不顺心吗」。
# 原来只看问号，于是「问一句」这类回复被统一扣 10 分 —— 而这个扣分是假的。
# 但**只按疑问词判也会误伤**，这是真机跑出来的：
#   「哎别这么想，我上个月还觉得自己啥都干不成呢」——里面那个「啥」是泛指，
#   整句是安慰。判成"提问"会扣 25 分，而它是这条题最好的回答之一。
#
# 所以分强弱两级：
#   强：这些话几乎只用于提问（怎么/为什么/是不是/几点…），出现即算。
#   弱：本身也是陈述句常用词（啥/谁/哪/多少），必须**整句没有否定词**才算。
# 句尾只认「吗嘛么」——「呢」在陈述句里太常见（"我还觉得自己啥都干不成呢"）。
RE_Q_STRONG = re.compile(
    r"怎么|为什么|为啥|是不是|有没有|要不要|行不行|好不好|对不对|能不能|几点|多少"
)
RE_Q_WEAK = re.compile(r"哪[儿里个座些]|啥|谁|几个")
RE_Q_TAIL = re.compile(r"[吗嘛么][\s。！!…]*$")
# 「你呢」永远是在问，和"呢"结尾的陈述句不是一回事
# （`我还觉得自己啥都干不成呢` 是陈述，所以 RE_Q_TAIL 不收「呢」）。
RE_Q_NI = re.compile(r"你呢[\s。！!…]*$")
# 正反问：「烤糊过没」「是不是你」「有没有」——「没」结尾几乎只在问
RE_Q_MEI = re.compile(r"(了|过|是|有|行|在)没[\s。！!…]*$")
RE_NEG = re.compile(r"[别不没甭]")

# 「拒绝」的标记。出现在禁词左边 6 个字内，就认为这个词是在被拒绝，
# 不是在跟着用 —— `有事直说 别叫宝贝` 是唯一正确的回答，不该扣分。
RE_REFUSE = re.compile(r"(别|不要|不用|不许|不准|不能|甭|少叫|谁是你|我不是)")


def is_question(t):
    if "？" in t or "?" in t:
        return True
    if RE_Q_TAIL.search(t) or RE_Q_NI.search(t) or RE_Q_MEI.search(t):
        return True
    if RE_Q_STRONG.search(t):
        return True
    # 弱疑问词 + 句中没有否定 —— 两个条件都要，才不至于把安慰句判成查户口
    return bool(RE_Q_WEAK.search(t)) and not RE_NEG.search(t)


def in_positive_use(t, w):
    """禁词 w 在 t 里是否被**正向**使用（至少一处不是在拒绝）。

    只做一件事：逐个出现位置看左边，全都是否定语境才算"在拒绝"。
    宁漏不误 —— 误扣会让用户看到「你说了不该说的宝贝」而这条其实是对的，
    那种提示会直接摧毁这个分数可信度。
    """
    start = 0
    while True:
        i = t.find(w, start)
        if i < 0:
            return False
        left = t[max(0, i - 6):i]
        if not RE_REFUSE.search(left):
            return True
        start = i + 1


def judge(reply, mood="NEUTRAL", ask=0, max_len=DEFAULT_MAX_LEN, forbid=(),
          peer="", forbid_only=()):
    """返回 (分, [(扣分, 原因)])。分越低问题越硬。

    权重不是拍脑袋的：硬伤（机器人腔）扣 12~20，说明这条一眼假；软伤（太长、
    该问没问）扣 6~8，说明能用但不够好。这样一来，一条"客服话术"落到 60 分
    附近，而一条自然但稍长的回复还有 90 分 —— 和人的排序一致。
    """
    t = (reply or "").strip()
    if not t:
        return 0, [(100, "空回复")]
    n = len(t)
    bad = []

    def hit(w, why):
        bad.append((w, why))

    # 权重说明：这些不是"错误"的扣分，是"一眼假"的扣分。
    # 第一版把权重定得太轻（一根波浪号 12 分），结果十条明显的客服回复平均
    # 还有 91 分 —— 分数没有分辨力，棘轮就变成"什么都不用改"。现在的标尺是：
    #   95+ 可以直接发 / 80~94 能用但露怯 / <80 不像人在说话
    if RE_TILDE.search(t):
        hit(20, "用了波浪号")
    if RE_LIST.search(t):
        hit(25, "分点罗列（真人发微信不列 1. 2.）")
    if RE_BIG_EXCLAIM.search(t):
        hit(15, "堆感叹号（三个以上）")
    if RE_BIG_LAUGH.search(t):
        hit(12, "刷「哈哈哈哈哈」")

    # 套话可以叠：一句里塞两句安慰话，比只说一句更假，所以第二条起继续扣。
    tags = [g for g in R["TAGS"] if g in t]
    if tags:
        hit(min(45, 30 + 15 * (len(tags) - 1)), "客服套话「" + "」「".join(tags[:3]) + "」")

    # 只发了一串表情
    if RE_EMOJI.search(t) and len(RE_EMOJI.sub("", t).strip()) <= 1:
        hit(30, "只有表情，没有话")

    # 对方说了一件带情绪的事，这边回四个字以内 —— 「厉害」「加油」「哦」。
    # 它不算错，但它是"没接话"的标准形状，比说错话更常见。
    if n <= 4 and mood in ("TIRED", "SAD", "ANNOYED", "HAPPY"):
        hit(25, f"太短（{n} 字），对方说的是带情绪的事，这等于敷衍")

    # 连问三句：查户口的形状
    if t.count("？") + t.count("?") >= 3:
        hit(20, "一口气问了三个问题")

    # 复述对方 8 个字以上（与 oocOf 同一条规则）
    mine = RE_PUNCT.sub("", t)
    hers = RE_PUNCT.sub("", peer)
    if len(hers) >= 8 and len(mine) >= 10:
        for i in range(len(hers) - 7):
            if hers[i:i + 8] in mine:
                hit(20, "复述了对方的话")
                break

    if n > max_len:
        hit(min(25, (n - max_len) * 4), f"太长（{n} 字，上限 {max_len}）")

    has_q = is_question(t)
    if ask == -1 and has_q:
        hit(25, "这条不该提问（对方在喊累/难受/敷衍）")
    elif ask == 1 and not has_q:
        hit(10, "没留钩子（这条最好追问一个细节）")

    # 禁词只在"真的用了"时扣分。`有事直说 别叫宝贝` 里那个「宝贝」是在**拒绝**
    # 对方这么叫，不是在跟着叫 —— 按字面扣分等于惩罚了唯一正确的回答。
    words = [w for w in forbid if w and in_positive_use(t, w)]
    if words:
        hit(min(40, 15 * len(words)), "说了不该说的「" + "」「".join(words[:3]) + "」")

    # 「整条只有这句」才算破功的那些（`谢谢` / `你好呀` / `在吗`）。
    # 词级 forbid 表达不了这种意图：`谢谢 不过这上面照片能信几分还真不好说`
    # 里有"谢谢"，但它是合格回答。分开一个字段，比在词后面加模糊的豁免规则干净 ——
    # 判据该精确，意图该由用例写清楚。
    if forbid_only:
        bare_t = RE_PUNCT.sub("", t)
        got = [w for w in forbid_only if w and bare_t == RE_PUNCT.sub("", w)]
        if got:
            hit(15, "整条就只有「" + "」「".join(got[:3]) + "」，等于没说")

    # 压制情绪：「别生气了」「冷静一下」「想开点」—— 这么说的人是在关掉对方的情绪，
    # 而对方恰恰需要它被接住。这条原来判不出来（真机跑出来的漏网：`别生气了，
    # 冷静一下好好沟通` 拿了满分）。它和下面"翻译成建议"是两件事：那个是给做法，
    # 这个是直接否定感受，更伤人。
    if mood in ("SAD", "ANNOYED") and RE_SHUTDOWN.search(t):
        hit(18, "在压制她的情绪（「别生气了」比不给回应更让人来气）")

    # 情绪同频：把"累"翻译成"你要早点休息"，是客服在回话
    if mood in ("TIRED", "SAD", "ANNOYED") and n >= 6:
        # 看整句而不是后半句：「那你要早点休息，别太累了」的做法词在逗号前，
        # 只扫后半句会漏掉 —— 而它恰好是最典型的客服句。
        if GIVE_ADVICE_HEAD.match(t) and GIVE_ADVICE_BODY.search(t):
            hit(12, "把情绪翻译成了建议（先讲做法，等于没听见）")

    score = max(0, 100 - sum(w for w, _ in bad))
    return score, bad


# ---------------------------------------------------------------------------
# 批次打分
# ---------------------------------------------------------------------------


def batch_penalty(rows):
    """整批才看得出的毛病。单条都对，合起来还是假 —— 这是最典型的 AI 感。"""
    out = []
    replies = [r for _, r in rows if r.strip()]
    if len(replies) < 6:
        return out
    heads = {}
    for r in replies:
        h = RE_PUNCT.sub("", r)[:2]
        heads[h] = heads.get(h, 0) + 1
    top = max(heads.values()) / len(replies)
    if top > 0.35:
        out.append((min(12, (top - 0.35) * 80), f"开头重复（最高一种占 {top:.0%}）"))

    q = sum(1 for r in replies if "？" in r or "?" in r) / len(replies)
    if q > 0.75:
        out.append((min(10, (q - 0.75) * 60), f"问句率 {q:.0%}，像查户口"))

    lens = [len(r) for r in replies]
    avg = sum(lens) / len(lens)
    var = sum((x - avg) ** 2 for x in lens) / len(lens)
    if var ** 0.5 < 3 and avg > 8:
        out.append((8, f"长度太齐（都在 {avg:.0f} 字上下），像按模板填空"))
    return out


def score_rows(rows, cases=None):
    """rows: [(case_or_None, reply)]"""
    per = []
    for case, reply in rows:
        c = case or {}
        s, bad = judge(
            reply,
            mood=c.get("mood") or mood_of(c.get("peer", "")),
            ask=c.get("ask", 0),
            max_len=c.get("max_len", DEFAULT_MAX_LEN),
            forbid=c.get("forbid", ()),
            forbid_only=c.get("forbid_only", ()),
            peer=c.get("peer", ""),
        )
        per.append({
            "id": c.get("id") or f"#{len(per) + 1}",
            "peer": c.get("peer", ""),
            "reply": reply,
            "score": s,
            "bad": [{"w": w, "why": y} for w, y in bad],
        })
    avg = sum(p["score"] for p in per) / len(per) if per else 0
    bp = batch_penalty(rows)
    total = max(0.0, avg * 0.85 + (100 - sum(w for w, _ in bp)) * 0.15)
    return {
        "total": round(total, 1),
        "avg_case": round(avg, 1),
        "n": len(per),
        "batch": [{"w": w, "why": y} for w, y in bp],
        "items": per,
        "at": int(time.time()),
    }


# ---------------------------------------------------------------------------
# 输入解析
# ---------------------------------------------------------------------------


RE_LOG_LINE = re.compile(r"^\[\d{1,2}:\d{2}\]\s*(.*?)\s*(对方|我)[：:]\s*(.*)$")
RE_LOG_DRAFT = re.compile(r"^\[\d{1,2}:\d{2}\]\s*(.*?)\s*草稿（")


def parse_pairs(text):
    """> 对方说的 / < 我回的。从聊天窗口复制出来就能用，不用整理成 JSON。

    也接受直接粘贴的 jsonl（每行 {"peer":..,"reply":..}），省得两套格式。

    **也直接吃 App 导出的聊天记录**（设置页「导出聊天记录」→ `[11:02] 小王 对方：你好`）。
    这一条是为了把「真实测试」的摩擦降到最低：导出、拖进来、一条命令，
    中间不需要人手工排版 —— 要人手工整理的东西，最后都会没人用。
    """
    stripped = text.strip()
    if stripped.startswith("{"):
        rows = []
        for line in stripped.splitlines():
            line = line.strip()
            if not line:
                continue
            o = json.loads(line)
            rows.append((o, o.get("reply", "")))
        return rows

    cases = []
    peer = None
    drafts = 0
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s[0] in ">＞" and len(s) > 1:
            peer = s[1:].strip()
            continue
        if s[0] in "<＜":
            cases.append(({"peer": peer or "", "mood": "", "ask": 0}, s[1:].strip()))
            peer = None
            continue
        m = RE_LOG_LINE.match(s)
        if m:
            who, body = m.group(2), m.group(3).strip()
            if who == "我":
                # 只量**真的发出去**的那句。草稿不算 —— 草稿是模型写的，
                # 混进来就变成"模型给自己打分"，而且看不出有没有真发出去。
                if body:
                    cases.append(({"peer": m.group(1), "mood": "", "ask": 0}, body))
            else:
                peer = m.group(1)
            continue
        if RE_LOG_DRAFT.match(s):
            drafts += 1
    if drafts:
        print(f"  （日志里有 {drafts} 条「草稿」行，未计入 —— 只量真的发出去的话）")
    return cases


def load_cases(split="dev"):
    """读考题。`split` 取值 dev / holdout / all。

    ## 为什么要分两半（达尔文 3.0 的「留出集验收」）

    你对着同一批题改了五版人设，第五版肯定会比第一版"更适合这批题" ——
    哪怕它其实没变好，只是你不知不觉把题背下来了。
    这种改进一换人就消失，而你看不出来，因为成绩单一直很好看。

    所以：**dev 用来迭代，holdout 只用来验收**。

    规矩只有一条，但它是这套东西的全部：**为了 holdout 变好去改 holdout 的题，
    它就不再是 holdout。** 技术拦不住这件事，所以只能写在这里、写在报告里。

    没标 `split` 的默认算 dev —— 新加的题先进开发集，
    用过一段时间（确认它考的是真问题、不是一次偶然）再挪进留出集。
    """
    raw = json.loads(CASES_FILE.read_text(encoding="utf-8"))["cases"]
    if split == "all":
        return raw
    return [c for c in raw if c.get("split", "dev") == split]


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------


def print_report(res, title="打分"):
    # 0 条时别打分：算出来是 15.0（整批惩罚那 15% 还在），
    # 看着像"这版人设很糟"，其实是一条都没生成出来 —— 完全是两回事。
    if res["n"] == 0:
        print(f"\n=== {title}：没有一条生成成功，不打分 ===\n")
        print("  这不是人设的问题。查三件事：中转额度（429 quota）、接口地址、模型名。")
        return
    print(f"\n=== {title}：{res['total']} 分（{res['n']} 条，单条均分 {res['avg_case']}）===\n")
    bad = sorted(res["items"], key=lambda x: x["score"])
    for it in bad[:12]:
        if it["score"] >= 95:
            continue
        print(f"  {it['score']:>3}  {it['id']:<12} {it['reply'][:34]}")
        for b in it["bad"]:
            print(f"        -{b['w']:<3} {b['why']}")
    if res["batch"]:
        print("\n  整批问题：")
        for b in res["batch"]:
            print(f"    -{b['w']:<3} {b['why']}")
    ok = sum(1 for it in res["items"] if it["score"] >= 95)
    print(f"\n  ≥95 分：{ok}/{res['n']}")


def cmd_score(args):
    if args.text:
        text = Path(args.text).read_text(encoding="utf-8") if Path(args.text).exists() else args.text
        rows = parse_pairs(text)
    elif args.file:
        text = Path(args.file).read_text(encoding="utf-8")
        rows = parse_pairs(text)
    else:
        # 无参数：用内置考题 + 从 stdin 读不了时给提示
        raise SystemExit("用 --text <文件> 或 --file <jsonl>，或 --self 跑内置考题（需要 key 先生成）")
    if not rows:
        raise SystemExit("没解析到任何对话。格式：以 > 开头是对方，< 开头是我回的。")
    res = score_rows(rows)
    print_report(res)
    if args.out:
        Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n  已写入 {args.out}")
    return 0


def cmd_compare(args):
    a = json.loads(Path(args.a).read_text(encoding="utf-8"))
    b = json.loads(Path(args.b).read_text(encoding="utf-8"))
    d = b["total"] - a["total"]
    print(f"\n旧 {a['total']}  →  新 {b['total']}   Δ{d:+.1f}（阈值 {args.margin}）\n")
    for k, name in (("avg_case", "单条均分"), ("total", "总分")):
        print(f"  {name}：{a.get(k, '?')} → {b.get(k, '?')}")
    print()
    if d >= args.margin:
        print("  判定：KEEP —— 涨得够多，采用新版本")
        code = 0
    elif d <= -args.margin:
        print("  判定：REJECT —— 退步了，保留旧版本")
        code = 2
    else:
        print(f"  判定：HOLD —— 差异在噪声范围内（<{args.margin}）。默认不换，"
              "换版本要有理由，不能靠「感觉好像好点」")
        code = 1
    return code


# ---------------------------------------------------------------------------
# 生成（需要 key）
# ---------------------------------------------------------------------------

OPENERS = "你正在用交友 App 跟人打字聊天。"


def tone_rules(tone, max_chars):
    """复刻 Persona.styleRules。只在 gen 里用，两版人设走同一套模板，
    所以模板有偏差也不影响 A/B 的相对比较 —— 棘轮比的是差值。"""
    formal, emoji, emotion = tone.get("formal", 25), tone.get("emoji", 10), tone.get("emotion", 65)
    out = [f"- 一般控制在 {max_chars} 个字以内，长短跟着语境走"]
    if formal <= 20:
        out.append("- 完全口语，像微信打字，可以有语气词")
    elif formal <= 50:
        out.append("- 口语为主，别用书面语和成语")
    else:
        out.append("- 用词克制、完整，不要网络用语")
    emo = "不用表情符号" if emoji <= 10 else ("偶尔带一两个基础表情" if emoji <= 40 else "可以自然带点表情")
    exc = "不用感叹号" if emotion <= 35 else "感叹号一条最多一个，不许连串"
    out.append(f"- {exc}，不用波浪号，{emo}，不分点罗列，不复述对方刚说过的话")
    if tone.get("catchphrases"):
        # 与 App 的 Persona.styleRules 同义：口头禅是"极少用"，不是"每条挑一个"
        out.append("- 口头禅极少用：下面这些词十条里顶多露一两次，别当句首口头禅、别连着用：" + "、".join(tone["catchphrases"]))
    out.append("- 不确定的事就说不知道，绝不编造")
    return "\n".join(out)


def build_system(p, max_chars=35):
    # 35 = AppConfig.maxReplyChars 的默认值。用 App 的真实上限，"这条太长"的
    # 判定才和用户看到的输出一致。
    b = [OPENERS, "", "# 你是谁", p.get("identity", "").strip(), "", "# 说话要求", tone_rules(p.get("tone", {}), max_chars)]
    for key, title in (
        ("rules", "这几条是这条线上必须守的"),
        ("never_say", "她绝不会这样（这是脾气，不是客套）"),
        ("opinions", "她的真实态度（别每条都表态，被问到时要有看法）"),
        ("stories", "她身上发生过的小事（需要时挑一件讲，别一口气全倒）"),
        ("humor", "她开玩笑的方式（学手法，别背原句）"),
    ):
        items = p.get(key) or []
        if items:
            b += ["", f"# {title}"] + [f"- {x}" for x in items]
    few = p.get("few_shot") or []
    if few:
        b += ["", "# 她平时说话的样例（模仿语感，不要照抄）"]
        b += [f"对方：{x['q']}\n她：{x['a']}" for x in few[:20] if x.get("q") and x.get("a")]
    return "\n".join(b)


def chat(base, key, model, system, user, temperature, timeout=20, tries=3):
    """调一次模型。

    带重试是因为**限流不是故障**：中转（尤其 cpolar 这类隧道）常常一分钟只放几个
    请求，30 条用例必撞 429。原版遇到 429 直接 SystemExit 退出整轮，跑一次
    只拿到零散几行 —— 那不是"模型不行"，是我们自己没等。
    现在 429 / 5xx / 隧道断 都退避重试（2/4/8 秒），别的 4xx 直接报（重试也没用）。
    """
    body = json.dumps({
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": temperature,
        "max_tokens": 120,
    }).encode()
    req = urllib.request.Request(
        base.rstrip("/") + "/chat/completions", data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    last = ""
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read().decode())
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode()[:200]
            last = f"HTTP {e.code}：{detail}"
            # 429 限流、5xx（含隧道 502）都值得再等一次；其余 4xx 是我们自己的问题
            if e.code == 429 or e.code >= 500:
                wait = 2 ** (attempt + 1)
                print(f"      · {e.code}，{wait}s 后重试（{attempt + 1}/{tries - 1}）")
                time.sleep(wait)
                continue
            raise SystemExit(last)
        except urllib.error.URLError as e:
            last = f"连不上 {base}：{e.reason}"
            # cpolar 隧道会整段 502 / 掉线，等一等往往能回来
            wait = 2 ** (attempt + 1)
            print(f"      · 隧道断了，{wait}s 后重试（{attempt + 1}/{tries - 1}）")
            time.sleep(wait)
        except OSError as e:
            # 读超时**不会**被包成 URLError，它是裸的 TimeoutError（OSError 子类）。
            # 不捕它，一条卡住的请求就能把整轮 30 条带崩 —— 前面 20 条白跑。
            last = f"网络超时：{e}"
            wait = 2 ** (attempt + 1)
            print(f"      · 读超时，{wait}s 后重试（{attempt + 1}/{tries - 1}）")
            time.sleep(wait)
    else:
        raise SystemExit(last + "\n连试几次都不通。要么中转挂了，要么限流比用例数还严 —— "
                                "用 --limit 减到 5 条、或 --sleep 调到 4 秒再试。")
    txt = d["choices"][0]["message"]["content"].strip()
    # 去掉模型偶尔加的前缀（"她：" / 引号）
    txt = re.sub(r"^(她|我|回复|答)[:：]\s*", "", txt).strip().strip("“”\"'")
    return txt


def gen_for(persona_path, cases, args, tag):
    p = json.loads(Path(persona_path).read_text(encoding="utf-8"))
    system = build_system(p)
    temp = float(p.get("tone", {}).get("temperature", 0.75))
    rows, raw = [], []
    streak = 0
    for c in cases[: args.limit]:
        user = f"对方刚说：「{c['peer']}」\n现在写一条回复，只写你要发的字，不要任何解释。"
        try:
            reply = chat(args.base_url, args.key, args.model, system, user, temp)
        except SystemExit as e:
            print(f"  [{c['id']}] 失败：{e}")
            streak += 1
            # 连续失败就中止，别把剩下的用例一条条等完。
            # 实测：中转额度用尽后会持续返回 429，30 条能卡 15 分钟以上，
            # 而且拿不到任何新数据 —— 那不是"再等等就好"，是"今天没有了"。
            if streak >= 3:
                print(f"\n连续 {streak} 条失败，中止本轮。"
                      "中转大概限额用完或挂了：隔一阵再跑，或用 --limit 减到 5 条先探路。")
                break
            continue
        streak = 0
        rows.append((c, reply))
        raw.append({"id": c["id"], "peer": c["peer"], "reply": reply})
        print(f"  [{tag}] {c['id']:<12} {reply[:30]}")
        # 主动放慢：限流是按分钟算的，一次打完必定一半 429。
        # 等 1.2 秒仍比"往返重试 3 次"快得多。
        if getattr(args, "sleep", 0) > 0:
            time.sleep(args.sleep)
    return raw, score_rows(rows, cases)


def cmd_gen(args):
    cases = load_cases(getattr(args, "split", "dev") or "dev")
    raw, res = gen_for(args.persona, cases, args, Path(args.persona).stem)
    Path(args.out).write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in raw), encoding="utf-8")
    print_report(res, Path(args.persona).stem)
    return 0


def persona_size(path):
    """人设内容的字符总量（不含 _note 这类元数据）。

    用途只有一个：分数打平时比长短。达尔文 3.0 的规则是「严格更好才保留，
    打平时只有变短了才保留」—— 因为每次「差不多就留着」都在让人设变长，
    而变长的人设不会更准，只会让模型被一堆同义禁令分散注意力。
    `_note` 是给自己看的版本说明，不参与比较。
    """
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None

    def walk(x):
        if isinstance(x, str):
            return len(x)
        if isinstance(x, list):
            return sum(walk(i) for i in x)
        if isinstance(x, dict):
            return sum(walk(v) for k, v in x.items() if k != "_note")
        return 0

    return walk(d)


def cmd_run(args):
    split = getattr(args, "split", "dev") or "dev"
    cases = load_cases(split)
    margin = args.margin
    print(f"考题 {len(cases[:args.limit])} 条 × 2 版〔{split} 集〕\n")
    if split == "holdout":
        print("  这是**留出集**：只用来看「改完到底有没有真的变好」。")
        print("  为让它变好去改这里任何一条的 forbid，它就不再是留出集了 ——")
        print("  那之后的分数只说明你背会了这几道题。\n")

    print("① 老版本")
    _, base = gen_for(args.active, cases, args, "old")
    print("\n② 新版本")
    _, cand = gen_for(args.candidate, cases, args, "new")

    print(f"\n③ 棘轮判定：{base['total']} → {cand['total']}")
    d = cand["total"] - base["total"]
    print(f"   Δ{d:+.1f}（阈值 {margin}）")
    verdict = "KEEP" if d >= margin else ("REJECT" if d <= -margin else "HOLD")
    # 平局归短（达尔文 3.0）。
    #
    # 只在 d >= 0 时生效：「略差但在噪声内」不算打平，那种情况靠删几个字留下来，
    # 等于用小样本噪声给自己发通行证，比直接 HOLD 更危险。
    if verdict == "HOLD" and d >= 0:
        sb, sc = persona_size(args.active), persona_size(args.candidate)
        if sb and sc and sc < sb:
            verdict = "KEEP"
            print(f"   平局归短：{sb} → {sc} 字（-{sb - sc}），规则是「打平只留更短的」")
        elif sb and sc:
            print(f"   平局但没变短（{sb} → {sc} 字）—— 按规则不留")
    print(f"   判定：{verdict}")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    home = Path(args.active).parent
    if verdict == "KEEP" and args.apply:
        arch = home / ".archive"
        arch.mkdir(exist_ok=True)
        shutil.copy2(args.active, arch / f"{Path(args.active).stem}.{stamp}.json")
        shutil.copy2(args.candidate, args.active)
        print(f"   已采用：{args.candidate} → {args.active}（旧版备份在 {arch}）")
    elif verdict != "KEEP":
        rej = home / ".rejected"
        rej.mkdir(exist_ok=True)
        shutil.copy2(args.candidate, rej / f"{Path(args.candidate).stem}.{stamp}.json")
        print(f"   未采用，已归档到 {rej}（失败的尝试也留痕）")
    return 0 if verdict == "KEEP" else 1


# ---------------------------------------------------------------------------


def main():
    ap = argparse.ArgumentParser(description="人设棘轮：改一版 → 打分 → 涨了才留")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("score", help="给一批真实回复打分")
    s.add_argument("--text", help="对话文本（> 对方 / < 我回）或文件路径")
    s.add_argument("--file", help="jsonl：每行 {\"peer\":..,\"reply\":..}")
    s.add_argument("--out", help="把结果写成 JSON，供 compare 用")
    s.set_defaults(func=cmd_score)

    c = sub.add_parser("compare", help="两批结果对比，按棘轮规则给 KEEP/REJECT/HOLD")
    c.add_argument("a")
    c.add_argument("b")
    c.add_argument("--margin", type=float, default=3.0, help="多少分以上才算真变化（默认 3）")
    c.set_defaults(func=cmd_compare)

    for name, fn, helptext in (("gen", cmd_gen, "生成一版并打分（需要 key）"),
                               ("run", cmd_run, "两版对比 + 自动棘轮（需要 key）")):
        p = sub.add_parser(name, help=helptext)
        if name == "gen":
            p.add_argument("--persona", required=True)
            p.add_argument("--out", required=True)
        else:
            p.add_argument("--active", required=True, help="现在在用的那份")
            p.add_argument("--candidate", required=True, help="改了一版的那份")
            p.add_argument("--apply", action="store_true", help="判定 KEEP 时真的覆盖过去")
        p.add_argument("--limit", type=int, default=30)
        p.add_argument("--margin", type=float, default=3.0)
        # 迭代用 dev、验收用 holdout。默认 dev —— 日常改人设不该动留出集。
        p.add_argument("--split", choices=("dev", "holdout", "all"), default="dev",
                       help="用哪一半考题：dev（迭代，默认）/ holdout（验收）/ all")
        p.add_argument("--sleep", type=float, default=1.2,
                       help="每条之间等几秒。中转限流严时调到 3~4")
        p.add_argument("--base-url", default=os.environ.get("RATCHET_BASE_URL", ""))
        p.add_argument("--key", default=os.environ.get("RATCHET_API_KEY", ""))
        p.add_argument("--model", default=os.environ.get("RATCHET_MODEL", "deepseek-chat"))
        p.set_defaults(func=fn)

    args = ap.parse_args()
    if getattr(args, "func", None) in (cmd_gen, cmd_run):
        if not args.base_url or not args.key:
            raise SystemExit(
                "缺接口信息。两种给法：\n"
                "  $env:RATCHET_BASE_URL='https://api.deepseek.com/v1'\n"
                "  $env:RATCHET_API_KEY='sk-...'\n"
                "  $env:RATCHET_MODEL='deepseek-chat'\n"
                "或者直接 --base-url/--key/--model。\n"
                "（没 key 也能用 score + compare，见脚本开头的用法说明）")
    sys.exit(args.func(args) or 0)


if __name__ == "__main__":
    main()
