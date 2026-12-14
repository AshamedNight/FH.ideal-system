#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「固定回复库」的接线检查（2026-12-14）。

## 为什么需要它

这个功能出错的形态和别的不一样：**它不会崩、不会报错，只会静默退回模型**。
界面上两句都是「一句话填进输入框」，区别只在不花 token、内容永远是那几句。
所以判据只钉那些「一错就看不出来」的接缝：

1. 库、游标**两个键必须各是各的**。复用 `KEY_REJOIN_GREETINGS` 那种写法
   会让两个库互相覆盖，症状是"改了固定库，二次招呼也变了"。
2. 引擎里这道分支必须**在模型之前**，且条件**三**半都在：
   `config.featureOn(Feature.FIXED_REPLY, pkg)`（插件开关 **且** 平台在作用域内，出厂关）
   + `isNotEmpty`（空库退回模型）。
   少最后一个 = 库一清空就再也不回话了；少作用域那半 = 别的平台也被顶上固定话术。

   **作用域是硬规则**（2026-12-14 晚）：固定回复库只对 BOSS 直聘成立。
   用户原话是"只要开限制，BOSS 这一部分的功能才可以用，不开的话，
   哪怕填了 BOSS 的地址也不可以使用"。所以判据要查三处：
   · `Feature.scopePkgs` / `appliesTo` 真的存在，且包名就是 `com.hpbr.bosszhipin`；
   · 执行路径用 `featureOn(..., pkg)`，不是单参 `feature(...)`；
   · `pkg` 从 `profile.pkg` 一路传到 `generate` —— 中途断了等于作用域失效。

   **开关只有插件里那一个**（2026-12-14 收口）：AppConfig 里不许再有 `fixedReplyOn`，
   设置页也不许再放一个 check() —— 两处各一个开关管同一件事，
   用户开了插件那项、设置页那个关着，表现就是"开了没反应"。
3. 游标必须是 `fixedReplyCursor`。写成 `greetingCursor` 表面能跑，
   实际是"发一条固定话术，开场白也前进一格" —— 两个库互相踩。
4. 开关默认必须 false（`onByDefault = false`）。默认 true 等于给所有老用户静默换了个回复引擎。
5. 设置页 `save()` 必须真的把 inputs 写回 config。
   只建输入框不写回 = 填完保存、重启就没了（`listItem` 那次的老毛病）。
6. 摘要那一行必须三态（插件里关着 / 开着但库空 / N 条轮换）。
   只写「N 条」时，开关关着也会显示在跑固定话术 —— 和「开场白」那行踩过同一个坑。
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")


def path(*parts):
    return os.path.join(J, *parts)


CFG = path("core", "AppConfig.kt")
ENG = path("core", "llm", "ReplyEngine.kt")
SET = path("ui", "SettingsActivity.kt")

fails = []


def check(cond, msg):
    if cond:
        print("  ok   " + msg)
    else:
        fails.append(msg)
        print("  FAIL " + msg)


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def seg(text, anchor, span=900):
    """从 anchor 起截一段 —— 够覆盖一个属性/一个分支就够了。"""
    i = text.find(anchor)
    return "" if i < 0 else text[i:i + span]


cfg = read(CFG)
eng = read(ENG)
set_src = read(SET)

print("[1] 库与游标的键各是各的；开关只在插件里，且出厂关")
kmap = dict(re.findall(r'private const val (KEY_FIXED_REPLY(?:_ON|_CURSOR)?)\s*=\s*"([^"]+)"', cfg))
check(kmap.get("KEY_FIXED_REPLY") == "fixed_reply_lines"
      and kmap.get("KEY_FIXED_REPLY_CURSOR") == "fixed_reply_cursor",
      f"库与游标各写各的值：{kmap}（复用 rejoin/greeting 的键会让两个库互相覆盖）")

# 两处开关管一件事：AppConfig 里不许再有 fixedReplyOn。写成注释里提一嘴没关系，
# 但 `var fixedReplyOn` 这种声明、以及 KEY_FIXED_REPLY_ON 这个键都必须消失。
check("var fixedReplyOn" not in cfg,
      "AppConfig 里没有 fixedReplyOn 属性 —— 有它就是第二个开关管同一件事")
check("KEY_FIXED_REPLY_ON" not in cfg,
      "没有 KEY_FIXED_REPLY_ON 这个键（残留的键说明还有人读它）")

lib = seg(cfg, "var fixedReplyLines")
check("getString(KEY_FIXED_REPLY," in lib and "putString(KEY_FIXED_REPLY," in lib,
      "库的读写用的是同一个键（读一个、写另一个 = 存了读不回来）")

cur = seg(cfg, "var fixedReplyCursor")
check("getInt(KEY_FIXED_REPLY_CURSOR" in cur and "putInt(KEY_FIXED_REPLY_CURSOR" in cur,
      "游标读写用的是同一个键")

