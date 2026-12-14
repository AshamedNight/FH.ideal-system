#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「固定回复库」的接线检查（2026-12-14）。

## 为什么需要它

这个功能出错的形态和别的不一样：**它不会崩、不会报错，只会静默退回模型**。
界面上两句都是「一句话填进输入框」，区别只在不花 token、内容永远是那几句。
所以判据只钉那些「一错就看不出来」的接缝：

1. 开关键、库、游标**三个键必须各是各的**。复用 `KEY_REJOIN_GREETINGS` 那种写法
   会让两个库互相覆盖，症状是"改了固定库，二次招呼也变了"。
2. 引擎里这道分支必须**在模型之前**，且条件两半都在：
   `fixedReplyOn`（用户按场景开）+ `isNotEmpty`（空库退回模型）。
   少后半个 = 库一清空就再也不回话了；少前半个 = 别的平台也被顶上固定话术。
3. 游标必须是 `fixedReplyCursor`。写成 `greetingCursor` 表面能跑，
   实际是"发一条固定话术，开场白也前进一格" —— 两个库互相踩。
4. 开关默认必须 false。默认 true 等于给所有老用户静默换了个回复引擎。
5. 设置页 `save()` 必须真的把 inputs 写回 config。
   只建输入框不写回 = 填完保存、重启就没了（`listItem` 那次的老毛病）。
6. 摘要那一行必须三态（关着 / 开着但库空 / N 条轮换）。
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

print("[1] 三个键各是各的，且默认关着")
kmap = dict(re.findall(r'private const val (KEY_FIXED_REPLY(?:_ON|_CURSOR)?)\s*=\s*"([^"]+)"', cfg))
check(kmap.get("KEY_FIXED_REPLY_ON") == "fixed_reply_on"
      and kmap.get("KEY_FIXED_REPLY") == "fixed_reply_lines"
      and kmap.get("KEY_FIXED_REPLY_CURSOR") == "fixed_reply_cursor",
      f"三个键各写各的值：{kmap}（复用 rejoin/greeting 的键会让两个库互相覆盖）")

on = seg(cfg, "var fixedReplyOn")
check("sp.getBoolean(KEY_FIXED_REPLY_ON, false)" in on,
      "开关默认 false —— 默认 true 等于给所有老用户静默换了回复引擎")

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
check("if (config.fixedReplyOn)" in head,
      "分支条件里有 fixedReplyOn —— 少了它，别的平台也被顶上固定话术")
check(re.search(r"if \(fixed\.isNotEmpty\(\)\)", head) is not None,
      "分支条件里有库非空 —— 少了它，库一清空就再也不回话了")
tail = eng[i_pick:i_pick + 200]
check('source = "固定回复库"' in tail,
      "返回值标了「固定回复库」—— 日志里要能分清这句是库还是模型写的")
check("single = true" in tail,
      "single = true：库里的每一行是一条完整消息，不能被分条器按逗号拆开")

print("[3] 游标独立")
pk = seg(eng, "private fun pickFixedReply")
check("config.fixedReplyCursor" in pk,
      "pickFixedReply 用的是 fixedReplyCursor")
check("greetingCursor" not in pk,
      "不许碰 greetingCursor —— 一发固定话术就推进开场白游标，两个库互相踩")

print("[4] 设置页：开关 + 输入框 + 真的写回")
check('check("固定回复库优先（关掉就走模型）", config.fixedReplyOn)' in set_src,
      "设置页有开关")
check('"fixedReplyLines"' in set_src,
      "设置页建了 fixedReplyLines 输入框")
check(re.search(r'config\.fixedReplyLines\s*=\s*inputs\["fixedReplyLines"\]', set_src) is not None,
      "save() 从 inputs 写回 config（不写回 = 填完保存、重启就没了）")

print("[5] 摘要那一行是三态")
check("!config.fixedReplyOn" in set_src and "config.fixedReplyLines.isEmpty()" in set_src,
      "摘要区分「关着 / 开着但库空 / N 条轮换」—— 只写 N 条时，开关关着也像在跑")
check('"固定回复" to fixedReply' in set_src,
      "摘要列表里真的有这一行（算了不放上去 = 白算）")

print()
if fails:
    print(f"{len(fails)} 项不通过。")
    raise SystemExit(1)
print("固定回复库接线全部通过。")
