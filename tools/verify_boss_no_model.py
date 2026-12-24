#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「BOSS 限制模型调用」+「全开不再关掉已开项」的接线检查（2026-12-15）。

## 为什么需要它

这两件事坏起来都不崩、也不报错：

1. **限制模型调用**（Feature.BOSS_NO_MODEL，BOSS 组，随整套默认关）
   - 它是"BOSS 里模型一次都不调"的硬闸：模型写的是陪聊风格，放进招聘场景不合适，
     BOSS 只用固定话术（开场白 / 二次招呼 / 固定回复库）。
   - 常见的错法：闸门写成单参 `feature(...)`（别的平台也被禁模型）；闸门放在
     `client.chat(...)` 之后（模型已经发出去了才拦）；固定在话术库块之前
     （开场白/固定回复反而失效）；开关默认开（整套没开却被单独打开）。
   - 走到闸门时固定话术没命中 / 库空 → 必须返回 Blocked（这一轮不回），不能静默走模型。

2. **点「全开」不再关掉已经打开的 BOSS 项 / 全自动演示**
   - 旧实现 `applyPreset(ALL)` 对 `actsForYou` 项写死 false，用户特意开着的
     「搜索并打招呼 / 换微信 / 全自动演示」被一键关掉，按钮还叫"全开"。
   - 新规则：`Preset.ALL` 对 `actsForYou` 项保持用户当前值（不打开关着的，也不关掉开着的）；
     其它两档仍是"收起来"。界面高亮必须用 `presetMatches`，否则全开永远不高亮。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")


def path(*parts):
    return os.path.join(J, *parts)


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


FEAT = read(path("core", "Features.kt"))
ENG = read(path("core", "llm", "ReplyEngine.kt"))
FLOW = read(path("core", "guard", "ReplyFlow.kt"))
SET = read(path("ui", "SettingsActivity.kt"))
PLUG = read(path("ui", "PluginsActivity.kt"))

fails = []


def check(cond, msg):
    if cond:
        print("  ok   " + msg)
    else:
        fails.append(msg)
        print("  FAIL " + msg)


def seg(text, anchor, span=900):
    i = text.find(anchor)
    return "" if i < 0 else text[i:i + span]


def between(text, a, b):
    i = text.find(a)
    if i < 0:
        return ""
    j = text.find(b, i + len(a))
    return "" if j < 0 else text[i + len(a):j]


print("[1] 插件项：BOSS 组、随整套默认关、不是 actsForYou")
m = re.search(r"\n    BOSS_NO_MODEL\(\n(.*?)\n    \),", FEAT, re.S)
blk = m.group(1) if m else ""
check(bool(blk), "Features.kt 里有 BOSS_NO_MODEL 项")
check('"boss_no_model"' in blk and "FeatureGroup.BOSS" in blk,
      "id 是 boss_no_model 且属于 BOSS 组（id 发布后不可改）")
check("onByDefault = false" in blk,
      "显式 onByDefault = false —— 属于 BOSS 整套，新装默认关")
check("actsForYou" not in blk,
      "不是 actsForYou —— 它只是关掉模型，不会替用户对外做动作")
check("默认全关" in FEAT and "com.hpbr.bosszhipin" in FEAT and "一个总开关" in FEAT,
      "组说明写明只对 BOSS 生效、整套默认全关、插件页一个总开关")
check("Preset.ALL -> !f.actsForYou" in FEAT,
      "「全开」仍不顺手打开 actsForYou 项（默认关的危险项不能被预设打开）")
# 2026-12-23：原来这条断言是「源码里有 if (g == FeatureGroup.BOSS) root.addView(...)」，
# 但那行恰好写进了 items.forEach 里 —— 断言绿着、页面上 BOSS 卡画 5 遍（审阅 0-3）。
# 现在改成：groupCard 必须在循环**外面**（when 分支），forEach 里只剩 featureCard。
_gc_loop = re.search(r"items\.forEach \{(.*?)\n            \}", PLUG, re.S)
check(_gc_loop is not None and "groupCard(" not in _gc_loop.group(1),
      "groupCard 不在 items.forEach 循环里（否则 BOSS 5 项会画 5 张一样的卡）")
check("when (g) {" in PLUG and "FeatureGroup.BOSS, FeatureGroup.WUBA -> root.addView(groupCard(g, items))" in PLUG,
      "插件页 BOSS / 58 组在循环外各画一个整套开关卡（不再让人挨个点）")
