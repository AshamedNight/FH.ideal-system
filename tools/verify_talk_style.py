"""说话风格（TalkStyle）的静态验算。

本机没有 JDK，编不了 Kotlin，所以这里用正则**直接从源码里读**风格表，
不手抄 —— 一旦源码改了而这份脚本没跟上，它会立刻报出来，而不是悄悄给出旧结论。

跑法：
    python tools/verify_talk_style.py
"""

import re
import sys
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
STYLE_KT = ROOT / "app/src/main/java/com/autoreply/app/core/llm/TalkStyle.kt"
ENGINE_KT = ROOT / "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt"
CONFIG_KT = ROOT / "app/src/main/java/com/autoreply/app/core/AppConfig.kt"
IME_KT = ROOT / "app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt"

fails = []


def read(p):
    return p.read_text(encoding="utf-8")


def expect(what, got, want):
    ok = got == want
    if not ok:
        fails.append(f"{what}: 实际 {got!r}，期望 {want!r}")
    print(f"  {'✓' if ok else '✗'} {what}: {got!r}" + ("" if ok else f"  期望 {want!r}"))


def check(what, ok, detail=""):
    if not ok:
        fails.append(f"{what} {detail}".strip())
    print(f"  {'✓' if ok else '✗'} {what}" + (f"  {detail}" if detail else ""))


src = read(STYLE_KT)

# ── 1. 读出风格表 ────────────────────────────────────────────────
# Item("id", "label", "hint")，hint 可能是空串
items = re.findall(
    r'Item\(\s*"([^"]+)"\s*,\s*"([^"]+)"\s*,\s*(?:""|"((?:[^"\\]|\\.)*)")\s*,?\s*\)',
    src,
)
print(f"【1】从 TalkStyle.kt 读出 {len(items)} 种风格")
for sid, label, hint in items:
    print(f"   {sid:<8} {label:<3} hint {len(hint)} 字")

check("至少 2 种风格", len(items) >= 2)
check("id 不重复", len({i[0] for i in items}) == len(items))
check("label 不重复", len({i[1] for i in items}) == len(items))
check("label 不超过 3 字（面板一行 5 格，长了会挤）", all(len(l) <= 3 for _, l, _ in items))

# ── 2. 默认值与回落 ─────────────────────────────────────────────
default_id = re.search(r'const val DEFAULT_ID = "([^"]+)"', src).group(1)
print(f"\n【2】默认风格 {default_id}")
expect("DEFAULT_ID 在表里", any(i[0] == default_id for i in items), True)
expect("DEFAULT_ID 是表里第一个（byId 的回落就是取 [0]）", items[0][0], default_id)

cfg_default = re.search(r'getString\(KEY_TALK_STYLE, "([^"]*)"\)', read(CONFIG_KT))
print(f"\n【3】AppConfig 默认值 {cfg_default.group(1) if cfg_default else '（没读到）'}")
check("AppConfig 读到了默认值", cfg_default is not None)
if cfg_default:
    expect("AppConfig 的默认值和 DEFAULT_ID 一致", cfg_default.group(1), default_id)

# ── 4. 空 hint 的意义 ───────────────────────────────────────────
# 「自然」是基线：hint 为空 = system 提示词一个字都不加 = 老用户升级后行为完全不变。
print("\n【4】hint 长度")
natural = [i for i in items if i[0] == default_id][0]
expect("默认风格的 hint 为空（不加指令＝保持原样）", natural[2], "")
for sid, label, hint in items:
    if sid == default_id:
        continue
    check(f"  {label} 的 hint 非空", hint.strip() != "")
    check(f"  {label} 的 hint 不超过 80 字（每轮都要随 system 发一次）", len(hint) <= 80, f"实际 {len(hint)}")

# 风格片段不该出现"长度/字数"这类硬约束 —— 那是 persona.styleRules 的职责，
# 两边都写就会互相打架，而且用户看到的是哪一条生效完全看模型心情。
for sid, label, hint in items:
    bad = [w for w in ("不超过", "字以内", "最多", "字数") if w in hint]
    check(f"  {label} 不插手长度约束", not bad, f"含 {bad}" if bad else "")

# ── 5. 注入点 ───────────────────────────────────────────────────
eng = read(ENGINE_KT)
print("\n【5】user 提示词末尾注入点（保护 system 前缀缓存 + 强注意力）")
check("ReplyEngine 引用了 TalkStyle.hintOf", "TalkStyle.hintOf(" in eng)
check("有「hint 为空就不加」的判断", "if (styleHint.isNotEmpty())" in eng)

i_sys = eng.find("private fun buildSystem")
i_usr = eng.find("private fun buildUser")
i_style = eng.find("TalkStyle.hintOf(")
if i_style < 0 or i_sys < 0 or i_usr < 0:
    fails.append("找不到风格注入点或 buildSystem / buildUser，检查 ReplyEngine.kt")
    print("  ✗ 定位失败")
