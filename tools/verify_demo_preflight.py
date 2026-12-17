#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""演示启动预检：缺哪一步要说成「去哪点哪个开关」（2026-12-17）。

## 为什么补这一组判据

真机现象：用户在插件页点了「全开」，再去 58 / BOSS 点演示，仍然被拦下：

  · 58：没有一个平台能自动读会话（缺 message 选择器，或只支持剪贴板交付）
  · BOSS：发送键定位不了：BOSS直聘 既没配 send，也没配 sendEdgeTap / sendTapOffset

两句都是假线索：58 压根不读会话（只走搜索并投递），BOSS 的 message 是配好的。
真因是「全开」预设**故意不打开** actsForYou 项 —— BOSS / 58 两组的整套开关和
「全自动演示」都得在插件页单独点；两组没开时，设置页连「BOSS / 58 搜索关键词」
输入框都不显示。判据守三件事：

  1. demoPreflight 碰到搜索模式的平台，走 demoBlockReason 给出具体缺步，
     不再只丢通用结论；
  2. demoBlockReason 对 com.wuba / com.hpbr.bosszhipin 分别指到
     「插件页 → X（整套开关）」和「设置 → BOSS / 58 搜索关键词」；
  3. 插件页「全开」的 toast 明说会替你出手的项保持原样、要单独点开。
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JAVA = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply")
CAP = os.path.join(JAVA, "app", "capture", "CaptureService.kt")
PLUG = os.path.join(JAVA, "app", "ui", "PluginsActivity.kt")
FEAT = os.path.join(JAVA, "app", "core", "Features.kt")

fails: list[str] = []


def check(ok: bool, msg: str) -> None:
    print(("  ok   " if ok else "  FAIL ") + msg)
    if not ok:
        fails.append(msg)


def read(p: str) -> str:
    return open(p, encoding="utf-8").read() if os.path.exists(p) else ""


def between(src: str, start: str, end: str, what: str) -> str:
    i = src.find(start)
    if i < 0:
        check(False, "找不到 %s 的起点 %r" % (what, start[:40]))
        return ""
    j = src.find(end, i + len(start))
    if j < 0:
        check(False, "找不到 %s 的终点 %r" % (what, end[:40]))
        return ""
    return src[i:j]


cap = read(CAP)
plug = read(PLUG)
feat = read(FEAT)

# ---------------------------------------------------------------------------
print("[1] demoPreflight：搜索模式平台走具体缺步，不再只给通用结论")
# ---------------------------------------------------------------------------
pf = between(cap, "private fun demoPreflight", "fun startDemo(", "demoPreflight")
check("val blockedReasons = profiles.filter" in pf,
      "预检先收集「跑不了的目标平台」的具体原因（blockedReasons）")
check("demoBlockReason(cfg, it)" in pf,
      "预检调用 demoBlockReason 取每个平台缺的那一步")
check("if (blockedReasons.isNotEmpty()) {" in pf
      and "blockedReasons.forEach { problems.add(it) }" in pf,
      "全平台都不可用时优先输出具体原因，而不是笼统的「没有一个平台能自动读会话」")
check("val sendReasons = cannotSend.mapNotNull { demoBlockReason(cfg, it) }.distinct()" in pf,
      "发送键定位不了时也先按平台给出具体缺步（sendReasons）")
check("if (sendReasons.isNotEmpty() || blockedReasons.isNotEmpty()) {" in pf,
      "sendReasons / blockedReasons 非空时替换掉通用「发送键定位不了」")
check("blockedReasons.filter { it !in sendReasons }.forEach { problems.add(it) }" in pf,
      "另一个跑不了的目标平台（如 58 被挡）也要一并列出来，别修完 BOSS 才看到 58")
check("没有一个平台能自动读会话（缺 message 选择器，或只支持剪贴板交付）" in pf,
      "通用兜底句仍保留（真没登记字段时间 message 时还要用）")
check("发送键定位不了：" in pf,
      "通用「发送键定位不了」兜底保留（非搜索模式且三样都没有时用）")
check(pf.find("val blockedReasons") < pf.find("if (usable.isEmpty())"),
      "blockedReasons 在 usable.isEmpty() 之前算好（否则第一分支拿不到具体原因）")

# ---------------------------------------------------------------------------
print("[2] demoBlockReason：BOSS / 58 分别指到该点的开关")
# ---------------------------------------------------------------------------
dbr = between(cap, "private fun demoBlockReason", "\n    /**\n     * 开始全自动演示", "demoBlockReason")
check('"com.wuba" -> Feature.WUBA_SEARCH' in dbr,
      "com.wuba 对应 Feature.WUBA_SEARCH")
check('"com.hpbr.bosszhipin" -> Feature.BOSS_SEARCH' in dbr,
      "com.hpbr.bosszhipin 对应 Feature.BOSS_SEARCH")
check("去 插件页 → $name 点一下整套开关" in dbr and "「$name（整套开关）」还没点开" in dbr,
      "整套开关没开时直接指向「插件页 → X（整套开关）」")
check("「全开」预设故意不打开它" in dbr,
      "顺带说明「全开」为什么没打开它（否则用户以为全开是坏的）")
check("「BOSS / 58 搜索关键词」是空的 —— 先填至少一个关键词" in dbr,
      "插件开了但关键词空时，指向设置页的关键词输入框")
check("只支持剪贴板交付，演示不会替它读会话" in dbr,
      "剪贴板交付的平台单独说清")
check("没配 message 选择器" in dbr and "feat == null" in dbr,
      "非搜索平台没配 message 时才归到 message 选择器问题")
check("return null" in dbr,
      "查不出配置问题时返回 null，回落到原来的通用判据")

# ---------------------------------------------------------------------------
print("[3] 插件页「全开」toast 明说不打开会替你出手的项")
# ---------------------------------------------------------------------------
check("p == Features.Preset.ALL" in plug,
      "toast 的额外说明只在「全开」出现（其它预设关掉危险项是预期行为）")
check("BOSS 直聘 / 58 同城 整套开关与全自动演示保持原样，要用请在下面单独点开" in plug,
      "「全开」后的 toast 明说要单独点开 BOSS / 58 整套开关与全自动演示")

# ---------------------------------------------------------------------------
print("[4] 依赖前提：这两项确实是 actsForYou，「全开」本来就不打开")
# ---------------------------------------------------------------------------
def feature_block(name: str) -> str:
    i = feat.find(name + "(")
    if i < 0:
        return ""
    j = feat.find("    ),", i)
    return feat[i:j] if j > 0 else feat[i:i + 800]


_boss = feature_block("BOSS_SEARCH")
_wuba = feature_block("WUBA_SEARCH")
check("actsForYou = true" in _boss, "BOSS_SEARCH 是 actsForYou（全开不会打开）")
check("actsForYou = true" in _wuba, "WUBA_SEARCH 是 actsForYou（全开不会打开）")
check("onByDefault = false" in _boss and "onByDefault = false" in _wuba,
      "两项都出厂关（必须由用户单独点开）")

print()
if fails:
    print("演示预检指路判据未通过：%d 项" % len(fails))
    sys.exit(1)
print("演示预检指路判据全部通过。")
sys.exit(0)
