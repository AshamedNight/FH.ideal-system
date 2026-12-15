#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「BOSS 限制模型调用 / 全开保留已开项」判据的反向验证。

在临时镜像树里跑，不原地改真文件。每一条都改回"看起来在跑、其实静默失效"的写法：

B1  限制开关改成单参 feature()：别的平台也禁止调模型
B2  限制开关条件写死 false：BOSS 里模型照调不误
B3  限制闸门不返回 Blocked：拦下却继续走到 client.chat
B4  限制开关默认开：整套没开却单独打开
B5  限制开关标成 actsForYou：预设/语义都变成"替你出手"
B6  设置页库空提示不按限制开关分叉：开着限制仍说"仍走模型"
B7  设置页摘要没有「BOSS 限制」行：用户看不到模型被关
B8  摘要硬编码"BOSS 不调模型"：关掉开关摘要还这么说
B9  applyPreset 不保留已开项：点「全开」又自动关掉演示/搜索
B10 presetKeeps 条件写错（永远保留 / 永远不保留）
B11 presetMatches 没排除保留项：全开时高亮不成立
B12 插件页高亮不用 presetMatches：全开显示成"自己调过的配置"
B13 presetKeeps 对「日常」也保留：日常档再也关不掉演示
B14 setGroup 不逐项写入：BOSS 总开关点了只改 UI 不生效
B15 BOSS 组仍按逐项卡片画：没有收成一个总开关
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FEAT = "app/src/main/java/com/autoreply/app/core/Features.kt"
ENG = "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt"
FLOW = "app/src/main/java/com/autoreply/app/core/guard/ReplyFlow.kt"
SET = "app/src/main/java/com/autoreply/app/ui/SettingsActivity.kt"
PLUG = "app/src/main/java/com/autoreply/app/ui/PluginsActivity.kt"
REL = [
    ("tools/verify_boss_no_model.py", None),
    (FEAT, None),
    (ENG, None),
    (FLOW, None),
    (SET, None),
    (PLUG, None),
]

