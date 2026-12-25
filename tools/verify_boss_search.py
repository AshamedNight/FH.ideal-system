#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「BOSS 搜索并打招呼」接线检查。

## 为什么需要它

这个功能错起来的形态都是**静默不动 / 静默乱动**，没有一种是会崩的：

1. 插件项没写 `onByDefault = false` / `actsForYou` → 装完就是开着的，会自己搜岗位点
   「立即沟通」（会被平台当成刷量，撤不回来）。
2. 执行路径用了单参 `feature(Feature.BOSS_SEARCH)` → 别的平台也会去找搜索框点。
3. 主循环没挂在演示上 / 没挂在 batchStep 的风险横幅之后 → 熔断了还在点。
4. 消息列表页那个「搜索联系人、公司、聊天记录」的 `#et_input` 也是 EditText，
   不排掉它就会把职位关键词写进聊天搜索框 → 永远搜不出岗位。
5. 半截岗位卡片不过滤 → 卡片中心可能落在 `#iv_improper`（举报）上。
6. 没回读校验的 `ACTION_SET_TEXT` 返回 true 不代表写进去了 → 拿着旧关键词搜。
7. 没落盘去重 / 没等界面反应就重复点 → 同一个岗位被打两次招呼。
8. 没有间隔（或沿用演示 4~10 秒）→ 连点「立即沟通」是平台最容易识别的特征。
9. 设置页不写回 / 整段不跟插件显隐 / 摘要不是三态 → 填了不生效或关着却像在跑。
10. 定时器不登记 demoRestTask → 「停止」撤不掉、心跳误报卡住。

