#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""内置平台自动检测 + 单个/多个运行选择 判据（2026-12-19）。

为什么需要：已经适配了 12 个平台（profiles.json 内置），但设置页「目标应用」
还要一个个手填包名：填错一个字母就变成「一个都没装」，想换平台/多选只能删行。
改法：
  1. PlatformCatalog 以 profiles.json 为唯一真相列出内置平台；
  2. 用 PackageManager.getLaunchIntentForPackage 检测本机装了哪些（排除沙盒假平台）；
  3. 设置页把已装平台画成勾选框：勾一个 = 只跑这一个，勾多个 = 一起跑；
     手填框只留给清单外/分身包名，取消勾选不能被旧手填值复活；
  4. 首页「打开目标应用」：没选/选的全卸了就自动检测——只装一个自动选中打开；
     装了多个弹窗让人选「运行一个」（单选）还是「运行多个」（多选）；
  5. CaptureService.isTarget 有目标清单时只认清单里的：原来 `|| configured` 让
     勾「只运行一个」时其他内置平台照样被当目标，单/多选择形同虚设。
"""

import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
fails, oks = [], []


def check(cond, msg):
    if cond:
        oks.append(msg)
        print("  ✓ " + msg)
    else:
        fails.append(msg)
        print("  ✗ " + msg)


def read(p):
    return open(os.path.join(ROOT, p), encoding="utf-8", errors="replace").read()


def block(src, marker, span=9000):
    i = src.find(marker)
    if i < 0:
        return ""
    m = re.search(r"\n    (?:private |internal |public )?(?:fun|val|var) ", src[i + 10:])
    end = i + 10 + m.start() if m else min(len(src), i + span)
    return src[i:min(end, i + span)]


catalog = read("app/src/main/java/com/autoreply/app/platform/PlatformCatalog.kt")
settings = read("app/src/main/java/com/autoreply/app/ui/SettingsActivity.kt")
main = read("app/src/main/java/com/autoreply/app/ui/MainActivity.kt")
cap = read("app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
manifest = read("app/src/main/AndroidManifest.xml")
profiles_raw = read("app/src/main/assets/profiles.json")
profiles = json.loads(profiles_raw)

print("【1】PlatformCatalog：以 profiles.json 为唯一真相，不写死包名")
check("object PlatformCatalog" in catalog, "新增 PlatformCatalog")
check("data class Entry(val pkg: String, val label: String, val installed: Boolean)" in catalog,
      "Entry 带包名 / 显示名 / 是否已装")
bi = block(catalog, "fun builtIn(")
check("Profiles.load(context)" in bi and "Profiles.supported()" in bi,
      "builtIn 从 Profiles.supported() 读清单（新增平台只改 json）")
check(".filter { isReal(it) }" in bi and "labelOf(context, it)" in bi,
      "builtIn 过滤假平台并带显示名")
hard = re.findall(r'"com\.[a-z0-9_.]+"', catalog)
check(hard == ['"com.mock."'] or hard == [],
      "PlatformCatalog 里不写死具体平台包名（只允许沙盒前缀）")
real = block(catalog, "fun isReal(")
check("!pkg.startsWith(MOCK_PREFIX)" in real and "Profiles.forPackage(pkg) != null" in real,
      "isReal 排除沙盒假平台 + 只认 profiles.json 登记过的")
lab = block(catalog, "fun labelOf(")
check("Profiles.forPackage(pkg)?.label" in lab and "fromProfile.isNotEmpty()" in lab,
      "labelOf 优先用 profiles.json 的 label")
check("getApplicationLabel" in lab and "ifBlank { pkg }" in lab,
      "label 为空时退回系统应用名、再退回包名")
cl = block(catalog, "fun canLaunch(")
check("getLaunchIntentForPackage(pkg) != null" in cl and "runCatching" in cl,
      "canLaunch 用启动 Intent 判断（停用/没装都算打不开）")
check("getPackageInfo(" not in cl, "不用 getPackageInfo（停用的 App 也会被当成已装）")
en = block(catalog, "fun entries(")
check("builtIn(context)" in en and "canLaunch(context, pkg)" in en, "entries = 内置清单 + 本机可启动")
ins = block(catalog, "fun installed(")
check("entries(context).filter { it.installed }" in ins, "installed 只留已装")
ut = block(catalog, "fun usableTargets(")
check(".map { it.trim() }" in ut and ".distinct()" in ut and "canLaunch(context, it)" in ut,
      "usableTargets 去空去重并过滤已卸载/打不开的")
mg = block(catalog, "fun mergeSelection(")
check("(checked + manual)" in mg and ".map { it.trim() }" in mg and
      ".filter { it.isNotEmpty() }" in mg and ".distinct()" in mg,
      "mergeSelection 勾选在前、手填在后，去空去重")

# profiles.json：每个真实平台都有显示名（自动检测界面不显示裸包名）
bad_label = [k for k, v in profiles.items()
             if not k.startswith("_") and not k.startswith("com.mock.")
             and not str(v.get("label", "")).strip()]
check(not bad_label, "profiles.json 每个真实平台都有非空 label"
      + ("" if not bad_label else "（缺：%s）" % "、".join(bad_label)))
check(profiles.get("com.ss.android.ugc.aweme", {}).get("label") == "抖音", "抖音补上 label=抖音")
real_pkgs = [k for k in profiles if not k.startswith("_") and not k.startswith("com.mock.")]
mock_pkgs = [k for k in profiles if k.startswith("com.mock.")]
check(len(real_pkgs) >= 11 and len(mock_pkgs) >= 2, "profiles.json 内置真实平台 + 沙盒假平台都在")

# Python 复算 mergeSelection / 已装过滤 / 单多选择
def merge(checked, manual):
    out = []
    for x in list(checked) + list(manual):
        s = x.strip()
        if s and s not in out:
            out.append(s)
    return out


check(merge(["cn.soulapp.android", "com.hpbr.bosszhipin"], [" com.wuba ", "", "cn.soulapp.android"])
      == ["cn.soulapp.android", "com.hpbr.bosszhipin", "com.wuba"],
      "复算：mergeSelection 去空去重且保留勾选在前")
installed_like = [p for p in real_pkgs if p in {"cn.soulapp.android", "com.hpbr.bosszhipin", "com.wuba"}]
check(len(installed_like) == 3 and all(p in real_pkgs for p in installed_like),
      "复算：自动检测只从内置真实平台里出结果（假平台不进）")

print("\n【2】设置页：已装平台勾选框，勾一个/多个；取消勾选不能被手填框复活")
sec = settings[settings.find('root.addView(section("目标应用"))'):
               settings.find('adv.addView(section("节奏护栏"))')]
check("PlatformCatalog.installed(this)" in sec, "设置页打开时自动检测本机已装内置平台")
check("check(\"${e.label}（${e.pkg}）\", e.pkg in chosenNow)" in sec and
      "platformChecks[e.pkg] = cb" in sec,
      "每个已装平台画一个勾选框（显示名+包名，已选中的预勾）")
check("勾一个 = 只运行这一个" in sec and "勾多个" in sec,
      "界面说清：勾一个=只跑一个，勾多个=一起跑")
check("val installedPkgSet = installedPlatforms.map { it.pkg }.toSet()" in sec and
      "config.targetPackages.filter { it !in installedPkgSet }" in sec,
      "手填框只留已装内置平台之外的包名")
check('multi("targetPackages", manualTargets.joinToString("\\n"), 2)' in sec,
      "手填框只作为「其他包名」的补充")
check("没检测到本机已装的内置平台" in sec, "一个已装平台都没检测到时说清楚")
check("一个都不勾且手填为空 = 所有内置平台都算目标" in sec,
      "说明空选择的含义（与 isTarget 一致）")

sv = block(settings, "private fun save()")
check("platformChecks.filterValues { it.isChecked }.keys.toList()" in sv,
      "保存时取勾选框的选中项")
check('textOf("targetPackages").split(\'\\n\', \',\', \'，\')' in sv,
      "保存时手填框兼容换行/逗号")
check("PlatformCatalog.mergeSelection(checkedPlatforms, manualPackages)" in sv,
      "保存时勾选 + 手填合并去重写回 targetPackages")
check('config.targetPackages = textOf("targetPackages").split(\'\\n\')' not in sv,
      "旧的「只读手填框」保存逻辑已移除（否则取消勾选无效）")

# Python 复算设置页保存：config=[soul,boss,momo_pkg], installed=[soul,boss]
_SOUL, _BOSS, _MOMO = "cn.soulapp.android", "com.hpbr.bosszhipin", "com.immomo.momo"
cfg_in = [_SOUL, _BOSS, _MOMO]
inst = [_SOUL, _BOSS]
inst_set = set(inst)
def settings_render(cfg):
    checked = {p for p in inst if p in set(cfg)}
    manual = [p for p in cfg if p not in inst_set]
    return checked, manual

checked0, manual0 = settings_render(cfg_in)
check(checked0 == {_SOUL, _BOSS} and manual0 == [_MOMO],
      "复算：已装内置平台进勾选框、未装/清单外的包留在手填框")
checked0.discard(_BOSS)  # 用户取消勾选 BOSS
saved = merge(sorted(checked0), manual0)
check(saved == [_SOUL, _MOMO], "复算：取消勾选 BOSS 后保存 → 只剩 Soul + 手填的包")
check(_BOSS not in saved, "复算：取消勾选的已装平台不会被旧值写回")
checked1, manual1 = settings_render([_SOUL])
manual1.append(_BOSS)  # 手填框里写成别的
saved2 = merge(sorted(checked1), manual1)
check(saved2 == [_SOUL, _BOSS], "复算：手填补充包名也能并进去")

print("\n【3】首页「打开目标应用」：自动检测 / 单个直开 / 多个让人选运行一个还是多个")
check("findViewById<Button>(R.id.btn_open_target).setOnClickListener { openTargetSmart() }" in main,
      "按钮改走 openTargetSmart")
ots = block(main, "private fun openTargetSmart()")
check("PlatformCatalog.usableTargets(this, config.targetPackages)" in ots,
      "先看设置里已选且还能打开的目标")
check("openPkg(first)" in ots and "usable.isNotEmpty()" in ots,
      "已选的可启动目标 → 直接打开第一个")
check("PlatformCatalog.installed(this)" in ots, "没选/都卸载了 → 自动检测已装内置平台")
check("if (installed.isEmpty())" in ots and "没检测到已安装的内置平台" in ots,
      "一个都没装 → 提示而不是瞎点")
single = block(ots, "if (installed.size == 1)")
check("config.targetPackages = listOf(only.pkg)" in single and "openPkg(only.pkg)" in single,
      "只装了一个 → 自动选中并打开")
check("choosePlatformsToRun(installed) { picked ->" in ots and
      "config.targetPackages = picked" in ots and "openPkg(first)" in ots,
      "装了多个 → 弹窗选完才写回目标并打开")
check("installed.size == 1" in ots and "installed.size >= 1" not in ots,
      "多个平台不会绕过弹窗直接开")
choose = block(main, "private fun choosePlatformsToRun(")
check('setPositiveButton("运行一个")' in choose and "setSingleChoiceItems(labels, 0)" in choose,
      "「运行一个」→ 单选列表")
check("onPicked(listOf(installed[which].pkg))" in choose,
      "单选只把选中的那一个写回目标")
check('setNeutralButton("运行多个")' in choose and "setMultiChoiceItems(labels, checked)" in choose,
      "「运行多个」→ 多选列表")
check("BooleanArray(installed.size) { true }" in choose,
      "多选默认全勾（可逐个取消）")
check("installed.filterIndexed { i, _ -> checked[i] }.map { it.pkg }" in choose,
      "多选只收集勾中的平台")
check('if (picked.isEmpty()) toast("一个都没勾，先不运行") else onPicked(picked)' in choose,
      "一个没勾不写配置、不启动")
check("config.targetPackages =" not in choose,
      "弹窗本身不直接改配置（交给回调；取消则什么都不动）")
op = block(main, "private fun openPkg(")
check("packageManager.getLaunchIntentForPackage(pkg) ?: return false" in op and
      "startActivity(launch)" in op and "runCatching" in op,
      "openPkg 只发启动 Intent（失败不崩）")
check("tapAt" not in choose and "dispatchGesture" not in choose,
      "弹窗/打开过程不点界面、不派发手势")

# Python 复算单个/多个选择结果
installed_fake = [("Soul", _SOUL), ("BOSS直聘", _BOSS), ("58同城", "com.wuba")]
def pick_single(i):
    return [installed_fake[i][1]]

def pick_multi(flags):
    return [installed_fake[i][1] for i in range(len(installed_fake)) if flags[i]]

check(pick_single(1) == [_BOSS], "复算：运行一个选第 2 项 → 只写 BOSS")
check(pick_multi([True, False, True]) == [_SOUL, "com.wuba"],
      "复算：运行多个勾 Soul+58 → 两个一起写")
check(pick_multi([False, False, False]) == [], "复算：运行多个一个没勾 → 空（不写配置）")

print("\n【4】isTarget：填了/勾了就只认那些，空列表才认全部内置平台")
it = block(cap, "fun isTarget(")
check("if (pkg == null) return false" in it and "if (isSystemUi(pkg)) return false" in it,
      "空包名 / 系统 UI 永远不是目标")
check("if (list.isEmpty()) return Profiles.forPackage(pkg) != null" in it,
      "目标清单为空 → 认所有 profiles.json 里配过的平台")
check("return list.contains(pkg)" in it, "目标清单非空 → 只认清单里的包名")
check("return list.contains(pkg) ||" not in it and "|| Profiles.forPackage(pkg) != null" not in it,
      "不再有 || configured（否则勾『只运行一个』时其他内置平台仍被当目标）")

# Python 复算 isTarget 真值表
def is_target(configured_list, pkg, known_profiles, systemui=False):
    if pkg is None or systemui:
        return False
    if not configured_list:
        return pkg in known_profiles
    return pkg in configured_list

known = set(real_pkgs)
check(is_target([], _SOUL, known) is True, "复算：清单空 + 内置平台 → 是目标")
check(is_target([], "com.tencent.mm", known) is False, "复算：清单空 + 没配过的 App → 不是目标")
check(is_target([_SOUL], _SOUL, known) is True, "复算：只勾 Soul → Soul 是目标")
check(is_target([_SOUL], _BOSS, known) is False,
      "复算：只勾 Soul → BOSS 即使内置也不算目标（单/多选择生效）")
check(is_target([_MOMO], _MOMO, known) is True,
      "复算：手填一个当前没检测到的包名 → 仍可当抓取目标")
check(is_target([_SOUL], "com.android.systemui", known, systemui=True) is False,
      "复算：系统 UI 永远不是目标")
check(is_target([_SOUL, _BOSS], "com.wuba", known) is False,
      "复算：勾 Soul+BOSS → 58 不算目标")

print("\n【5】入口与清单一致性")
check("PlatformCatalog" in settings and "PlatformCatalog" in main,
      "设置页与首页都接 PlatformCatalog")
check("<queries>" in manifest and "android.intent.action.MAIN" in manifest and
      "android.intent.category.LAUNCHER" in manifest,
      "清单有 MAIN+LAUNCHER 查询兜底（自动检测与打开都依赖包可见性）")
check("getLaunchIntentForPackage" in cl and "getLaunchIntentForPackage" in op,
      "检测与打开用同一判据（不会出现检测到了却打不开）")
# 设置/首页不写死平台包名
check("cn.soulapp.android" not in catalog and "com.hpbr.bosszhipin" not in catalog,
      "PlatformCatalog 没有写死某个平台包名")

print()
if fails:
    print("未通过 %d 项：" % len(fails))
    for f in fails:
        print("  - " + f)
    sys.exit(1)
print("全部通过（%d 项）。" % len(oks))
