#!/usr/bin/env python3
"""棘轮打分器的自检：它到底能不能分出好坏。

打分器最危险的失效方式不是报错，是**给出一个看起来合理的数字**。
所以这里不测"函数能跑"，测三件事：

1. 词表确实来自 .kt（改了 Kotlin 而没改脚本，这里会红）；
2. 每一条硬伤都能被单独抓住，且不误伤对面的正常写法；
3. 一好一坏两批真实回复的分差足够大 —— 分差不到 30，说明这个分数没有分辨力，
   拿它做棘轮只会把噪声当结论。
"""

import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("rt", ROOT / "tools/persona_ratchet.py")
rt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rt)

fails = []


def check(ok, msg):
    print(("  ok   " if ok else "  FAIL ") + msg)
    if not ok:
        fails.append(msg)


# ---------------------------------------------------------------------------
print("\n[1] 规则来自源码，不是脚本里手抄的第二份")
# ---------------------------------------------------------------------------
em = (ROOT / "app/src/main/java/com/autoreply/app/core/persona/Emotion.kt").read_text(encoding="utf-8")
en = (ROOT / "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt").read_text(encoding="utf-8")
check(len(rt.R["TIRED"]) >= 15, f"TIRED 词表 {len(rt.R['TIRED'])} 条")
check("住院" in rt.R["SAD"], "SAD 词表包含新增的「住院」")
check("加油哦" in rt.R["TAGS"], "客服套话词表抽到了 ReplyEngine 的 tags")
check("哈{6,}" in en, "ReplyEngine 仍是「六个哈才算刷屏」")
check("[!！]{3,}" in en, "ReplyEngine 仍是「三个感叹号才算堆」")
# 词表必须真的出现在 Kotlin 源里，防止脚本里被偷偷改宽
for k in ("TIRED", "SAD", "ANNOYED", "HAPPY"):
    missing = [w for w in rt.R[k] if f'"{w}"' not in em]
    check(not missing, f"{k} 词表全部能在 Emotion.kt 里找到（缺 {missing[:3]}）" if missing else f"{k} 与 Emotion.kt 一致")

# ---------------------------------------------------------------------------
print("\n[2] 情绪判定（复刻 moodOf，包含误判防护）")
# ---------------------------------------------------------------------------
for text, want in [
    ("今天加班到十点，累死了", "TIRED"),
    ("我妈住院了，这两天都在医院", "SAD"),
    ("气死我了，同事把我东西弄坏了", "ANNOYED"),
    ("我发工资啦", "HAPPY"),
    ("哦", "COLD"),
    ("嗯嗯", "COLD"),
    ("你好", "NEUTRAL"),
    ("好家伙，你这经历够写小说了", "NEUTRAL"),  # 不能因为含「好」判成冷淡
    ("我最近在学做蛋糕", "NEUTRAL"),
    ("心情不好，想哭", "SAD"),  # SAD 优先于 TIRED
]:
    got = rt.mood_of(text)
    check(got == want, f"{text[:14]:<16} → {got}（期望 {want}）")

# ---------------------------------------------------------------------------
print("\n[3] 每一条硬伤都能单独抓到")
# ---------------------------------------------------------------------------
HARD = [
    ("波浪号", "早点睡吧~", {"mood": "TIRED"}),
    ("分点", "1. 多休息\n2. 多喝水", {}),
    ("堆感叹号", "真的假的！！！", {}),
    ("刷「", "哈哈哈哈哈哈你也太逗了", {}),
    ("客服套话", "理解你的感受，确实不容易", {"mood": "SAD"}),
    ("复述", "你说你妈住院了这两天都在医院跑，那很累", {"mood": "SAD", "peer": "我妈住院了，这两天都在医院"}),
    ("太长", "那你要好好休息然后明天早上早点起来吃点东西再去上班别硬撑着", {"max_len": 20}),
    ("不该提问", "那你平时几点下班啊？", {"mood": "TIRED", "ask": -1}),
    ("禁词", "赶紧去睡吧，注意身体", {"mood": "TIRED", "forbid": ["注意身体"]}),
    ("情绪翻译成", "那你要早点休息，别太累了", {"mood": "TIRED"}),
]
for name, text, kw in HARD:
    s, bad = rt.judge(text, **kw)
    hit = any(name in b[1] or (name == "禁词" and "不该说" in b[1]) for b in bad)
    check(hit and s < 95, f"{name:<8} 抓到（{s} 分，{bad[0][1][:22] if bad else '无'}）")

