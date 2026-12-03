#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""网页工坊与命令行工具的判据同步检查。

## 为什么需要它

`tools/persona_studio.html` 里有一份判据（六维口径、情绪词表、破功词表、几个阈值），
它是 `tools/voice_profile.py` 的浏览器端复刻 —— 因为网页拿不到 Kotlin 源码，只能写死。

写死的东西一定会漂。而这里漂了不会报错，只会出现最难查的一类问题：
**同一个改动，网页说绿、命令行说红**。人就会开始怀疑两边都不准，最后一个都不用了。

所以这条检查只做一件事：把网页里的常量抠出来，和 Python 从 .kt 抽出来的值逐项比。
比不过就红，红了就必须改 —— 这正是"改一处要改两处"变成机器保证的地方。

## 不比什么

- **正则的字面量**。网页里 `LIST_MARKER` 写成 `(^|\\n)` 是因为 JS 没有 Python 那种
  `(?m)` 内联标志，一个用模式标志、一个用分组，语义等价但字面不同。比字面量会误报。
  非要比就得写一个正则等价判定器 —— 那个东西本身会比被检查的代码更容易出错。
  所以只比词表和数字，正则靠"两边都从 .kt 抽/都对着同一份源码写"这条约束。
- **排序与格式**。词表按集合比。顺序在这两处都不影响结果（都是 any/in 判定）。

## 用法

    python tools/verify_studio_sync.py        # precheck 会调它