CASES = [
    ("B1 限制开关改成单参 feature()（别的平台也禁模型）",
     ENG,
     "        if (config.featureOn(Feature.BOSS_NO_MODEL, pkg)) {\n",
     "        if (config.feature(Feature.BOSS_NO_MODEL)) {\n"),

    ("B2 限制开关条件写死 false（模型照调）",
     ENG,
     "        if (config.featureOn(Feature.BOSS_NO_MODEL, pkg)) {\n",
     "        if (false) {\n"),

    ("B3 闸门不立刻返回 Blocked（拦下却继续调用模型）",
     ENG,
     "        if (config.featureOn(Feature.BOSS_NO_MODEL, pkg)) {\n"
     "            return Result.Blocked(\n",
     "        if (config.featureOn(Feature.BOSS_NO_MODEL, pkg)) {\n"
     "            if (false) return Result.Blocked(\n"),

    ("B4 限制开关默认开（整套没开却单独打开）",
     FEAT,
     '        "BOSS 里也允许调模型写聊天回复 —— 当前的模型是陪聊风格，放在招聘场景里并不合适。",\n'
     "        onByDefault = false,\n"
     "    ),\n"
     "    FIXED_REPLY(",
     '        "BOSS 里也允许调模型写聊天回复 —— 当前的模型是陪聊风格，放在招聘场景里并不合适。",\n'
     "        onByDefault = true,\n"
     "    ),\n"
     "    FIXED_REPLY("),

    ("B5 限制开关标成 actsForYou（预设语义变成替你出手）",
     FEAT,
     "        onByDefault = false,\n"
     "    ),\n"
     "    FIXED_REPLY(",
     "        onByDefault = false,\n"
     "        actsForYou = true,\n"
     "    ),\n"
     "    FIXED_REPLY("),

    ("B6 库空提示不按限制开关分叉（开着仍说走模型）",
     SET,
     "                if (config.fixedReplyLines.isEmpty()) {\n"
     "                    if (config.feature(Feature.BOSS_NO_MODEL)) {\n",
     "                if (config.fixedReplyLines.isEmpty()) {\n"
     "                    if (false) {\n"),

    ("B7 摘要没有「BOSS 限制」行（看不到模型被关）",
     SET,
     '            "BOSS 限制" to modelGuard,\n',
     ""),

    ("B8 摘要硬编码不调模型（关掉限制还说关着）",
     SET,
     "        val bossNoModelOn = config.feature(Feature.BOSS_NO_MODEL)\n",
     "        val bossNoModelOn = true\n"),

    ("B9 applyPreset 不保留已开项（全开又关掉演示/搜索）",
     FEAT,
     "            val on = if (presetKeeps(p, f)) before[i] else presetOn(p, f)\n",
     "            val on = presetOn(p, f)\n"),

    ("B10 presetKeeps 条件写错（永远不保留）",
     FEAT,
     "    fun presetKeeps(p: Preset, f: Feature): Boolean =\n"
     "        p == Preset.ALL && (f.actsForYou || f.group == FeatureGroup.BOSS)\n",
     "    fun presetKeeps(p: Preset, f: Feature): Boolean = p == Preset.ALL && false\n"),

    ("B11 presetMatches 没排除保留项（全开不高亮）",
     FEAT,
     "            presetKeeps(p, f) || isOn(ctx, f) == presetOn(p, f)\n",
     "            isOn(ctx, f) == presetOn(p, f)\n"),

    ("B12 插件页高亮不用 presetMatches（显示自己调过的配置）",
     PLUG,
     "            val same = Features.presetMatches(this, p)\n",
     "            val same = Feature.values().all { Features.isOn(this, it) == Features.presetOn(p, it) }\n"),

    ("B13 presetKeeps 对「日常」也保留（日常关不掉演示）",
     FEAT,
     "    fun presetKeeps(p: Preset, f: Feature): Boolean =\n"
     "        p == Preset.ALL && (f.actsForYou || f.group == FeatureGroup.BOSS)\n",
     "    fun presetKeeps(p: Preset, f: Feature): Boolean = p != Preset.MINIMAL && f.actsForYou\n"),

    ("B14 setGroup 不逐项写入（总开关点了不生效）",
     FEAT,
     "        Feature.values().filter { it.group == group }.forEach { set(ctx, it, on) }",
     "        Feature.values().filter { it.group == group }.forEach { }"),

    ("B15 BOSS 组仍按逐项卡片画（没做成一个总开关）",
     PLUG,
     "                if (g == FeatureGroup.BOSS) root.addView(groupCard(g, items))",
     "                if (false) root.addView(groupCard(g, items))"),
]


def newline_of(p):
    with open(p, "rb") as f:
        return "\r\n" if b"\r\n" in f.read() else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_boss_no_model.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_boss_no_model_")
    try:
        for rel, _ in REL:
            src = os.path.join(ROOT, rel)
            to = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(src, to)

        code, red = run(dst)
        print("原样：%s" % ("绿（判据可跑）" if code == 0 else "红 %d 项 —— 判据本身有问题" % len(red)))
        if code != 0:
            for r in red:
                print("   " + r)
            return 1

        misses = 0
        for name, rel, old, new in CASES:
            path = os.path.join(dst, rel)
            nl = newline_of(path)
            with open(path, encoding="utf-8") as f:
                s = f.read()
            if old not in s:
                print("%s → MISS（镜像里找不到要改的那段）" % name)
                misses += 1
                continue
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(s.replace(old, new, 1))
            code, red = run(dst)
            hit = code != 0 and red
            print("%s → %s%s" % (name, "✓ 变红" if hit else "✗ 仍然绿（判据没咬住）",
                                 ("：" + red[0]) if red else ""))
            if not hit:
                misses += 1
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(s)

        code, red = run(dst)
        print("\n全部还原后复跑：%s" % ("通过" if code == 0 else "仍有 %d 项红" % len(red)))
        return 1 if (code != 0 or misses) else 0
    finally:
        shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
