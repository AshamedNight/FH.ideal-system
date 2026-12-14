#!/usr/bin/env python3
"""插件注册表自检。

`Features.kt` 是一个纯声明式的枚举，这带来一个特别难查的失效方式：
**它不会报错，只会不生效**。

- id 写重复了 → 两个功能共用同一个 SharedPreferences key，开关一个另一个跟着变。
  编译通过、运行不崩、界面上看不出来。
- `needs` 指向自己或形成环 → `available()` 永远 false，那一项永远灰着。
- 代码里写了 `Feature.XXX` 但枚举里没这个常量 → 这个 precheck 抓不到，
  但至少能抓"枚举里有、代码里从来没引用过"这种反过来的情形（多半是拼错了）。
- `onByDefault` 全 true → "插件"页变成一列全开，等于没有默认精简。

它检查的是**一致性**，不是正确性：
没人能自动判断"这个功能该不该默认开"，但能判断"你声明的和实际用的是不是一回事"。
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FEATURES = ROOT / "app/src/main/java/com/autoreply/app/core/Features.kt"
SRC = ROOT / "app/src/main/java/com/autoreply/app"

fails = []


def check(ok, msg):
    if ok:
        print(f"  ok   {msg}")
    else:
        print(f"  FAIL {msg}")
        fails.append(msg)


src = FEATURES.read_text(encoding="utf-8")

# ---------------------------------------------------------------------------
print("[1] 枚举项与 id")
# ---------------------------------------------------------------------------
# 形如：  GREETING(
#             "greeting", FeatureGroup.REPLY,
block = re.search(r"enum class Feature\((.*?)\n\s*;\n", src, re.S)
if not block:
    # 没有分号结尾（最后一项后直接 `}`）也要能认
    block = re.search(r"enum class Feature\((.*?)\n\s*\n\s*/\*\*.*?\*/\s*val groupLabel", src, re.S)
if not block:
    print("  FAIL 找不到 enum class Feature 的项列表（正则失效了，改结构后要同步改脚本）")
    sys.exit(1)

items = re.findall(r"^\s{4}([A-Z][A-Z0-9_]*)\(\s*\n\s*\"([a-z0-9_]+)\"", block.group(1), re.M)
check(len(items) >= 8, f"解析到 {len(items)} 项（≥8 才像正常注册表）")

names = [n for n, _ in items]
ids = [i for _, i in items]
dup_name = {n for n in names if names.count(n) > 1}
dup_id = {i for i in ids if ids.count(i) > 1}
check(not dup_name, f"常量名不重复（重复：{sorted(dup_name)}）" if dup_name else "常量名不重复")
check(not dup_id, f"id 不重复（重复：{sorted(dup_id)}）" if dup_id else "id 不重复")

# id 一旦发布就不能改：加前缀能让"哪一项属于哪一组"一眼看出来，
# 也避免以后两组各加一个 "auto" 撞车。
bad_id = [i for i in ids if not re.fullmatch(r"[a-z][a-z0-9_]{2,24}", i)]
check(not bad_id, f"id 都是小写下划线（异常：{bad_id}）" if bad_id else "id 格式统一")

# ---------------------------------------------------------------------------
print("\n[2] 依赖关系")
# ---------------------------------------------------------------------------
# needs = ASK 这种
needs = dict(re.findall(r"^\s{4}([A-Z][A-Z0-9_]*)\([^)]*?needs\s*=\s*([A-Z][A-Z0-9_]*)", block.group(1), re.S | re.M))
unknown = {k: v for k, v in needs.items() if v not in names}
check(not unknown, f"needs 指向的常量都存在（异常：{unknown}）" if unknown else "needs 指向的常量都存在")
self_ref = [k for k, v in needs.items() if k == v]
check(not self_ref, f"没有自依赖（{self_ref}）" if self_ref else "没有自依赖")

# 环：A→B→A
cycles = []
for a, b in needs.items():
    if b in needs and needs[b] == a:
        cycles.append(f"{a}↔{b}")
check(not cycles, f"没有两两成环（{cycles}）" if cycles else "没有两两成环")

# ---------------------------------------------------------------------------
print("\n[3] 代码里真的用到了它们")
# ---------------------------------------------------------------------------
# 每一项要么在本仓库某处被 `Feature.XXX` 引用（说明真的接了闸门），
# 要么在 Features.kt 自己的预设里被点名。两处都没有 = 只声明不接线。
kt_files = list(SRC.rglob("*.kt"))
body = "\n".join(
    f.read_text(encoding="utf-8", errors="ignore") for f in kt_files if f != FEATURES
)
preset_part = src[src.find("fun presetOn"):] if "fun presetOn" in src else ""

unwired = []
for n in names:
    used = re.search(rf"Feature\.{n}\b", body)
    in_preset = re.search(rf"Feature\.{n}\b", preset_part)
    if not used and not in_preset:
        unwired.append(n)
check(not unwired, f"每一项都接了线（只声明未使用：{unwired}）" if unwired else
      f"{len(names)} 项都在代码或预设里被引用")

# ---------------------------------------------------------------------------
print("\n[4] 默认值与预设")
# ---------------------------------------------------------------------------
# 预设的语义必须能靠代码读出来，不能只写在注释里：
# MINIMAL 是"够回话的最小集合"（≤4 项），DAILY 不碰调试组，ALL 全开。
minimal = re.search(r"Preset\.MINIMAL ->(.*?)\n\s*Preset\.DAILY", src, re.S)
daily = re.search(r"Preset\.DAILY ->(.*?)\n\s*Preset\.ALL", src, re.S)
allp = re.search(r"Preset\.ALL ->(.*?)\n\s*\}", src, re.S)
check(minimal and len(re.findall(r"Feature\.[A-Z_]+", minimal.group(1))) <= 4,
      "「基础」档最多 4 项（再多就不叫基础了）")
check(daily and "DEBUG" in daily.group(1),
      "「日常」档把调试组排除在外")

# 「全开」原来的判据是"表达式以 true 开头"。加演示模式之后这条不成立了：
# 演示会**替你点发送**，点一次"全部开启"顺手打开它，等于用一个便利按钮
# 换掉一个会自己发消息的开关。所以允许豁免，但豁免必须满足三条：
#   1. 白名单里的（DEMO / 会替你对外做动作的那些）；
#   2. 枚举里真的写了 onByDefault = false；
#   3. 不是"顺手"写错 —— 表达式里出现 `!= Feature.X` 就必须真在枚举里声明关。
#
# 2026-12-14：光写"白名单"不够用。BOSS 那组（固定回复 / 主动换微信 / 同意交换）
# 都是 `actsForYou` —— 它们替你交微信号，比"替你发一条消息"更重。
# 于是加第二种写法：`!f.actsForYou`。它必须同时满足
#   a. 枚举里至少有一项标了 actsForYou = true（否则这个条件恒为真，等于全开）；
#   b. **每一项** actsForYou 都显式写了 onByDefault = false。
ALLOW_EXEMPT = {"DEMO"}


def enum_block(name):
    m = re.search(r"\n\s+" + name + r"\(\n(.*?)\n\s+\),", src, re.S)
    return m.group(1) if m else ""


all_expr = allp.group(1).strip() if allp else ""
if all_expr.startswith("true"):
    check(True, "「全开」档真的是全开")
elif re.search(r"!\s*f\.actsForYou", all_expr):
    # 第二种写法：按 actsForYou 豁免。见 ALLOW_EXEMPT 上面的说明。
    acts = [n for n in names if "actsForYou = true" in enum_block(n)]
    not_off = [n for n in acts if "onByDefault = false" not in enum_block(n)]
    check(bool(acts),
          "「全开」按 actsForYou 豁免：会替你出手的项一个都没被打开" if acts
          else "「全开」按 actsForYou 豁免，但没有任何一项标了 actsForYou = true（条件恒真 = 全开）")
    check(not not_off,
          f"会替你做动作的项都必须显式 onByDefault = false（漏了：{not_off}）" if not_off
          else "会替你做动作的项（" + "、".join(sorted(acts)) + "）都显式关着，且不被「全开」打开")
else:
    exempt = re.findall(r"!=\s*Feature\.([A-Z_]+)", all_expr)
    unknown = [e for e in exempt if e not in ALLOW_EXEMPT]
    not_off = [e for e in exempt if "onByDefault = false" not in enum_block(e)]
    if unknown:
        check(False, f"「全开」档豁免了不该豁免的项：{unknown}")
    elif not_off:
        check(False, f"「全开」档豁免了 {not_off}，但它们没有显式 onByDefault = false")
    elif not exempt:
        check(False, "「全开」档既不是 true，也没有可识别的豁免项（写法变了？）")
    else:
        check(True, "「全开」档只豁免了默认关的危险项：" + "、".join(sorted(exempt)))

# 默认全开其实是对的：老用户升级后行为不变，不能替他把在用的按钮藏起来。
# 但那样插件页就没有"默认起点"，所以必须有一个真的很少的预设当落点，
# 否则用户进来只会看到一列全开，等于一个空页面。
off_by_default = bool(re.search(r"onByDefault\s*=\s*false", src))
minimal_n = len(re.findall(r"Feature\.[A-Z_]+", minimal.group(1))) if minimal else 99
check(off_by_default or minimal_n <= 4,
      "默认全开时，「基础」档必须真的很少（≤4 项），否则用户没有一键减配的落点")
check(minimal_n < len(names) - 4,
      f"「基础」({minimal_n} 项) 与全部 ({len(names)} 项) 差得够远，切过去能看出变化")

# ---------------------------------------------------------------------------
print("\n[5] 持久化的 key 不会撞上其它配置")
# ---------------------------------------------------------------------------
# Features 用独立的 SharedPreferences 文件。如果哪天有人把它并进 "autoreply"，
# 这里的 id 就可能和 AppConfig 的 KEY_* 撞车（比如 level / persona）。
cfg = (SRC / "core/AppConfig.kt").read_text(encoding="utf-8")
cfg_keys = set(re.findall(r'private const val KEY_\w+\s*=\s*"([^"]+)"', cfg))
clash = cfg_keys & set(ids)
check(not clash, f"id 与 AppConfig 的 key 不撞（撞了：{sorted(clash)}）" if clash
      else f"与 AppConfig 的 {len(cfg_keys)} 个 key 都不撞")

own_sp = re.search(r'private const val SP_NAME\s*=\s*"([^"]+)"', src)
check(own_sp and own_sp.group(1) != "autoreply",
      f"用的是独立的 SP 文件「{own_sp.group(1) if own_sp else '?'}」，没混进主配置")

# ---------------------------------------------------------------------------
print("\n[6] 设置页的双闸开关都读了插件状态")
# ---------------------------------------------------------------------------
# 有一类配置是"AND 闸"：插件页说这个功能装没装，设置页的勾说这一阵用不用，
# 运行时两者都成立才生效（ReplyEngine 就是这么写的）。设置页只画自己那一道时，
# 插件关掉后页面仍然显示「☑ 启用开场白」，而回复根本没走库 ——
# 用户不可能自己发现，因为他每次检查都只看同一个地方。
#
# 这一条只查**存在性**：设置页里出现这个配置项，就必须也出现对应的 Feature。
# 它判不了"显示得对不对"，但能挡住"以后再加一段，忘了接闸门"。
DOUBLE_GATED = [
    ("greetingEnabled", "GREETING", "启用开场白"),
    ("askAfterReply", "ASK", "回完提问"),
    ("burstChance", "BURST", "分条概率"),
    ("morningLines", "MORNING", "早安话术"),
]
settings_path = SRC / "ui/SettingsActivity.kt"
if not settings_path.exists():
    check(False, f"找不到 {settings_path}（挪了文件要同步改脚本）")
else:
    settings = settings_path.read_text(encoding="utf-8")
    missing = []
    for cfg_key, feat, label in DOUBLE_GATED:
        if cfg_key not in settings:
            missing.append(f"{label}（{cfg_key} 已不在设置页，清单该更新）")
        elif not re.search(rf"Feature\.{feat}\b", settings):
            missing.append(f"{label} 有开关但设置页没读 Feature.{feat}")
    check(not missing,
          "设置页每个双闸开关都读了插件状态（缺：" + "；".join(missing) + "）" if missing
          else f"{len(DOUBLE_GATED)} 个双闸开关都读了插件状态")

# ---------------------------------------------------------------------------
print()
if fails:
    print(f"✗ {len(fails)} 项未通过")
    sys.exit(1)
print("✓ 插件注册表自检全过")