"""

import importlib.util
import io
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
STUDIO = ROOT / "tools" / "persona_studio.html"

spec = importlib.util.spec_from_file_location("vp", ROOT / "tools" / "voice_profile.py")
vp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vp)

fails = []


def check(ok, msg):
    print(("  ok   " if ok else "  FAIL ") + msg)
    if not ok:
        fails.append(msg)


def read_html():
    with io.open(STUDIO, "r", encoding="utf-8") as f:
        src = f.read()
    # **必须先剥注释**。第一版直接正则找 `MAX_CHARS\s*=\s*(\d+)`，命中的是我写在
    # 说明注释里的「MAX_CHARS   = 35」，于是把代码里的值改成 40 它也照样报 ok ——
    # 一个假绿灯，比没有检查更糟。
    src = re.sub(r"/\*[\s\S]*?\*/", "", src)
    return re.sub(r"//[^\n]*", "", src)


JS_STR = re.compile(r'"([^"]*)"')


def js_array(src, name):
    """抽 `const NAME = [ "a", "b" ];`。抽不到返回 None，由调用方判失败。"""
    m = re.search(r"const\s+" + name + r"\s*=\s*\[([\s\S]*?)\]", src)
    return JS_STR.findall(m.group(1)) if m else None


def js_set(src, name):
    """抽 `const NAME = new Set([...]);`"""
    m = re.search(r"const\s+" + name + r"\s*=\s*new\s+Set\(\[([\s\S]*?)\]\)", src)
    return JS_STR.findall(m.group(1)) if m else None


def js_int(src, name):
    m = re.search(r"\b" + name + r"\s*=\s*(\d+)\b", src)
    return int(m.group(1)) if m else None


def js_ints(src, name):
    m = re.search(r"\b" + name + r"\s*=\s*\[([\d,\s]+)\]", src)
    return sorted(int(x) for x in re.findall(r"\d+", m.group(1))) if m else None


def js_object_arrays(src, name, keys):
    """抽 `const NAME = { K1:[...], K2:[...] };`"""
    m = re.search(r"const\s+" + name + r"\s*=\s*\{([\s\S]*?)\n\};", src)
    if not m:
        return None
    body = m.group(1)
    out = {}
    for k in keys:
        km = re.search(r"\b" + k + r"\s*:\s*\[([\s\S]*?)\]", body)
        if not km:
            return None
        out[k] = JS_STR.findall(km.group(1))
    return out


def main():
    src = read_html()
    rules = vp.load_rules()

    print("[1] 阈值：网页写死的数字 vs 脚本从 Kotlin 抽的值")
    check(js_int(src, "MAX_CHARS") == rules["max_chars"],
          "MAX_CHARS = %s（AppConfig 的 maxReplyChars 是 %s）"
          % (js_int(src, "MAX_CHARS"), rules["max_chars"]))
    check(js_ints(src, "EMOJI_BANDS") == rules["emoji_bands"],
          "EMOJI_BANDS = %s（Persona 的分档是 %s）"
          % (js_ints(src, "EMOJI_BANDS"), rules["emoji_bands"]))
    check(js_int(src, "EMOTION_CUT") == rules["emotion_cut"],
          "EMOTION_CUT = %s（Persona 的阈值是 %s）"
          % (js_int(src, "EMOTION_CUT"), rules["emotion_cut"]))
    check(js_int(src, "COLD_MAX") == rules["moods"]["cold_max"],
          "COLD_MAX = %s（Emotion 的长度判据是 %s）"
          % (js_int(src, "COLD_MAX"), rules["moods"]["cold_max"]))

    print("\n[2] 情绪词表：少一个词，网页就把一条示范归到别的档")
    got = set(js_array(src, "NEEDS_COMFORT") or [])
    want = set(rules["moods"]["needs_comfort"])
    check(got == want, "NEEDS_COMFORT = %s" % sorted(got) if got == want
          else "NEEDS_COMFORT 不一致：网页 %s / Kotlin %s" % (sorted(got), sorted(want)))

    table = js_object_arrays(src, "MOOD_TABLE", ["SAD", "ANNOYED", "TIRED", "HAPPY"])
    if table is None:
        check(False, "MOOD_TABLE 抽不出来（网页里的写法变了？）")
    else:
        for k in ("SAD", "ANNOYED", "TIRED", "HAPPY"):
            # Python 那边的键带 _WORDS 后缀（它是按 Kotlin 里的字段名抽的）
            a, b = set(table[k]), set(rules["moods"]["table"][k + "_WORDS"])
            if a == b:
                check(True, "MOOD_TABLE.%s %d 条" % (k, len(a)))
            else:
                check(False, "MOOD_TABLE.%s 不一致：网页多 %s / 少 %s"
                      % (k, sorted(a - b), sorted(b - a)))

    cold = set(js_set(src, "COLD_WHOLE") or [])
    check(cold == set(rules["moods"]["cold"]),
          "COLD_WHOLE %d 条" % len(cold) if cold == set(rules["moods"]["cold"])
          else "COLD_WHOLE 不一致：网页多 %s / 少 %s"
               % (sorted(cold - set(rules["moods"]["cold"])),
                  sorted(set(rules["moods"]["cold"]) - cold)))

    print("\n[3] 破功词表：网页这边的用途是提醒「这条示范真机会被打回」")
    tags = js_array(src, "OOC_TAGS")
    if tags is None:
        check(False, "OOC_TAGS 抽不出来")
    else:
        a, b = set(tags), set(rules["ooc"]["tags"])
        if a == b:
            check(True, "OOC_TAGS %d 条，与 ReplyEngine 的 tags 一致" % len(a))
        else:
            check(False, "OOC_TAGS 不一致：网页多 %s / 少 %s"
                  % (sorted(a - b), sorted(b - a)))

    print("\n[4] 网页里确实用上了这些常量（不是抽了没用）")
    for name in ("MAX_CHARS", "EMOJI_BANDS", "EMOTION_CUT", "COLD_MAX",
                 "NEEDS_COMFORT", "MOOD_TABLE", "COLD_WHOLE", "OOC_TAGS"):
        uses = len(re.findall(r"\b" + name + r"\b", src))
        check(uses >= 2, "%s 出现 %d 次（声明 + 至少一处使用）" % (name, uses))

    print()
    if fails:
        print("✗ %d 项未通过 —— 网页与命令行会给出不同结论" % len(fails))
        for f in fails:
            print("   -", f)
        return 1
    print("✓ 网页工坊与 voice_profile.py 判据一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
