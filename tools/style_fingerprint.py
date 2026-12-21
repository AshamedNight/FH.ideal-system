#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从**真实聊天记录**里抽「风格指纹」：把「像不像这个人」拆成能数的维度。

## 为什么需要它

`tools/voice_profile.py` 量的是「人设**声明**的字和**样板**的字对不对得上」；
它不回答「样板本身像不像真人」。模型学的是 few_shot / dialogues 里的示范句，
如果示范句是我们想象出来的（偏长、爱打句号、爱用感叹号），模型就会照那个学，
输出永远差一点人味。所以先拿真实语料当尺子：

    真实语料（素材/小陈…、素材/女号2…、以后手机导出的 log）
        ↓ 只取「我」的行（对方的话是输入不是声音）
    风格指纹 JSON（corpus/fingerprints/<人设>.json，都是统计量，不含原句）
        ↓ 对照
    人设样板（few_shot 的 a + dialogues 的 self）→ 哪一维漂了
        ↓ 给候选草稿打分
    3 条候选重排 / 评测（--score / --rank）

## 量什么（确定性统计，不调模型、不联网）

    长短 L   均/中位/p25/p75/p90/最长 + 长度分桶（≤4 / 5-10 / 11-20 / 21-40 / 41+）
    分段 P   一轮里我方连续发几条：单发占比 / 平均 / 最长 / 分布（1 / 2 / 3+）
    问句 Q   带问句的消息占比（口径直接复用 voice_profile.six_dims）
    语气词 M 每百字个数 + 高频词；句尾语气词占比（呀/吧/啦/喔…）
    表情 E   unicode 表情占比、平台贴纸 [捂脸哭×3] 占比、笑（哈哈/嘿嘿…）占比
    标点 T   叹号/逗号/句号收尾/句号出现/无标点收尾/波浪/省略/问号
    口癖 O   句首口头禅 top + 2~4 字高频候选（用来对照 tone.catchphrases）
    节奏 R   若语料带逐条时间戳（App 导出 log）：对方→我方首条的间隔分位数

「六维」字段（length.* / six.*）和 `voice_profile.py` 同一套口径，数值可以直接对。

## 隐私

指纹里只留：计数、百分比、分位数，以及 ≤4 字的 n-gram 和语气词。
**不留整句**。真实语料本身在 .gitignore 里（/素材/、/dumps/），指纹也不进 App。

## 用法

    python tools/style_fingerprint.py                  # 打报告：真实语料 vs 人设样板
    python tools/style_fingerprint.py --write          # 写 corpus/fingerprints/*.json
    python tools/style_fingerprint.py --check          # 基线是否和当前语料/脚本一致
    python tools/style_fingerprint.py --persona 小陈同学 --json
    python tools/style_fingerprint.py --persona 小陈同学 --score "你咋啦，刚忙完呀"
    python tools/style_fingerprint.py --persona 小陈同学 --rank drafts.txt
    python tools/style_fingerprint.py --corpus 某个记录.txt=小陈同学   # 临时指定语料

退出码：0 正常；1 --check 不一致 / 参数错；报告里有人设样板漂移只打印 ✗，不影响退出码
（漂移是提示，不是判据 —— 要不要按语料改样板由人决定，别把考卷自动改了）。
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import re
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import voice_profile as vp  # noqa: E402  # 六维口径只留一份，别复制

PERSONA_DIR = os.path.join(ROOT, "app", "src", "main", "assets", "personas")
OUT_DIR = os.path.join(ROOT, "corpus", "fingerprints")

# 真实语料 → 人设 的默认映射（文件都在 .gitignore 里，本机有就用）。
# 新增人设/语料时在这里加一行；也可以用 --corpus 临时指。
DEFAULT_MAP = [
    ("素材/小陈-真实聊天记录整理.txt", "小陈同学"),
    ("素材/女号2-真实聊天记录脱敏整理.txt", "小张-淄博"),
]

# ---------------------------------------------------------------- 解析

RE_BLOCK = re.compile(r"^\[(\d{4}年[^\]]*)\]\s*$")
# App 导出聊天记录：`[13:45] 装潢设计 对方：你好`（与 mine_corpus.py / voice_profile.py 同源）
RE_LOG_LINE = re.compile(r"^\[(\d{1,2}):(\d{2})\]\s*(.*?)\s*(对方|我)[：:]\s*(.*)$")
RE_MINE = re.compile(r"^我[：:]\s*(.*)$")
RE_OTHER = re.compile(r"^对方[：:]\s*(.*)$")
# 素材整理里偶尔把两人写在同一行：`我：你工作自由吗 / 对方：我没有规定时间…`
RE_INLINE_SPLIT = re.compile(r"\s+/\s+(?=(?:对方|我)[：:])")
RE_PERSONA_MARK = re.compile(r"^#\s*-+\s*人设：(.+?)\s*#\S+")
# 引用前缀 `（引用：去过红河）啊` → 去掉前缀只留「啊」
RE_QUOTE_PREFIX = re.compile(r"^（引用[：:][^）]*）\s*")
# `[捂脸哭×3]` / `[表情]` / `[被遮挡：么的]` / `[早上好图片]`
RE_ANNOT = re.compile(r"\[([^\]]{1,16})\]")
HIDE_MARKS = ("被遮挡",)

