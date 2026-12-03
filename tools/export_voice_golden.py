#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把内置人设的「声音指标」算成一份基线，供 **手机端自对账** 用。

## 为什么需要这么个东西

声音体检已经在三处实现了：这里是 Python（PC 上跑）、persona_studio.html 里是 JS、
App 里是 Kotlin。三份必然漂 —— 而漂了不报错，只会出现「网页说绿、手机说红」，
然后三边都不被信任。

治漂一般靠单元测试，但这个项目本机**没有 JDK**，Kotlin 一行都编译不了。
所以退一步：让 App 自己把算出来的数和这里的基线比一遍，在手机上直接显示
「与命令行一致 / 不一致（App 12.7 vs 基线 12.6）」。

这不是测试的替代品，但它有个测试没有的好处：**用户点一下就能看到**，
不需要有人记得去跑 CI。

## 谁是真源

App 那份是。它直接调 `Emotion.moodOf()` 和 `oocOf()`，而这里是从 .kt 源码
正则抽词表再复刻判定 —— 抽错了就假绿（`verify_studio_sync.py` 第一版就是这么
骗了自己一次：读到了注释里的常量）。所以对账不一致时，**先怀疑这份基线**。

## 用法

    python tools/export_voice_golden.py            # 重新生成基线
    python tools/export_voice_golden.py --check    # 只校验基线有没有过期（precheck 用）
"""

import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import voice_profile as vp  # noqa: E402


OUT = os.path.join(vp.ROOT, "app", "src", "main", "assets", "voice_golden.json")

# 情绪档位的展示顺序，和体检报告里一致
MOOD_ORDER = ["TIRED", "ANNOYED", "SAD", "HAPPY", "COLD", "NEUTRAL"]


def r2(x):
    return round(float(x), 2)


def one(path, rules):
    with io.open(path, "r", encoding="utf-8") as f:
        persona = json.load(f)
    lines = vp.samples_of(persona)
    d = vp.six_dims(lines) if lines else None
    if d is None:
        return None

    burst = vp.burst_stats(persona)

    # few_shot 按对方那句话的情绪分桶 —— 和体检 [3] 段同一套判据
    buckets = {}
    for e in persona.get("few_shot") or []:
        key = vp.mood_of(e.get("q", ""), rules["moods"])
        buckets[key] = buckets.get(key, 0) + 1

    dirty = sum(1 for x in lines if vp.ooc_reasons(x, rules["ooc"]))

    return {
        "samples": d["n"],
        "len_mean": r2(d["len_mean"]),
        "len_median": d["len_median"],
        "len_p90": d["len_p90"],
        "len_max": d["len_max"],
        "q_pct": r2(d["q_pct"]),
        "mood_per100": r2(d["mood_per100"]),
        "emoji_pct": r2(d["emoji_pct"]),
        "exclaim_pct": r2(d["exclaim_pct"]),
        "wave_pct": r2(d["wave_pct"]),
        "ellipsis_pct": r2(d["ellipsis_pct"]),
        "period_pct": r2(d["period_end_pct"]),
        "burst_single_pct": r2(burst["single_pct"]) if burst else None,
        "burst_max_run": burst["max_run"] if burst else None,
        "moods": {k: buckets[k] for k in MOOD_ORDER if k in buckets},
        "ooc_dirty": dirty,
    }


def build():
    rules = vp.load_rules()
    out = {}
    for path in sorted(vp.glob.glob(os.path.join(vp.PERSONA_DIR, "*.json"))):
        with io.open(path, "r", encoding="utf-8") as f:
            name = (json.load(f).get("name") or "").strip()
        if not name:
            raise SystemExit("%s 没有 name 字段，没法做基线键" % os.path.basename(path))
        row = one(path, rules)
        if row is None:
            continue
        out[name] = row
    return out


def render(data):
    doc = {
        "_note": (
            "声音指标基线，由 tools/export_voice_golden.py 生成，别手改。"
            "App 的「声音体检」会拿它和自己算的数对账；不一致时先怀疑这份基线"
            "（它是从 .kt 源码正则抽词表复刻的，App 那份调的是真函数）。"
        ),
        "max_chars": vp.load_rules()["max_chars"],
        "personas": data,
    }
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


def main(argv):
    data = build()
    text = render(data)

    if "--check" in argv:
        if not os.path.exists(OUT):
            print("基线不存在：%s" % OUT)
            print("跑一次 python tools/export_voice_golden.py 生成它。")
            return 1
        with io.open(OUT, "r", encoding="utf-8") as f:
            old = json.load(f)
        if old.get("personas") != data:
            print("基线已过期 —— 内置人设或判据变了，手机端会对不上账：")
            for name in sorted(set(list(old.get("personas", {})) + list(data))):
                a = old.get("personas", {}).get(name)
                b = data.get(name)
                if a == b:
                    continue
                if a is None:
                    print("  + %s（基线里没有）" % name)
                elif b is None:
                    print("  - %s（已删除）" % name)
                else:
                    diff = [k for k in b if a.get(k) != b.get(k)]
                    print("  ~ %s：%s" % (name, " / ".join(diff)))
            print("跑一次 python tools/export_voice_golden.py 更新。")
            return 1
        print("声音基线：%d 份人设，与当前判据一致" % len(data))
        return 0

    with io.open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print("已写入 %s（%d 份人设）" % (os.path.relpath(OUT, vp.ROOT), len(data)))
    for name, row in data.items():
        print("  %-12s 样本 %d  均长 %.1f  p90 %d  问句 %.0f%%  破功 %d"
              % (name, row["samples"], row["len_mean"], row["len_p90"],
                 row["q_pct"], row["ooc_dirty"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