check("else -> items.forEach { root.addView(featureCard(it)) }" in PLUG,
      "普通组才逐项画 featureCard")
gc = between(PLUG, "private fun groupCard", "private fun featureCard")
check("val onCount = items.count { Features.isOn(this, it) }" in gc
      and "val allOn = onCount == items.size" in gc
      and "val target = !allOn" in gc
      and "Features.setGroup(this@PluginsActivity, g, target)" in gc,
      "总开关：按整组全开/未全开取反，一次 setGroup 开关整套")
check("部分开" in gc and "onCount > 0" in gc,
      "部分开着时显示「部分开」，点一下补齐成整套开")

print("\n[2] 引擎硬闸：固定话术之后、模型调用之前、按平台算")
i_pick = ENG.find("pickFixedReply(fixed, peer, echo)")
i_gate = ENG.find("if (config.featureOn(Feature.BOSS_NO_MODEL, pkg)) {")
i_client = ENG.find("val client = LlmClient(")
i_chat = ENG.find("client.chat(")
check(i_gate > 0 and "config.featureOn(Feature.BOSS_NO_MODEL, pkg)" in ENG,
      "闸门条件走 featureOn(Feature.BOSS_NO_MODEL, pkg)（按平台作用域算）")
check("config.feature(Feature.BOSS_NO_MODEL)" not in ENG,
      "引擎里没有单参 feature(BOSS_NO_MODEL)（那会让别的平台也被禁模型）")
check(0 < i_pick < i_gate,
      "闸门排在固定话术（开场白/二次招呼/固定回复库）之后 —— 固定话术照常先命中")
check(i_gate < i_client and i_gate < i_chat,
      "闸门排在建 client / 调 client.chat 之前 —— 模型一次都不会请求")
gate_after = seg(ENG, "if (config.featureOn(Feature.BOSS_NO_MODEL, pkg)) {", 500)
check(re.search(r"if \(config\.featureOn\(Feature\.BOSS_NO_MODEL, pkg\)\) \{\s*\n"
                r"\s*return Result\.Blocked\(", gate_after) is not None,
      "固定话术没命中时直接返回 Blocked（这一轮不回，不退回模型）")
check("不调模型" in gate_after and "固定回复库" in gate_after,
      "拦下原因写清是「限制模型调用开着 / 只用固定回复库」")
check("fun generate(" in ENG and re.search(r"fun generate\((.*?)pkg:\s*String", ENG, re.S),
      "generate 仍收 pkg 参数（刹车靠它判断是不是 BOSS）")
check("pkg = pkg" in FLOW,
      "ReplyFlow 把真实包名原样传给 generate（中途丢了 = 刹车永远不生效）")
check("is ReplyEngine.Result.Blocked ->" in FLOW and "result.reason" in seg(FLOW, "is ReplyEngine.Result.Blocked ->", 300),
      "Blocked 的原因会写进判定链日志（用户能看到为什么不回）")

print("\n[3] 设置页：文案 / 状态 / 摘要都说真话")
check("if (config.feature(Feature.BOSS_NO_MODEL))" in SET,
      "固定回复库为空的提示会按「限制模型调用」是否开着分叉（不再一律说仍走模型）")
check("「限制模型调用」也开着，BOSS 里这一轮直接不回" in SET,
      "库空 + 限制开着时明确说「这一轮直接不回（不会走模型）」")
check("限制模型调用" in seg(SET, "固定回复（不调模型）", 2400),
      "固定回复段说明里提到限制模型调用（用户知道模型被谁关了）")
guard_seg = between(SET, "val bossNoModelOn", "val modelGuard")
model_guard = seg(SET, "val modelGuard", 400)
check("config.feature(Feature.BOSS_NO_MODEL)" in guard_seg
      and "不调模型" in model_guard and "允许调模型" in model_guard,
      "摘要的「BOSS 限制」行按插件状态分两态")
check('"BOSS 限制" to modelGuard' in SET,
      "摘要列表里真的有「BOSS 限制」这一行")

print("\n[4] 「全开」不再关掉已经打开的 BOSS / 演示")
check("fun setGroup(ctx: Context, group: FeatureGroup, on: Boolean)" in FEAT
      and "Feature.values().filter { it.group == group }.forEach { set(ctx, it, on) }" in FEAT,
      "Features.setGroup 一次开关整组（插件页 BOSS 总开关走这里）")