# 句首口头禅候选（长词优先匹配；只用于「开头像不像」，不是硬规则）。
# 故意不收「你/那/这/行」这类代词和泛连接词 —— 谁都会用，统计出来只剩噪音。
OPENER_WORDS = [
    "我靠", "哈哈", "嘿嘿", "嘻嘻", "哎呀", "好家伙", "确实", "好吧", "是啊", "对了",
    "话说", "其实", "不是", "咋啦", "啥呀", "好的", "是的", "对啊",
    "唉", "诶", "啊", "嗯", "哦", "噢", "喔",
]
# 句尾语气词（统计时先剥掉末尾标点再看最后一个字）
END_PARTICLES = "呀吧啦啊呢嘛哦喔呗哈嘿唉诶嗯咯喽呐"
# 笑着说的词
RE_LAUGH = re.compile(r"(哈哈+|嘿嘿+|嘻嘻+|笑死|2333|hhh|emmm|额)")
# n-gram 候选里的纯虚词（整串都是这些字就跳过；不收「哈」—— 哈哈/哈哈哈 要能当候选）
NGRAM_STOP = set("我你他她它的了吗呢吧啊呀是在不有就都也很这那个一么嘛哦嗯啦着得地之与和")
# AI 腔/客服腔（只在打分里做降权提示，不是禁令；真语料里几乎不会出现）
AI_PHRASES = ("您好", "请问", "很高兴", "祝您", "呢~", "哦~", "呀~", "～")
# 一个月内超过这么久就视为新的一段对话（只有逐条时间戳时用）
SESSION_GAP_MIN = 30