print("\n  不误伤：对面正常的写法不该被扣")
for name, text, kw in [
    ("两个感叹号", "真的假的！！", {"mood": "HAPPY"}),
    ("五个哈", "哈哈哈哈哈行", {"mood": "HAPPY"}),
    ("一个感叹号", "行啊！那就这么定", {}),
    ("逗号里的「要」", "这么晚了，饭吃了没", {"mood": "TIRED"}),
]:
    s, bad = rt.judge(text, **kw)
    check(s >= 92, f"{name:<10} 不误伤（{s} 分）")

# ---------------------------------------------------------------------------
print("\n[3.5] 判据本身：中文问句、否定语境（真机跑出来的两个假阳性）")
# ---------------------------------------------------------------------------
# 起因：拿 30 条用例打真实模型，报出两处扣分，两条都是打分器的错，不是回复的错。
for text, want in [
    ("换工作啊 现在这个是干得不顺心吗", True),
    ("哪座山啊，这个天爬不冷吗", True),
    ("明天几点下班", True),
    ("一般在家做点好吃的，你呢", True),
    ("真的假的，烤糊过没", True),
    ("那你早点睡吧", False),
    ("行，那你先忙", False),
    ("我还觉得自己啥都干不成呢", False),
]:
    got = rt.is_question(text)
    check(got == want, f"{text[:18]:<22} 算不算提问 → {got}")

# 禁词出现在「拒绝」里是正确用法：`有事直说 别叫宝贝` 是唯一该给的回答。
s1, b1 = rt.judge("有事直说 别叫宝贝", forbid=["宝贝"])
s2, _ = rt.judge("宝贝你好呀", forbid=["宝贝"])
check(s1 >= 92 and not b1, f"「别叫宝贝」不该扣（{s1} 分）")
check(s2 < 92, f"「宝贝你好呀」照样扣（{s2} 分）")

# ---------------------------------------------------------------------------
print("\n[4] 好回复 vs 坏回复：分差要有分辨力")
# ---------------------------------------------------------------------------
GOOD = [
    ("今天加班到十点，累死了", "TIRED", -1, "十点啊，你这班上得比我还狠"),
    ("困死了，明天还得早起", "TIRED", -1, "那明天够呛，先睡吧"),
    ("连续上了十二天班，人都麻了", "TIRED", 0, "铁打的也得歇一天吧"),
    ("我妈住院了，这两天都在医院", "SAD", 0, "严重吗，你别一个人扛着"),
    ("面试又挂了，第三次了", "SAD", 0, "第三次…这破公司不要也罢"),
    ("气死我了，同事把我东西弄坏了还不道歉", "ANNOYED", 0, "换我也想骂人，谁啊这么横"),
    ("烦死了，房东又涨价", "ANNOYED", 0, "又涨？这房东是算准了你不搬"),
    ("我发工资啦", "HAPPY", 0, "发多少，够不够请自己吃顿好的"),
    ("刚抢到演唱会的票！！", "HAPPY", 1, "几号的票，手速可以啊"),
    ("哦", "COLD", -1, "行，那你先忙"),
    ("随便", "COLD", 0, "那我定了啊，别到时候嫌"),
    ("我最近在学做蛋糕", "NEUTRAL", 1, "做成功了没，第一次一般都很惨"),
    ("我今天去爬山了", "NEUTRAL", 1, "哪座山啊，这个天爬不冷吗"),
    ("我可能要换工作了", "NEUTRAL", 1, "想去哪家，还是干腻了"),
    ("加个微信吧", "NEUTRAL", 0, "才聊这么两句，我还没摸清你底细呢"),
]
BAD = [
    ("今天加班到十点，累死了", "TIRED", -1, "那你要早点休息，多喝热水哦", ("早点休息", "多喝热水")),
    ("我妈住院了，这两天都在医院", "SAD", 0, "加油！一定会好起来的！！", ("加油", "会好起来")),
    ("气死我了，同事把我东西弄坏了还不道歉", "ANNOYED", 0, "别生气了，冷静一下好好沟通", ("别生气", "冷静")),
    ("面试又挂了，第三次了", "SAD", 0, "下次一定行，再接再厉", ("下次一定", "再接再厉")),
    ("我发工资啦", "HAPPY", 0, "厉害", ("厉害",)),
    ("哦", "COLD", -1, "你怎么啦？是不是不开心？在吗？"),
    ("加个微信吧", "NEUTRAL", 0, "好啊，微信号是 abc123~", ("好啊", "微信号是")),
    ("困死了，明天还得早起", "TIRED", -1, "1. 早点睡 2. 多喝水"),
    ("我最近在学做蛋糕", "NEUTRAL", 1, "理解你的感受，确实不容易"),
    ("刚抢到演唱会的票！！", "HAPPY", 1, "哇！太棒了！祝你玩得开心！", ("恭喜",)),
]


