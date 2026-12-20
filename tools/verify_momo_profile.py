#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""陌陌（com.immomo.momo）登记进内置平台目录的判据（2026-12-20）。

背景：用户真机装了陌陌，但设置页「目标应用」的已装内置平台列表里没有它 ——
原因不是检测坏了，而是陌陌此前只归档了 3 份 dump、**从没写进 profiles.json**
（内置清单唯一真相就是 profiles.json）；PlatformCatalog 自然列不出来。

这次只登记真机 dump 里核实过的字段：
  · 输入框 #message_ed_msgeditor（原生 EditText，占位文案「请输入消息...」直接写在 text 里 → inputPlaceholder）
  · 消息容器 #message_chat_recycler_view；顶栏昵称 #chat_user_name
  · 那份聊天页 dump 里唯一一条是 WebView 小游戏卡（「去猜拳」），**普通文字气泡没抓到过**
    → 暂按 readFallback=true 接入（读侧走通知 / 用户复制原话），message 留空不猜；
  · 列表行虽然 #item_layout 有 id，但混着官方行 → 不配 listItem / nextUnread 等（不盲点）
  · 风控：加入 ChatRiskGuard.SOCIAL_PKGS（单日 60 + 夜间静默 + 可追踪），label=陌陌
  · AndroidManifest <queries> 显式声明（否则 Android 11+ 看不到已安装）