print("[2] 引擎里在模型之前、条件两半都在")
i_pick = eng.find("pickFixedReply(fixed, peer, echo)")
i_burst = eng.find("val burst =")
check(i_pick > 0, "真的调了 pickFixedReply（写了库不加分支 = 摆设）")
check(0 < i_pick < i_burst if i_burst > 0 else False,
      "固定库分支排在模型那一整套之前（排在后面就永远轮不到）")
head = eng[max(0, i_pick - 800):i_pick]
check("if (config.featureOn(Feature.FIXED_REPLY, pkg))" in head,
      "分支条件里是 featureOn(FIXED_REPLY, pkg) —— 单参 feature() 只管勾没勾，"
      "用它等于「任何平台都走这批话术」")
check(re.search(r"if \(fixed\.isNotEmpty\(\)\)", head) is not None,
      "分支条件里有库非空 —— 少了它，库一清空就再也不回话了")
tail = eng[i_pick:i_pick + 200]
check('source = "固定回复库"' in tail,
      "返回值标了「固定回复库」—— 日志里要能分清这句是库还是模型写的")
check("single = true" in tail,
      "single = true：库里的每一行是一条完整消息，不能被分条器按逗号拆开")

print("[2b] 作用域：固定回复库只对 BOSS 直聘成立")
feat = read(path("core", "Features.kt"))
fr_blk = re.search(r"\n    FIXED_REPLY\(\n(.*?)\n    \),", feat, re.S)
check(fr_blk is not None and "onByDefault = false" in fr_blk.group(1),
      "FIXED_REPLY 显式出厂关 —— 默认开等于给所有老用户静默换了个回复引擎，"
      "而且换完没人知道为什么回复开始千篇一律")
check('val BOSS_PKGS = setOf("com.hpbr.bosszhipin")' in feat,
      "Features.BOSS_PKGS 里就是 BOSS 的包名（写错 = 永远不生效，或者生效到别的应用上）")
scope = seg(feat, "val scopePkgs", 600)
check("FeatureGroup.BOSS" in scope and "Features.BOSS_PKGS" in scope,
      "scopePkgs 只把 BOSS 组收窄，别的组不限 —— 写反了会把普通功能一起锁死")
apl = seg(feat, "fun appliesTo(", 500)
check("isNullOrBlank()" in apl and "return false" in apl,
      "包名读不到时返回 false（失败方向是「不做」）—— 读不到就猜，等于在不确定时替你出手")

gen_sig = seg(eng, "fun generate(", 3000)
check("pkg: String" in gen_sig,
      "generate 收了 pkg 参数 —— 不收就只能在引擎里猜平台")

fl = read(path("core", "guard", "ReplyFlow.kt"))
check('pkg: String = ""' in fl and "pkg = pkg" in fl,
      "ReplyFlow.decide 收 pkg 并原样传给 generate（中途丢掉 = 引擎永远收到空串）")
check("Feature.FIXED_REPLY.appliesTo(pkg)" in fl,
      "作用域没命中时写一行日志 —— 否则用户只看到「开了不生效」，只能得出「坏了」")

for rel, name, needle in (
    ("platform/ReplyRunner.kt", "ReplyRunner（自动/连点/演示）", "pkg = profile.pkg"),
    ("ui/MainActivity.kt", "首页手动试填", "pkg = pkg"),
):
    src = read(path(*rel.split("/")))
    check(needle in src,
          f"{name} 把真实包名传进 decide（不传 = BOSS 里开着也不生效）")

print("[3] 游标独立")
pk = seg(eng, "private fun pickFixedReply")
check("config.fixedReplyCursor" in pk,
      "pickFixedReply 用的是 fixedReplyCursor")
check("greetingCursor" not in pk,
      "不许碰 greetingCursor —— 一发固定话术就推进开场白游标，两个库互相踩")

print("[4] 设置页：输入框 + 真的写回（开关已挪去插件页）")
check("config.fixedReplyOn" not in set_src,
      "设置页里没有第二个开关（`config.fixedReplyOn` 一次都不该出现）")
check('"fixedReplyLines"' in set_src,
      "设置页建了 fixedReplyLines 输入框")
check(re.search(r'config\.fixedReplyLines\s*=\s*inputs\["fixedReplyLines"\]', set_src) is not None,
      "save() 从 inputs 写回 config（不写回 = 填完保存、重启就没了）")

print("[5] 摘要那一行是三态")
check("!config.feature(Feature.FIXED_REPLY)" in set_src
      and "config.fixedReplyLines.isEmpty()" in set_src,
      "摘要区分「关着 / 开着但库空 / N 条轮换」—— 只写 N 条时，开关关着也像在跑")
check('"固定回复" to fixedReply' in set_src,
      "摘要列表里真的有这一行（算了不放上去 = 白算）")

print()
if fails:
    print(f"{len(fails)} 项不通过。")
    raise SystemExit(1)
print("固定回复库接线全部通过。")
