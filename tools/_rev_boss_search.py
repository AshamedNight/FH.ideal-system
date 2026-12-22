#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「BOSS 搜索并打招呼」判据的反向验证。

在**临时镜像树**里跑，不原地改真文件。每一处都改回"能编译、看起来在跑、
其实静默失效或静默乱动"的写法：

R1  插件项默认开：装完就会自己搜岗位点「立即沟通」
R2  执行路径用单参 feature()：别的平台也去找搜索框
R3  主循环不判 demoActive：演示停了它还在点
R4  bossSearchStep 少了 demoActive 硬闸
R5  关键词非空不判：没填关键词也走搜索流程空转
R6  设置页不写回：关键词填完保存、重启就没了
R7  设置段不跟插件显隐：关着插件也占一屏
R8  搜索框不排聊天输入框 / 消息页搜索框：关键词写到错的地方
R9  写入不回读：ACTION_SET_TEXT 返回 true 当写进去了
R10 半截卡片不过滤：卡片中心可能落到举报按钮上
R11 点卡片前不查去重账本：同一岗位反复打招呼
R12 搜索排程不登记 demoRestTask：停止撤不掉、心跳误报卡住
R13 clearDemoState 不清搜索状态：停止后留残局
R14 关键词全搜完不拦：无限重搜
R15 点完「立即沟通」不记落盘：重复点同一岗位
R16 结果页不等 60~150 秒间隔：连续点立即沟通
R17 「搜索」提交改成包含匹配：会点到提示语/气泡
R18 启动自检不豁免搜索模式：BOSS 永远开不了演示
R19 返回不按配置找 #iv_back：退回全局返回/找不到按钮空转
R20 搜索输入页不排聊天输入框与消息搜索框：关键词写到错的地方
R21 点搜索入口/职位 tab/结果页搜索框没有次数上限：点不动就无限空点
R22 打满 30 个招呼不触发查回复：消息页的 BOSS 回复永远没人回
R23 会话不核对最后一条是不是对方发的：我方刚发的招呼也被当回复再发一句
R24 换微信不等「确定与对方交换微信吗」弹窗就按确认：可能按到别处
R25 消息列表不按岗位名匹配：把历史无关会话全点开
R26 放大镜入口形状兜底没接上：职位页右上角纯图标进不了搜索
R27 hasComposer 不排除搜索输入框：#et_search 拿焦点被当成会话页，报「找不到返回按钮」
R28 搜索输入页判据排在结果列表之后：联想页被当结果页，一直上滑不点岗位
R29 图标组容器取最左而不是最右：点到顶栏「+」发布岗位，不是放大镜
R30 右上角兜底取最左：点到「+」而不是最右的放大镜
R31 详情页 JD 可见但按钮没认出时不当详情页：把详情页 #rv_list（JD）当结果列表一直上滑
R32 searchHint 不退回搜索框文字：新版搜索栏没 #tv_search_hint 时永远读不到关键词
R33 关键词仍要求整句相等：结果页提示带附加信息/读不到就重搜或划走
R34 详情页按钮不认识就写进永久去重账本：该岗位以后永远不再打招呼
R35 详情页按钮认不出 id 时没有按「立即沟通/继续沟通」文案兜底
R36 BOSS 搜索点「立即沟通」后不记发出：后台检测页把正在跑的设备标成「卡住 · 本次已发 0」
R37 固定回复确认发出后不记发出：同上，心跳 sent / idleSec 停在原地
R38 查回复只认「打满 30 个」：上限 15 时永远不回去看消息、到上限直接停
R39 对方主动发来交换微信请求仍先发固定话术：不直接同意交换
R40 消息页会话行还没加载就切回职位页：看着像从没查过消息
R41 倒计时仍按固定 30 算还差几个：上限小于 30 时显示自相矛盾
R42 消息页识别退回 firstMatch(messageList)：BOSS 的 messageList 是 mRecycleView，恒认不出消息列表
R43 到消息页不先切「全部」分类：停在「新招呼」时看的全是对方主动打招呼的会话
R44 「全部」标签不设「只点一次」：每拍都点，永远在点标签不扫会话
R45 关键词全搜完直接停：没凑满 30 个就永远不回消息页看已打过招呼的消息
R46 收工前查回复不看「已查过的招呼数」：到上限/词用完又重复进查回复或永远不进
R47 查完不记已查过的招呼数：收工时判定失真
R48 全部标签不限在标签栏内找：页面别处的「全部」文字也会被点
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FEAT = "app/src/main/java/com/autoreply/app/core/Features.kt"
CFG = "app/src/main/java/com/autoreply/app/core/AppConfig.kt"
SET = "app/src/main/java/com/autoreply/app/ui/SettingsActivity.kt"
SEL = "app/src/main/java/com/autoreply/app/platform/Selector.kt"
NQ = "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt"
TW = "app/src/main/java/com/autoreply/app/platform/TextWriter.kt"
CAP = "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"
STORE = "app/src/main/java/com/autoreply/app/core/guard/BossSearchStore.kt"
PROFILES = "app/src/main/assets/profiles.json"
MAIN = "app/src/main/java/com/autoreply/app/ui/MainActivity.kt"
LAYOUT = "app/src/main/res/layout/activity_main.xml"
REL = [
    ("tools/verify_boss_search.py", None),
    (FEAT, None),
    (CFG, None),
    (SET, None),
    (SEL, None),
    (NQ, None),
    (TW, None),
    (CAP, None),
    (STORE, None),
    (PROFILES, None),
    (MAIN, None),
    (LAYOUT, None),
    ("tools/verify_send_anchor.py", None),
    ("tools/verify_assistant_greeting.py", None),
    ("dumps/boss消息列表-20261218.txt", None),
]

