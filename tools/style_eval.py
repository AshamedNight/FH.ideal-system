#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真实语料评测集：把「对方上文 → 本人真实回复」切成固定题集，用来量模仿度。

为什么需要它：
  - 风格指纹只量「样板像不像本人」和「单条草稿像不像本人」，回答不了
    「改了人设/换了模型/加了候选重排，到底有没有变好」——没有固定题集，改完只能
    看几条输出凭感觉。
  - 这里从真实语料里切出 (前文, 本人这轮回的一串消息)，固定存本地，同一批题
    改前改后各跑一次，比句长、语气词、问句率、AI 腔、指纹分；题集不跟人设改动漂。

切法：
  - 按会话段（`[日期]` 或 App 导出 log 的对象+时间间隔）走；
  - 每当出现「对方说完 → 我连续回 N 条」就收一道题：
      context = 之前的对话（最多 CONTEXT_TURNS 条，纯贴纸/打码行不进）
      reply   = 我这轮连发的消息列表（纯贴纸行不进，至少 1 条文字）
  - 如果 reply 里有一句原样出现在人设样板（few_shot / dialogues）里，标
    overlap=True：这类题模型在提示词里见过答案，统计时单独一组看，别混在一起
    冒充「没见过的题」。

用法（题集在 corpus/eval/*.jsonl，和真实语料一样被 .gitignore 忽略）：
    python tools/style_eval.py build                 # 切题集（确定性，可重跑）
    python tools/style_eval.py baseline              # 真实回复自己的指纹分（参照系）
    python tools/style_eval.py template --out drafts.jsonl   # 导出待填草稿模板
    python tools/style_eval.py score --drafts drafts.jsonl   # 给草稿打分对比
    python tools/style_eval.py score --drafts out.jsonl --json report.json --limit 10

草稿文件格式：JSONL，一行一题 {"id": "小陈同学#s02#t05", "draft": "你好呀\\n你呢"}
（draft 里的 \\n 表示这轮想连发多条）；或 .txt 一行一题（按题集顺序对齐）。
只做确定性统计与打分，不调模型、不联网；只给「像不像本人」打分，不代表「回得好不好」。
"""

import argparse
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import style_fingerprint as sf  # noqa: E402
import voice_profile as vp  # noqa: E402

# 题集放子目录 sets/：草稿/模板/报告都写在 corpus/eval/ 根下，别让 load_items 把草稿当题集
EVAL_DIR = os.path.join(ROOT, "corpus", "eval")
# 题集目录：默认 corpus/eval/sets；补充题集（网络自造）用环境变量指到 sets_extra 等，
# 免得把自造题混进真实语料题集的 93 题口径里，也让 verify 的 93 题断言不受影响。
SETS_DIR = os.environ.get("EVAL_SETS_DIR") or os.path.join(EVAL_DIR, "sets")  # 默认 sets/
CONTEXT_TURNS = 12
MIN_OVERLAP_LEN = 4
# 参考线（只是给人看的「大概算接近」，不是硬标准；论文式精确阈值等有大批真机草稿再调）
PASS_SCORE_RATIO = 0.85
PASS_LEN_TOL = 0.5

REAL = "对方"
MINE = "我"


def read(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def eval_path(persona):
    return os.path.join(SETS_DIR, persona + ".jsonl")


def persona_samples(persona):
    """人设样板里我方输出（few_shot 的 a + dialogues 的 self）；没有该人设返回 []。"""
    p = sf._persona_path(persona)
    if not p:
        return []
    try:
        data = json.loads(read(p))
    except Exception:
        return []
    return vp.samples_of(data)


def pairs_from_sessions(sessions):
    """sessions → 题目草稿列表（还没算 overlap / id 由 build_items 加）。

    session = {"label": str, "turns": [{"role": "我"|"对方", "raw": ...}, ...]}
    """
    out = []
    for si, sess in enumerate(sessions):
        turns = sess.get("turns") or []
        i = 0
        while i < len(turns):
            if turns[i].get("role") != MINE:
                i += 1
                continue
            # 连续的我方消息 = 这一轮连发的一串
            j = i
            while j < len(turns) and turns[j].get("role") == MINE:
                j += 1
            if i > 0 and turns[i - 1].get("role") == REAL:
                ctx = []
                for t in turns[:i]:
                    txt = sf.clean_raw(t.get("raw", ""))[0]
                    if txt:
                        ctx.append({"role": t.get("role"), "text": txt})
                reply = []
                for t in turns[i:j]:
                    txt = sf.clean_raw(t.get("raw", ""))[0]
                    if txt:
                        reply.append(txt)
                # 对方最后一条若是纯贴纸/被打码（洗完变空），上下文就会停在我方上一句；
                # 这种「不是在回对方一句文字」的题不收，保证 context 一定以对方文字结尾。
                if ctx and reply and ctx[-1]["role"] == REAL:
                    before = len(ctx)
                    if len(ctx) > CONTEXT_TURNS:
                        ctx = ctx[-CONTEXT_TURNS:]
                    out.append({
                        "session": si,
                        "turn": i,
                        "label": sess.get("label") or "",
                        "context": ctx,
                        "context_trimmed": before - len(ctx),
                        "reply": reply,
                    })
            i = j
    return out


def build_items(persona, sessions, samples=None):
    """题目草稿 + id + overlap → 固定题集。"""
    if samples is None:
        samples = persona_samples(persona)
    sample_set = set(samples)
    items = []
    for k, p in enumerate(pairs_from_sessions(sessions)):
        overlap = any(len(r) >= MIN_OVERLAP_LEN and r in sample_set for r in p["reply"])
        items.append({
            "id": "%s#s%02d#t%02d" % (persona, p["session"] + 1, p["turn"] + 1),
            "persona": persona,
            "session": p["session"] + 1,
            "label": p["label"],
            "context": p["context"],
            "context_trimmed": p["context_trimmed"],
            "reply": p["reply"],
            "overlap": bool(overlap),
        })
    return items


def build_all(only=""):
    """按 sf.load_corpora() 切全部有语料的人设 → {persona: items}。"""
    corpora = sf.load_corpora()
    out = {}
    for persona in sorted(corpora):
        if only and persona != only:
            continue
        sessions = [s for src in corpora[persona] for s in src["sessions"]]
        out[persona] = build_items(persona, sessions)
    return out


def write_items(persona, items):
    os.makedirs(SETS_DIR, exist_ok=True)
    p = eval_path(persona)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False, separators=(",", ":")) + "\n")
    return p


def load_items(only=""):
    """读已建好的题集 → {persona: items}；没建过返回空。"""
    out = {}
    for p in sorted(glob.glob(os.path.join(SETS_DIR, "*.jsonl"))):
        name = os.path.basename(p)[:-6]
        if only and name != only:
            continue
        rows = []
        for line in read(p).splitlines():
            line = line.strip()
            if line:
                rows.append(json.loads(line))
        out[name] = rows
    return out


def flatten(items_by_persona):
    rows = []
    for name in sorted(items_by_persona):
        rows.extend(items_by_persona[name])
    return rows


# ---------------------------------------------------------------- 统计 / 打分

def msg_metrics(fp, msgs):
    """一串消息的指标（对轮内每条消息分别量，再平均/计数）。"""
    msgs = [m.strip() for m in msgs if m and m.strip()]
    if not msgs:
        return {"n_msgs": 0, "avg_len": 0.0, "avg_score": 0.0, "q_pct": 0.0,
                "particle_pct": 0.0, "ai_hits": 0, "ai_msgs": 0, "max_len": 0}
    scores = [sf.score_text(fp, m) for m in msgs]
    lens = [vp.klen(m) for m in msgs]
    qs = [1 if vp.six_dims([m])["q_pct"] > 0 else 0 for m in msgs]
    pas = [1 if any(w in m for w in vp.MOOD_WORDS) else 0 for m in msgs]
    ai_msgs = [s for s in scores if s["ai"]]
    return {
        "n_msgs": len(msgs),
        "avg_len": round(sum(lens) / float(len(lens)), 2),
        "avg_score": round(sum(s["score"] for s in scores) / float(len(scores)), 1),
        "q_pct": round(100.0 * sum(qs) / len(qs), 1),
        "particle_pct": round(100.0 * sum(pas) / len(pas), 1),
        "ai_hits": sum(len(s["ai"]) for s in scores),
        "ai_msgs": len(ai_msgs),
        "max_len": max(lens),
    }


def split_draft(draft):
    """草稿字符串 → 轮内消息列表（换行 = 想连发的多条）。"""
    return [x.strip() for x in (draft or "").splitlines() if x.strip()]


def score_item(fp, item, draft_text):
    real = msg_metrics(fp, item.get("reply") or [])
    draft = msg_metrics(fp, split_draft(draft_text))
    return {"id": item.get("id"), "persona": item.get("persona"),
            "overlap": bool(item.get("overlap")),
            "real": real, "draft": draft, "has_draft": draft["n_msgs"] > 0}


def _agg(rows):
    """一组已打分题目的汇总（只看有草稿的题）。"""
    rows = [r for r in rows if r.get("has_draft")]
    if not rows:
        return {"n": 0}
    n = len(rows)
    r_score = sum(r["real"]["avg_score"] for r in rows) / n
    d_score = sum(r["draft"]["avg_score"] for r in rows) / n
    r_len = sum(r["real"]["avg_len"] for r in rows) / n
    d_len = sum(r["draft"]["avg_len"] for r in rows) / n
    passed = 0
    for r in rows:
        rl, dl = r["real"]["avg_len"], r["draft"]["avg_len"]
        ok_len = abs(dl - rl) <= max(2.0, PASS_LEN_TOL * rl)
        ok_score = r["real"]["avg_score"] > 0 and r["draft"]["avg_score"] >= PASS_SCORE_RATIO * r["real"]["avg_score"]
        if ok_len and ok_score and r["draft"]["ai_hits"] == 0:
            passed += 1
    return {
        "n": n,
        "real_score": round(r_score, 1),
        "draft_score": round(d_score, 1),
        "score_ratio": round(d_score / r_score, 3) if r_score else None,
        "real_len": round(r_len, 1),
        "draft_len": round(d_len, 1),
        "len_ratio": round(d_len / r_len, 2) if r_len else None,
        "real_q_pct": round(sum(r["real"]["q_pct"] for r in rows) / n, 1),
        "draft_q_pct": round(sum(r["draft"]["q_pct"] for r in rows) / n, 1),
        "real_particle_pct": round(sum(r["real"]["particle_pct"] for r in rows) / n, 1),
        "draft_particle_pct": round(sum(r["draft"]["particle_pct"] for r in rows) / n, 1),
        "real_msgs": round(sum(r["real"]["n_msgs"] for r in rows) / n, 2),
        "draft_msgs": round(sum(r["draft"]["n_msgs"] for r in rows) / n, 2),
        "ai_msgs": sum(r["draft"]["ai_msgs"] for r in rows),
        "pass_pct": round(100.0 * passed / n, 1),
    }


def summarize(rows):
    """全部 / 没在提示词里见过的（heldout）/ 见过的（overlap）三组汇总 + 按人设。"""
    rows = [r for r in rows if r.get("has_draft")]
    per = {}
    for p in sorted(set(r.get("persona") or "" for r in rows)):
        per[p] = _agg([r for r in rows if (r.get("persona") or "") == p])
    return {
        "all": _agg(rows),
        "heldout": _agg([r for r in rows if not r.get("overlap")]),
        "overlap": _agg([r for r in rows if r.get("overlap")]),
        "by_persona": per,
    }


# ---------------------------------------------------------------- 读草稿

def read_drafts(path, all_items):
    """草稿文件 → {item_id: draft}。

    - .jsonl / .json 每行一个 {"id":..., "draft": "..."}（也接受 reply/text 键）；
    - 其他按 .txt 处理：一行一题，按 all_items 的顺序对齐（空行也占位）。
    未知 id / 重复 id / txt 行数对不上 → SystemExit（不猜）。
    """
    if not os.path.exists(path):
        raise SystemExit("草稿文件不存在：%s" % path)
    raw = read(path)
    known = {it["id"] for it in all_items}
    if path.lower().endswith(".jsonl") or path.lower().endswith(".json"):
        out = {}
        for ln, line in enumerate(raw.splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception as e:
                raise SystemExit("草稿文件第 %d 行不是合法 JSON：%s" % (ln, e))
            iid = str(obj.get("id") or "").strip()
            if not iid:
                raise SystemExit("草稿文件第 %d 行缺 id" % ln)
            if iid not in known:
                raise SystemExit("草稿文件第 %d 行的 id 不在题集里：%s" % (ln, iid))
            if iid in out:
                raise SystemExit("草稿文件里 id 重复：%s" % iid)
            d = obj.get("draft")
            if d is None:
                d = obj.get("reply", obj.get("text", ""))
            out[iid] = str(d or "")
        return out
    # 纯文本：一行一题（行尾空行不算一题；中间空行表示这题没填）
    lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    if len(lines) != len(all_items):
        raise SystemExit("草稿 txt 有 %d 行，题集有 %d 题，对不上；建议改用 JSONL 带 id"
                         % (len(lines), len(all_items)))
    return {it["id"]: line.strip() for it, line in zip(all_items, lines)}


# ---------------------------------------------------------------- 命令

def cmd_build(args):
    data = build_all(args.persona)
    if not data:
        print("没有找到语料（素材/ 或 dumps/logs/），没法切题集。")
        return 1
    total = 0
    for name in sorted(data):
        items = data[name]
        p = write_items(name, items)
        total += len(items)
        held = sum(1 for it in items if not it["overlap"])
        print("  %s：%d 题（未在提示词里出现 %d / 样板里见过 %d）→ %s"
              % (name, len(items), held, len(items) - held,
                 os.path.relpath(p, ROOT).replace("\\", "/")))
    print("共 %d 题。题集含真实聊天原句，只留本地（corpus/ 已 gitignore）。" % total)
    if args.show > 0:
        for it in flatten(data)[:args.show]:
            last = (it["context"][-1]["text"] if it["context"] else "")[:24]
            rep = " / ".join(it["reply"])[:36]
            print("  %s  对方：%s  →  我：%s%s"
                  % (it["id"], last, rep, "  [见过]" if it["overlap"] else ""))
    return 0


def _fingerprints(names):
    fps = {}
    for n in names:
        try:
            fps[n] = sf.load_fingerprint(n)
        except SystemExit:
            raise SystemExit("没有 %s 的指纹，先跑：python tools/style_fingerprint.py --write" % n)
    return fps


def cmd_baseline(args):
    data = load_items(args.persona)
    if not data:
        print("没有题集，先跑：python tools/style_eval.py build")
        return 1
    fps = _fingerprints(sorted(data))
    print("真实回复自评（同一把指纹尺子量真人原话；这是参照线，不是满分 100）：")
    for name in sorted(data):
        items = data[name]
        fp = fps[name]
        held = [it for it in items if not it["overlap"]]
        ov = [it for it in items if it["overlap"]]
        for label, group in (("全部", items), ("未见", held), ("见过", ov)):
            if not group:
                continue
            m = msg_metrics(fp, [x for it in group for x in it["reply"]])
            per_item = [msg_metrics(fp, it["reply"]) for it in group]
            print("  %s / %s：%d 题 | 每条均长 %.1f 字 | 指纹分 %.1f | 问句 %.0f%% | 带语气词 %.0f%%"
                  " | 平均 %.1f 条/轮 | AI 腔 %d"
                  % (name, label, len(group), m["avg_len"], m["avg_score"],
                     m["q_pct"], m["particle_pct"],
                     sum(x["n_msgs"] for x in per_item) / float(len(group)), m["ai_hits"]))
    return 0


def cmd_template(args):
    data = load_items(args.persona)
    if not data:
        print("没有题集，先跑：python tools/style_eval.py build")
        return 1
    rows = flatten(data)
    out = args.out or os.path.join(EVAL_DIR, "drafts-template.jsonl")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        for it in rows:
            f.write(json.dumps({"id": it["id"], "persona": it["persona"],
                                "context": it["context"], "draft": ""},
                               ensure_ascii=False, separators=(",", ":")) + "\n")
    print("已写出 %d 题草稿模板 → %s（把 draft 填上再跑 score --drafts）" % (len(rows), out))
    return 0


def _fmt_agg(label, a):
    if not a or not a.get("n"):
        return "  %-6s（没有题）" % label
    ratio = "%.0f%%" % (100.0 * a["score_ratio"]) if a.get("score_ratio") is not None else "—"
    lratio = "%.0f%%" % (100.0 * a["len_ratio"]) if a.get("len_ratio") is not None else "—"
    return ("  %-6s %3d 题 | 风格分 草稿 %.1f / 真 %.1f（%s） | 句长 %.1f / %.1f（%s）"
            " | 语气词 %.0f%% / %.0f%% | 问句 %.0f%% / %.0f%% | 条数 %.2f / %.2f"
            " | AI 腔 %d 条 | 达标 %.0f%%"
            % (label, a["n"], a["draft_score"], a["real_score"], ratio,
               a["draft_len"], a["real_len"], lratio,
               a["draft_particle_pct"], a["real_particle_pct"],
               a["draft_q_pct"], a["real_q_pct"],
               a["draft_msgs"], a["real_msgs"], a["ai_msgs"], a["pass_pct"]))


def cmd_score(args):
    data = load_items(args.persona)
    if not data:
        print("没有题集，先跑：python tools/style_eval.py build")
        return 1
    all_items = flatten(data)
    drafts = read_drafts(args.drafts, all_items)
    fps = _fingerprints(sorted(data))
    rows = []
    for it in all_items:
        if it["id"] not in drafts:
            continue
        rows.append(score_item(fps[it["persona"]], it, drafts[it["id"]]))
    if not rows:
        print("草稿文件里没有一题对得上题集 id。")
        return 1
    sumry = summarize(rows)
    valid = sum(1 for r in rows if r["has_draft"])
    print("评测：提交 %d 题 / 有效草稿 %d 题 / 题集 %d 题（缺 %d 题）"
          % (len(rows), valid, len(all_items), len(all_items) - len(rows)))
    if valid == 0:
        print("所有 draft 都是空的，没有可评的。")
        return 1
    if args.limit > 0:
        print("逐题（前 %d 题）：" % min(args.limit, len(rows)))
        for r in rows[:args.limit]:
            d, rr = r["draft"], r["real"]
            flag = "  ⚠AI腔" if d["ai_msgs"] else ""
            print("  %-22s%s 句长 %4.1f/%-4.1f 分 %5.1f/%-5.1f 语气词 %3.0f%% / %3.0f%%%s"
                  % (r["id"], "见" if r["overlap"] else "新",
                     d["avg_len"], rr["avg_len"], d["avg_score"], rr["avg_score"],
                     d["particle_pct"], rr["particle_pct"], flag))
    print("汇总（草稿 / 真实回复）：")
    print(_fmt_agg("全部", sumry["all"]))
    if sumry["heldout"].get("n"):
        print(_fmt_agg("未见", sumry["heldout"]))
    if sumry["overlap"].get("n"):
        print(_fmt_agg("见过", sumry["overlap"]))
    for p in sorted(sumry["by_persona"]):
        print(_fmt_agg(p, sumry["by_persona"][p]))
    if args.json:
        with open(args.json, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"summary": sumry, "rows": rows}, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print("明细已写：%s" % args.json)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="真实语料评测集：切题 / 参照线 / 草稿打分")
    sub = ap.add_subparsers(dest="cmd")
    b = sub.add_parser("build", help="从真实语料切固定题集到 corpus/eval/")
    b.add_argument("--persona", default="")
    b.add_argument("--show", type=int, default=0, help="打印前 N 题看切得对不对")
    b.set_defaults(fn=cmd_build)
    bl = sub.add_parser("baseline", help="真实回复自己的指纹分（参照系）")
    bl.add_argument("--persona", default="")
    bl.set_defaults(fn=cmd_baseline)
    t = sub.add_parser("template", help="导出待填草稿模板 JSONL")
    t.add_argument("--out", default="")
    t.add_argument("--persona", default="")
    t.set_defaults(fn=cmd_template)
    s = sub.add_parser("score", help="给草稿文件打分并与真实回复对比")
    s.add_argument("--drafts", required=True)
    s.add_argument("--persona", default="")
    s.add_argument("--limit", type=int, default=15)
    s.add_argument("--json", default="")
    s.set_defaults(fn=cmd_score)
    args = ap.parse_args(argv)
    if not getattr(args, "fn", None):
        ap.print_help()
        return 0
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
