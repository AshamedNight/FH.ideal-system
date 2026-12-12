#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
「多发开场白 = 五格，但填几条发几条」的接线检查。

## 这条为什么需要单独判

`3 → 5` 是**最容易只改一半**的改动，而且三种漏法都不报错：

1. 只加输入框、没加存储 key → 第四、五格填进去，保存后**静默消失**。
   用户看到的是"我填了五条，它只发三条"，日志里一个字都没有。
2. 存储加了、`multiFilled` 却按固定 3 条切片 → 后两条永远发不出去（同上症状）。
3. 反过来也别扭：把五格**都**塞进队列（含空串）→ 变成"发五条，其中三条是空白"，
   比少发更糟 —— 会往对话框里推空消息。

所以「槽位数」和「实发条数」是两件事，判据必须分别咬住：
槽位数只有一个来源（`GREETING_MULTI_SLOTS`），实发条数由 `multiFilled` 过滤空行得出。
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")

CONFIG = os.path.join(J, "core", "AppConfig.kt")
SETTINGS = os.path.join(J, "ui", "SettingsActivity.kt")
ENGINE = os.path.join(J, "core", "llm", "ReplyEngine.kt")
IME = os.path.join(J, "ime", "AutoReplyImeService.kt")

fail = 0


def bad(msg):
    global fail
    fail += 1
    print("  FAIL " + msg)


def ok(msg):
    print("  ok   " + msg)


def read(p):
    if not os.path.exists(p):
        bad("文件不存在：" + os.path.relpath(p, ROOT))
        return ""
    with open(p, encoding="utf-8") as f:
        return f.read()


def slice_between(src, start, end):
    """从 start 切到 end（找不到 end 就切到文件尾）。

    不能用"大括号配对"取函数体：这几个属性/函数是 `get() = …` + `set { }`
    的写法，第一个 `{` 在 setter 上，配对回来只有 setter 那半截 ——
    判据就会把"getter 没读 M4"判成绿的（自测踩过）。
    """
    i = src.find(start)
    if i < 0:
        return ""
    j = src.find(end, i + len(start))
    return src[i:j if j > 0 else len(src)]


cfg = read(CONFIG)
sett = read(SETTINGS)
eng = read(ENGINE)
ime = read(IME)

print("== 1. 槽位数只此一份：GREETING_MULTI_SLOTS = 5 ==")
m = re.search(r"const val GREETING_MULTI_SLOTS\s*=\s*(\d+)", cfg)
if not m:
    bad("AppConfig 里没有 GREETING_MULTI_SLOTS —— UI / 存储 / 摘要各写各的数字，改一处漏两处")
elif int(m.group(1)) != 5:
    bad("GREETING_MULTI_SLOTS = %s，用户要的是五条" % m.group(1))
else:
    ok("GREETING_MULTI_SLOTS = 5")

print("== 2. 五个 key 都在，而且 getter / setter 一起覆盖 ==")
for i in range(1, 6):
    if 'KEY_GREETING_M%d = "greeting_multi_%d"' % (i, i) not in cfg:
        bad("缺 KEY_GREETING_M%d（第 %d 格填了也存不上）" % (i, i))

body = slice_between(cfg, "var greetingMultiLines: List<String>", "二次招呼话术库")
if not body:
    bad("找不到 greetingMultiLines 属性")
else:
    getter, _, setter = body.partition("set(value)")
    for i in range(1, 6):
        if "KEY_GREETING_M%d" % i not in getter:
            bad("getter 没读 M%d（这一格永远显示为空，用户以为没保存）" % i)
        if "KEY_GREETING_M%d" % i not in setter:
            bad("setter 没写 M%d（填了不落盘）" % i)
    if "getOrElse(4)" not in setter:
        bad("setter 没有第 5 格的默认值 —— 只填三格时第 4/5 格会写进旧值或崩")
    if "getOrElse(4)" in getter:
        bad("getter 里不该出现 getOrElse：它返回的就是定长列表")
    if fail == 0:
        ok("5 个 key · getter 读全 · setter 写全")

print("== 3. 设置页按 SLOTS 建框、按 SLOTS 读回：不许出现写死的 M1..M3 ==")
if "AppConfig.GREETING_MULTI_SLOTS" not in sett:
    bad("设置页没引用 SLOTS —— 数字抄成了 5，改槽位数时这一页会漏")
if 'textOf("greetingM$it")' not in sett:
    bad("保存时没按槽位循环读（漏一格 = 那一格填了保存后静默消失）")
if '"greetingM$i"' not in sett:
    bad("建框时没按槽位循环建（少一格 = 用户没有第四、五格可填）")
# 反向特征：曾经写死的三格清单
if re.search(r'listOf\(\s*textOf\("greetingM1"\)[^)]*greetingM3"\)', sett):
    bad("保存那段还是写死的 M1..M3 —— 后两格填了不会存")
if "multiFilled" in sett and "isNotBlank()" not in sett:
    bad("摘要/直播状态没按「真的填了几条」算，会说「五条」而实际只发两条")
if fail == 0:
    ok("建框/存盘/摘要三处都跟着 SLOTS 走")

print("== 4. 实发条数 = 滤掉空行后的条数（填几条发几条） ==")
mf = slice_between(eng, "private fun multiFilled(", "private fun pickRejoinGreeting(")
if not mf:
    bad("ReplyEngine 里找不到 multiFilled")
else:
    if "filter { it.isNotEmpty() }" not in mf:
        bad("multiFilled 没滤空行 —— 空格子会变成一条空消息填进输入框")
    if re.search(r"\.take\(\s*3\s*\)|\[0\]\s*\+\s*\[1\]\s*\+\s*\[2\]", mf):
        bad("multiFilled 还在按 3 条切片 —— 第 4/5 条永远发不出去")
    if "greetingMultiLines" not in mf:
        bad("multiFilled 没读配置")
    if "mapNotNull" not in mf:
        bad("multiFilled 没滤「填不上」的条目（{昵称} 没读到就会把花括号发出去）")
    if all(x in mf for x in ("filter { it.isNotEmpty() }", "mapNotNull", "greetingMultiLines")):
        ok("滤空行 + 滤填不上 + 不切片")

# 单条时 parts 留空走单条老路；多条才进队列 —— 这条不看条数，看的是"空串不能进队列"
gd = slice_between(eng, "val filled = multiFilled(peer, echo)", "pickGreeting(greetings")
if gd:
    if "if (filled.isEmpty())" in gd or "filled.isNotEmpty()" in gd:
        ok("整组填不上时退回库/模型（不硬发空白）")
    gap = eng.find("greetingTotal = filled.size")
    if gap < 0:
        bad("greetingTotal 不是 filled.size —— 续发游标会按槽位数算，补到空格子上去")

print("== 5. 输入法面板那条路也认同样的条数 ==")
if "greetingMultiLines" not in ime:
    bad("输入法「用开场白」没读同一份配置")
else:
    seg = ime[ime.find("cfg.greetingMultiLines"):]
    seg = seg[:600]
    if "filter { it.isNotEmpty() }" not in seg:
        bad("输入法这条路没滤空行 —— 面板会把子虚乌有的一条写进框")
    else:
        ok("输入法按同一份列表过滤")

print()
if fail:
    print("开场白槽位判据未通过 %d 项" % fail)
    raise SystemExit(1)
print("开场白槽位判据通过")
