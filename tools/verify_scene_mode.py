#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""D1 场景模式独立判据：场景从「贴在风格页第 2 行」拆成独立页签之后，整套接缝不许走散。

为什么单独一个 verify（而不是继续塞在 verify_talk_style.py 第 7 节）：
  verify_talk_style 判的是「表 / 配置 / 引擎尾巴 / 两处 UI 都按 SceneMode.ALL 生成」；
  这一份判的是 D1 这次改动的**结构**：面板四页签的顺序、页号与提示语的对应、
  设置页把场景提到常驻区、以及「旧页号不会越界」。

判据（任何一条红了都说明 D1 接缝断了）：
  1. 输入法面板 4 个页签：回复(0) / 场景(1) / 风格(2) / 话题(3)，顺序与 showPage(n) 一致；
  2. SlidePager 按同样顺序装 4 页（pageReply / pageScene / pageStyle / pageTopics），
     且 pageScene 在 pageStyle 之前；
  3. pageScene 只放场景：用 SceneMode.ALL 生成、不写死场景名、不混入风格/时段 chip；
  4. 风格页不再塞场景（防止两处都留一份、以后改一处漏一处）；
  5. 页号范围：AppConfig.imePage 存 0..3、面板读 imePage 也 coerceIn(0,3)，
     话题页的提示语跟的是 3（不是 2）；
  6. 设置页：场景模式是**常驻段**（root.addView(section("场景模式"))），不在高级区 adv 里；
     高级区开关文案不再宣称它管「场景」；导航 navRow 有「场景模式」；
  7. 场景模式区块在设置页里仍按 SceneMode.ALL.forEach 生成（加场景不用改设置页）；
  8. 引擎：场景只出现在 buildUser 尾巴（不进 system），且在任何 TalkStyle 之后。

用法：python tools/verify_scene_mode.py
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IME_KT = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt")
SETTINGS_KT = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/ui/SettingsActivity.kt")
CONFIG_KT = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/AppConfig.kt")
SCENE_KT = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/llm/SceneMode.kt")
ENGINE_KT = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt")

fails = []