else:
    check("在 buildUser 里（不污染 system 前缀缓存）", i_style > i_usr)
    check("选「高冷」时自动压掉主动提问，不和答完就停打架", 'config.talkStyle == "cool"' in eng)

# ── 6. 面板是否真的用这张表 ─────────────────────────────────────
ime = read(IME_KT)
print("\n【6】输入法面板")
check("第 2 页按 TalkStyle.ALL 生成（加风格不用改面板）", "TalkStyle.ALL.map" in ime)
check("没有写死风格名（写死就会和表脱节）",
      not any(f'chip("{l}"' in ime for _, l, _ in items if l != "自动时段"))

print()
if fails:
    print(f"✗ {len(fails)} 项不通过：")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("全部通过。")

# ── 7. 场景模式（SceneMode）─────────────────────────────────────
# 和 TalkStyle 同一套契约、同一个注入尾巴：改一处没改另一处（表/配置/引擎/面板）
# 都能在这里抓出来，而不是等 CI 编译或真机体感。
SCENE_KT = ROOT / "app/src/main/java/com/autoreply/app/core/llm/SceneMode.kt"
SETTINGS_KT = ROOT / "app/src/main/java/com/autoreply/app/ui/SettingsActivity.kt"

print("\n【7】场景模式（SceneMode）")
scene_src = read(SCENE_KT)
scene_items = re.findall(
    r'Item\(\s*"([^"]+)"\s*,\s*"([^"]+)"\s*,\s*(?:""|"((?:[^"\\]|\\.)*)")\s*,?\s*\)',
    scene_src,
)
print(f"  从 SceneMode.kt 读出 {len(scene_items)} 个场景")
check("至少 3 个场景（加场景不用改代码）", len(scene_items) >= 3, f"实际 {len(scene_items)}")
check("id 不重复", len({i[0] for i in scene_items}) == len(scene_items))
check("label 不重复", len({i[1] for i in scene_items}) == len(scene_items))
check("label 不超过 3 字（面板一行 6 格，长了会挤）", all(len(l) <= 3 for _, l, _ in scene_items))

s_default = re.search(r'const val DEFAULT_ID = "([^"]+)"', scene_src)
expect("SceneMode 有 DEFAULT_ID", s_default is not None, True)
if s_default:
    expect("DEFAULT_ID 在表里", any(i[0] == s_default.group(1) for i in scene_items), True)
    expect("DEFAULT_ID 是表里第一个（byId 的回落就是取 [0]）", scene_items[0][0], s_default.group(1))
    s_cfg = re.search(r'getString\(KEY_SCENE_MODE, "([^"]*)"\)', read(CONFIG_KT))
    expect("AppConfig 读到了 sceneMode 默认值", s_cfg is not None, True)
    if s_cfg:
        expect("AppConfig.sceneMode 默认值与 SceneMode.DEFAULT_ID 一致", s_cfg.group(1), s_default.group(1))

if scene_items:
    s_natural = [i for i in scene_items if i[0] == (s_default.group(1) if s_default else "")][0]
    expect("默认场景的 hint 为空（不加指令＝保持原样）", s_natural[2], "")
    for sid, label, hint in scene_items:
        if sid == s_natural[0]:
            continue
        check(f"  {label} 的 hint 非空", hint.strip() != "")
        check(f"  {label} 的 hint 不超过 80 字（每轮随 user 发一次）", len(hint) <= 80, f"实际 {len(hint)}")
        bad = [w for w in ("不超过", "字以内", "最多", "字数") if w in hint]
        check(f"  {label} 不插手长度约束", not bad, f"含 {bad}" if bad else "")

# 注入点：SceneMode 必须和 TalkStyle 在同一个 user 尾巴里，且在它之后（顺序稳定）。
i_scene = eng.find("SceneMode.hintOf(")
check("ReplyEngine 引用了 SceneMode.hintOf", i_scene > 0)
check("有「sceneHint 为空就不加」的判断", "if (sceneHint.isNotEmpty())" in eng)
if i_scene > 0 and i_style > 0 and i_usr > 0:
    check("也在 buildUser 里（不污染 system 前缀缓存）", i_scene > i_usr)
    check("排在 TalkStyle 之后（两个尾巴顺序固定，不互相盖）", i_scene > i_style)

# 面板 / 设置页都按 SceneMode.ALL 生成，不写死场景名。
# 注意「自动时段」这类显式写死的非场景 chip 不在表里，不会被误判 ——
# 只把**表里每个场景的 label** 当作"不该在 chip() 里写死"的检查对象。
check("面板按 SceneMode.ALL 生成（加场景不用改面板）", "SceneMode.ALL.map" in ime)
check("设置页按 SceneMode.ALL 生成", "SceneMode.ALL.forEach" in read(SETTINGS_KT))
check("没有写死场景名（写死就会和表脱节）",
      not any(f'chip("{l}"' in ime for _, l, _ in scene_items))

print()
if fails:
    print(f"✗ 场景模式 {len(fails)} 项不通过：")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("场景模式判据全部通过。")
