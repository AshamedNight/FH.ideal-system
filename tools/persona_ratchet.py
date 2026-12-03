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

    # ② 没 key：把自己看到的回复粘进来打分（> 对方说的 / < 我回的）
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


def judge(reply, mood="NEUTRAL", ask=0, max_len=DEFAULT_MAX_LEN, forbid=(), peer=""):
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

    has_q = ("？" in t) or ("?" in t)
    if ask == -1 and has_q:
        hit(25, "这条不该提问（对方在喊累/难受/敷衍）")
    elif ask == 1 and not has_q:
        hit(10, "没留钩子（这条最好追问一个细节）")

    words = [w for w in forbid if w and w in t]
    if words:
        hit(min(40, 15 * len(words)), "说了不该说的「" + "」「".join(words[:3]) + "」")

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


def parse_pairs(text):
    """> 对方说的 / < 我回的。从聊天窗口复制出来就能用，不用整理成 JSON。

    也接受直接粘贴的 jsonl（每行 {"peer":..,"reply":..}），省得两套格式。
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
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s[0] in ">＞" and s[1:].strip():
            peer = s[1:].strip()
        elif s[0] in "<＜":
            cases.append(({"peer": peer or "", "mood": "", "ask": 0}, s[1:].strip()))
            peer = None
    return cases


def load_cases():
    return json.loads(CASES_FILE.read_text(encoding="utf-8"))["cases"]


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------


def print_report(res, title="打分"):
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
        out.append("- 偶尔可以用这些口头禅：" + "、".join(tone["catchphrases"]))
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


def chat(base, key, model, system, user, temperature, timeout=60):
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
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise SystemExit(f"HTTP {e.code}：{e.read().decode()[:300]}")
    except urllib.error.URLError as e:
        raise SystemExit(f"连不上 {base}：{e.reason}\n"
                         "如果接口在墙外，先开代理，或先跑 python tools/model-relay.py")
    txt = d["choices"][0]["message"]["content"].strip()
    # 去掉模型偶尔加的前缀（"她：" / 引号）
    txt = re.sub(r"^(她|我|回复|答)[:：]\s*", "", txt).strip().strip("“”\"'")
    return txt


def gen_for(persona_path, cases, args, tag):
    p = json.loads(Path(persona_path).read_text(encoding="utf-8"))
    system = build_system(p)
    temp = float(p.get("tone", {}).get("temperature", 0.75))
    rows, raw = [], []
    for c in cases[: args.limit]:
        user = f"对方刚说：「{c['peer']}」\n现在写一条回复，只写你要发的字，不要任何解释。"
        try:
            reply = chat(args.base_url, args.key, args.model, system, user, temp)
        except SystemExit as e:
            print(f"  [{c['id']}] 失败：{e}")
            continue
        rows.append((c, reply))
        raw.append({"id": c["id"], "peer": c["peer"], "reply": reply})
        print(f"  [{tag}] {c['id']:<12} {reply[:30]}")
    return raw, score_rows(rows, cases)


def cmd_gen(args):
    cases = load_cases()
    raw, res = gen_for(args.persona, cases, args, Path(args.persona).stem)
    Path(args.out).write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in raw), encoding="utf-8")
    print_report(res, Path(args.persona).stem)
    return 0


def cmd_run(args):
    cases = load_cases()
    margin = args.margin
    print(f"考题 {len(cases[:args.limit])} 条 × 2 版\n")

    print("① 老版本")
    _, base = gen_for(args.active, cases, args, "old")
    print("\n② 新版本")
    _, cand = gen_for(args.candidate, cases, args, "new")

    print(f"\n③ 棘轮判定：{base['total']} → {cand['total']}")
    d = cand["total"] - base["total"]
    print(f"   Δ{d:+.1f}（阈值 {margin}）")
    verdict = "KEEP" if d >= margin else ("REJECT" if d <= -margin else "HOLD")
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
