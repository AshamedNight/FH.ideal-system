#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真实测试的量化：对方到底接不接。

## 为什么是「接没接」，不是「回得好不好」

改人设之后想知道有没有变好，第一个冒出来的念头是打分。但那件事已经证明做不了：
让模型给自己打分接近随机（arXiv 2605.23899，准确率 46.4%），让人给分则写不出标准
（写成条款就成了考卷，模型会背考卷）。剩下的唯一真实信号，是**对方的反应**。

而对方的反应里，能被日志抓住的只有一件事：**你说完这句话，对方有没有再说话。**
接话率是个二值量，不需要谁来评分，也不会因为"今天心情好"漂移。

## 这个工具刻意不算的东西

**回复间隔不算。** 日志里的时间戳是「程序首次读到这条消息」的时间，不是消息发送时间
（见 core/log/ChatLogStore.kt 的 Kdoc）。所以算出来的间隔是「你多久打开一次会话」的
函数，跟对方多快回复没有关系。拿它当指标，等于用自己看手机的频率评价别人。

**情绪变化不算。** 「对方从热到冷」这件事，日志里没有语气信息可依，硬算就是编。

这两条写在这里，是因为它们最容易被加进来 —— 而加了之后，工具会开始输出看起来很
专业、实际由观测方式决定的数字。

## 它算的三件事

    接话率   我方说完了，对方有没有再开口（按人设版本分开统计）
    冷场点   哪几句发出去之后就没了下文 —— 复盘就盯这几句
    会话深度 每个会话聊了几轮就断了

## 用法

    python tools/reply_rate.py 2026-12-03.txt
    python tools/reply_rate.py chatlog.txt --min 5      # 少于 5 轮的人设不单列

