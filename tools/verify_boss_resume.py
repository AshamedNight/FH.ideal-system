#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""BOSS 演示「卡住后重开演示 → 从上一场进度接着跑」判据（2026-12-22 用户需求）。

## 用户现场

BOSS 演示能去消息页看回复了，但**在某个环节卡住之后，重新点演示会重新来一轮 30 个
打招呼**，不能继续回复已经打过招呼的消息。

根因：`startDemo()` 一进来就 `bossSearchReset()`，把 `bossSearchGreeted` /
`bossReplyPhase` / `bossReplyGreetedTitles` / `bossReplyCheckedGreeted` 全清零 ——
重开演示等于「从第 1 个岗位重新搜、重新点立即沟通」，已经打过招呼的消息没人回查。

## 这次收口后必须成立的事

1. 有落盘的续跑账本 `BossDemoStore`（独立 SP，按 GreetQuota.windowKey 分天，
   跨天自动作废；存 greeted / checked / phase / titles / doneKeys）；
2. `startDemo()` 清完状态后**立刻** `bossResumeFromStore(cfg)`：
   - 上一场「打过招呼但没回查」→ `bossReplyPhase = LEAVE_SEARCH`，重开先回消息页；
   - 上一场「打满且查过」→ 不恢复查回复阶段，重新从搜索结果页开始；
   - 已打数从账本恢复（不是 0），继续打到本场上限为止，不重来一轮；
3. 打招呼成功 / 进查回复 / 查回复阶段切换 / 结单都 `bossPersistProgress()` 落盘；
4. 回复列表匹配 `convMatchesGreeted` 认账本里的岗位名（接续时内存里是恢复的，不信账本会漏）；
5. 查回复列表判定「哪一串是打过招呼的」也认「这一场 + 账本」，不只看内存 HashSet；
6. 收工判断 `bossSearchCheckBeforeStop` 认「接续回查过」的数（`bossResumeChecked`），
   不会把「还没查」误判成「查过了」；查完回复后 `bossReplyCheckedGreeted = bossSearchGreeted`；
