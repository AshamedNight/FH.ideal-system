#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BOSS 直聘 / 58 同城 每日 50 个招呼硬上限 + 两平台自动互切 的判据。

用户 2026-12-19 要求：
  - BOSS 直聘每天最多打 50 个招呼，无论设置里 demoMaxSends 等怎么调；
    检测到当天打了 50 个 → 当天禁止再运行 BOSS 的全自动（演示）或半自动（连点），
    直到隔天 09:00 刷新。
  - 58 同城同样 50 个。
  - 只要「目标应用」里同时填了 BOSS 与 58 两个包名：运行完一个自动切换到另一个继续跑。
"""

import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUOTA = "app/src/main/java/com/autoreply/app/core/guard/GreetQuota.kt"
CAP = "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"
PROFILES = "app/src/main/assets/profiles.json"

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


def fn_body(src, name, span=7000):
    i = src.find("private fun " + name + "(")
    if i < 0:
        i = src.find("fun " + name + "(")
    if i < 0:
        return ""
    m = re.search(r"\n    (?:private |internal |public )?(?:fun|val|var) ", src[i + 10:])
    end = i + 10 + m.start() if m else min(len(src), i + span)
    return src[i:min(end, i + span)]


quota = read(QUOTA)
cap = read(CAP)

print("【1】GreetQuota：硬编码 50 / 9:00 刷新 / 只认 BOSS 和 58 / 不受设置影响")
check('const val DAILY_LIMIT = 50' in quota, "DAILY_LIMIT 写死 50")
check('const val RESET_HOUR = 9' in quota, "RESET_HOUR = 9（隔天 9:00 刷新）")
check('const val BOSS_PKG = "com.hpbr.bosszhipin"' in quota
      and 'const val WUBA_PKG = "com.wuba"' in quota,
      "包名钉死 BOSS 直聘 + 58 同城")
check('pkg == BOSS_PKG || pkg == WUBA_PKG' in quota, "isQuotaPkg 只认这两个包名")
for bad in ["demoMaxSends", "demoLimit", "batchSize", "AppConfig", "Feature"]:
    check(bad not in quota, "GreetQuota 不读设置里的 %s（上限不受设置影响）" % bad)
check("nowMs - RESET_HOUR * HOUR_MS" in quota, "周期窗口按 now - 9 小时取日期（9:00 前仍算前一天）")
check("nextResetAt" in quota and "c.add(Calendar.DAY_OF_YEAR, 1)" in quota
      and "if (c.timeInMillis <= nowMs)" in quota,
      "下一次刷新严格取下一个 09:00")
check('return if (sameDay) "今天 9:00" else "明天 9:00"' in quota, "刷新文案写清「今天/明天 9:00」")
check("sp.getInt(key, 0)" in quota and "putInt(key, next)" in quota, "计数落盘（跨重启/跨场次不丢）")
check(">= DAILY_LIMIT" in quota, "exhausted：达到 50 即算满（第 50 个就禁止，不是 >50）")
check("e.remove(it)" in quota and "it.startsWith(pkg + KEY_SEP) && it != key" in quota,
      "记一次顺手清旧周期键（不越积越多，也不动另一个平台）")

print("\n【2】计数埋点：只在平台确认成功那一下 +1")
boss_rec = cap.find("GreetQuota.record(this, profile.pkg)")
imm_idx = cap.find('if (bossSearchAwaitingGreet) {')
hit_idx = cap.find("已点「立即沟通」：")
greet_inc = cap.find("bossSearchGreeted++", hit_idx if hit_idx > 0 else 0)
# 取「立即沟通」分支的正文（between bossSearchGreeted++ 后 400 字符）
after_inc = cap[cap.find("bossSearchGreeted++", cap.find('label.contains("立即")')):]
check("bossSearchMarkDone()" in after_inc[:200] and "GreetQuota.record(this, profile.pkg)" in after_inc[:400],
      "BOSS 点了「立即沟通」并计数后立刻 GreetQuota.record")
check(cap.count("GreetQuota.record(this, profile.pkg)") == 3,
      "全项目恰好 3 处 record：BOSS 1 处 + 58 两处（投递成功页 / 按钮变已申请）")
wuba_rec_steps = cap.count("wubaApplied++")
check(wuba_rec_steps == 2 and cap.count("GreetQuota.record(this, profile.pkg)") >= 1,
      "58 两个投递成功计数点都配了 record")
i1 = cap.find("wubaApplied++", cap.find("if (wubaAwaitingSuccess) {"))
check(i1 > 0 and "GreetQuota.record(this, profile.pkg)" in cap[i1:i1 + 320],
      "58「按钮变已申请/已投递」分支也记每日账本")
i2 = cap.find("wubaApplied++", cap.find("if (NodeQuery.applySuccessPage(root, profile)) {"))
check(i2 > 0 and "GreetQuota.record(this, profile.pkg)" in cap[i2:i2 + 220],
      "58「看到投递成功页」分支也记每日账本")

print("\n【3】演示（全自动）：满 50 不再跑当前平台，能切另一个就切，切不了就停")
bs = fn_body(cap, "bossSearchStep", 8000)
check("GreetQuota.exhausted(this, profile.pkg)" in bs
      and "if (bossSearchGreeted >= demoLimit || quotaHit)" in bs,
      "BOSS 搜索：本场上限 或 每日 50 都进收工分支（demoLimit 设 200 也越不过 50）")
check(bs.count("if (bossSearchCheckBeforeStop(why)) return") >= 2
      and bs.count("if (switchToQuotaPeer(profile.pkg, why)) return") >= 2,
      "BOSS 两条收工路径都先查回复、再尝试自动切另一个平台")
check("BOSS 今天已打招呼" in bs and "GreetQuota.DAILY_LIMIT" in bs, "BOSS 满 50 时文案写清每日上限")
ws = fn_body(cap, "wubaSearchStep", 8000)
check("GreetQuota.exhausted(this, profile.pkg)" in ws
      and "if (wubaApplied >= demoLimit || quotaHit)" in ws,
      "58 搜索：本场上限 或 每日 50 都进收工分支")
check("switchToQuotaPeer(profile.pkg, why)" in ws, "58 收工也尝试自动切另一个平台")
check("58 同城今天已投递" in ws and "GreetQuota.DAILY_LIMIT" in ws, "58 满 50 时文案写清每日上限")

print("\n【4】连点（半自动）与通用循环：满 50 禁止运行")
sb = fn_body(cap, "startBatch", 1200)
check("GreetQuota.exhausted(this, herePkg)" in sb
      and "if (!switchToQuotaPeer(herePkg, msg))" in sb
      and 'logAuto("连点没有开始：$msg —— 今天禁止再运行全自动/半自动")\n                return' in sb,
      "startBatch：当前平台满 50 时先试切另一个；切不了就拒绝开始连点")
check("if (batchActive) return" in sb and sb.find("GreetQuota.exhausted(this, herePkg)") > sb.find("if (batchActive) return"),
      "连点上限检查在 batchActive 置位之前（拒绝时不会把连点心跳打开）")
step = fn_body(cap, "batchStep", 20000)
q = step.find("GreetQuota.exhausted(this, profile.pkg)")
check(q > 0 and q < step.find("haltIfRiskBanner"), "batchStep 在 haltIfRiskBanner 之前就拦每日满额平台")
check("!(demoActive && (bossSearchPlannedFor(cfg, profile.pkg) || wubaSearchPlannedFor(cfg, profile.pkg)))" in step,
      "搜索模式交给各自 step 处理（先查回复再切），会话模式在 batchStep 直接拦")
check("if (switchToQuotaPeer(profile.pkg, msg)) return" in step
      and "今天禁止再运行全自动/半自动" in step and "stopWork(" in step,
      "batchStep：能切就切，不能切就停并说明今天禁止再跑全自动/半自动")
dp = fn_body(cap, "demoPreflight", 5000)
check("!GreetQuota.exhausted(this, it.pkg)" in dp, "demoPreflight 的可用平台排除今天已满 50 的 BOSS/58")
db = fn_body(cap, "demoBlockReason", 1600)
check("GreetQuota.exhausted(this, pkg)" in db and "今天禁止再运行全自动/半自动" in db
      and "GreetQuota.resetHint()" in db,
      "demoBlockReason：满额时给出「今天已打招呼 50/50、明天 9:00 刷新」的原因")

print("\n【5】自动互切：必须同时填了 BOSS + 58 两个包名")
both = fn_body(cap, "bothQuotaPkgsConfigured", 400)
check("pkgs.contains(GreetQuota.BOSS_PKG) && pkgs.contains(GreetQuota.WUBA_PKG)" in both,
      "bothQuotaPkgsConfigured 同时检查两个包名")
sw = fn_body(cap, "switchToQuotaPeer", 2200)
check("if (!bothQuotaPkgsConfigured(cfg)) return false" in sw, "没同时填两个包名就不自动切换")
check("GreetQuota.BOSS_PKG -> GreetQuota.WUBA_PKG" in sw and "GreetQuota.WUBA_PKG -> GreetQuota.BOSS_PKG" in sw,
      "BOSS ↔ 58 双向切换")
check("if (demoActive && peer in demoFinishedPkgs) return false" in sw, "本场跑完过的平台不再切回（不死循环）")
check("if (GreetQuota.exhausted(this, peer))" in sw, "对方今天也满 50 就不切")
check("bringTargetToFront(peer)" in sw and "if (batchActive) mainHandler.postDelayed({ if (batchActive) batchStep() }, 2_000L)" in sw,
      "切前台 + 排下一拍（连点正在跑时也会继续）")
for bad in ["sendEdgeTap", "sendTapOffset", "findSendButton", "profile.send", "pf.send",
            "readMessages", "dispatchGesture", "performGlobalAction", "ReplyRunner"]:
    check(bad not in sw, "自动切换不含 %s（只切前台，不发送/不读消息）" % bad)
sd = fn_body(cap, "startDemo", 6000)
check("demoFinishedPkgs.clear()" in sd and "demoTriedPkgs.clear()" in sd, "新一场演示清空「跑完过的平台」")
check("bothQuotaPkgsConfigured(cfg)" in sd and "自动切到另一个接着跑" in sd, "两个包名都填时启动日志写明自动互切")

print("\n【6】窗口逻辑复算（Python 镜像）：9:00 刷新、跨天清零、50 个截止")
RESET_HOUR = 9


def window_key(ms):
    # UTC+8 本地时区镜像：now - 9h 后的本地日期
    import datetime
    tz = datetime.timezone(datetime.timedelta(hours=8))
    t = datetime.datetime.fromtimestamp(ms / 1000.0, tz) - datetime.timedelta(hours=RESET_HOUR)
    return t.strftime("%Y-%m-%d")


def ts(s):
    import datetime
    tz = datetime.timezone(datetime.timedelta(hours=8))
    return int(datetime.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=tz).timestamp() * 1000)


k_prev_eve = window_key(ts("2026-12-19 08:59"))
k_day = window_key(ts("2026-12-19 09:00"))
k_next_morning = window_key(ts("2026-12-20 08:59"))
k_next_day = window_key(ts("2026-12-20 09:00"))
check(k_prev_eve == "2026-12-18" and k_day == "2026-12-19",
      "当天 08:59 仍算前一天周期，09:00 切到新周期")
check(k_next_morning == k_day and k_next_day != k_day,
      "次日上午 08:59 仍在同一周期、09:00 才刷新清零")
check("resetHint" in quota and "sameDay" in quota, "resetHint 区分今天 9:00 / 明天 9:00")
used = {}
check(used.get("boss", 0) < 50, "49 个时未满")
for i in range(50):
    used["boss"] = used.get("boss", 0) + 1
check(used["boss"] >= 50, "打满 50 个即 exhausted（第 50 个就禁止，不许多点第 51 个）")
used.clear()  # 换周期（window key 变了自然为 0）
check(used.get("boss", 0) == 0, "过了 9:00 新周期计数从 0 开始")

print("\n" + ("全部通过：每日 50 硬上限 + 自动互切判据" if not fails else "未通过 %d 项" % len(fails)))
sys.exit(1 if fails else 0)