日志格式与 tools/persona_ratchet.py、tools/voice_profile.py 相同（App 设置页导出）。
人设版本分隔行由 ChatLogStore.markPersona 写入：`# ---- 人设：小陈大夫 #57-1a2b3c（…）`。
"""

import io
import re
import sys

# 与 persona_ratchet / voice_profile 同一条正则 —— 三个工具吃的是同一个文件。
# 改一处要改三处（有意各自留一份：这三个脚本要能单独拷走用，不想引一个公共模块）。
RE_LOG_LINE = re.compile(r"^\[\d{1,2}:\d{2}\]\s*(.*?)\s*(对方|我)[：:]\s*(.*)$")

# ChatLogStore.markPersona 写的那一行。`（此后的回复来自这一版）` 是全角括号。
RE_PERSONA = re.compile(r"^#\s*-+\s*人设[:：]\s*(.*?)\s*#(\S+?)[（(]")

UNMARKED = ("?", "未标记")


def read(path):
    with io.open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def parse(text):
    """→ [(人设key, 人设名, peer, side, text)]，顺序与文件一致。

    人设标记是全局的（不在某个会话里），所以顺序扫描时维护「当前版本」，
    每条消息归到它出现时的那个版本。这比"按会话归属"更准 —— 一个会话可能
    跨两次人设改动。
    """
    rows = []
    persona = UNMARKED
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        m = RE_PERSONA.match(s)
        if m:
            persona = (m.group(2), m.group(1))
            continue
        if s.startswith("#"):
            continue
        m = RE_LOG_LINE.match(s)
        if not m:
            continue
        peer, side, body = m.group(1), m.group(2), m.group(3).strip()
        if not body or body.startswith("草稿"):
            continue
        rows.append((persona, peer, side, body))
    return rows


def rounds_of(rows):
    """把同一个会话切成「我方说的几轮」，每轮记：版本、我方那几句、对方接没接。

    为什么要按轮而不是按条：对方连发三条「嗯」「哦」「在忙」是一条回应，不是三条；
    我方连发两条（真人常这么干）也是一轮。按条算会把接话率算成 1/3，
    而实际情况是"接了"。
    """
    per_peer = {}
    for persona, peer, side, body in rows:
        per_peer.setdefault(peer, []).append((persona, side, body))

    out = []
    for peer, seq in per_peer.items():
        mine = []
        for persona, side, body in seq:
            if side == "我":
                mine.append((persona, body))
                continue
            if mine:
                out.append({
                    "peer": peer,
                    "persona": mine[-1][0],
                    "said": [b for _, b in mine],
                    "replied": True,
                })
                mine = []
            # 对方先说、我方还没说：不构成一轮，忽略（这是对方主动）
        if mine:
            # 我方说了，到文件结束都没等到对方 —— 可能是真冷场，也可能是
            # 你之后就没再打开过这个会话。**无法区分**，所以单独标出来，不算进接话率分母。
            out.append({
                "peer": peer,
                "persona": mine[-1][0],
                "said": [b for _, b in mine],
                "replied": None,
            })
    return out


def summarize(rounds, min_n):
    done = [r for r in rounds if r["replied"] is True]
    open_ = [r for r in rounds if r["replied"] is None]

    by = {}
    for r in done + open_:
        key = r["persona"]
        d = by.setdefault(key, {"done": 0, "got": 0, "open": 0})
        if r["replied"] is True:
            d["done"] += 1
            d["got"] += 1
        else:
            d["open"] += 1

    total_done = len(done)
    rate = ("%.0f%%" % (100.0 * len(done) / total_done)) if total_done else "—"
    print("接话率  %-5s  （%d 轮被接 / %d 轮可知）" % (rate, len(done), total_done))
    if open_:
        print("        另有 %d 轮「我方说完就没下文」。那些可能只是你没再打开过，"
              "所以不塞进分母 —— 把「不知道」算成失败，数字会随你看手机的频率变"
              % len(open_))

    print("\n按人设版本")
    for (ver, name), d in sorted(by.items(), key=lambda kv: -kv[1]["done"]):
        n = d["done"] + d["open"]
        if n < min_n:
            print("  %-14s #%-8s %d 轮 —— 太少，不单列" % (name, ver, n))
            continue
        rate = (100.0 * d["got"] / d["done"]) if d["done"] else 0
        print("  %-14s #%-8s 我方 %d 轮，被接 %d/%d（%.0f%%）%s"
              % (name, ver, n, d["got"], d["done"], rate,
                 "" if not d["open"] else "，另 %d 轮没下文" % d["open"]))

    if open_:
        print("\n冷场点（说完就没下文 —— 复盘盯这几句）")
        for r in open_:
            ver, name = r["persona"]
            print("  %s  %s  「%s」" % (r["peer"], name, r["said"][-1][:40]))

    # 会话深度：一两个来回就断，多半是破冰没破开，而不是某一句写差了。
    depth = {}
    for r in done + open_:
        depth[r["peer"]] = depth.get(r["peer"], 0) + 1
    if depth:
        buckets = {"1~2 轮": 0, "3~5 轮": 0, "6 轮以上": 0}
        for n in depth.values():
            if n <= 2:
                buckets["1~2 轮"] += 1
            elif n <= 5:
                buckets["3~5 轮"] += 1
            else:
                buckets["6 轮以上"] += 1
        print("\n会话深度（%d 个会话）" % len(depth))
        for k, v in buckets.items():
            print("  %-10s %d" % (k, v))
    return 0


def selfcheck():
    """内置样例冒烟。真实测试的输出没有标准答案，但**解析**有。

    只验三件最容易错的事：
      ① 人设标记行要切换归属，且自己不能混进消息；
      ② 草稿行不算"我发的" —— 那是模型写的，混进去等于让它给自己打分；
      ③ 我方连发两条算一轮，对方连发三条算一次接话（按条数算会把接话率算成 1/3）。
    """
    log = "\n".join([
        "# AutoReply 聊天记录",
        "[10:00] 小王 对方：你好",
        "[10:01] 小王 草稿（已填入）：你好呀",
        "[10:02] 小王 我：你好呀",
        "[10:03] 小王 对方：刚到家",
        "[10:04] 小王 我：那你先歇着",
        "[10:05] 小王 我：我先不吵你了",
        "[10:06] 小王 对方：嗯",
        "[10:07] 小王 对方：哦",
        "# ---- 人设：小陈 #57-1a2b3c（此后的回复来自这一版）----",
        "[14:00] 小王 我：在干嘛",
    ])
    rows = parse(log)
    rs = rounds_of(rows)
    bad = []

    if len(rows) != 8:
        bad.append("应该读到 8 条消息（跳过 1 条草稿），实际 %d" % len(rows))
    if len(rs) != 3:
        bad.append("应该切成 3 轮，实际 %d" % len(rs))
    if len([r for r in rs if len(r["said"]) > 1]) != 1:
        bad.append("我方连发两条应该并成 1 轮，实际 %d 轮是多条的"
                   % len([r for r in rs if len(r["said"]) > 1]))
    if rows and rows[-1][0][0] != "57-1a2b3c":
        bad.append("人设标记没切换版本（最后一条归属 %s）" % (rows[-1][0],))
    if len([r for r in rs if r["replied"] is True]) != 2:
        bad.append("被接的应该是 2 轮，实际 %d 轮"
                   % len([r for r in rs if r["replied"] is True]))
    if len([r for r in rs if r["replied"] is None]) != 1:
        bad.append("没下文的应该是 1 轮（最后那条「在干嘛」）")

    if bad:
        print("✗ reply_rate 自检未通过")
        for b in bad:
            print("   -", b)
        return 1
    print("✓ reply_rate 自检通过：版本切换 / 跳过草稿 / 连发合轮")
    return 0


def main(argv):
    if "--selfcheck" in argv:
        return selfcheck()

    args = [a for a in argv if not a.startswith("--")]
    min_n = 5
    if "--min" in argv:
        i = argv.index("--min")
        if i + 1 >= len(argv):
            raise SystemExit("--min 后面要跟一个数字")
        min_n = int(argv[i + 1])
        args = [a for a in args if a != argv[i + 1]]

    if not args:
        raise SystemExit("用法：python tools/reply_rate.py <导出的聊天记录.txt> [--min 5]")

    path = args[0]
    rows = parse(read(path))
    if not rows:
        raise SystemExit("%s 里没有可识别的消息行（格式见 core/log/ChatLogStore.kt）" % path)

    mine = sum(1 for r in rows if r[2] == "我")
    print("== %s ==" % path)
    print("读到 %d 条消息，其中我方 %d 条，会话 %d 个\n"
          % (len(rows), mine, len({r[1] for r in rows})))
    if mine == 0:
        raise SystemExit("没有一条「我：」—— 这个文件里没有你的发言，算不出接话率")
    return summarize(rounds_of(rows), min_n)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