def read(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def _hms_min(h, m):
    return int(h) * 60 + int(m)


def parse_corpus_text(text):
    """解析一份语料 → [(persona_or_None, [session, ...])]。

    session = {"label": ..., "turns": [{"role": "我"|"对方", "raw": ..., "ts": 分钟|None}, ...]}
    - 素材整理格式：`[2026年11月19日 21:19 - 21:45 ...]` 一行一段，`我：`/`对方：` 一行一句；
      没有逐条时间（ts=None），整份归 persona=None（由文件映射决定人设）。
    - App 导出 log：`[13:45] 昵称 对方：xxx`，带逐条时间；`# ---- 人设：xxx #hash` 切人设段；
      同一对象连续、且没隔超过 SESSION_GAP_MIN 分钟算同一段。
    """
    segments = []
    cur_persona = None
    cur_sessions = []
    cur_session = None
    last_ts = None
    last_peer = None

    def new_session(label="", ts=None):
        return {"label": label, "turns": [], "_start_ts": ts}

    def close_session():
        nonlocal cur_session, last_ts, last_peer
        if cur_session is not None and cur_session["turns"]:
            cur_sessions.append(cur_session)
        cur_session = None
        last_ts = None
        last_peer = None

    def close_segment():
        nonlocal cur_persona, cur_sessions
        close_session()
        if cur_sessions:
            segments.append((cur_persona, cur_sessions))
        cur_persona = None
        cur_sessions = []

    def add_turn(role, raw, ts=None):
        nonlocal cur_session, last_ts, last_peer
        if cur_session is None:
            cur_session = new_session("", ts)
        cur_session["turns"].append({"role": role, "raw": raw, "ts": ts})
        last_ts = ts
        last_peer = cur_peer

    cur_peer = None
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        m = RE_PERSONA_MARK.match(s)
        if m:
            close_segment()
            cur_persona = m.group(1).strip()
            continue
        if s.startswith("#"):
            continue
        m = RE_BLOCK.match(s)
        if m:
            close_session()
            cur_session = new_session(m.group(1))
            continue
        m = RE_LOG_LINE.match(s)
        if m:
            ts = _hms_min(m.group(1), m.group(2))
            peer = m.group(3).strip()
            role = m.group(4)
            raw = m.group(5)
            if (cur_session is None or peer != last_peer or last_ts is None
                    or ts < last_ts or ts - last_ts > SESSION_GAP_MIN):
                close_session()
                cur_session = new_session(peer, ts)
            cur_peer = peer
            add_turn(role, raw, ts)
            continue
        # 普通 `我：` / `对方：`（可能同一行里用 / 连着两个人）
        parts = RE_INLINE_SPLIT.split(s)
        for part in parts:
            part = part.strip()
            if not part:
                continue
            mm = RE_MINE.match(part)
            if mm:
                add_turn("我", mm.group(1))
                continue
            mo = RE_OTHER.match(part)
            if mo:
                add_turn("对方", mo.group(1))
                continue
            # 不认识的行（说明/标题）直接跳过，不硬猜
    close_segment()
    return segments


def clean_raw(raw):
    """一句我方原文 → (正文, 贴纸列表, 是否被打码)。

    正文去掉 `（引用：…）` 前缀和 `[…]` 标注 —— 标注是平台表情/图片/遮挡，
    不是打出来的字；混进长度和标点统计会把数字带偏。
    """
    s = (raw or "").strip()
    s = RE_QUOTE_PREFIX.sub("", s)
    stickers = []
    masked = False

    def repl(m):
        nonlocal masked
        tok = m.group(1)
        if any(h in tok for h in HIDE_MARKS):
            masked = True
            return ""
        stickers.append(tok)
        return ""

    text = RE_ANNOT.sub(repl, s).strip()
    return text, stickers, masked


# ---------------------------------------------------------------- 统计

def _round(x, n=1):
    return round(float(x), n)


def _pct(n, d):
    return _round(100.0 * n / d) if d else 0.0


def _rank(sorted_vals, q):
    """分位数（与 voice_profile.six_dims 的 p90 同口径：round(n*q)-1，夹在 0..n-1）。"""
    n = len(sorted_vals)
    if n == 0:
        return 0
    i = min(n - 1, max(0, int(round(n * q)) - 1))
    return sorted_vals[i]


def _length_stats(lens):
    if not lens:
        return {"mean": 0.0, "median": 0, "p25": 0, "p75": 0, "p90": 0, "max": 0, "buckets": {}}
    s = sorted(lens)
    n = len(s)
    buckets = [
        ("1-4", lambda x: x <= 4),
        ("5-10", lambda x: 5 <= x <= 10),
        ("11-20", lambda x: 11 <= x <= 20),
        ("21-40", lambda x: 21 <= x <= 40),
        ("41+", lambda x: x >= 41),
    ]
    return {
        "mean": _round(sum(s) / float(n)),
        "median": s[n // 2] if n % 2 else _round((s[n // 2 - 1] + s[n // 2]) / 2.0),
        "p25": _rank(s, 0.25),
        "p75": _rank(s, 0.75),
        "p90": _rank(s, 0.9),
        "max": s[-1],
        "buckets": {name: _pct(sum(1 for x in s if fn(x)), n) for name, fn in buckets},
    }


def _burst_stats(sessions):
    """一轮里我方连续发几条。按会话里的角色序列数，和 voice_profile.burst_stats 同义。"""
    runs = []
    for ss in sessions:
        run = 0
        for t in ss["turns"]:
            if t["role"] == "我":
                run += 1
            else:
                if run:
                    runs.append(run)
                run = 0
        if run:
            runs.append(run)
    if not runs:
        return {"runs": 0, "single_pct": 0.0, "avg_run": 0.0, "max_run": 0,
                "dist": {"1": 0.0, "2": 0.0, "3+": 0.0}}
    n = len(runs)
    return {
        "runs": n,
        "single_pct": _pct(sum(1 for r in runs if r == 1), n),
        "avg_run": _round(sum(runs) / float(n), 2),
        "max_run": max(runs),
        "dist": {
            "1": _pct(sum(1 for r in runs if r == 1), n),
            "2": _pct(sum(1 for r in runs if r == 2), n),
            "3+": _pct(sum(1 for r in runs if r >= 3), n),
        },
    }


def _delays(sessions):
    """对方消息 → 我方本轮第一条 的间隔（分钟），只统计同段内、0~6 小时的。"""
    out = []
    for ss in sessions:
        prev_other_ts = None
        last_role = None
        for t in ss["turns"]:
            if t["role"] == "对方":
                prev_other_ts = t.get("ts")
                last_role = "对方"
            else:
                if last_role != "我" and prev_other_ts is not None and t.get("ts") is not None:
                    d = t["ts"] - prev_other_ts
                    if 0 <= d <= 360:
                        out.append(d)
                last_role = "我"
    if not out:
        return None
    s = sorted(out)
    n = len(s)
    return {
        "n": n,
        "median_min": _round(s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0),
        "p25_min": _rank(s, 0.25),
        "p75_min": _rank(s, 0.75),
    }


def _top_ngrams(texts, min_count=2, top=12):
    """2~4 字高频片段（只留汉字串，按标点切段）。

    去掉「被更长且同频的片段包含」的冗余（如「哈哈」和「哈哈哈」同频只留长的），
    也跳过整串都是虚词的。用来对照 tone.catchphrases 是不是编的。
    """
    cnt = Counter()
    for s in texts:
        for seg in re.findall(r"[\u4e00-\u9fff]+", s):
            for n in (2, 3, 4):
                for i in range(len(seg) - n + 1):
                    g = seg[i:i + n]
                    if all(ch in NGRAM_STOP for ch in g):
                        continue
                    cnt[g] += 1
    items = [(g, c) for g, c in cnt.items() if c >= min_count]
    keep = []
    for g, c in items:
        if any(g != h and g in h and ch == c for h, ch in items):
            continue
        keep.append((g, c))
    keep.sort(key=lambda x: (-x[1], -len(x[0]), x[0]))
    return [[g, c] for g, c in keep[:top]]


def _openers(texts):
    words = sorted(OPENER_WORDS, key=len, reverse=True)
    cnt = Counter()
    for s in texts:
        for w in words:
            if s.startswith(w):
                cnt[w] += 1
                break
    top = sorted(cnt.items(), key=lambda x: (-x[1], x[0]))[:8]
    return {"top": [[w, c] for w, c in top if c > 0]}


def _opener_hit(text, fp):
    """这句话的开头是不是语料里出现过的口头禅/高频片段。"""
    if not text:
        return False
    for w, _ in (fp.get("openers") or {}).get("top") or []:
        if text.startswith(w):
            return True
    for g, _ in (fp.get("ngrams") or {}).get("top") or []:
        if len(g) >= 2 and text[:len(g)] == g:
            return True
    return False


def _particles(texts):
    """语气词密度 + 句尾语气词。"""
    joined = "".join(texts)
    n = len(texts)
    total_chars = sum(vp.klen(x) for x in texts) or 1
    mood_count = {w: joined.count(w) for w in vp.MOOD_WORDS}
    mood_total = sum(mood_count.values())
    top = sorted(((c, w) for w, c in mood_count.items() if c), reverse=True)[:6]
    end_cnt = Counter()
    end_hits = 0
    msg_hits = 0
    for s in texts:
        if any(w in s for w in vp.MOOD_WORDS):
            msg_hits += 1
        t = s.rstrip("。！？!?…~～，,、 \t")
        if t and t[-1] in END_PARTICLES:
            end_cnt[t[-1]] += 1
            end_hits += 1
    end_top = sorted(end_cnt.items(), key=lambda x: (-x[1], x[0]))[:6]
    return {
        "per100": _round(100.0 * mood_total / total_chars),
        "msg_pct": _pct(msg_hits, n),
        "top": [[w, c] for c, w in top],
        "end_pct": _pct(end_hits, n),
        "end_top": [[w, c] for w, c in end_top],
    }


def build_fingerprint(persona, sources):
    """sources: [{"path": ..., "sessions": [...]}] → 指纹 dict（纯统计，可 JSON 序列化）。"""
    sessions = []
    src_rows = []
    raw_msgs = []          # [(text, stickers)]
    for src in sources:
        sessions.extend(src["sessions"])
        texts = []
        for ss in src["sessions"]:
            for t in ss["turns"]:
                if t["role"] == "我":
                    tx, st, _ = clean_raw(t["raw"])
                    raw_msgs.append((tx, st))
                    if tx:
                        texts.append(tx)
        src_rows.append({"path": src["path"], "my_msgs": sum(
            1 for ss in src["sessions"] for t in ss["turns"] if t["role"] == "我"),
            "sessions": len(src["sessions"])})

    total = len(raw_msgs)
    texts = [tx for tx, _ in raw_msgs if tx]
    sticker_only = sum(1 for tx, st in raw_msgs if not tx and st)
    chars = sum(vp.klen(x) for x in texts)

    # 六维：直接复用 voice_profile.six_dims，保证和 App / 网页工坊一个口径
    six = vp.six_dims(texts) if texts else {
        "n": 0, "len_mean": 0.0, "len_median": 0, "len_p90": 0, "len_max": 0,
        "q_pct": 0.0, "mood_per100": 0.0, "top_mood": [], "emoji_pct": 0.0,
        "exclaim_pct": 0.0, "wave_pct": 0.0, "ellipsis_pct": 0.0, "period_end_pct": 0.0,
    }
    six = dict(six)
    six["top_mood"] = [[w, c] for c, w in (six.get("top_mood") or [])]
    lens = [vp.klen(x) for x in texts]
    ln = _length_stats(lens)
    six["len_p25"] = ln["p25"]
    six["len_p75"] = ln["p75"]
    n = len(texts)

    # 标点（在去掉标注后的正文上数）
    q_mark = sum(1 for x in texts if "?" in x or "？" in x)
    comma = sum(1 for x in texts if "，" in x or "," in x)
    period_any = sum(1 for x in texts if "。" in x)
    no_end = sum(1 for x in texts if x and x.rstrip()[-1] not in "。！？!?…~～，,、")
    punct = {
        "q_mark_pct": _pct(q_mark, n),
        "comma_pct": _pct(comma, n),
        "period_any_pct": _pct(period_any, n),
        "no_end_punct_pct": _pct(no_end, n),
    }

    sticker_cnt = Counter()
    for _, st in raw_msgs:
        for tok in st:
            sticker_cnt[tok] += 1
    sticker_hits = sum(1 for _, st in raw_msgs if st)
    emoji = {
        "emoji_pct": six.get("emoji_pct", 0.0),
        "sticker_pct": _pct(sticker_hits, total),
        "sticker_top": [[k, v] for k, v in sorted(sticker_cnt.items(), key=lambda x: (-x[1], x[0]))[:6]],
        "laugh_pct": _pct(sum(1 for x in texts if RE_LAUGH.search(x)), n),
    }

    fp = {
        "_note": "自动生成，别手改；来源：python tools/style_fingerprint.py --write。"
                 "只含统计量（计数/百分比/≤4字片段），不含原句。",
        "schema": 1,
        "persona": persona,
        "sources": src_rows,
        "volume": {
            "my_msgs": total, "text_msgs": n, "sticker_only": sticker_only,
            "chars": chars, "sessions": len(sessions),
        },
        "length": _length_stats(lens),
        "burst": _burst_stats(sessions),
        "six": six,
        "punct": punct,
        "particles": _particles(texts),
        "openers": _openers(texts),
        "ngrams": {"top": _top_ngrams(texts)},
        "emoji": emoji,
        "delay": _delays(sessions),
    }
    return fp


# ---------------------------------------------------------------- 人设样板对照

def _persona_path(name):
    """人设名 → personas/*.json（精确文件名 → 再去掉括号后缀模糊匹配）。"""
    exact = os.path.join(PERSONA_DIR, name + ".json")
    if os.path.exists(exact):
        return exact
    for p in sorted(glob.glob(os.path.join(PERSONA_DIR, "*.json"))):
        try:
            d = json.loads(read(p))
        except Exception:
            continue
        if d.get("name") == name:
            return p
    short = re.split(r"[（(]", name)[0]
    for p in sorted(glob.glob(os.path.join(PERSONA_DIR, "*.json"))):
        try:
            d = json.loads(read(p))
        except Exception:
            continue
        if re.split(r"[（(]", str(d.get("name") or ""))[0] == short:
            return p
    return None


def drift_against_persona(fp, persona):
    """真实语料指纹 vs 人设自己的样板（few_shot a + dialogues self）。"""
    plines = vp.samples_of(persona)
    if not plines:
        return {"n": 0, "rows": [], "warn_count": 0, "error": "人设没有我方样板"}
    psix = vp.six_dims(plines)
    pburst = vp.burst_stats(persona) or {}
    csix = fp["six"]

    def row(label, corpus, sample, kind, tol):
        if kind == "ratio":
            delta = (sample - corpus) / corpus if corpus else 0.0
            warn = abs(delta) > tol
            delta_s = "%+.0f%%" % (delta * 100)
        else:
            delta = sample - corpus
            warn = abs(delta) > tol
            delta_s = "%+.1f" % delta
        return {"label": label, "corpus": _round(corpus), "sample": _round(sample),
                "delta": delta_s, "warn": bool(warn)}

    rows = [
        row("句长均值", csix["len_mean"], psix["len_mean"], "ratio", 0.25),
        row("句长中位", csix["len_median"], psix["len_median"], "ratio", 0.25),
        row("句长 p90", csix["len_p90"], psix["len_p90"], "ratio", 0.25),
        row("问句占比 %", csix["q_pct"], psix["q_pct"], "abs", 12.0),
        row("表情占比 %", csix["emoji_pct"], psix["emoji_pct"], "abs", 12.0),
        row("叹号占比 %", csix["exclaim_pct"], psix["exclaim_pct"], "abs", 10.0),
        row("波浪占比 %", csix["wave_pct"], psix["wave_pct"], "abs", 5.0),
        row("省略号占比 %", csix["ellipsis_pct"], psix["ellipsis_pct"], "abs", 10.0),
        row("句号收尾 %", csix["period_end_pct"], psix["period_end_pct"], "abs", 10.0),
        row("语气词/百字", csix["mood_per100"], psix["mood_per100"], "ratio", 0.40),
    ]
    if pburst:
        rows.append(row("单发占比 %", fp["burst"]["single_pct"], pburst["single_pct"], "abs", 15.0))
        rows.append(row("平均连发条数", fp["burst"]["avg_run"], pburst["avg_run"], "ratio", 0.25))
    return {"n": len(plines), "rows": rows,
            "warn_count": sum(1 for r in rows if r["warn"])}


# ---------------------------------------------------------------- 打分 / 重排

def score_text(fp, text):
    """给一条候选草稿打 0~100 的「像不像语料里这个人」。

    只用指纹里的统计量，确定性；用于多候选重排 / 评测，不是「回复好不好」。
    分项：长度 0.25 / 问句 0.15 / 标点习惯 0.15 / 语气词 0.20 / 表情 0.10 /
          开头 0.15；命中 AI 腔词再乘 0.75 降权。
    """
    s, stickers, _ = clean_raw(text)
    if not s:
        return {"score": 0.0, "parts": {}, "ai": []}
    s = s.strip()
    L = vp.klen(s)
    ln = fp["length"]
    med = ln["median"] or 8
    iqr = max((ln["p75"] or 0) - (ln["p25"] or 0), 6)
    p_len = math.exp(-0.5 * ((L - med) / float(iqr)) ** 2)

    six = fp["six"]
    q_obs = 1.0 if vp.six_dims([s])["q_pct"] > 0 else 0.0
    p_q = six["q_pct"] / 100.0
    p_question = max(0.0, 1.0 - abs(q_obs - p_q))

    def habit(rate_pct, obs):
        p = rate_pct / 100.0
        if obs and p < 0.08:
            return 0.0  # 语料里几乎不用的习惯，候选用了就是明显不像
        return max(0.0, 1.0 - abs(obs - p))

    h_period = habit(six["period_end_pct"], 1.0 if s.endswith("。") else 0.0)
    h_exclaim = habit(six["exclaim_pct"], 1.0 if ("！" in s or "!" in s) else 0.0)
    h_wave = habit(six["wave_pct"], 1.0 if ("~" in s or "～" in s) else 0.0)
    p_punct = (h_period + h_exclaim + h_wave) / 3.0

    # 单句太短时「每百字密度」噪声极大（4 个字带 1 个语气词就是 25/百字），
    # 所以打分只用「这句带不带语气词」对语料里「带语气词消息占比」——
    # 既不会奖励堆语气词，也不会因为短句天然密度高就误杀。密度仍留在指纹里做语料级对照。
    pa = fp.get("particles") or {}
    obs_pa = 1.0 if any(w in s for w in vp.MOOD_WORDS) else 0.0
    p_pa = pa.get("msg_pct", 0.0) / 100.0
    if obs_pa and p_pa < 0.08:
        p_mood = 0.0
    else:
        p_mood = max(0.0, 1.0 - abs(obs_pa - p_pa))

    e_cp = fp["emoji"]["emoji_pct"]
    e_obs = 1.0 if vp.RE_EMOJI.search(s) else 0.0
    if e_obs and e_cp < 8.0:
        p_emoji = 0.0
    else:
        p_emoji = max(0.0, 1.0 - abs(e_obs - e_cp / 100.0))

    p_open = 1.0 if _opener_hit(s, fp) else 0.6
    parts = {
        "length": _round(p_len, 3), "question": _round(p_question, 3),
        "punct": _round(p_punct, 3), "particles": _round(p_mood, 3),
        "emoji": _round(p_emoji, 3), "opener": _round(p_open, 3),
    }
    raw = (0.25 * p_len + 0.15 * p_question + 0.15 * p_punct + 0.20 * p_mood
           + 0.10 * p_emoji + 0.15 * p_open)
    ai = [w for w in AI_PHRASES if w in s]
    if ai:
        raw *= 0.75
    return {"score": _round(raw * 100.0, 1), "parts": parts, "ai": ai}


def rank_texts(fp, texts):
    scored = [(score_text(fp, t)["score"], t) for t in texts if t.strip()]
    scored.sort(key=lambda x: (-x[0], x[1]))
    return scored


# ---------------------------------------------------------------- 载入 / 输出

def load_corpora(extra=(), include_logs=True):
    """→ {persona: [{"path": rel, "sessions": [...]}]}"""
    out = {}

    def add(persona, rel, sessions):
        if not sessions:
            return
        out.setdefault(persona, []).append({"path": rel, "sessions": sessions})

    for rel, persona in list(DEFAULT_MAP) + list(extra):
        p = os.path.join(ROOT, rel)
        if not os.path.exists(p):
            continue
        for seg_persona, sessions in parse_corpus_text(read(p)):
            add(seg_persona or persona, rel, sessions)

    if include_logs:
        for p in sorted(glob.glob(os.path.join(ROOT, "dumps", "logs", "*.txt"))):
            rel = os.path.relpath(p, ROOT).replace("\\", "/")
            for seg_persona, sessions in parse_corpus_text(read(p)):
                if seg_persona:
                    add(seg_persona, rel, sessions)
    return out


def fingerprint_files():
    return sorted(glob.glob(os.path.join(OUT_DIR, "*.json")))


def load_fingerprint(persona):
    p = os.path.join(OUT_DIR, persona + ".json")
    if os.path.exists(p):
        return json.loads(read(p))
    raise SystemExit("没有 %s 的指纹，先跑：python tools/style_fingerprint.py --write" % persona)


def write_fingerprint(fp):
    os.makedirs(OUT_DIR, exist_ok=True)
    p = os.path.join(OUT_DIR, fp["persona"] + ".json")
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        json.dump(fp, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return p


def _fmt_top(items, unit="×"):
    return "、".join("%s%s%d" % (w, unit, c) for w, c in items) or "无"


def _fmt_cnt(items):
    """贴纸/片段这类自带符号的条目：`捂脸哭×3(5)`，避免叠成 `×3×5`。"""
    return "、".join("%s(%d)" % (w, c) for w, c in items) or "无"


def print_report(name, fp, drift):
    v = fp["volume"]
    print("== %s ==" % name)
    print("  语料：%s" % "，".join("%s（%d 条 / %d 段）" % (s["path"], s["my_msgs"], s["sessions"])
                                  for s in fp["sources"]))
    print("  我方消息 %d 条（有字 %d / 纯表情 %d）/ %d 段 / %d 字"
          % (v["my_msgs"], v["text_msgs"], v["sticker_only"], v["sessions"], v["chars"]))
    if v["my_msgs"] < 30:
        print("  ! 样本偏少（%d 条）：分位数只能当参考，先攒到 50 条以上再看" % v["my_msgs"])

    ln, br, six, pu, pa, em = (fp["length"], fp["burst"], fp["six"], fp["punct"],
                               fp["particles"], fp["emoji"])
    print("[1] 长短与节奏")
    print("  句长  中位 %s / 均 %.1f / p25 %s / p75 %s / p90 %s / 最长 %s"
          % (ln["median"], ln["mean"], ln["p25"], ln["p75"], ln["p90"], ln["max"]))
    print("  分桶  " + " / ".join("%s: %.0f%%" % (k, x) for k, x in ln["buckets"].items()))
    print("  分段  单发 %.0f%% / 平均 %.2f 条/轮 / 最长连发 %d 条（1 条 %.0f%% / 2 条 %.0f%% / 3+ %.0f%%）"
          % (br["single_pct"], br["avg_run"], br["max_run"],
             br["dist"]["1"], br["dist"]["2"], br["dist"]["3+"]))

    print("[2] 标点与口癖")
    print("  问句 %.0f%%（带问号 %.0f%%）/ 叹号 %.0f%% / 逗号 %.0f%% / 句号收尾 %.0f%% / 句号出现 %.0f%% / 无标点收尾 %.0f%%"
          % (six["q_pct"], pu["q_mark_pct"], six["exclaim_pct"], pu["comma_pct"],
             six["period_end_pct"], pu["period_any_pct"], pu["no_end_punct_pct"]))
    print("  波浪 %.0f%% / 省略号 %.0f%%" % (six["wave_pct"], six["ellipsis_pct"]))
    print("  语气词 %.1f 个/百字、带语气词消息 %.0f%%（%s）；句尾语气词 %.0f%%（%s）"
          % (pa["per100"], pa["msg_pct"], _fmt_top(pa["top"]), pa["end_pct"], _fmt_top(pa["end_top"])))
    print("  高频开头：%s" % _fmt_top(fp["openers"]["top"]))
    print("  口头禅候选：%s" % _fmt_top(fp["ngrams"]["top"]))
    print("  表情：unicode %.0f%% / 贴纸 %.0f%% / 笑 %.0f%%（贴纸 top：%s）"
          % (em["emoji_pct"], em["sticker_pct"], em["laugh_pct"], _fmt_cnt(em["sticker_top"])))
    dl = fp.get("delay")
    if dl:
        print("  回复间隔（分钟）：中位 %s / p25 %s / p75 %s（%d 个样本）"
              % (dl["median_min"], dl["p25_min"], dl["p75_min"], dl["n"]))
    else:
        print("  回复间隔：语料没有逐条时间戳，量不到")

    print("[3] 人设样板 vs 真实语料（✔ 接近 / ✗ 漂了）")
    if drift.get("error"):
        print("  ! %s" % drift["error"])
    else:
        for r in drift["rows"]:
            mark = "✗" if r["warn"] else "✔"
            print("  %s %-10s 真实 %.1f vs 样板 %.1f（%s）"
                  % (mark, r["label"], r["corpus"], r["sample"], r["delta"]))
        print("  共 %d 维，%d 维漂移（样板 %d 条）" % (len(drift["rows"]), drift["warn_count"], drift["n"]))


def main(argv=None):
    ap = argparse.ArgumentParser(description="真实语料 → 风格指纹（对照人设样板 / 给候选打分）")
    ap.add_argument("--persona", default="", help="只处理某个人设（默认全部有语料的）")
    ap.add_argument("--corpus", action="append", default=[], metavar="PATH=人设",
                    help="临时加一份语料（可多次）")
    ap.add_argument("--no-logs", action="store_true", help="不扫 dumps/logs/*.txt")
    ap.add_argument("--write", action="store_true", help="写 corpus/fingerprints/<人设>.json")
    ap.add_argument("--check", action="store_true", help="只校验已有基线是否最新（不一致退出 1）")
    ap.add_argument("--json", action="store_true", help="打印指纹 JSON（不打印报告）")
    ap.add_argument("--score", default="", metavar="TEXT", help="给一条草稿打分")
    ap.add_argument("--rank", default="", metavar="FILE", help="给文件里每行一条候选打分并排序")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    # --score / --rank 只读已写好的指纹，不需要重新扫语料
    if args.score or args.rank:
        if not args.persona:
            raise SystemExit("--score / --rank 需要配合 --persona 指定哪个人设的指纹")
        fp = load_fingerprint(args.persona)
        if args.score:
            r = score_text(fp, args.score)
            print("%.1f  %s" % (r["score"], args.score))
            if not args.quiet:
                print("  分项：" + " / ".join("%s %.2f" % (k, v) for k, v in r["parts"].items()))
                if r["ai"]:
                    print("  命中 AI 腔词（降权）：%s" % "、".join(r["ai"]))
        else:
            texts = [ln.strip() for ln in read(args.rank).splitlines()
                     if ln.strip() and not ln.strip().startswith("#")]
            for sc, t in rank_texts(fp, texts):
                print("%5.1f  %s" % (sc, t))
        return 0

    extra = []
    for item in args.corpus:
        if "=" not in item:
            raise SystemExit("--corpus 要写成 PATH=人设，例如 素材/xx.txt=小陈同学")
        path, persona = item.rsplit("=", 1)
        extra.append((path, persona))

    corpora = load_corpora(extra=extra, include_logs=not args.no_logs)
    if args.persona:
        corpora = {k: v for k, v in corpora.items() if k == args.persona or k.startswith(args.persona)}
    if not corpora:
        if args.check:
            print("（本机没有真实语料或基线，跳过）")
            return 0
        raise SystemExit("没有找到真实语料（素材/小陈…、素材/女号2… 或 --corpus 指定）")

    if args.check:
        stale = 0
        for name, sources in sorted(corpora.items()):
            fp = build_fingerprint(name, sources)
            p = os.path.join(OUT_DIR, name + ".json")
            if not os.path.exists(p):
                print("✗ %s 还没有基线（跑 --write 生成）" % name)
                stale += 1
                continue
            old = json.loads(read(p))
            if old != json.loads(json.dumps(fp, ensure_ascii=False)):
                print("✗ %s 的基线过期了（语料或脚本变了，跑 --write 重新生成）" % name)
                stale += 1
            else:
                print("✓ %s 基线最新" % name)
        return 1 if stale else 0

    rc = 0
    for name, sources in sorted(corpora.items()):
        fp = build_fingerprint(name, sources)
        ppath = _persona_path(name)
        persona = json.loads(read(ppath)) if ppath else None
        drift = drift_against_persona(fp, persona) if persona else {
            "n": 0, "rows": [], "warn_count": 0, "error": "没有找到同名/近名人设"}
        if args.write:
            p = write_fingerprint(fp)
            print("已写 %s" % os.path.relpath(p, ROOT).replace("\\", "/"))
            continue
        if args.json:
            out = dict(fp)
            out["drift"] = drift
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print_report(name, fp, drift)
            print("")
    return rc


if __name__ == "__main__":
    sys.exit(main())