CASES = [
    ("R1 插件项默认打开（装完就自己打招呼）",
     FEAT,
     "        // 所以必须显式出厂关，三档预设也不会顺手打开它。\n        onByDefault = false,",
     "        // 所以必须显式出厂关，三档预设也不会顺手打开它。\n        onByDefault = true,"),

    ("R2 执行路径用单参 feature()（别的平台也搜）",
     CAP,
     "        cfg.featureOn(Feature.BOSS_SEARCH, pkg) && cfg.bossSearchKeywords.isNotEmpty()",
     "        cfg.feature(Feature.BOSS_SEARCH) && cfg.bossSearchKeywords.isNotEmpty()"),

    ("R3 主循环不判 demoActive",
     CAP,
     "        if (demoActive && bossSearchPlannedFor(cfg, profile.pkg)) {",
     "        if (bossSearchPlannedFor(cfg, profile.pkg)) {"),

    ("R4 bossSearchStep 少了 demoActive 硬闸",
     CAP,
     "        if (!demoActive) return\n        // 上一个动作还在等界面反应：任何别的路径叫进来都不许重复点同一张卡片",
     "        // 上一个动作还在等界面反应：任何别的路径叫进来都不许重复点同一张卡片"),

    ("R5 关键词非空不判（没填也走搜索流程）",
     CAP,
     "        cfg.featureOn(Feature.BOSS_SEARCH, pkg) && cfg.bossSearchKeywords.isNotEmpty()",
     "        cfg.featureOn(Feature.BOSS_SEARCH, pkg) && true"),

    ("R6 设置页不写回（填完保存、重启就没了）",
     SET,
     '        config.bossSearchKeywords = inputs["bossSearchKeywords"]?.text?.toString().orEmpty()\n'
     "            .split('\\n', ',', '，').map { it.trim() }.filter { it.isNotEmpty() }\n",
     ""),

    ("R7 设置段不跟插件显隐（关着也占屏）",
     SET,
     "                if (config.feature(Feature.BOSS_SEARCH) || config.feature(Feature.WUBA_SEARCH)) View.VISIBLE",
     "                View.VISIBLE"),

    ("R8 搜索框不排聊天输入框/消息搜索框",
     NQ,
     "            if (profile.input.any { it.matches(n) }) return@collect false\n"
     "            // 结果页顶栏那个「当前关键词」框（searchHint）也是 EditText，但它不是输入框：\n"
     "            // 把它当输入框会在结果页上走「填词→提交」分支（2026-12-16 真机反复点搜索）。\n"
     "            if (profile.searchHint.any { it.matches(n) }) return@collect false\n"
     "            !looksLikeContactSearch(n, profile)\n",
     "            // 结果页顶栏那个「当前关键词」框（searchHint）也是 EditText，但它不是输入框：\n"
     "            // 把它当输入框会在结果页上走「填词→提交」分支（2026-12-16 真机反复点搜索）。\n"
     "            if (profile.searchHint.any { it.matches(n) }) return@collect false\n"
     "            !looksLikeContactSearch(n, profile)\n"),

    ("R9 写入不回读（返回 true 当写进去了）",
     NQ,
     "        return input.text?.toString()?.trim() == want",
     "        return true"),

    ("R10 半截卡片不过滤（可能点到举报）",
     NQ,
     "            if (cb.top < listRect.top || cb.bottom > listRect.bottom) continue",
     "            if (cb.top < listRect.top) continue"),

    ("R11 点卡片前不查去重账本",
     CAP,
     "            if (store.isDone(key) || key in bossSearchSkipKeys) {",
     "            if (key in bossSearchSkipKeys) {"),

    ("R12 排程不登记 demoRestTask（停止撤不掉）",
     CAP,
     "        demoRestTask = rest\n        mainHandler.postDelayed(rest, d)",
     "        mainHandler.postDelayed(rest, d)"),

    ("R13 clearDemoState 不清搜索状态",
     CAP,
     "        listFallbackPeer = \"\"\n        // BOSS / 58 搜索也得按场清：不清的话下一场会从上一场停在的那个关键词/那张卡片接着走，\n"
     "        // 连「已打够上限」的计数都带进来。\n        bossSearchReset()\n        wubaSearchReset()\n    }",
     "        listFallbackPeer = \"\"\n        wubaSearchReset()\n    }"),

    ("R14 关键词全搜完不拦（无限重搜）",
     CAP,
     "        if (bossSearchIdx >= keywords.size) {",
     "        if (false) {"),

    ("R15 点完「立即沟通」不记落盘（会重复点）",
     CAP,
     "                bossSearchGreeted++\n                bossSearchMarkDone()",
     "                bossSearchGreeted++"),

    ("R16 结果页不等 60~150 秒间隔",
     CAP,
     "            val left = bossSearchNextGreetAt - SystemClock.elapsedRealtime()",
     "            val left = 0L"),

    ("R17 「搜索」提交改成包含匹配",
     NQ,
     '            n.isVisibleToUser && n.text?.toString()?.trim() == "搜索" && r(n).top <= topLimit',
     '            n.isVisibleToUser && n.text?.toString()?.contains("搜索") && r(n).top <= topLimit'),

    ("R18 自检不豁免搜索模式（BOSS 开不了演示）",
     CAP,
     "                    !bossSearchPlannedFor(cfg, it.pkg)",
     "                    true"),

    ("R19 返回按钮不按配置找（退回全局返回那种写法）",
     CAP,
     "        val back = NodeQuery.jobBackNode(root, profile)",
     "        val back: AccessibilityNodeInfo? = null"),

    ("R21 点搜索入口没有次数上限（点不动就无限空点）",
     CAP,
     "            if (bossSearchEntryTries > BOSS_SEARCH_ENTRY_MAX) {",
     "            if (false) {", "ALL"),

    ("R20 搜索输入页不排聊天输入框与消息搜索框",
     NQ,
     "            if (profile.input.any { it.matches(n) }) return@collect false\n"
     "            // 结果页顶栏那个「当前关键词」框（searchHint）也是 EditText，但它不是输入框：\n"
     "            // 把它当输入框会在结果页上走「填词→提交」分支（2026-12-16 真机反复点搜索）。\n"
     "            if (profile.searchHint.any { it.matches(n) }) return@collect false\n"
     "            !looksLikeContactSearch(n, profile)\n",
     "            if (profile.input.any { it.matches(n) }) return@collect false\n"
     "            // 结果页顶栏那个「当前关键词」框（searchHint）也是 EditText，但它不是输入框：\n"
     "            // 把它当输入框会在结果页上走「填词→提交」分支（2026-12-16 真机反复点搜索）。\n"
     "            if (profile.searchHint.any { it.matches(n) }) return@collect false\n"
     "            true\n"),

    ("R22 打满 30 个招呼不触发查回复",
     CAP,
     "                val replyDue = bossReplyCheckDue(bossSearchGreeted, demoLimit)",
     "                val replyDue = bossSearchGreeted % BOSS_SEARCH_REPLY_EVERY == 0"),

    ("R23 不核对最后一条是不是对方发的",
     CAP,
     "        if (last == null || !last.fromOther) {",
     "        if (last == null) {"),

    ("R24 换微信不等确认弹窗就点",
     CAP,
     "        val confirm = NodeQuery.exchangeConfirmNode(root, profile)",
     "        val confirm: AccessibilityNodeInfo? = null"),

    ("R25 消息列表不按岗位名匹配（点开所有历史会话）",
     CAP,
     "            row.key !in bossReplyDoneKeys && row.unread && convMatchesGreeted(row.position)",
     "            row.key !in bossReplyDoneKeys && row.unread"),

    ("R26 放大镜形状兜底没接上",
     NQ,
     "        }.minByOrNull { r(it).top } ?: return topRightSearchIcon(root, profile)",
     "        }.minByOrNull { r(it).top } ?: return null"),

    ("R27 hasComposer 不排除搜索输入框（#et_search 被当会话页）",
     NQ,
     "        if (searchInputNode(root, profile) != null) return false\n",
     ""),

    ("R28 搜索输入页判据排在结果列表之后（联想页一直上滑）",
     CAP,
     "        if (input != null && cards.isEmpty()) {",
     "        if (false) {"),

    ("R29 图标组容器取最左（点到「+」不是放大镜）",
     NQ,
     "                val right = kids.maxByOrNull { r(it).left }",
     "                val right = kids.minByOrNull { r(it).left }"),

    ("R30 右上角兜底取最左（点到「+」不是放大镜）",
     NQ,
     "        return hits.maxByOrNull { r(it).right }",
     "        return hits.minByOrNull { r(it).left }"),

    ("R31 详情页 JD 可见但按钮未认出时不当详情页（滑 JD / 换词）",
     CAP,
     "        if (NodeQuery.jobDetailPage(root, profile)) {",
     "        if (false) {"),

    ("R32 searchHint 不退回搜索框文字（新搜索栏读不到关键词）",
     NQ,
     "        return searchInputNode(root, profile)?.text?.toString()?.trim().orEmpty()",
     '        return ""'),

    ("R33 关键词仍要求整句相等（读不到提示就重搜/划走）",
     CAP,
     "            if (hintMatches || acceptedWithoutHint) {",
     "            if (shownNorm == keywordNorm) {"),

    ("R34 按钮文案不认识就写进永久去重账本",
     CAP,
     "                if (bossSearchPendingKey.isNotEmpty()) bossSearchSkipKeys.add(bossSearchPendingKey)",
     "                bossSearchMarkDone()"),

    ("R35 详情页按钮没有按文案兜底",
     NQ,
     '            if (t != "立即沟通" && t != "继续沟通" && t != "立即打招呼" &&\n'
     '                t != "申请职位" && t != "已申请"\n'
     '            ) return@collect false',
     "            if (true) return@collect false"),

    ("R36 BOSS 搜索点「立即沟通」后不记发出（检测页标成卡住/本次已发 0）",
     CAP,
     "                // （2026-12-16 实测 #03 OPPO：demo=true、idleSec 一路涨到 14 小时）。\n                noteSentOk()",
     "                // （2026-12-16 实测 #03 OPPO：demo=true、idleSec 一路涨到 14 小时）。"),

    ("R37 固定回复确认发出后不记发出（检测页标成卡住/本次已发 0）",
     CAP,
     "        // 固定回复也是真的发出去了：同样推进心跳的 sent / idleSec（检测页状态要跟得上）。\n        noteSentOk()",
     "        // 固定回复也是真的发出去了（移除）"),

    ("R38 查回复只认「打满 30 个」：上限 15 时永远不回去看消息",
     CAP,
     "greeted > 0 && (greeted % BOSS_SEARCH_REPLY_EVERY == 0 || greeted >= limit)",
     "greeted > 0 && (greeted % BOSS_SEARCH_REPLY_EVERY == 0)"),

    ("R39 对方主动发来交换微信请求仍先发固定话术",
     CAP,
     "if (acceptReq != null || NodeQuery.exchangeRequestShown(root, profile)) {",
     "if (false) {"),

    ("R40 消息页会话行还没加载就切回职位页",
     CAP,
     "        val rows = NodeQuery.convRows(root, profile)\n        if (rows.isEmpty()) {",
     "        val rows = NodeQuery.convRows(root, profile)\n        if (false) {"),

    ("R41 倒计时仍按固定 30 算还差几个",
     CAP,
     "                val leftToCheck = bossReplyCheckLeft(bossSearchGreeted, demoLimit)",
     "                val leftToCheck = BOSS_SEARCH_REPLY_EVERY - bossSearchGreeted % BOSS_SEARCH_REPLY_EVERY"),

    ("R42 消息页识别退回 firstMatch(messageList)",
     CAP,
     "        if (NodeQuery.messageListPage(root, profile)) {\n"
     "            val tab = NodeQuery.searchTabNode(root, profile)",
     "        if (NodeQuery.firstMatch(root, profile.messageList) != null) {\n"
     "            val tab = NodeQuery.searchTabNode(root, profile)"),

    ("R43 到消息页不先切「全部」分类",
     CAP,
     '            val allTab = NodeQuery.convAllTabNode(root, profile)\n'
     '            if (allTab != null && tapNode(allTab, "消息页「全部」标签")) {',
     '            val allTab = NodeQuery.convAllTabNode(root, profile)\n'
     '            if (allTab != null && false) {'),

    ("R44 「全部」标签不设只点一次",
     CAP,
     "        if (!bossReplyAllTabTapped) {\n"
     "            bossReplyAllTabTapped = true",
     "        if (true) {\n"
     "            bossReplyAllTabTapped = true"),

    ("R45 关键词全搜完直接停（不查回复）",
     CAP,
     "            if (bossSearchCheckBeforeStop(why)) return\n"
     "            if (switchToQuotaPeer(profile.pkg, why)) return\n"
     '            stopDemo("演示结束：BOSS 搜索的 $why，上限 $demoLimit")',
     "            if (false) return\n"
     "            if (switchToQuotaPeer(profile.pkg, why)) return\n"
     '            stopDemo("演示结束：BOSS 搜索的 $why，上限 $demoLimit")'),

    ("R46 收工前查回复不看已查过的招呼数",
     CAP,
     "        if (bossSearchGreeted <= 0 || bossSearchGreeted <= bossReplyCheckedGreeted) return false",
     "        if (bossSearchGreeted <= 0) return false"),

    ("R47 查完不记已查过的招呼数",
     CAP,
     "        bossReplyCheckedGreeted = bossSearchGreeted\n        bossReplyAllTabTapped = false",
     "        bossReplyTries = 0\n        bossReplyAllTabTapped = false"),

    ("R48 全部标签不限在标签栏内找",
     NQ,
     "        val scopes = if (profile.convTabBar.isEmpty()) {\n"
     "            listOf(root)\n"
     "        } else {\n"
     "            collect(root) { n -> n.isVisibleToUser && profile.convTabBar.any { it.matches(n) } }\n"
     "        }",
     "        val scopes = listOf(root)"),
]


def newline_of(p):
    with open(p, "rb") as f:
        return "\r\n" if b"\r\n" in f.read() else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_boss_search.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_boss_search_")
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
        for case in CASES:
            name, rel, old, new = case[:4]
            all_occ = len(case) > 4 and case[4] == "ALL"
            path = os.path.join(dst, rel)
            nl = newline_of(path)
            with open(path, encoding="utf-8") as f:
                s = f.read()
            if old not in s:
                print("%s → MISS（镜像里找不到要改的那段）" % name)
                misses += 1
                continue
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(s.replace(old, new) if all_occ else s.replace(old, new, 1))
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