check(re.search(r"fun presetKeeps\(p: Preset, f: Feature\): Boolean =\s*\n?\s*p == Preset\.ALL && \(f\.actsForYou \|\| f\.group == FeatureGroup\.BOSS\)",
                FEAT) is not None,
      "presetKeeps 对 Preset.ALL 同时保留 actsForYou 与整个 BOSS 组（不会只开 BOSS 的半个）")
ap = between(FEAT, "fun applyPreset", "fun reset")
check("val before = cache ?: load(ctx)" in ap,
      "applyPreset 先取当前开关状态（不取 = 没东西可保留）")
check("if (presetKeeps(p, f)) before[i] else presetOn(p, f)" in ap,
      "applyPreset 对 actsForYou 保留原值：已开的不关、关着的不开")
pm = between(FEAT, "fun presetMatches", "fun applyPreset")
check("presetKeeps(p, f)" in pm and "isOn(ctx, f) == presetOn(p, f)" in pm,
      "presetMatches 把预设保留的项排除在比较外（否则全开永远不高亮）")
check("Features.presetMatches(this, p)" in PLUG,
      "插件页 chip 高亮走 presetMatches（不再直接比 presetOn）")
check("Features.presetMatches(this@PluginsActivity, p)" in PLUG,
      "插件页说明文字也走 presetMatches")
check("Features.presetOn" not in PLUG,
      "插件页不再直接拿 presetOn 比当前状态（会显示成「自己调过的配置」）")

print("\n[5] 逻辑复刻：全开只开不关，日常/基础照旧收起来")
DANGER = {"demo", "boss_search", "exchange_ask", "exchange_accept"}
ALL_ITEMS = [
    # (name, group, on_by_default, acts_for_user)
    ("greeting", "REPLY", True, False),
    ("demo", "DEBUG", False, True),
    ("boss_no_model", "BOSS", False, False),
    ("fixed_reply", "BOSS", False, False),
    ("exchange_ask", "BOSS", False, True),
    ("exchange_accept", "BOSS", False, True),
    ("boss_search", "BOSS", False, True),
]


def preset_on(p, name, group, on_default, acts):
    if p == "MINIMAL":
        return name in ("greeting", "ask", "voice_text")
    if p == "DAILY":
        return group != "DEBUG" and on_default and not acts
    return not acts


def preset_keeps(p, acts, group):
    return p == "ALL" and (acts or group == "BOSS")


def apply(state, p):
    out = {}
    for name, group, on_default, acts in ALL_ITEMS:
        out[name] = state.get(name, on_default) if preset_keeps(p, acts, group) \
            else preset_on(p, name, group, on_default, acts)
    return out


def matches(state, p):
    return all(preset_keeps(p, acts, group) or state.get(name, on_default) == preset_on(p, name, group, on_default, acts)
               for name, group, on_default, acts in ALL_ITEMS)


before = {"greeting": False, "demo": True, "boss_search": True, "exchange_accept": False,
          "exchange_ask": False, "fixed_reply": False, "boss_no_model": True}
after_all = apply(before, "ALL")
check(after_all["demo"] is True and after_all["boss_search"] is True,
      "复刻：已打开的演示、搜索并打招呼点「全开」后仍保持打开")
check(after_all["exchange_accept"] is False and after_all["exchange_ask"] is False,
      "复刻：关着的危险项点「全开」不会被打开（底线还在）")
check(after_all["greeting"] is True,
      "复刻：普通项点「全开」照常打开")
check(after_all["fixed_reply"] is False and after_all["boss_no_model"] is True,
      "复刻：BOSS 整套保持原样（「全开」不单独开关其中半个）")
check(matches(after_all, "ALL"), "复刻：此时「全开」高亮成立（不会被判成自己调过的配置）")
after_daily = apply(after_all, "DAILY")
check(all(after_daily[k] is False for k in DANGER),
      "复刻：点「日常」仍把危险项全部收起来（演示/换微信/搜索都关）")
check(after_daily["fixed_reply"] is False and after_daily["boss_no_model"] is False,
      "复刻：「日常」不会顺手打开 BOSS 整套里的任何一项")
after_min = apply(after_all, "MINIMAL")
check(after_min["greeting"] is True and after_min["boss_no_model"] is False,
      "复刻：「基础」只留三样，其余（含限制项）关掉")

print()
if fails:
    print("%d 项不通过。" % len(fails))
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("BOSS 限制模型调用 / 全开保留已开项 接线全部通过。")