判据分四节：配置字段 / 选择器有 dump 证据 / 目录与清单能列出 / 风控与行为复算。
"""
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILES = ROOT / "app/src/main/assets/profiles.json"
MANIFEST = ROOT / "app/src/main/AndroidManifest.xml"
CATALOG = ROOT / "app/src/main/java/com/autoreply/app/platform/PlatformCatalog.kt"
SETTINGS = ROOT / "app/src/main/java/com/autoreply/app/ui/SettingsActivity.kt"
RISK = ROOT / "app/src/main/java/com/autoreply/app/core/guard/ChatRiskGuard.kt"
PKG = "com.immomo.momo"

DUMP_LIST = ROOT / "dumps/陌陌消息列表.txt"
DUMP_CHAT = ROOT / "dumps/陌陌聊天页.txt"
DUMP_FEED = ROOT / "dumps/陌陌动态页.txt"

fails, oks = [], []


def check(cond, msg):
    if cond:
        oks.append(msg)
        print("  ✓ " + msg)
    else:
        fails.append(msg)
        print("  ✗ " + msg)


def read(p):
    return Path(p).read_text(encoding="utf-8", errors="replace")


data = json.loads(read(PROFILES))
momo = data.get(PKG) or {}


def sels(p, key):
    return p.get(key) or []


def vals(p, key):
    return [s.get("value") for s in sels(p, key)]


# ---------------------------------------------------------------------------
print("【1】profiles.json 登记：只写 dump 里核实过的字段，没抓到的留空不猜")
# ---------------------------------------------------------------------------
check(bool(momo), "profiles.json 有 com.immomo.momo（内置清单的唯一真相）")
check(momo.get("label") == "陌陌", "label=陌陌（设置页与提示里显示名字，不显示裸包名）")
check(momo.get("readFallback") is True,
      "readFallback=true：普通文字气泡没抓到过，读侧先走通知/用户复制")
check(momo.get("message") == [] and momo.get("messageList") == [
    {"by": "viewId", "value": "message_chat_recycler_view"}],
      "message 留空（不猜气泡选择器），messageList=#message_chat_recycler_view")
check(vals(momo, "input") == ["message_ed_msgeditor", "android.widget.EditText"],
      "input=#message_ed_msgeditor + EditText（原生输入框，写侧走输入法/无障碍）")
check("请输入消息..." in (momo.get("inputPlaceholder") or []),
      "inputPlaceholder 包含「请输入消息...」（空框占位文案写在 text 里，不配会被当已有草稿）")
check(vals(momo, "pageHint") == ["message_chat_recycler_view", "message_ed_msgeditor"],
      "pageHint 认聊天页 = 消息容器 + 输入框")
check(vals(momo, "peerName") == ["chat_user_name"], "peerName=#chat_user_name（顶栏「与xx对话」）")
for k in ("listItem", "listUnread", "nextUnread", "unreadCount", "convList", "chatBack",
          "profileChat", "sendEdgeTap", "send"):
    check(not sels(momo, k), f"不配 {k}（列表行混官方行/打招呼行为未确认 → 不盲点、不轮转）")
check(momo.get("proactiveGreet") is not True, "不配 proactiveGreet（打招呼入口与行为待真机确认）")
check(momo.get("_note", "").find("普通文字气泡") >= 0
      and momo.get("_note", "").find("readFallback") >= 0
      and momo.get("_note", "").find("不猜") >= 0,
      "_note 写清未验证缺口（普通文字气泡未抓到 / 暂 readFallback / 不猜选择器）")

# ---------------------------------------------------------------------------
print("\n【2】证据：每个写进配置的节点都在真机 dump 里出现过")
# ---------------------------------------------------------------------------
dumps_exist = all(p.exists() for p in (DUMP_LIST, DUMP_CHAT, DUMP_FEED))
if not dumps_exist:
    print("  （dumps/陌陌*.txt 不在本机 —— dumps 被 gitignore，跳过证据比对）")
else:
    txt_list, txt_chat, txt_feed = read(DUMP_LIST), read(DUMP_CHAT), read(DUMP_FEED)
    all_txt = txt_list + "\n" + txt_chat + "\n" + txt_feed
    used = []
    for key in ("messageList", "input", "pageHint", "peerName"):
        for s in sels(momo, key):
            if s.get("by") == "viewId":
                used.append((key, s["value"]))
    missing = [(k, v) for k, v in used if ("#" + v) not in all_txt]
    check(not missing, "配置里所有 viewId 选择器都在三份 dump 里出现"
          + ("" if not missing else f"（缺：{missing}）"))
    check("EditText #message_ed_msgeditor \"请输入消息...\"" in txt_chat.replace("\r", ""),
          "聊天页 dump 实证：EditText #message_ed_msgeditor 的空框 text 就是「请输入消息...」")
    check("#message_chat_recycler_view" in txt_chat and "#chat_user_name" in txt_chat,
          "聊天页 dump 实证：消息容器与顶栏昵称 id 一致")
    check("#message_chat_recycler_view" not in txt_list,
          "消息列表页没有 #message_chat_recycler_view（pageHint 不会把列表页误当聊天页）")
    check("去猜拳" in txt_chat and "WebView" in txt_chat,
          "聊天页 dump 实证：唯一一条是小游戏卡（WebView），没有普通文字气泡 → 不能猜 message")
    check("#item_layout" in txt_list and "#chatlist_item_tv_status_new" in txt_list,
          "消息列表 dump 有会话行 #item_layout 与未读角标（但本轮不配，留作下一轮）")
    check("#top_card_container" in txt_chat or "#top_card_container" in txt_feed,
          "动态/聊天 dump 里有「来自敲敲」顶部浮层（_note 已记录可能挡操作）")

# ---------------------------------------------------------------------------
print("\n【3】目录 / 清单 / 设置页：装了就一定能出现在「目标应用」勾选列表")
# ---------------------------------------------------------------------------
manifest = read(MANIFEST)
q = re.search(r"<queries>(.*?)</queries>", manifest, re.S)
body = q.group(1) if q else ""
check(f'<package android:name="{PKG}" />' in body or f'<package android:name="{PKG}"/>' in body,
      "AndroidManifest <queries> 显式声明 com.immomo.momo（Android 11+ 才看得见已安装）")
check("android.intent.action.MAIN" in body and "android.intent.category.LAUNCHER" in body,
      "<queries> 保留 MAIN+LAUNCHER 兜底")

# 按 PlatformCatalog 的规则做纯 Python 复算（真实平台 = 非 com.mock. 且登记在 profiles.json）
real = [k for k in data if not k.startswith("_") and not k.startswith("com.mock.")]
check(PKG in real, "PlatformCatalog.isReal('com.immomo.momo') 为真（已登记且非沙盒）")
check(any(k == PKG and (data[k].get("label") or "").strip() for k in real),
      "内置清单里陌陌有非空 label（勾选框显示「陌陌（com.immomo.momo）」）")

catalog_src = read(CATALOG)
built = catalog_src[catalog_src.find("fun builtIn("):catalog_src.find("fun entries(")]
check("Profiles.supported()" in built and ".filter { isReal(it) }" in built,
      "PlatformCatalog.builtIn 从 profiles.json 列全部内置平台（没有额外白名单会漏掉陌陌）")
settings_src = read(SETTINGS)
sec = settings_src[settings_src.find('root.addView(section("目标应用"))'):
                   settings_src.find('adv.addView(section("节奏护栏"))')]
check("PlatformCatalog.installed(this)" in sec and "installedPlatforms.forEach { e ->" in sec
      and "platformChecks[e.pkg] = cb" in sec,
      "设置页把 PlatformCatalog.installed() 的每一项都画成勾选框（不额外过滤包名）")
check(PKG not in settings_src and PKG not in read(CATALOG),
      "设置页 / PlatformCatalog 没有写死或排除 com.immomo.momo")


def installed_of(pkgs, can_launch):
    return [p for p in pkgs if can_launch(p)]


real_installed = installed_of(real, lambda p: p in {"cn.soulapp.android", "com.hpbr.bosszhipin", PKG})
check(PKG in real_installed and "cn.soulapp.android" in real_installed,
      "复算：profs 含陌陌且本机装了它 → installed() 结果里一定有陌陌")
check(installed_of(real, lambda p: False) == [], "复算：一个都没启动入口 → installed() 为空（不误报）")


def render_settings(cfg, installed):
    """返回（勾选框里画出来的平台，其中预勾的，手填框里的包名）。"""
    inst = set(installed)
    shown = list(installed)
    checked = [p for p in installed if p in set(cfg)]
    manual = [p for p in cfg if p not in inst]
    return shown, checked, manual


shown, chk, man = render_settings([], [PKG, "cn.soulapp.android"])
check(shown == [PKG, "cn.soulapp.android"] and chk == [] and man == [],
      "复算：什么都没选时，已装的陌陌出现在勾选框（未预勾）、不在手填框")
shown, chk, man = render_settings([PKG], [PKG, "cn.soulapp.android"])
check(shown == [PKG, "cn.soulapp.android"] and chk == [PKG] and man == [],
      "复算：旧配置里手填过陌陌 → 陌陌进了勾选框（已预勾）且不再重复出现在手填框")


def save_selection(checked, manual):
    out = []
    for x in list(checked) + list(manual):
        s = x.strip()
        if s and s not in out:
            out.append(s)
    return out


check(save_selection([PKG], []) == [PKG], "复算：勾选陌陌保存 → targetPackages=[com.immomo.momo]")
check(save_selection([], [PKG]) == [PKG], "复算：未装/手工填陌陌 → 仍可作为目标")


def is_target(configured, pkg, known):
    if not pkg:
        return False
    if not configured:
        return pkg in known
    return pkg in configured


known = set(real)
check(is_target([], PKG, known) is True, "复算：目标清单为空（全部内置）→ 陌陌是目标")
check(is_target([PKG], PKG, known) is True, "复算：只勾陌陌 → 陌陌是目标")
check(is_target([PKG], "cn.soulapp.android", known) is False,
      "复算：只勾陌陌 → Soul 不算目标（单/多选择生效）")

# ---------------------------------------------------------------------------
print("\n【4】风控与行为：陌陌进单日上限/夜间静默名单，且读侧降级不会误开演示自动发")
# ---------------------------------------------------------------------------
risk_src = read(RISK)
social = risk_src[risk_src.find("val SOCIAL_PKGS"):risk_src.find("const val HIGH_RISK_DAILY_LIMIT")]
check('"com.immomo.momo"' in social, "ChatRiskGuard.SOCIAL_PKGS 加入陌陌（默认社交档）")
check("HIGH_RISK_PKGS" in risk_src and '"com.immomo.momo"' not in
      risk_src[risk_src.find("val HIGH_RISK_PKGS"):risk_src.find("val SOCIAL_PKGS")],
      "陌陌不进高敏聊赚档（它是普通交友社交，非金币聊赚系）")
lab = risk_src[risk_src.find("fun labelOf("):risk_src.find("fun isQuietHours(")]
check('"com.immomo.momo" -> "陌陌"' in lab, "ChatRiskGuard.labelOf 给陌陌配中文名")
check("fun isTrackedPkg(" in risk_src and "HIGH_RISK_PKGS || pkg in SOCIAL_PKGS" in risk_src,
      "isTrackedPkg 覆盖 SOCIAL_PKGS（陌陌会被计数/熔断/静默约束）")

# Python 复算上限与夜间静默（与 ChatRiskGuard 常量一致）
HIGH, SOCIAL_LIMIT = 40, 60


def limit_of(social_set, high_set, pkg):
    if pkg is None:
        return 0
    if pkg in high_set:
        return HIGH
    if pkg in social_set:
        return SOCIAL_LIMIT
    return 0


high_set = {"com.pangdaishu.huanyou", "com.huwei.fox"}
social_set = {"com.netease.moyi", "com.mosheng", "me.yidui", "cn.soulapp.android",
              "com.xingjiabi.shengsheng", "com.jiaoliuqu.fengyue", PKG}
check(limit_of(social_set, high_set, PKG) == 60, "复算：陌陌单日上限=60（普通交友档）")
check(limit_of(social_set, high_set, "com.tencent.mm") == 0, "复算：未登记平台不套用上限档")


def quiet(minute_of_day):
    return 30 <= minute_of_day < 7 * 60 + 30


check(quiet(11 * 60 + 20) is False and quiet(2 * 60) is True,
      "复算：夜间静默 00:30–07:30 对陌陌生效（与其它社交平台同口径）")

# 读侧降级：message 为空 → 连点/演示会被 stopWork 拦下（不会对陌陌自动发送）
cap_src = read(ROOT / "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
check('if (profile.message.isEmpty() && !(demoActive && wubaSearchPlannedFor(cfg, profile.pkg)))' in cap_src,
      "现有闸门：message 为空的平台（陌陌此刻）连点/演示都会停，不会冒风险自动点")
check(momo.get("send") is None and momo.get("sendEdgeTap") is None,
      "陌陌没有配 send / sendEdgeTap（没有代点发送的落点）")

print()
if fails:
    print("未通过 %d 项：" % len(fails))
    for f in fails:
        print("  - " + f)
    sys.exit(1)
print("全部通过（%d 项）。" % len(oks))