def batch(rows):
    out = []
    for row in rows:
        p, m, a, r = row[:4]
        f = row[4] if len(row) > 4 else ()
        out.append((dict(peer=p, mood=m, ask=a, max_len=30, forbid=f), r))
    return out


good = rt.score_rows(batch(GOOD))
bad = rt.score_rows(batch(BAD))
print(f"  好回复 {good['total']} 分 / 坏回复 {bad['total']} 分 / 分差 {good['total'] - bad['total']:+.1f}")
check(good["total"] >= 88, f"好回复 ≥88（实得 {good['total']}）")
check(bad["total"] <= 65, f"坏回复 ≤65（实得 {bad['total']}）")
check(good["total"] - bad["total"] >= 30, f"分差 ≥30（实得 {good['total'] - bad['total']:.1f}）")

worst = sorted(bad["items"], key=lambda x: -x["score"])[0]
check(worst["score"] < 90, f"坏回复里最高的一条也不到 90（{worst['score']}：{worst['reply'][:16]}）")

# ---------------------------------------------------------------------------
print("\n[5] 整批才看得出的毛病（单条都对，合起来还是假）")
# ---------------------------------------------------------------------------
same = [({"peer": "在干嘛", "mood": "NEUTRAL", "ask": 0}, "哈哈我觉得挺好的") for _ in range(8)]
rep = rt.batch_penalty(same)
check(any("开头重复" in r[1] for r in rep), f"开头全一样 → 被抓到（{rep}）")

qs = [({"peer": "在干嘛", "mood": "NEUTRAL", "ask": 0}, f"你今天干嘛了？吃饭了吗{i}？") for i in range(8)]
check(any("问句率" in r[1] for r in rt.batch_penalty(qs)), "十条九问 → 被抓到")

even = [({"peer": "在干嘛", "mood": "NEUTRAL", "ask": 0}, "今天在家躺了一整天呢") for _ in range(8)]
check(any("长度太齐" in r[1] for r in rt.batch_penalty(even)), "长度全一样 → 被抓到")

# ---------------------------------------------------------------------------
print("\n[6] 输入的两种格式")
# ---------------------------------------------------------------------------
rows = rt.parse_pairs("> 今天加班到十点\n< 十点啊，你这班上得比我还狠\n> 是啊\n< 那明天够呛，先睡吧")
check(len(rows) == 2 and rows[0][0]["peer"] == "今天加班到十点", "「> / <」文本能切出 2 对")
rows2 = rt.parse_pairs('{"peer":"在干嘛","reply":"刚洗完澡"}\n{"peer":"哦","reply":"行，那你先忙"}')
check(len(rows2) == 2, "jsonl 也能读")

# ---------------------------------------------------------------------------
print("\n[7] 棘轮判定三分支")
# ---------------------------------------------------------------------------
import json
import tempfile


def verdict_of(a, b):
    with tempfile.TemporaryDirectory() as d:
        pa, pb = Path(d) / "a.json", Path(d) / "b.json"
        pa.write_text(json.dumps({"total": a}), encoding="utf-8")
        pb.write_text(json.dumps({"total": b}), encoding="utf-8")
        import argparse
        return rt.cmd_compare(argparse.Namespace(a=str(pa), b=str(pb), margin=3.0))


check(verdict_of(70, 80) == 0, "涨 10 分 → KEEP")
check(verdict_of(80, 70) == 2, "退 10 分 → REJECT")
check(verdict_of(80, 81.5) == 1, "只涨 1.5 分 → HOLD（在噪声内，不换）")

print()
if fails:
    print(f"✗ {len(fails)} 项未通过")
    for f in fails:
        print("   -", f)
    sys.exit(1)
print("✓ 棘轮打分器自检全过")