def read(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def strip_comments(src):
    """剥掉 // 和 /* */ 注释：判断"有没有这句代码"时注释不算。"""
    src = re.sub(r'/\*.*?\*/', '', src, flags=re.S)
    src = re.sub(r'//[^\n]*', '', src)
    return src


def check(name, cond, extra=""):
    if cond:
        print("  ok  " + name)
    else:
        print("  FAIL " + name + (" — " + extra if extra else ""))
        fails.append(name)


def body_of(src, marker, open_ch="{", close_ch="}"):
    """从 marker 之后的第一个 { 起做花括号配对，返回整段（用于检查某个块的完整分支体）。"""
    i = src.find(marker)
    if i < 0:
        return ""
    j = src.find(open_ch, i)
    if j < 0:
        return ""
    depth = 0
    for k in range(j, len(src)):
        if src[k] == open_ch:
            depth += 1
        elif src[k] == close_ch:
            depth -= 1
            if depth == 0:
                return src[i:k + 1]
    return src[i:]


ime = strip_comments(read(IME_KT))
settings = strip_comments(read(SETTINGS_KT))
cfg = strip_comments(read(CONFIG_KT))
scene = strip_comments(read(SCENE_KT))
eng = strip_comments(read(ENGINE_KT))

print("【1】面板 4 个页签与顺序")
order = re.findall(r'tabLabel\("([^"]+)"\)\s*\{\s*showPage\((\d+)\)\s*\}', ime)
check("恰好 4 个页签", len(order) == 4, f"实际 {order}")
if len(order) == 4:
    check("顺序是 回复/场景/风格/话题", [x[0] for x in order] == ["回复", "场景", "风格", "话题"], str(order))
    check("页号依次是 0/1/2/3", [int(x[1]) for x in order] == [0, 1, 2, 3], str(order))
check("tabs 列表含 4 项", re.search(r'tabs = listOf\(tabReply, tabScene, tabStyle, tabTopic\)', ime) is not None)

print("\n【2】SlidePager 装 4 页，顺序是 回复/场景/风格/话题")
pager = body_of(ime, "val p = SlidePager(this)")
check("找到 SlidePager 块", bool(pager))
if pager:
    pages = re.findall(r'addView\(\s*(page\w+)\s*,', pager)
    check("4 个页面按顺序装进去", pages == ["pageReply", "pageScene", "pageStyle", "pageTopics"], str(pages))
    check("场景页在风格页之前（页号才对得上页签）",
          pages.index("pageScene") < pages.index("pageStyle") if "pageScene" in pages and "pageStyle" in pages else False)

print("\n【3】场景页只放场景")
ps = body_of(ime, "val pageScene = LinearLayout(this)")
check("找到 pageScene 块", bool(ps))
if ps:
    check("pageScene 用 SceneMode.ALL 生成", "SceneMode.ALL.map" in ps)
    labels = re.findall(r'Item\(\s*"([^"]+)"\s*,\s*"([^"]+)"\s*,', scene)
    check("pageScene 里没写死场景名", not any(f'chip("{l}"' in ps for _, l in labels))
    check("pageScene 不混入风格/时段（chip 不是 TalkStyle/时段）",
          "TalkStyle" not in ps and "timeOfDay" not in ps)
    check("pageScene 说明写了「日常=不加指令」之类", ("不加指令" in ps) or ("日常" in ps))

print("\n【4】风格页不再塞场景（防两处各留一份）")
style_page = body_of(ime, "val pageStyle = LinearLayout(this)")
check("找到 pageStyle 块", bool(style_page))
if style_page:
    check("pageStyle 里不再出现 SceneMode.ALL（场景已搬走）", "SceneMode.ALL" not in style_page)
    check("pageStyle 仍保留 TalkStyle.ALL", "TalkStyle.ALL" in style_page)

print("\n【5】页号范围与提示语")
check("AppConfig.imePage 存 0..3", "coerceIn(0, 3)" in body_of(cfg, "var imePage"))
check("面板读 imePage 也 coerceIn(0,3)", "cfg.imePage.coerceIn(0, 3)" in ime)
# 话题页的提示语必须挂在第 3 页（原来第 2 页）
hint = body_of(ime, "private fun updateHint()")
check("话题页提示语对应 currentPage == 3", "currentPage == 3" in hint and "填进输入框" in hint)
check("updateHint 里没有残留 currentPage == 2 的「填进输入框」", not re.search(r'currentPage == 2\s*->[^\n]*填进输入框', hint))

print("\n【6】设置页：场景模式是常驻段，不在高级区里")
# 第一层：存在 root.addView(section("场景模式"))
root_scene = re.search(r'root\.addView\(section\("场景模式"\)\)', settings)
adv_scene = re.search(r'adv\.addView\(section\("场景模式"\)\)', settings)
check("设置页有场景模式这一节", root_scene is not None or adv_scene is not None)
check("场景模式挂在常驻 root（不是高级区 adv）", root_scene is not None and adv_scene is None)
# 场景这一节的 RadioGroup 也是挂 root
scene_group = body_of(settings, "val sceneGroup = RadioGroup(this)")
check("sceneGroup 存在", bool(scene_group))
# 看 sceneGroup 声明之后到「下一个 section」之间，最后 addView 到谁
after = settings[settings.find("val sceneGroup = RadioGroup(this)"):]
after = after[:after.find("adv.addView(section(\"说话风格\"))")] if "adv.addView(section(\"说话风格\"))" in after else after
check("sceneGroup 加到 root（不是 adv）", "root.addView(sceneGroup)" in after and "adv.addView(sceneGroup)" not in after)
# 高级区开关文案不再把「场景」列进去
check("高级区开关文案不再宣称管场景", "时段 / 说话风格 / 精力 / 节奏护栏" in settings and "展开高级：时段 / 说话风格 / 精力 / 节奏护栏" in settings)
check("高级区开关文案里没有「场景」", "展开高级：时段 / 说话风格 / 精力 / 节奏护栏" in settings
      and "场景" not in re.search(r'val advToggle = action\("([^"]+)"\)', settings).group(1))
# 导航里有场景
nav = body_of(settings, "private fun navRow(root: ViewGroup)")
check("分区导航含「场景模式」", "场景模式" in nav)

print("\n【7】设置页仍按 SceneMode.ALL 生成（加场景不用改设置页）")
check("settings 里有 SceneMode.ALL.forEach", "SceneMode.ALL.forEach" in settings)

print("\n【8】引擎：场景只在 buildUser 尾巴，在 TalkStyle 之后")
i_usr = eng.find("private fun buildUser")
i_scene = eng.find("SceneMode.hintOf(")
i_style = eng.find("TalkStyle.hintOf(")
i_sys = eng.find("private fun buildSystem")
check("SceneMode.hintOf 存在", i_scene > 0)
check("在 buildUser 里（不在 buildSystem）", i_usr > 0 and i_scene > i_usr > i_sys)
check("排在 TalkStyle.hintOf 之后", i_style > 0 and i_scene > i_style)

print("\n【9】场景表本身（结构底线）")
items = re.findall(r'Item\(\s*"([^"]+)"\s*,\s*"([^"]+)"\s*,', scene)
check("场景表 >= 3 条", len(items) >= 3, str(items))
check("id 不重复", len({i[0] for i in items}) == len(items))
check("label 不重复", len({i[1] for i in items}) == len(items))
check("label <= 3 字", all(len(l) <= 3 for _, l in items))
check("第一项是 normal（默认=不加指令）", items and items[0][0] == "normal", str(items[:1]))

print()
if fails:
    print(f"✗ 场景模式（D1）{len(fails)} 项不通过：")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("场景模式（D1）判据全部通过。")