7. 今天 BOSS 已打满 50 个但还有没回查的 → 放行重开演示（只回查、不再点招呼）；
8. 重开接续时用户不在 BOSS 消息页 → 留 20 秒窗口让用户切过去。
"""
import os
import re
import sys

ROOT = os.environ.get("AR_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAP = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
STORE = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/guard/BossDemoStore.kt")
QUOTA = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/core/guard/GreetQuota.kt")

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


def strip_comments(src):
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?m)//.*$", "", src)


def between(text, start, end, label):
    i = text.find(start)
    if i < 0:
        check(False, "找不到 " + label)
        return ""
    j = text.find(end, i + len(start))
    if j < 0:
        check(False, "找不到 " + label + " 的结尾")
        return ""
    return text[i:j]


cap = strip_comments(read(CAP))
store = read(STORE)
quota = read(QUOTA)

print("== 1. BossDemoStore 账本 ==")
check("class BossDemoStore" in store, "存在 BossDemoStore 类")
check('getSharedPreferences(SP_NAME' in store and 'SP_NAME = "boss_demo_progress"' in store,
      "独立 SP 文件 boss_demo_progress（不污染去重账本/每日额度）")
for fn in ("fun save(", "fun load(", "fun clear(", "fun leftToday("):
    check(fn in store, "BossDemoStore 有 " + fn)
check("GreetQuota.windowKey(" in store, "按 9:00 窗口 key 存（跨天自动作废）")
check('put("greeted"' in store and 'put("checked"' in store and 'put("titles"' in store
      and 'put("doneKeys"' in store and 'put("phase"' in store,
      "账本存 greeted / checked / titles / doneKeys / phase")
check("fun leftAfterResume(" in store and "leftAfterResume(p.greeted, p.checked)" in store,
      "leftToday 用 leftAfterResume 纯函数算「还剩几个没回查」")

print("\n== 2. startDemo 接续恢复 ==")
start_fn = between(cap, "fun startDemo(", "fun stopDemo(", "startDemo")
i_reset = start_fn.find("bossSearchReset()")
i_resume = start_fn.find("bossResumeFromStore(cfg)")
check(i_reset >= 0 and i_resume > i_reset,
      "startDemo 在 bossSearchReset() 之后调 bossResumeFromStore(cfg)")
check('logAuto(resumeNote)' in start_fn or 'if (resumeNote.isNotEmpty()) logAuto(resumeNote)' in start_fn,
      "恢复结果写一行日志（用户能看到「接续上一场」）")
res = between(cap, "private fun bossResumeFromStore(", "private fun bossPendingResume(", "bossResumeFromStore")
check("bossDemoStore().load()" in res, "bossResumeFromStore 从账本读上一场进度")
check("bossSearchGreeted = p.greeted" in res, "已打数从账本恢复（不是 0）")
check("bossReplyGreetedTitles.addAll(" in res, "本场打过招呼的岗位名从账本恢复")
check("bossReplyCheckedGreeted = p.checked" in res, "已回查的数从账本恢复")
check("BOSS_REPLY_PHASE_LEAVE_SEARCH" in res, "还有没回查的招呼 → 先回消息页查回复")
check("bossResumePending = left > 0" in res, "接续时挂上「等用户切到消息页」的窗口标记")
check("p.greeted >= demoLimit && p.checked >= p.greeted" in res,
      "上一场「打满且查过」→ 不恢复查回复阶段（重新从搜索结果页开始）")
check("bossReplyDoneKeys.clear()" in res,
      "接续时清「已处理会话」：账本里该查的是那一批，不让上一轮查过的 key 挡住再查")

print("\n== 3. 关键节点落盘 ==")
det = between(cap, "label.contains(\"立即\") ->", "else -> {", "onDetail 立即沟通分支")
check("bossPersistProgress()" in det, "点完「立即沟通」就落盘（卡在这里也能接续）")
check("bossPersistProgress()" in between(cap, "private fun bossSearchCheckBeforeStop(", "private fun bossSearchStep(",
                                         "bossSearchCheckBeforeStop"),
      "收工前进查回复阶段也落盘")
fin = between(cap, "private fun bossSearchReplyFinish(", "private fun wubaSearch", "bossSearchReplyFinish")
check("bossReplyCheckedGreeted = bossSearchGreeted" in fin and "bossPersistProgress()" in fin,
      "查回复收工记下已查数并落盘")
persist = between(cap, "private fun bossPersistProgress()", "private fun bossResumeFromStore(", "bossPersistProgress")
check("bossSearchGreeted <= 0" in persist and "bossDemoStore().save(" in persist,
      "bossPersistProgress：没打过招呼不写，打过就 save 整份进度")

print("\n== 4. 回复列表匹配认账本 ==")
cmg = between(cap, "private fun convMatchesGreeted(", "private fun bossSearchReplyChatStep(", "convMatchesGreeted")
check("bossReplyGreetedTitles" in cmg and "bossDemoStore().load()?.titles" in cmg,
      "convMatchesGreeted 认「这一场 + 账本」两处岗位名")
lst = between(cap, "private fun bossSearchReplyListStep(", "private fun bossSearchReplyChatStep(", "bossSearchReplyListStep")
check("convMatchesGreeted(row.position)" in lst, "回复列表只点对得上本场招呼岗位的会话")

print("\n== 5. 收工判断认接续回查 ==")
cbs = between(cap, "private fun bossSearchCheckBeforeStop(", "private fun bossSearchStep(", "bossSearchCheckBeforeStop")
check("maxOf(bossReplyCheckedGreeted, bossResumeChecked)" in cbs,
      "收工判断用 max(已回查, 接续回查过)，不会把没查误判成查过")
check("bossResumeChecked = 0" in cap, "bossResumeChecked 有清零点（reset / 查完回复后）")
check("bossPersistProgress()" in between(cap, "private fun bossSearchReplyListStep(", "private fun bossSearchReplyChatStep(",
                                         "bossSearchReplyListStep"),
      "回复列表点开过会话就落盘（doneKeys 不丢）")

print("\n== 6. 已打满但有待回查 → 放行重开 ==")
pref = between(cap, "private fun demoPreflight(", "fun startDemo(", "demoPreflight")
check("bossPendingResume(cfg)" in pref, "demoPreflight 对「已打满但有待回查」的 BOSS 放行")
check("bossPendingResume(cfg)" in between(cap, "private fun demoBlockReason(", "fun startDemo(", "demoBlockReason"),
      "demoBlockReason 不为「已打满但有待回查」说「今天禁止再运行」")
check("bossDemoStore().leftToday() > 0" in cap, "bossPendingResume 判据 = 账本里还有 leftToday")

print("\n== 7. 接续时不在消息页 → 留窗口 ==")
nav = between(cap, "private fun bossSearchReplyNavStep(", "private fun bossSearchReplyListStep(", "bossSearchReplyNavStep")
check("bossResumePending" in nav and "bossResumeWaitForMessages(profile)" in nav,
      "导航步在接续窗口内先等用户切到消息页，不硬点")
wait = between(cap, "private fun bossResumeWaitForMessages(", "private fun bossSearchProgressNote(", "bossResumeWaitForMessages")
check("NodeQuery.messageListPage(root, profile)" in wait and "bossResumeWindowUntil" in wait,
      "窗口内看到消息页就放行，到点还在窗口外就不纠缠")
check("BOSS_RESUME_WAIT_MS = 20_000L" in cap, "窗口是 20 秒")

print("\n== 8. 纯逻辑复算：left/是否接续（常量从 .kt 读）==")
m = re.search(r"BOSS_RESUME_WAIT_MS\s*=\s*(\d[\d_]*)L", cap)
check(m is not None, "能从 .kt 读到 BOSS_RESUME_WAIT_MS")
if m:
    wait_ms = int(m.group(1).replace("_", ""))
    check(wait_ms == 20000, "窗口 20000ms")

    def left_after(greeted, checked):
        return max(0, greeted - checked)

    # 接续判据 = 有没有「打过招呼但没回查」的
    cases = [
        (17, 0, 17, True),
        (30, 0, 30, True),
        (30, 30, 0, False),
        (50, 50, 0, False),
        (0, 0, 0, False),
        (5, 3, 2, True),
    ]
    for g, c, want_left, want_pending in cases:
        left = left_after(g, c)
        pending = left > 0
        check(left == want_left and pending == want_pending,
              f"greeted={g} checked={c} → left={left}（期望 {want_left}），要回查={pending}（期望 {want_pending}）")

print()
if fails:
    print("BOSS 续跑接续判据 %d 项不通过。" % len(fails))
    sys.exit(1)
print("BOSS 续跑接续判据全部通过。")