判据尽量钉在「一改就静默失效」的接缝上；选择器值按 2026-11-13 真机 dump
（结果页 / 详情页 / 消息列表页底部 tab）核对。
"""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")


def path(*parts):
    return os.path.join(J, *parts)


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def between(text, start, end, label):
    i = text.find(start)
    if i < 0:
        return ""
    j = text.find(end, i + len(start))
    return text[i:j if j > i else len(text)]


def fn_body(src, name, span=4000):
    m = re.search(r"(?:private )?fun " + re.escape(name) + r"\(", src)
    if not m:
        return ""
    i = m.start()
    j = src.find("\n    private fun ", i + 10)
    j2 = src.find("\n    fun ", i + 10)
    if j2 > i and (j < 0 or j2 < j):
        j = j2
    return src[i:j if 0 < j < i + span else i + span]


CFG = path("core", "AppConfig.kt")
FEAT = path("core", "Features.kt")
SET = path("ui", "SettingsActivity.kt")
SEL = path("platform", "Selector.kt")
NQ = path("platform", "NodeQuery.kt")
TW = path("platform", "TextWriter.kt")
CAP = path("capture", "CaptureService.kt")
STORE = path("core", "guard", "BossSearchStore.kt")
PROFILES = os.path.join(ROOT, "app", "src", "main", "assets", "profiles.json")

fails = []


def check(cond, msg):
    if cond:
        print("  ok   " + msg)
    else:
        fails.append(msg)
        print("  FAIL " + msg)


cfg = read(CFG)
feat = read(FEAT)
set_src = read(SET)
sel = read(SEL)
nq = read(NQ)
tw = read(TW)
cap = read(CAP)
store_src = read(STORE) if os.path.exists(STORE) else ""
prof = json.loads(read(PROFILES))
boss = prof.get("com.hpbr.bosszhipin", {})

# ---------------------------------------------------------------------------
print("[1] 插件项：BOSS 组、出厂关、会替你出手、只对 BOSS")
# ---------------------------------------------------------------------------
blk = re.search(r"\n    BOSS_SEARCH\(\n(.*?)\n    \),", feat, re.S)
check(blk is not None, "Features.kt 里有 BOSS_SEARCH 项")
body = blk.group(0) if blk else ""
check('"boss_search"' in body and "FeatureGroup.BOSS" in body,
      "id 是 boss_search 且属于 BOSS 组（id 一旦发布不可改）")
check("onByDefault = false" in body,
      "显式 onByDefault = false —— 默认开等于装完就会自己点「立即沟通」")
check("actsForYou = true" in body,
      "actsForYou = true —— 三项预设（含「全开」）都不会顺手打开它")
check('val BOSS_PKGS = setOf("com.hpbr.bosszhipin")' in feat,
      "BOSS_PKGS 仍然是 com.hpbr.bosszhipin")
scope = between(feat, "val scopePkgs", "fun appliesTo(", "scopePkgs")
check("FeatureGroup.BOSS" in scope and "Features.BOSS_PKGS" in scope,
      "scopePkgs 只收窄 BOSS 组（写反了会把普通功能一起锁死）")

# ---------------------------------------------------------------------------
print("\n[2] 配置：独立键、没有第二个开关")
# ---------------------------------------------------------------------------
check('private const val KEY_BOSS_SEARCH_KEYWORDS = "boss_search_keywords"' in cfg,
      "关键词键是独立的 boss_search_keywords")
lib = between(cfg, "var bossSearchKeywords", "偶尔分条发", "bossSearchKeywords")
check("getString(KEY_BOSS_SEARCH_KEYWORDS" in lib and "putString(" in lib
      and "KEY_BOSS_SEARCH_KEYWORDS" in lib.split("putString(")[-1],
      "读写用的是同一个键（读一个写另一个 = 存了读不回来）")
check("var bossSearchOn" not in cfg and "KEY_BOSS_SEARCH_ON" not in cfg,
      "AppConfig 里没有第二个开关 —— 开关只在插件页 Feature.BOSS_SEARCH")

# ---------------------------------------------------------------------------
print("\n[3] 设置页：输入框、真的写回、跟插件显隐、摘要三态")
# ---------------------------------------------------------------------------
check('"bossSearchKeywords"' in set_src, "设置页建了 bossSearchKeywords 输入框")
check(re.search(r'config\.bossSearchKeywords\s*=\s*inputs\["bossSearchKeywords"\]', set_src) is not None,
      "save() 从 inputs 写回 config（不写回 = 填完保存、重启就没了）")
box = between(set_src, "val bossSearchBox", "root.addView(bossSearchBox)", "bossSearchBox")
check('tag = "skipWhenGone"' in box,
      "整段带 skipWhenGone：关掉插件时编号也要跳过它")
check("if (config.feature(Feature.BOSS_SEARCH) || config.feature(Feature.WUBA_SEARCH))" in set_src,
      "插件里没开「搜索并打招呼」也没开 58「搜索并投递」时整段隐藏（任一开启才露出共用的关键词格）")
summary = between(set_src, "val bossSearch = when", "val offFeatures", "summary")
check("!config.feature(Feature.BOSS_SEARCH)" in summary
      and "config.bossSearchKeywords.isEmpty()" in summary,
      "摘要区分「插件关着 / 开着但关键词空 / N 个关键词」三态")
check('"BOSS 搜索" to bossSearch' in set_src, "摘要列表里真的有这一行")

# ---------------------------------------------------------------------------
print("\n[4] 选择器：PlatformProfile 字段、解析、profiles.json 值")
# ---------------------------------------------------------------------------
SEL_FIELDS = ["searchEntry", "searchHint", "searchTab", "searchInput", "searchSubmit",
              "jobList", "jobCard", "jobTitle", "jobCompany", "jobChatButton",
              "jobDetail", "messageTab", "convTabBar", "convTabAll",
              "convPosition", "convLast", "convStatus"]
for f in SEL_FIELDS:
    check(re.search(rf"val {f}: List<Selector>", sel) is not None,
          f"PlatformProfile 有 {f}")
    check(f'o.selectors("{f}")' in sel, f"Profiles.parse 解析了 {f}（写了不解析 = 摆设）")
check("val searchInputIgnore: List<String>" in sel
      and 'o.strings("searchInputIgnore")' in sel,
      "searchInputIgnore（字符串列表）有字段也有解析")


def vals(key):
    out = []
    for it in boss.get(key) or []:
        if isinstance(it, dict) and it.get("value"):
            out.append(it["value"])
    return out


check("constraintLayout_search_input" in vals("searchEntry"),
      "searchEntry 命中结果页搜索条 #constraintLayout_search_input（dump.txt）")
check("tv_search_hint" in vals("searchHint"),
      "searchHint 是 #tv_search_hint（结果页上显示的当前关键词）")
check("cl_tab_1" in vals("searchTab"),
      "searchTab 是底部「职位」tab #cl_tab_1（boss消息列表.txt）")
check(vals("jobList") == ["recyclerView_list", "rv_list"],
      "jobList 认 #recyclerView_list（旧结果页）和 #rv_list（2026-12-15 职位页 dump），不混筛选条")
check("recyclerview_filter_new" not in vals("jobList")
      and "recyclerView_lable_filter" not in vals("jobList"),
      "jobList 没混进筛选条那两个 RecyclerView")
check("boss_job_card_view" in vals("jobCard"), "jobCard 是卡片锚点 #boss_job_card_view")
check("tv_position_name" in vals("jobTitle") and "tvJobNameIcon" in vals("jobTitle"),
      "jobTitle 认 #tv_position_name（旧）和 #tvJobNameIcon（2026-12-15 搜索结果页 dump）")
check("tv_company_name" in vals("jobCompany"), "jobCompany 是 #tv_company_name")
check("btn_chat" in vals("jobChatButton"),
      "jobChatButton 是详情页底部 #btn_chat（「立即沟通/继续沟通」）")
check("tv_description" in vals("jobDetail") and "ll_textmodule" in vals("jobDetail"),
      "jobDetail 认详情页 JD 正文（#tv_description / #ll_textmodule）")
check("iv_back" in vals("jobBack") and "iv_back_ai" in vals("jobBack"),
      "jobBack 认详情页/会话页 #iv_back 和搜索页 #iv_back_ai（返回不用系统全局返回键）")
check("et_search" in vals("searchInput") and "tv_search" in vals("searchSubmit"),
      "searchInput=#et_search、searchSubmit=#tv_search（2026-12-15 搜索页面 dump）")
check("ly_menu" in vals("searchEntry"),
      "searchEntry 认职位页顶栏图标组 #ly_menu（再由 NodeQuery 取最右那颗放大镜）")
check("搜索联系人" in (boss.get("searchInputIgnore") or [])
      and "聊天记录" in (boss.get("searchInputIgnore") or []),
      "searchInputIgnore 排掉消息页那个「搜索联系人、公司、聊天记录」的框")
check("cl_tab_3" in vals("messageTab"),
      "messageTab 是底部「消息」tab #cl_tab_3（查回复时从搜索页切过去）")
check("contact_tab_view" in vals("convTabBar") and "全部" in vals("convTabAll"),
      "convTabBar=#contact_tab_view、convTabAll=文案「全部」（消息页分类标签，2026-12-18 dump）")
check("tv_position" in vals("convPosition")
      and "tv_msg" in vals("convLast")
      and "iv_msg_status" in vals("convStatus"),
      "消息行字段 convPosition/convLast/convStatus 按 2026-12-10 消息列表 dump 配齐")
check(any(it.get("by") == "contentDescContains" and it.get("value") == "搜索"
          for it in (boss.get("searchEntry") or []))
      and any(it.get("by") == "viewIdEnds" and it.get("value") == "search"
              for it in (boss.get("searchEntry") or [])),
      "searchEntry 也认 desc 含「搜索」/ viewId 以 search 结尾的放大镜图标")
check(boss.get("send") == [],
      "BOSS 的 send 仍然留空（搜索流程不点聊天框的发送键）")

# ---------------------------------------------------------------------------
print("\n[5] NodeQuery：排除消息搜索框、半截卡片过滤、写入回读、提交整句")
# ---------------------------------------------------------------------------
jc = fn_body(nq, "jobCards")
check("profile.jobTitle.any { it.matches(n) }" in jc, "jobCards 按 jobTitle 找可见标题")
check("tb.bottom > listRect.bottom" in jc and "cb.bottom > listRect.bottom" in jc,
      "半截卡片（标题或卡片底边越过列表底边）必须过滤 —— 点歪会点到举报 #iv_improper")
check("n.isVisibleToUser" in jc and "seen.add(key)" in jc,
      "只取可见卡片 + 按职位名/公司去重")
jco = fn_body(nq, "jobCardOf")
check("profile.jobCard.any { it.matches(cur) }" in jco and "if (from.isClickable)" in jco,
      "jobCardOf 从标题往上找卡片锚点，再找可点祖先")
jcb = fn_body(nq, "jobChatButton")
check("profile.jobChatButton.any { it.matches(n) }" in jcb,
      "jobChatButton 按配置找 #btn_chat")
check('t != "立即沟通" && t != "继续沟通"' in jcb and "bottomStart" in jcb,
      "jobChatButton 认不出 id 时按「立即沟通/继续沟通」文案兜底（改 id 也不把 JD 当结果页滑走）")
jdp = fn_body(nq, "jobDetailPage")
check("profile.jobDetail" in jdp and "isVisibleToUser" in jdp,
      "jobDetailPage 用 JD 正文节点认出详情页")
shint = fn_body(nq, "searchHint")
check("searchInputNode(root, profile)?.text" in shint,
      "searchHint 读不到 #tv_search_hint 时退回搜索框 #et_search 里的词")
jbk = fn_body(nq, "jobBackNode")
check("profile.jobBack.any { it.matches(n) }" in jbk and "clickableAnchor(hit)" in jbk,
      "jobBackNode 按配置找可见的 #iv_back")
sen = fn_body(nq, "searchEntryNode")
check("for (sel in profile.searchEntry)" in sen
      and "looksLikeContactSearch(n, profile)" in sen
      and "searchEntryAnchor(hit)" in sen,
      "searchEntryNode 按声明顺序试配置（更具体的在前），且排掉消息页的聊天搜索框")
sea = fn_body(nq, "searchEntryAnchor")
check("hit.isClickable" in sea and "maxByOrNull { r(it).left }" in sea,
      "命中图标组容器（#ly_menu）时取最右那颗可点图标（右边是放大镜，左边是「+」）")
check("topRightSearchIcon(root, profile)" in sen,
      "searchEntryNode 配置都命中不到时，兜底找右上角放大镜图标")
tri = fn_body(nq, "topRightSearchIcon")
check("clickableAnchor(n)" in tri and "maxByOrNull { r(it).right }" in tri
      and "rightStart" in tri and "topLimit" in tri,
      "topRightSearchIcon 兼容不可点 ImageView（点父容器），按顶栏右上角筛后取最右那颗")
hc = fn_body(nq, "hasComposer")
check("searchInputNode(root, profile) != null" in hc,
      "hasComposer 排除搜索输入页（#et_search 拿焦点时不能被当成聊天输入框）")
mtn = fn_body(nq, "messageTabNode")
check("profile.messageTab.any { it.matches(n) }" in mtn and "clickableAnchor(hit)" in mtn,
      "messageTabNode 按配置找底部「消息」tab")
cat = fn_body(nq, "convAllTabNode")
check("profile.convTabAll" in cat and "profile.convTabBar" in cat
      and "clickableAnchor(hit)" in cat,
      "convAllTabNode 在 convTabBar 范围内找 convTabAll 文案并返回可点祖先（全部标签）")
mlp = fn_body(nq, "messageListPage")
check("hasComposer(root, profile)" in mlp and "jobList(root, profile)" in mlp
      and "jobChatButton(root, profile)" in mlp and "searchInputNode(root, profile)" in mlp
      and "profile.messageTab" in mlp and "profile.listItem" in mlp,
      "messageListPage 用「底部 tab + 会话行」认消息页，并排掉聊天/结果/详情/搜索输入页")
cvr = fn_body(nq, "convRows")
check("profile.listItem.any { it.matches(n) }" in cvr
      and "nodeTextIn(row, profile.convPosition)" in cvr
      and "nodeTextIn(row, profile.convLast)" in cvr
      and "nodeTextIn(row, profile.convStatus)" in cvr
      and "convRowOf(nameNode)" in cvr,
      "convRows 从 #tv_name 往上找可点行容器，读职位/最后一条/状态")
csz = fn_body(nq, "looksLikeContactSearch")
check("profile.searchInputIgnore" in csz and "hintText" in csz and "contentDescription" in csz,
      "looksLikeContactSearch 按配置的提示词查 text/hint/desc，并往上覆盖容器")
sin = fn_body(nq, "searchInputNode")
check("profile.input.any { it.matches(n) }" in sin
      and "looksLikeContactSearch(n, profile)" in sin,
      "searchInputNode 排除聊天输入框和消息页搜索框（否则会把关键词写错地方）")
check("minByOrNull { r(it).top }" in sin, "多个可编辑节点时取最上面那个（搜索框在顶栏）")
fsi = fn_body(nq, "fillSearchInput")
check('ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, ""' in fsi
      and "ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, want" in fsi,
      "fillSearchInput 先清空再写入（带 composing 的框会拼成旧+新）")
check("input.text?.toString()?.trim() == want" in fsi,
      "写入后回读校验（ACTION_SET_TEXT 返回 true 不代表字进去了）")
ssn = fn_body(nq, "searchSubmitNode")
check('== "搜索"' in ssn and "topLimit" in ssn,
      "searchSubmitNode 用整句等于「搜索」且限屏幕上半部（包含匹配会命中提示语/气泡）")
sjl = fn_body(nq, "scrollJobList")
check("ACTION_SCROLL_FORWARD" in sjl and "list.parent" in sjl,
      "scrollJobList 先滚列表，列表不吃滚动时退到父容器")
check("fun swipeUpIn(" in tw and "dispatchGesture" in tw,
      "TextWriter.swipeUpIn 提供列表内手势上滑兜底（分屏按容器坐标）")

# 语义小复刻：半截卡片 / 隐藏卡片都必须被过滤（规则与 Kotlin jobCards 同一条）
def visible_cards(cards, list_bottom):
    out = []
    seen = set()
    for c in cards:
        if not c["visible"]:
            continue
        if c["title_bottom"] > list_bottom or c["card_bottom"] > list_bottom:
            continue
        if c["card_top"] < 0:
            continue
        key = c["title"] + "|" + c["company"]
        if key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


sample = [
    {"title": "高级法务专员", "company": "常法法律", "visible": True,
     "title_bottom": 809, "card_top": 664, "card_bottom": 1245},
    {"title": "法务经理/主管", "company": "山东润航资产管理", "visible": True,
     "title_bottom": 1390, "card_top": 1245, "card_bottom": 1826},
    # 第三张：底边 = 列表底边（2241）内，但整卡在视口下沿、desc 全 hidden —— 这里按“可见标题”仍可处理
    {"title": "半截卡片", "company": "X", "visible": True,
     "title_bottom": 2241, "card_top": 1900, "card_bottom": 2300},
    {"title": "隐藏卡片", "company": "Y", "visible": False,
     "title_bottom": 900, "card_top": 800, "card_bottom": 1000},
    {"title": "高级法务专员", "company": "常法法律", "visible": True,
     "title_bottom": 809, "card_top": 664, "card_bottom": 1245},
]
got = visible_cards(sample, 2241)
check("半截卡片|X" not in got, "语义复刻：卡片底边越过列表底边的被过滤")
check("隐藏卡片|Y" not in got, "语义复刻：不可见卡片被过滤")
check(got.count("高级法务专员|常法法律") == 1 and "法务经理/主管|山东润航资产管理" in got,
      "语义复刻：完整卡片保留且去重")

# ---------------------------------------------------------------------------
print("\n[6] CaptureService：演示闸、风险横幅之后、作用域开关")
# ---------------------------------------------------------------------------
step = between(cap, "private fun batchStep", "private fun afterBatchFill", "batchStep")
i_halt = step.find("haltIfRiskBanner(root, cfg)")
i_branch = step.find("if (demoActive && bossSearchPlannedFor(cfg, profile.pkg))")
i_composer = step.find("if (!NodeQuery.hasComposer(root, profile))")
check(i_branch > 0 and "bossSearchStep(root, profile, cfg)" in step[i_branch:i_branch + 220],
      "batchStep 里真的有搜索分支并在分支内 return")
check(i_halt >= 0 and i_branch > i_halt,
      "搜索分支排在 haltIfRiskBanner 之后（风险横幅一响就先熔断，不能接着点）")
check(i_composer > i_branch,
      "搜索分支排在「先确认是不是在聊天里」之前（结果页没有输入框，不能被当成列表页流程）")
planned = fn_body(cap, "bossSearchPlannedFor", 600)
check("cfg.featureOn(Feature.BOSS_SEARCH, pkg)" in planned
      and "cfg.bossSearchKeywords.isNotEmpty()" in planned,
      "搜索开关按平台算（featureOn 含 appliesTo），并且关键词非空")
check("cfg.feature(Feature.BOSS_SEARCH)" not in cap,
      "执行路径里没有单参 feature(BOSS_SEARCH)（那只管勾没勾，不管平台）")
bs = fn_body(cap, "bossSearchStep", 6000)
check("if (!demoActive) return" in bs, "bossSearchStep 自己开头也有 demoActive 硬闸")
check("bossSearchBusyUntil" in bs, "上一动作冷却期内不重复点同一张卡片")
check("bossReplyPhase != BOSS_REPLY_PHASE_OFF" in bs and "bossSearchReplyStep(" in bs,
      "复盘流程（每 30 个招呼去消息页）挂进搜索主循环")
i_reply = bs.find("bossReplyPhase != BOSS_REPLY_PHASE_OFF")
i_limit = bs.find("bossSearchGreeted >= demoLimit")
check(0 <= i_reply < i_limit,
      "查回复分支排在 demoLimit 停止之前（第 30 个刚好是上限时也先查完回复）")
check("bossSearchGreeted >= demoLimit" in bs and "stopDemo(" in bs,
      "打够 demoLimit 个岗位就停（不许无限点）")
check("bossSearchIdx >= keywords.size" in bs, "所有关键词搜完就停")
check("NodeQuery.jobChatButton" in bs and "NodeQuery.hasComposer" in bs
      and "NodeQuery.jobList" in bs and "NodeQuery.searchInputNode" in bs
      and "NodeQuery.searchEntryNode" in bs and "NodeQuery.searchTabNode" in bs
      and "NodeQuery.jobDetailPage" in bs and "bossSearchOnDetailWait(" in bs,
      "搜索主循环的每一屏判据都接上了（含详情页 JD 可见但按钮未认出）")
i_detail = bs.find("NodeQuery.jobDetailPage(root, profile)")
i_reslist = bs.find("if (list != null || cards.isNotEmpty())")
check(0 < i_detail < i_reslist,
      "详情页判据排在结果列表之前（详情页 #rv_list 是 JD 滚动容器，不能当结果列表滑）")
i_in = bs.find("NodeQuery.searchInputNode(root, profile)")
i_jl = bs.find("NodeQuery.jobList(root, profile)")
check("input != null && cards.isEmpty()" in bs and 0 <= i_in < i_jl,
      "搜索输入页判据排在结果列表之前（联想页下面也有 #recyclerView_list，不能当结果页一直上滑）")
check("tapNode(" in bs and "logAuto(" in bs, "所有点击走 tapNode、每一步写 logAuto")
check("bossSearchEntryTries > BOSS_SEARCH_ENTRY_MAX" in bs
      and "BOSS_SEARCH_ENTRY_MAX = 4" in cap,
      "点搜索入口/职位 tab 有次数上限（点了没反应不会原地无限点）")

res = fn_body(cap, "bossSearchOnResults", 7000)
check("store.isDone(key) || key in bossSearchSkipKeys" in res and "bossSearchStore()" in res,
      "点卡片前查落盘去重账本 + 本场跳过集（不查就会重复打招呼）")
loop = between(res, "for (card in cards)", "if (skipped > 0)", "cards")
check("tv_digest" not in loop and "contains(keyword" not in loop
      and "title.contains" not in loop and "company.contains" not in loop,
      "卡片循环不按 JD / 标题 / 公司是否含关键词过滤岗位（结果页可见岗位都打招呼）")
check("bossSearchNextGreetAt" in res and "BOSS_SEARCH_GAP_MIN_MS" in res,
      "结果页点下一张卡片前先等 60~150 秒间隔")
check("bossSearchSwipeStreak > BOSS_SEARCH_SWIPE_MAX" in res
      and "bossSearchAdvanceKeyword()" in res,
      "连续 4 屏没有新岗位就换下一个关键词")
check("bossSearchEntryTries > BOSS_SEARCH_ENTRY_MAX" in res
      and "if (hintMatches || acceptedWithoutHint) {" in res
      and "shownNorm.contains(keywordNorm" in res and "cards.isNotEmpty()" in res,
      "结果页有入口重试上限；关键词核对放宽（提示可含附加信息/读不到时按刚提交+有岗位兜底）")
det_wait = fn_body(cap, "bossSearchOnDetailWait", 1800)
check("BOSS_SEARCH_DETAIL_WAIT_MAX" in det_wait and "bossSearchSkipKeys.add(bossSearchPendingKey)" in det_wait
      and "bossSearchGoBack(" in det_wait and "scrollJobList" not in det_wait,
      "详情页按钮一直没认出时等几拍后跳过返回（绝不滑 JD / 换关键词）")
check("NodeQuery.scrollJobList(target)" in res and "TextWriter.swipeUpIn(this, target)" in res,
      "翻页先 ACTION_SCROLL_FORWARD，滑不动再手势上滑")

inp = fn_body(cap, "bossSearchOnInput", 4000)
check("NodeQuery.fillSearchInput(root, profile, keyword)" in inp,
      "搜索输入页写入关键词（走带清空 + 回读校验的那条）")
check("NodeQuery.searchSubmitNode(root, profile)" in inp
      and "ACTION_IME_ENTER" in inp,
      "提交先找「搜索」按钮，找不到用键盘搜索键兜底")
check("bossSearchSubmittedKeyword = keyword" in inp and "bossSearchSubmittedAt" in inp,
      "记下已提交的词/时刻（结果刷新前不重复点提交）")

det = fn_body(cap, "bossSearchOnDetail", 5000)
check('label.contains("继续")' in det and 'label.contains("立即")' in det,
      "详情页按 #btn_chat 文案分流：继续跳过 / 立即沟通")
check("bossSearchGreeted++" in det, "点了立即沟通才计数（跳过的不算）")
imm = between(det, 'label.contains("立即")', "else ->", "立即分支")
check("noteSentOk()" in imm,
      "点完立即沟通记一次发出（心跳 sent / idleSec 跟着动，后台检测页不会标成「卡住 · 本次已发 0」）")
i_inc = imm.find("bossSearchGreeted++")
check(i_inc > 0 and "bossSearchMarkDone()" in imm[i_inc:i_inc + 140],
      "点完立即沟通（立即分支里）立刻记落盘（不等确认，防重复点）")
check("bossSearchAwaitingGreet" in imm and "bossSearchGoBack(root, profile, \"打完招呼直接回结果列表\")" in imm,
      "点完立即沟通不等界面/回复，下一拍直接点返回结果列表")
check("BOSS_SEARCH_GREET_WAIT_TRIES" not in cap and "bossSearchGreetWaitTries" not in cap,
      "不再有「点了立即沟通后反复等按钮变化」的等待计数")
check("bossReplyCheckDue(bossSearchGreeted, demoLimit)" in imm
      and "BOSS_REPLY_PHASE_LEAVE_SEARCH" in imm
      and "if (replyDue)" in imm,
      "每打满 30 个招呼或到达本场上限时进入「退出搜索页查回复」阶段（上限 15 也能触发）")
due = fn_body(cap, "bossReplyCheckDue", 500)
check("greeted % BOSS_SEARCH_REPLY_EVERY == 0" in due and "greeted >= limit" in due,
      "bossReplyCheckDue：每满 30 个或达到本场上限都算到期")
leftf = fn_body(cap, "bossReplyCheckLeft", 700)
check("bossReplyCheckDue(greeted, limit)" in leftf and "minOf(" in leftf and "limit" in leftf,
      "bossReplyCheckLeft：倒计时按上限封顶（上限先到就按上限算）")
check("bossReplyGreetedTitles.add(bossSearchPendingTitle)" in imm,
      "打招呼时记下岗位名（查回复时按消息行「公司 | 职位」认回会话）")
else_blk = between(det, "else ->", "}", "else")
check('bossSearchSkipKeys.add(bossSearchPendingKey)' in else_blk
      and "bossSearchMarkDone()" not in else_blk,
      "按钮文案不认识只在本次跳过，不写进永久去重账本（否则该岗位以后永远不再打）")
check("bossSearchNextGreetAt = now + BOSS_SEARCH_GAP_MIN_MS" in det,
      "每个岗位之间排 60~150 秒随机间隔")
prog = fn_body(cap, "bossSearchProgressNote", 700)
check("bossSearchGreeted" in prog and "BOSS_SEARCH_REPLY_EVERY" in prog
      and "bossReplyCheckLeft(bossSearchGreeted, demoLimit)" in prog
      and "还差" in prog,
      "进度文案带「已打招呼 X/Y 个 / 每满 30 个或到上限查一次 / 还差几个」")
check("bossSearchProgressNote()" in imm
      and cap.count("bossSearchProgressNote()") >= 5,
      "点立即沟通、等间隔、点开卡片、上滑翻页的日志都带进度（首页只露 4 条也能看到）")

print("\n[6b] 查回复三件事：退出搜索→消息页→固定一句→换微信")
rep = fn_body(cap, "bossSearchReplyStep", 1200)
check("BOSS_REPLY_PHASE_LEAVE_SEARCH" in rep and "BOSS_REPLY_PHASE_LIST" in rep
      and "BOSS_REPLY_PHASE_CHAT" in rep and "BOSS_REPLY_PHASE_BACK" in rep,
      "查回复流程按阶段分发")
nav = fn_body(cap, "bossSearchReplyNavStep", 4000)
check("NodeQuery.messageListPage(root, profile)" in nav
      and "NodeQuery.messageTabNode(root, profile)" in nav
      and "NodeQuery.jobBackNode(root, profile)" in nav,
      "退出搜索页：到消息页/点底部「消息」tab/点返回退出去，三级路都接上")
check("BOSS_SEARCH_REPLY_NAV_MAX" in nav, "退出搜索页有连续步数上限（不会原地空转）")
lst = fn_body(cap, "bossSearchReplyListStep", 4500)
check("NodeQuery.convRows(root, profile)" in lst
      and "convMatchesGreeted(row.position)" in lst
      and "bossReplyDoneKeys" in lst,
      "消息列表只点「公司 | 职位」对得上本场打过招呼岗位的会话，且同一轮不重复进")
check("rows.isEmpty()" in lst and "BOSS_SEARCH_REPLY_LIST_WAIT_MAX" in lst
      and "scheduleBossSearch(1_200L)" in lst
      and "BOSS_SEARCH_REPLY_LIST_WAIT_MAX = 4" in cap,
      "消息页行还没加载出来时等几拍再判，不直接当「没有会话」切回职位页")
check("bossReplyWaitStep = 0" in lst and "BOSS_REPLY_PHASE_CHAT" in lst
      and "NodeQuery.messageListPage" in lst,
      "点开会话进会话阶段；不在消息页时回导航")
cmg = fn_body(cap, "convMatchesGreeted", 900)
check("bossReplyGreetedTitles" in cmg and "bossDemoStore().load()" in cmg
      and "substringAfter('|')" in cmg,
      "会话行按职位名匹配打过招呼的岗位（不碰历史无关会话；接续时也认账本里的岗位名）")
chat = fn_body(cap, "bossSearchReplyChatStep", 1800)
check("NodeQuery.hasComposer(root, profile)" in chat,
      "会话阶段先确认真的在聊天页")
judge = fn_body(cap, "bossSearchReplyJudgeStep", 4000)
check("last == null || !last.fromOther" in judge or "!last.fromOther" in judge,
      "只有最后一条是对方发的才当有 BOSS 回复")
check("cfg.fixedReplyLines.firstOrNull" in judge
      and "TextWriter.write(this, profile, line)" in judge,
      "有回复就写固定回复库第一句（设置好的那一句话）")
i_acc = judge.find("NodeQuery.exchangeAcceptNode(root, profile)")
i_send = judge.find("cfg.fixedReplyLines.firstOrNull")
check(i_acc >= 0 and i_send > i_acc
      and "NodeQuery.exchangeRequestShown(root, profile)" in judge
      and 'Feature.EXCHANGE_ACCEPT' in judge
      and re.search(
          r'if\s*\(\s*acceptOn\s*&&\s*acceptReq\s*!=\s*null\s*\)\s*\{\s*'
          r'if\s*\(\s*!tapNode\(\s*acceptReq\s*,\s*"交换请求卡片上的「同意」"\s*\)\s*\)',
          judge) is not None
      and re.search(
          r'if\s*\(\s*!tapNode\(\s*acceptReq[^)]*\)\s*\).*?exchangeDonePeer = peer',
          judge, re.S) is not None
      and "bossReplyWaitStep = 5" in judge,
      "对方主动发来交换微信请求：排在固定话术之前，直接同意后返回消息列表（不再发固定回复）")
i_fail_log = judge.find("不点同意也不发固定回复")
i_msgs = judge.find("val msgs = NodeQuery.readMessages")
check(i_fail_log > 0 and i_msgs > i_fail_log
      and "bossSearchReplyLeaveChat()" in judge[i_fail_log:i_msgs]
      and "return" in judge[i_fail_log:i_msgs],
      "有交换请求但闸门关着/认不出「同意」时不发固定话术：直接离开会话跳过这一位")
sendtap = fn_body(cap, "bossSearchReplySendTapStep", 2600)
check("NodeQuery.sendTextButton(root, profile)" in sendtap
      and "NodeQuery.sendTarget(root, profile)" in sendtap
      and "tapNode(btn, \"发送固定回复\")" in sendtap,
      "固定句写入后点发送（文案按钮优先、自绘发送位兜底）")
sendok = fn_body(cap, "bossSearchReplySendConfirmStep", 2000)
check("GreetingProgress.similar(bossReplyLine, lastOwn)" in sendok
      and "input != null && input.isBlank()" in sendok
      and "BOSS_SEARCH_REPLY_SEND_MAX" in sendok,
      "发送后确认真的发出（消息区出现该句或输入框清空，有重试上限）")
check("noteSentOk()" in sendok,
      "固定回复确认发出后记一次发出（心跳 sent / idleSec 跟着动）")
exs = fn_body(cap, "bossSearchReplyExchangeStep", 3000)
check("NodeQuery.exchangeAcceptNode(root, profile)" in exs
      and "NodeQuery.exchangeAskNode(root, profile)" in exs
      and "Feature.EXCHANGE_ASK" in exs and "Feature.EXCHANGE_ACCEPT" in exs,
      "发完固定句点换微信：对方请求优先同意，否则点顶部「换微信」")
exc = fn_body(cap, "bossSearchReplyExchangeConfirmStep", 1300)
check("NodeQuery.exchangeConfirmNode(root, profile)" in exc
      and "exchangeCancelNode(root)" in exc,
      "换微信弹窗标题对得上才点「确认」，对不上点「取消」收掉")
backf = fn_body(cap, "bossSearchReplyBackStep", 2400)
check("NodeQuery.messageListPage(root, profile)" in backf
      and "NodeQuery.jobBackNode(root, profile)" in backf,
      "会话处理完点 #iv_back 回消息列表，确认回到消息页再继续")
fin = fn_body(cap, "bossSearchReplyFinish", 2000)
check("NodeQuery.searchTabNode(root, profile)" in fin
      and "bossReplyPhase = BOSS_REPLY_PHASE_OFF" in fin,
      "一轮回复查完切回「职位」tab，退出查回复阶段")
reset = fn_body(cap, "bossSearchReset", 1600)
check("bossReplyPhase = BOSS_REPLY_PHASE_OFF" in reset
      and "bossReplyDoneKeys.clear()" in reset
      and "bossReplyGreetedTitles.clear()" in reset
      and "bossReplyCheckedGreeted = 0" in reset
      and "bossReplyAllTabTapped = false" in reset,
      "bossSearchReset 把查回复状态清零（上一场不带到下一场）")

# ---- 2026-12-18：消息列表页识别 / 切「全部」分类 / 收工前先查回复 ----
check("NodeQuery.firstMatch(root, profile.messageList)" not in cap,
      "CaptureService 不再用 firstMatch(messageList) 认消息页：BOSS 的 messageList 是聊天页 "
      "#mRecycleView，消息页的列表是 #recyclerView（2026-12-18 dump），恒不命中")
step = fn_body(cap, "bossSearchStep", 6000)
check("NodeQuery.messageListPage(root, profile)" in step
      and "NodeQuery.searchTabNode(root, profile)" in step
      and "firstMatch(root, profile.messageList)" not in step,
      "bossSearchStep 用 messageListPage 认消息列表页并点「职位」tab 回去")
check('bossSearchCheckBeforeStop(why)' in step
      and step.count("bossSearchCheckBeforeStop(why)") >= 2
      and "已到本场上限 $demoLimit 个" in step
      and "${keywords.size} 个关键词都处理完了" in step,
      "打满上限 / 关键词全搜完两条收工路径都先走 bossSearchCheckBeforeStop")
cbs = fn_body(cap, "bossSearchCheckBeforeStop", 1600)
check("bossSearchGreeted <= maxOf(bossReplyCheckedGreeted, bossResumeChecked)" in cbs
      and "BOSS_REPLY_PHASE_LEAVE_SEARCH" in cbs
      and "bossReplyDoneKeys.clear()" in cbs
      and "bossReplyAllTabTapped = false" in cbs
      and "scheduleBossSearch(1_200L)" in cbs and "return true" in cbs,
      "收工前还有没查过回复的招呼就进查回复阶段（不是直接 stopDemo；接续重开时也算回查过）")
check("bossReplyCheckedGreeted = bossSearchGreeted" in fin,
      "查回复结束记下已查过的招呼数（否则收工时反复进查回复或永远不进）")
lst2 = fn_body(cap, "bossSearchReplyListStep", 4500)
i_guard = lst2.find("if (!bossReplyAllTabTapped)")
i_tab = lst2.find("NodeQuery.convAllTabNode(root, profile)")
i_tap = lst2.find('tapNode(allTab, "消息页「全部」标签")')
i_wait = lst2.find("scheduleBossSearch(1_500L)")
i_rows = lst2.find("NodeQuery.convRows(root, profile)")
check(0 < i_guard < i_tab < i_tap < i_wait < i_rows
      and "bossReplyAllTabTapped = true" in lst2[i_guard:i_tab]
      and "if (allTab != null && tapNode(allTab" in lst2[i_tab:i_tap + 80],
      "扫消息列表前先切到「全部」分类（每轮只点一次，点完等 1.5s 重扫）")
trig = fn_body(cap, "bossSearchOnDetail", 7000)
fin2 = fn_body(cap, "bossSearchReplyFinish", 2200)
check("bossReplyAllTabTapped = false" in trig
      and "bossReplyAllTabTapped = false" in fin2
      and "bossReplyAllTabTapped = false" in reset
      and "bossReplyAllTabTapped = false" in cbs,
      "「全部」标签开关在触发 / 查完 / 重置 / 收工前四处都清零")
check("BOSS_SEARCH_REPLY_EVERY = 30" in cap,
      "每 30 个招呼查一次回复（常量是 30）")
check("scheduleBossSearch(" in rep + chat + judge + exs,
      "查回复流程全部走 scheduleBossSearch 排程（停止撤得掉、心跳认得出）")

sched = fn_body(cap, "scheduleBossSearch", 700)
check("if (!demoActive) return" in sched, "排程前再查 demoActive（停了就别再排）")
check("demoRestTask = rest" in sched and "mainHandler.postDelayed(rest, d)" in sched,
      "定时器登记在 demoRestTask 上（停止撤得掉、心跳不误报）")

done = fn_body(cap, "bossSearchMarkDone", 500)
check("bossSearchStore().markDone(key)" in done,
      "去重记账真的写进 BossSearchStore")
back = fn_body(cap, "bossSearchGoBack", 1600)
check("NodeQuery.jobBackNode(root, profile)" in back and "tapNode(back" in back
      and "BOSS_SEARCH_BACK_MAX" in back,
      "返回走 BOSS 自己的 #iv_back（有次数上限，找不到按钮就说清楚）")
check("performGlobalAction" not in cap,
      "CaptureService 里不用系统全局返回（会按掉别的 App 正在看的页面）")
check("BOSS_SEARCH_GAP_MIN_MS = 60_000L" in cap
      and "BOSS_SEARCH_GAP_MAX_MS = 150_000L" in cap,
      "岗位间隔是 60~150 秒（不是演示回复的 4~10 秒）")
check("BOSS_SEARCH_SWIPE_MAX = 4" in cap, "翻 4 屏没有新岗位就换词")

start_fn = between(cap, "fun startDemo(", "fun stopDemo(", "startDemo")
clear_fn = between(cap, "private fun clearDemoState", "private fun stopWork", "clearDemoState")
check("bossSearchReset()" in start_fn, "startDemo 清零搜索状态（上一场不带到下一场）")
check("bossSearchReset()" in clear_fn, "clearDemoState 清零搜索状态（停止后不留残局）")
check("bossSearchPlanned(cfg)" in start_fn, "startDemo 写一行「BOSS 搜索已开启」日志")
pf = between(cap, "private fun demoPreflight", "fun startDemo(", "demoPreflight")
check("!bossSearchPlannedFor(cfg, it.pkg)" in pf,
      "自检不把搜索模式的 BOSS 当成「发送键定位不了」拦下")

check("BossSearchStore" in cap and "store.isDone" in res,
      "CaptureService 用了 BossSearchStore")
check("fun isDone(" in store_src and "fun markDone(" in store_src and "fun keyOf(" in store_src,
      "BossSearchStore 有 isDone/markDone/keyOf")
check('getSharedPreferences("boss_search_jobs"' in store_src,
      "去重账本用独立 SP 文件，不污染其他配置")

# 11.12 首页流动倒计时：等待 60~150 秒也不能像卡死
main_src = read(path("ui", "MainActivity.kt"))
layout_src = read(os.path.join(ROOT, "app", "src", "main", "res", "layout", "activity_main.xml"))
cd = fn_body(cap, "autoCountdownText", 1800)
check("bossSearchNextGreetAt" in cd and "bossSearchBusyUntil" in cd
      and "%02d:%02d" in cd and "已打招呼" in cd and "还差" in cd
      and "bossReplyCheckLeft(bossSearchGreeted, demoLimit)" in cd,
      "autoCountdownText 实时算出 mm:ss 倒计时并带「已打招呼 X/Y / 还差几个查回复」")
check('android:id="@+id/status_countdown"' in layout_src,
      "首页布局有 status_countdown 这一行")
ct = between(main_src, "private val countdownTick", "override fun onResume", "countdownTick")
check("autoCountdownText()" in ct and "1_000L" in ct and "GONE" in ct,
      "countdownTick 每 1 秒刷新倒计时，停跑/无等待时隐藏")
check("postDelayed(countdownTick" in main_src and "removeCallbacks(countdownTick)" in main_src,
      "倒计时 tick 在 onResume 挂上、onStop 撤掉")

# ---------------------------------------------------------------------------
print("\n[7] 2026-12-18 真机消息列表页 dump（停在「新招呼」分类）")
# ---------------------------------------------------------------------------
sys.path.insert(0, os.path.join(ROOT, "tools"))
import verify_send_anchor as V7  # noqa: E402

_ml = os.path.join(ROOT, "dumps", "boss消息列表-20261218.txt")
if not os.path.exists(_ml):
    # dump 不入库（.gitignore 的 /dumps/），CI 干净检出里没有它 → 跳过不报红
    print("  skip dumps/boss消息列表-20261218.txt 不在本机（dump 不入库，CI 上属正常）")
else:
    _nodes = V7.parse_dump(_ml)
    _root = _nodes[0]
    _vis = [n for n in _nodes if not n.hidden]
    _head = [l.strip() for l in open(_ml, encoding="utf-8", errors="replace")][1]
    check("[0,0,1080,2412]" in _head and _root.box == (0, 0, 1080, 2280),
          "12-18 dump 根窗口 1080x2412（可用区 1080x2280，和 12-15 两份 BOSS dump 同尺寸）")
    _titles = [n.text for n in _vis if n.vid == "tv_title"]
    check(any(n.vid == "contact_tab_view" and not n.hidden for n in _vis)
          and set(_titles) >= {"全部", "新招呼", "仅沟通", "有交换"},
          f"顶部有分类标签栏 #contact_tab_view，标签是 {_titles}")
    check("新招呼" in _titles,
          "这份 dump 当前停在「新招呼」分类 —— 不切「全部」就只会看到对方主动打招呼的会话")
    check(any(n.vid == "recyclerView" and not n.hidden for n in _nodes)
          and not any(n.vid == "mRecycleView" for n in _nodes),
          "消息列表页的列表容器是 #recyclerView，没有聊天页的 #mRecycleView —— "
          "firstMatch(messageList) 在这一页恒不命中")
    check(any(n.vid == "cl_tab_3" and not n.hidden for n in _vis),
          "底部「消息」tab #cl_tab_3 可见（messageListPage 的 tab 判据成立）")
    _names = [n for n in _vis if n.vid == "tv_name" and n.text]
    check(len(_names) >= 4,
          f"可见会话行 #tv_name {len(_names)} 个（messageListPage 的行判据成立）")
    check(not any(n.vid in ("et_search", "recyclerView_list", "rv_list") for n in _vis)
          and not any(n.vid == "editText_with_scrollbar" for n in _nodes),
          "消息页上没有搜索输入框 #et_search / 结果列表 / 聊天输入框（三个排除条件不会误伤）")
    check(any(s.get("by") == "viewId" and s.get("value") == "contact_tab_view"
              for s in (boss.get("convTabBar") or []))
          and any(n.vid == "contact_tab_view" and not n.hidden for n in _vis),
          "convTabBar 的 viewId 选择器能命中这份 dump 的标签栏")
    _all_tab = [n for n in _nodes if n.vid == "tv_title" and n.text == "全部"]
    check(len(_all_tab) == 1
          and any(n.vid == "contact_tab_view" for n in _nodes),
          "「全部」标签（#tv_title）只有一处且在标签栏内 —— 按文案找不会拿到别处的「全部」")
    # 会话行字段仍能读出来（convRows 依赖）
    _row_txt = [n for n in _vis if n.vid in ("tv_position", "tv_msg", "tv_name")]
    check(any(n.vid == "tv_position" and "|" in (n.text or "") for n in _vis)
          and any(n.vid == "tv_msg" for n in _vis),
          "行内 #tv_position（公司 | 职位）/ #tv_msg 仍可见 —— convRows 三个字段还能读")

print()
if fails:
    print(f"{len(fails)} 项不通过。")
    raise SystemExit(1)
print("BOSS 搜索并打招呼接线全部通过。")
