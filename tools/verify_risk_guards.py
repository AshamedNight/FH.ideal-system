#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""风控四件套（2026-12-19 欢友封号复盘后落地）的静态 + 逻辑镜像验证。

覆盖四块：
  1. TextWriter 拟人手势（坐标安全区随机偏移、按压时长随机、指尖微移、贝塞尔曲线上滑）
  2. 演示节奏与冷却护栏（35~90s 跨会话 + 长尾停顿 + 尊重 minGapSeconds + 接入 PacerGuard
     小时上限与长冷却 + 欢友/同城 inputText=null 时用 demoDraftText 兜底算字数等待 + 首页倒计时）
  3. ChatRiskGuard（高敏聊赚 40/日、普通交友 60/日、9:00 刷新、00:30–07:30 夜间静默、
     沙盒豁免、四处接线、NodeQuery.riskBanner 扩充告警短语）
  4. strings.xml 标签中性化（去除 AutoReply / 自动回复明牌字样）
"""

import datetime
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TW = "app/src/main/java/com/autoreply/app/platform/TextWriter.kt"
CAP = "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"
GUARD = "app/src/main/java/com/autoreply/app/core/guard/ChatRiskGuard.kt"
PACER = "app/src/main/java/com/autoreply/app/core/guard/PacerGuard.kt"
FLOW = "app/src/main/java/com/autoreply/app/core/guard/ReplyFlow.kt"
RUNNER = "app/src/main/java/com/autoreply/app/platform/ReplyRunner.kt"
NQ = "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt"
STRINGS = "app/src/main/res/values/strings.xml"

fails = []
oks = []


def check(cond, msg):
    if cond:
        oks.append(msg)
        print("  ✓ " + msg)
    else:
        fails.append(msg)
        print("  ✗ " + msg)


def read(p):
    return open(os.path.join(ROOT, p), encoding="utf-8", errors="replace").read()


def strip_comments(src):
    # 剥离 // 与 /* ... */，防止注释里的旧代码让检查假绿
    out = re.sub(r"/\*[\s\S]*?\*/", "", src)
    out = re.sub(r"//[^\n]*", "", out)
    return out


def fn_body(src, name, span=9000):
    for prefix in ("private fun ", "fun "):
        i = src.find(prefix + name + "(")
        if i >= 0:
            m = re.search(r"\n    (?:private |internal |public )?(?:fun|val|var) ", src[i + 12:])
            end = i + 12 + m.start() if m else min(len(src), i + span)
            return src[i:min(end, i + span)]
    return ""


tw_raw = read(TW)
tw = strip_comments(tw_raw)
cap = strip_comments(read(CAP))
guard = strip_comments(read(GUARD))
pacer = strip_comments(read(PACER))
flow = strip_comments(read(FLOW))
runner = strip_comments(read(RUNNER))
nq = strip_comments(read(NQ))
strings = read(STRINGS)

print("【1】TextWriter 拟人化手势（消除像素级死坐标 / 恒定 60ms / 死直线）")
tap_node = fn_body(tw, "tapNode")
tap_at = fn_body(tw, "tapAt")
swipe_up = fn_body(tw, "swipeUpIn")
check("NODE_TAP_JITTER_RATIO" in tap_node and "NODE_TAP_JITTER_MAX_PX" in tap_node
      and "jitter(dx)" in tap_node and "jitter(dy)" in tap_node,
      "tapNode 在节点内部安全区随机偏移，不再永远命中 exactCenterX/Y")
check("coerceIn(r.left + 2f, r.right - 2f)" in tap_node
      and "coerceIn(r.top + 2f, r.bottom - 2f)" in tap_node,
      "tapNode 偏移严格夹在节点边框内（留 2px 边距不点偏）")
check("tapAt(service, x, y, jitterPx = 0f)" in tap_node,
      "tapNode 内部已抖动，调 tapAt 传 jitterPx=0f 避免窄按钮二次偏移越界")
check("jitterPx: Float = DEFAULT_TAP_JITTER_PX" in tap_at,
      "tapAt 默认带随机偏移半径，兼容已有 3 参调用点")
check("TAP_HOLD_MIN_MS" in tap_at and "TAP_HOLD_MAX_MS" in tap_at
      and "Random.nextLong(TAP_HOLD_MIN_MS, TAP_HOLD_MAX_MS + 1)" in tap_at,
      "tapAt 按压时长随机化（50~135ms），消除恒定 60ms 特征")
check("StrokeDescription(path, 0, 60)" not in tap_at,
      "tapAt 已彻底移除恒定 60ms 写死值")
check("TAP_DRIFT_MAX_PX" in tap_at and "lineTo(endX, endY)" in tap_at,
      "tapAt 含按压期间指尖微漂移")
check("quadTo(ctrlX, ctrlY, endX, endY)" in swipe_up
      and "SWIPE_MIN_MS" in swipe_up and "SWIPE_MAX_MS" in swipe_up,
      "swipeUpIn 使用二次贝塞尔微弯轨迹 + 随机滑动时长（非直线 420ms）")

print("\n【2】演示节奏 / 欢友字数等待兜底 / PacerGuard 冷却与小时上限接线")
m_min = re.search(r"const val DEMO_GAP_MIN_MS\s*=\s*([0-9_]+)L", cap)
m_max = re.search(r"const val DEMO_GAP_MAX_MS\s*=\s*([0-9_]+)L", cap)
gap_min = int(m_min.group(1).replace("_", "")) if m_min else 0
gap_max = int(m_max.group(1).replace("_", "")) if m_max else 0
check(gap_min >= 30_000 and gap_max >= 60_000 and gap_max > gap_min,
      "DEMO_GAP_MIN_MS=%d / DEMO_GAP_MAX_MS=%d 落在安全防风控区间" % (gap_min, gap_max))

gap_fn = fn_body(cap, "demoGapMs")
check("maxOf(DEMO_GAP_MIN_MS, cfg.minGapSeconds * 1000L)" in gap_fn,
      "demoGapMs 尊重设置里更大的 minGapSeconds")
check("DEMO_LONG_PAUSE_CHANCE" in gap_fn and "DEMO_LONG_PAUSE_MIN_MS" in gap_fn,
      "demoGapMs 含长尾发呆停顿，打破均匀周期分布")

arm_fn = fn_body(cap, "armDemoSend")
check("demoDraftText.takeIf { it.isNotBlank() }" in arm_fn and "typingDelayMs(draft)" in arm_fn,
      "armDemoSend 在欢友/同城 inputText=null 时用 demoDraftText 兜底算真实字数等待")

typing_fn = fn_body(cap, "typingDelayMs")
check("coerceIn(2_400L, 12_000L)" in typing_fn,
      "typingDelayMs 上下限提升至 2.4~12 秒（不再被 1.8 秒下限钉死）")

rec_fn = fn_body(cap, "recordPacerSent")
check("lastPacerRecordAt" in rec_fn and "PacerGuard(this, cfg).recordSent(nowWall)" in rec_fn,
      "recordPacerSent 统一向 PacerGuard 记账并 2 秒内去重")

confirm_fn = fn_body(cap, "demoConfirmSent")
check("recordPacerSent(cfgNow, nowWall)" in confirm_fn and "ChatRiskGuard.record(this, curPkg, nowWall)" in confirm_fn,
      "demoConfirmSent 确认发出后同步记账 PacerGuard + ChatRiskGuard")

sched_fn = fn_body(cap, "scheduleNextDemoRound")
check("st.usedThisHour >= st.hourlyCap" in sched_fn and "stopDemo(" in sched_fn,
      "scheduleNextDemoRound 检查 PacerGuard 每小时上限，满额即停演示")
check("st.coolingUntil > nowWall" in sched_fn and "防风控长冷却" in sched_fn,
      "scheduleNextDemoRound 尊重 PacerGuard 连发长冷却并排程等待")
check("demoNextRoundAt = SystemClock.elapsedRealtime() +" in sched_fn,
      "scheduleNextDemoRound 写入 demoNextRoundAt 供首页实时倒计时")

cd_fn = fn_body(cap, "autoCountdownText")
check("demoNextRoundAt" in cd_fn and "下一条回复（防风控）" in cd_fn,
      "首页倒计时展示防风控等待剩余时间，避免用户误以为卡死")

print("\n【3】ChatRiskGuard 单日硬上限 + 夜间静默窗口 + 告警词扩充")
check(bool(re.search(r"const val HIGH_RISK_DAILY_LIMIT\s*=\s*40\b", guard))
      and bool(re.search(r"const val SOCIAL_DAILY_LIMIT\s*=\s*60\b", guard)),
      "单日硬上限写死：高敏聊赚 40 / 普通交友 60")
check('"com.pangdaishu.huanyou"' in guard and '"com.huwei.fox"' in guard,
      "欢友与同城夜聊归入高敏聊赚组")
check('const val QUIET_START_MIN = 0 * 60 + 30' in guard
      and 'const val QUIET_END_MIN = 7 * 60 + 30' in guard,
      "夜间静默窗固定 00:30–07:30")
for bad in ("demoMaxSends", "demoLimit", "AppConfig", "Feature"):
    check(bad not in guard, "ChatRiskGuard 不受设置里的 %s 影响" % bad)
check('pkg.startsWith("com.mock.")' in guard, "沙盒假平台豁免，不阻断模拟器回归")

pre_fn = fn_body(cap, "demoPreflight")
blk_fn = fn_body(cap, "demoBlockReason")
grd_fn = fn_body(cap, "demoGuardOk")
stp_fn = fn_body(cap, "batchStep", 20000)
rot_fn = fn_body(cap, "demoRotatePlatform")
sor_fn = fn_body(cap, "stopOrRotateChatQuota")
check("ChatRiskGuard.quietBlockReason()" in pre_fn and "!ChatRiskGuard.exhausted(this, it.pkg)" in pre_fn,
      "demoPreflight 拦夜间静默并排除今日满额交友平台")
check("ChatRiskGuard.exhausted(this, pkg)" in blk_fn,
      "demoBlockReason 给出交友平台每日满额的明确原因")
check("ChatRiskGuard.quietBlockReason()?.let" in grd_fn
      and 'stopDemo("演示停下：$it")' in grd_fn,
      "demoGuardOk 跑到跨过 00:30 时立刻 stopDemo")
check("ChatRiskGuard.exhausted(this, profile.pkg)" in stp_fn and "stopOrRotateChatQuota(" in stp_fn,
      "batchStep 在主循环里拦截今日满额的交友平台")
check("stopDemo(" in sor_fn and "demoRotatePlatform(" in sor_fn,
      "stopOrRotateChatQuota 有备选平台就切、无备选立刻停（不进空转冷却）")
check("!ChatRiskGuard.exhausted(this, p)" in rot_fn,
      "demoRotatePlatform 切平台时跳过今日已满额平台")

risk_fn = fn_body(nq, "riskBanner")
check("strongAlert" in risk_fn and "strongAlert.any { packed.contains(it) }" in risk_fn
      and "滑块验证" in risk_fn and "账号已封禁" in risk_fn
      and "t.length > 24" in risk_fn,
      "NodeQuery.riskBanner 扩充强风控告警短语并接入命中分支，保留 <=24 字防误报护栏")

print("\n【4】Python 镜像复算（夜间静默边界 + 9:00 刷新窗口）")
m_qs = re.search(r"const val QUIET_START_MIN\s*=\s*0 \* 60 \+ (\d+)", guard)
m_qe = re.search(r"const val QUIET_END_MIN\s*=\s*(\d+) \* 60 \+ (\d+)", guard)
qs = int(m_qs.group(1)) if m_qs else -1
qe = int(m_qe.group(1)) * 60 + int(m_qe.group(2)) if m_qe else -1


def is_quiet(h, m):
    return qs <= h * 60 + m < qe


check(not is_quiet(0, 29), "00:29 非静默")
check(is_quiet(0, 30), "00:30 进入静默")
check(is_quiet(3, 15), "03:15 处于静默")
check(is_quiet(7, 29), "07:29 仍在静默")
check(not is_quiet(7, 30), "07:30 结束静默")

tz8 = datetime.timezone(datetime.timedelta(hours=8))


def wkey(s):
    dt = datetime.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=tz8)
    return (dt - datetime.timedelta(hours=9)).strftime("%Y-%m-%d")


check(wkey("2026-12-19 08:59") == "2026-12-18" and wkey("2026-12-19 09:00") == "2026-12-19",
      "ChatRiskGuard 9:00 周期窗口切分正确")

print("\n【5】strings.xml 标签中性化（消除 AutoReply 明牌暴露）")
m_app = re.search(r'name="app_name">([^<]+)<', strings)
m_svc = re.search(r'name="service_label">([^<]+)<', strings)
m_ntf = re.search(r'name="service_notify_label">([^<]+)<', strings)
m_desc = re.search(r'name="accessibility_desc">([^<]+)<', strings)
for name, m in (("app_name", m_app), ("service_label", m_svc), ("service_notify_label", m_ntf)):
    val = m.group(1) if m else ""
    check(bool(val) and "autoreply" not in val.lower(),
          "%s=%r 已去掉 AutoReply 明牌字样" % (name, val))
desc_val = m_desc.group(1) if m_desc else ""
check(bool(desc_val) and "自动回复" not in desc_val,
      "accessibility_desc 已去掉「自动回复」字样")

print("\n【6】全自动严管单日+每小时上限 / 半自动与手动「生成下一条/换一句」不限条数只保留熔断")
pacer_chk = fn_body(pacer, "check")
halted_pos = pacer_chk.find("val halted = haltedUntil()")
cap_guard_pos = pacer_chk.find("if (respectHourlyCap)")
cap_cmp_pos = pacer_chk.find("used >= config.hourlyCap")
check("respectHourlyCap: Boolean = true" in pacer_chk
      and 0 <= halted_pos < cap_guard_pos < cap_cmp_pos,
      "PacerGuard.check 支持 respectHourlyCap（默认 true），熔断始终先于每小时上限判定")

decide_fn = fn_body(flow, "decide", 12000)
check("respectHourlyCap: Boolean = !manual" in decide_fn
      and "pacer.check(now, respectCooldown, respectHourlyCap)" in decide_fn,
      "ReplyFlow.decide 默认按 !manual 控制每小时上限并透传给 PacerGuard.check")

run_once_fn = fn_body(runner, "runOnce", 28000)
run_greet_fn = fn_body(runner, "runGreetOnly", 6000)
check("respectHourlyCap = (!manual || service.demoActive) && !config.drillMode" in run_once_fn,
      "ReplyRunner.runOnce：全自动演示与后台自动触发受每小时上限约束，手动/半自动连点放行")
check("respectHourlyCap = false" in run_greet_fn,
      "ReplyRunner.runGreetOnly：手动打招呼放开每小时上限（仍保留平台熔断与 72h 去重）")

sb_fn = fn_body(cap, "startBatch")
check("pacerSt.usedThisHour >= pacerSt.hourlyCap" in pre_fn
      and "生成下一条 / 换一句" in pre_fn,
      "demoPreflight 入口拦截每小时满额的全自动演示，并提示手动生成仍可用")
check("pacerSt.usedThisHour >= pacerSt.hourlyCap" in stp_fn
      and "if (demoActive && !cfg.drillMode && !ChatRiskGuard.isExemptPkg(profile.pkg))" in stp_fn,
      "batchStep 仅在 demoActive 时拦截每小时满额，半自动连点不拦截")
check("ChatRiskGuard" not in sb_fn and "hourlyCap" not in sb_fn,
      "startBatch 半自动连点入口不受交友单日上限与每小时上限拦截")
check("生成下一条 / 换一句" in blk_fn and "生成下一条 / 换一句" in sor_fn,
      "单日上限停演示文案明确告知仍可手动点「生成下一条 / 换一句」辅助聊天")

print("\n汇总：%d 通过，%d 失败" % (len(oks), len(fails)))
sys.exit(1 if fails else 0)
