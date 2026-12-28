# -*- coding: utf-8 -*-
"""验算「打招呼模式」（他趣 / 觅友 这类读不到页面的平台只做一句开场白）。

背景（2026-12-18）：
  - 他趣 / 觅友 整棵无障碍树被摘掉（readFallback），读不到消息，
    之前只能「通知来了 → 帮写回复 → 人点发送」；主动打招呼没有入口：
    面板上的「用开场白」只会直接塞一句进输入框，没有去重、不写日志。
  - 用户要求：这类平台只做「打招呼」，后续聊天真人接手。
  - 同一天欢友账号在「全自动演示」中发完三条开头被检测异常封号 →
    新入口**只出一条、不排队多发、不点发送**.

本机没有 JDK，跑不了 Kotlin 单测；判据全是对源码/配置的结构断言，
再按 [GreetedStore] 的规则用 Python 复算一遍去重窗口。
"""

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = ROOT / "app/src/main/java/com/autoreply/app"
ENGINE = (MAIN / "core/llm/ReplyEngine.kt").read_text(encoding="utf-8")
FLOW = (MAIN / "core/guard/ReplyFlow.kt").read_text(encoding="utf-8")
RUNNER = (MAIN / "platform/ReplyRunner.kt").read_text(encoding="utf-8")
STORE = (MAIN / "core/guard/GreetedStore.kt").read_text(encoding="utf-8")
IME = (MAIN / "ime/AutoReplyImeService.kt").read_text(encoding="utf-8")
PROFILES = json.loads(
    (ROOT / "app/src/main/assets/profiles.json").read_text(encoding="utf-8")
)

FAILS = []


def check(cond, msg):
    if cond:
        print("  ✓ " + msg)
    else:
        FAILS.append(msg)
        print("  ✗ " + msg)


def mask_kotlin(text):
    """把注释和字符串内容替换成空格（保留长度与换行），只在掩码上找花括号/关键字。

    否则注释里的 `{昵称}` 会被当成函数体的第一个 '{'，切出来的块只有两个汉字。
    """
    out = list(text)
    i, n = 0, len(text)
    state = "code"  # code / line / block / str / chr
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if state == "code":
            if c == "/" and nxt == "/":
                state = "line"
                out[i] = out[i + 1] = " "
                i += 2
                continue
            if c == "/" and nxt == "*":
                state = "block"
                out[i] = out[i + 1] = " "
                i += 2
                continue
            if c == '"':
                state = "str"
                out[i] = " "
                i += 1
                continue
            if c == "'":
                state = "chr"
                out[i] = " "
                i += 1
                continue
            i += 1
        elif state == "line":
            if c == "\n":
                state = "code"
            else:
                out[i] = " "
            i += 1
        elif state == "block":
            if c == "*" and nxt == "/":
                out[i] = out[i + 1] = " "
                state = "code"
                i += 2
                continue
            if c != "\n":
                out[i] = " "
            i += 1
        elif state in ("str", "chr"):
            end = '"' if state == "str" else "'"
            if c == "\\":
                out[i] = " "
                if i + 1 < n:
                    out[i + 1] = " "
                i += 2
                continue
            if c == end:
                out[i] = " "
                state = "code"
                i += 1
                continue
            if c != "\n":
                out[i] = " "
            i += 1
    return "".join(out)


def block_end(masked, start_idx):
    """start_idx 之后第一个 '{' 的配对 '}' 下标（找不到返回 -1）。"""
    i = masked.find("{", start_idx)
    if i < 0:
        return -1
    depth = 0
    for j in range(i, len(masked)):
        if masked[j] == "{":
            depth += 1
        elif masked[j] == "}":
            depth -= 1
            if depth == 0:
                return j
    return -1


def fun_block(text, marker):
    """从 marker（函数签名/if 语句开头）到它之后第一个代码花括号的配对 '}' 为止。

    在掩码上找花括号：注释和字符串里的 `{昵称}` 不算，否则会切在注释里。
    """
    masked = mask_kotlin(text)
    i = masked.find(marker)
    if i < 0:
        return ""
    j = block_end(masked, i)
    if j < 0:
        return ""
    return text[i : j + 1]


def between(text, a, b):
    i = text.find(a)
    if i < 0:
        return ""
    j = text.find(b, i)
    if j < 0:
        return ""
    return text[i:j]


print("【1】平台：读降级 = 他趣 / 觅友 / 陌陌，且都没有发送键配置（不自动发送）")
degraded = sorted(k for k, v in PROFILES.items()
                  if isinstance(v, dict) and v.get("readFallback"))
check(degraded == ["com.immomo.momo", "com.jiaoliuqu.fengyue", "com.xingjiabi.shengsheng"],
      "readFallback 平台恰为他趣 + 觅友 + 陌陌：%s" % degraded)
for pkg in degraded:
    p = PROFILES[pkg]
    check(p.get("message") == [] or p.get("message") is None,
          "%s：message 为空（读不到消息）" % p["label"])
    check(not p.get("send") and not p.get("sendEdgeTap") and p.get("sendTapOffset") is None,
          "%s：没有 send / sendEdgeTap / sendTapOffset（不会替你点发送）" % p["label"])

print("\n【2】ReplyEngine：greetOnly 只走开场白库、只出一条、无上下文也放行")
check("greetOnly: Boolean = false" in ENGINE, "generate(...) 新增 greetOnly 参数")
check("if (turns.isEmpty() && !greetOnly)" in ENGINE,
      "没有对话消息时：greetOnly 放行，正常回复仍拦")
check("if (last == null && !reengage && !greetOnly)" in ENGINE,
      "没有对方消息时：greetOnly 放行，正常回复仍拦")
gen = fun_block(ENGINE, "fun generate(")
g_pos = gen.find("if (greetOnly) {")
check(g_pos > 0, "generate 内有 if (greetOnly) 分支")
gblock = fun_block(gen, "if (greetOnly) {")
check("pickGreeting(greetings, peer, echo)" in gblock,
      "打招呼优先用用户开场白库（游标轮换）")
check("GreetingHooks.DEFAULT" in gblock,
      "库里全填不上（{昵称}/{原话}）时用内置钩子库兜底，不把花括号发出去")
check(gblock.count("single = true") == 2,
      "两条返回都是 single = true（整句一条，不拆段）")
check("Result.Blocked(" in gblock,
      "两个来源都填不上时明确拦下（不会悄悄退回模型）")
check("greetingMulti" not in gblock and "multiFilled" not in gblock,
      "打招呼分支不碰「多发开场白」（不连发多条）")
g_end = g_pos + len(gblock)
gm_first = gen.find("greetingMulti")
check(gm_first < 0 or gm_first >= g_end,
      "generate 里第一处「多发」判据排在打招呼分支之后（招呼不会被它截走）")
check(".chat(" not in gblock and "ReplyClient" not in gblock,
      "打招呼分支不调模型")
# 位置：必须排在多发/续发分支之前
check(0 < g_pos < gen.find("if (greetAllowed && config.greetingMulti && greetingPart >= 0)"),
      "打招呼分支排在续发/多发分支之前（不会被它们截走）")

print("\n【3】ReplyFlow：风险闸门照旧，只跳过「回复类」判断")
check("greetOnly: Boolean = false" in FLOW, "ReplyFlow.decide 新增 greetOnly 参数")
dec = fun_block(FLOW, "fun decide(")
pacer_at = dec.find("pacer.check(now, respectCooldown, respectHourlyCap)")
greet_at = dec.find("if (greetOnly)")
check(0 <= pacer_at < greet_at,
      "平台风险闸门（PacerGuard：熔断在首位）排在 greetOnly 之前，打招呼遇熔断同样拦")
for guard in (
    "if (!greetOnly && turns.isEmpty())",
    "if (!greetOnly && last == null && !reengage)",
    "if (!greetOnly && lastIsMine && !reengage && !resumingGreeting)",
):
    check(guard in dec, "放行门保留但 greetOnly 例外：%s" % guard)
check("if (greetOnly || reengage || resumingGreeting || last == null) null else NecessityJudge",
      "打招呼不做 NecessityJudge（没有消息可判）")
check("if (tired && respectEnergy && !greetOnly)" in dec,
      "打招呼不被「精力低」拦")
check("greetOnly = greetOnly" in dec, "greetOnly 透传给 ReplyEngine.generate")

print("\n【4】ReplyRunner：打招呼短路、去重、只填不发")
check("greetOnly: Boolean = false" in RUNNER, "runOnce 新增 greetOnly 参数")
# 2026-12-25：读消息改走 UiSurface（方案稿 4.1），那行从
# `var messages = NodeQuery.readMessages(root, profile)` 变成
# `var messages: List<ChatMessage> = surface.messages(root).value ?: emptyList()`。
# 判据的语义没变（打招呼短路必须排在第一次读消息之前），锚点取「var messages」那一行。
_msg_line = next((l for l in RUNNER.splitlines() if l.lstrip().startswith("var messages")), "")
short = between(RUNNER, "if (greetOnly) {", _msg_line)
# 2026-12-25 审稿 P1 #3 的 4.3：runGreetOnly 也带上了安全模式判定（verdict），
# 锚点由 `runGreetOnly(pkg, profile, peer, onDone)` 改为「以后缀匹配、形参只多不减」。
if re.search(r"runGreetOnly\(pkg, profile, peer, onDone(?:, \w+)?\)", short):
    print("  \u2713 greetOnly 在读消息之前短路（不读上下文，读降级平台也不卡在读空）")
else:
    check(False, "greetOnly 在读消息之前短路（不读上下文，读降级平台也不卡在读空）")
gr = fun_block(RUNNER, "private fun runGreetOnly(")
check(bool(gr), "有独立的 runGreetOnly 实现")
hit_at = gr.find("GreetedStore.check(service, pkg, peer, now)")
check(0 <= hit_at < gr.find("Thread {"),
      "先查已招呼账本，命中就不生成")
hit_branch = fun_block(gr, "GreetedStore.check(")
check("GreetedStore.record" not in hit_branch,
      "去重命中时不再记账（不会把窗口越推越长）")
check("service.logAuto(detail)" in gr, "去重命中写进运行日志（首页能看到为什么没动）")
check("greetOnly = true" in gr, "调用 ReplyFlow 时传 greetOnly = true")
check("respectEnergy = false" in gr and "respectCooldown = false" in gr and "manual = true" in gr,
      "打招呼按手动处理：不让精力/长冷却拦，但平台闸门照旧")
check("val delivered = r.filled || r.pending || r.copied" in gr,
      "只有草稿真的交付（填入/挂起/剪贴板）才记入已招呼")
check("GreetedStore.record(service, pkg, peer, text, now)" in gr,
      "交付成功后记一笔（成功才记）")
check("greetingMulti" not in gr and "multiFilled" not in gr and "DraftQueue" not in gr,
      "打招呼不碰多发/断句队列（只出一条）")
for danger in ("tapAt(", "demoDoSend", "performSendAction", "ACTION_CLICK", "sendEdgeTap"):
    check(danger not in gr, "打招呼路径不含发送动作：%s" % danger)
check("fallbackKey = fallbackKey" in gr and "ConversationMemory.fallbackKeyOf(pkg, peer)" in gr,
      "读降级平台把这一句记进会话自账（之后靠通知/复制回复时看得到自己说过什么）")

print("\n【5】GreetedStore：两档窗口 + 归一化")
check("object GreetedStore" in STORE, "新增 GreetedStore")
m = re.search(r"const val KNOWN_TTL_MS = ([0-9L *_]+)", STORE)
unk = re.search(r"const val UNKNOWN_COOLDOWN_MS = ([0-9L *_]+)", STORE)
known_ms = eval(m.group(1).replace("L", "")) if m else -1
unk_ms = eval(unk.group(1).replace("L", "")) if unk else -1
check(known_ms == 3 * 24 * 3600 * 1000,
      "读得到昵称：同一人 3 天内不重复（%d 小时）" % (known_ms // 3600000))
check(2000 <= unk_ms <= 15000,
      "读不到昵称：短窗口只防手滑（%.0f 秒，换人不会被长时间卡住）" % (unk_ms / 1000))
check("val ttl = if (known) KNOWN_TTL_MS else UNKNOWN_COOLDOWN_MS" in STORE,
      "窗口按「昵称读没读到」分档")
check("if (left <= 0L || left > ttl) return null" in STORE,
      "过期（或时钟回拨）返回 null = 可以打")
check('val p = peer.trim().lowercase()' in STORE and 'return if (p.isEmpty()) UNKNOWN else p' in STORE,
      "昵称归一化（去空白/小写），空昵称落到同一个占位键")
check("MAX_ENTRIES" in STORE and "KEEP_MS" in STORE, "账本有清理上限，不会无限膨胀")
check("take(60)" in STORE, "只存上次那句的前 60 字（够了，不存整段聊天）")


# 按 GreetedStore 规则复算一遍窗口（模拟时间）
def check_window(peer, ago_ms, known_ttl, unknown_ttl):
    known = bool(peer.strip())
    ttl = known_ttl if known else unknown_ttl
    left = -ago_ms + ttl
    if left <= 0 or left > ttl:
        return None
    return left


check(check_window("小雅", 3600_000, known_ms, unk_ms) is not None,
      "复算：有昵称、1 小时前打过 → 拦（3 天窗口内）")
check(check_window("小雅", 3 * 86400_000, known_ms, unk_ms) is None,
      "复算：有昵称、3 天整 → 放行（窗口已过）")
check(check_window("", 3000, known_ms, unk_ms) is not None,
      "复算：无昵称、3 秒前刚打过 → 拦（防双击）")
check(check_window("", unk_ms, known_ms, unk_ms) is None,
      "复算：无昵称、窗口过后 → 放行（换人立刻能打）")

print("\n【6】输入法面板：读降级平台显示「打招呼」，换了 App 会重建面板")
check('?.let { it.readFallback || it.proactiveGreet } == true' in IME,
      "按当前绑定包名判断「打招呼」入口（读降级 或 需要主动打招呼的平台）")
panel_zone = between(IME, "val actionCells = mutableListOf", 'actionCells += panelCard("复制草稿")')
check('panelCard("打招呼") { generate(clearFirst = true, greetOnly = true) }' in panel_zone,
      "读降级平台出现「打招呼」按钮（只填不发）")
check("if (greetMode)" in panel_zone and "else if (cfg.feature(com.autoreply.app.core.Feature.GREETING))" in panel_zone,
      "「打招呼」与「用开场白」二选一（不会同时出现两条入口）")
check('return "$boundPkg\\u241E$phrases\\u241E$feats"' in IME,
      "panelSig 含 boundPkg（切 App 时按平台重建面板，不留上一个平台的按钮）")
check("private fun generate(clearFirst: Boolean, reengage: Boolean = false, greetOnly: Boolean = false, toast: Boolean = false)" in IME,
      "generate 新增 greetOnly（以及主页浮签用的 toast 结果提示）")
check('greetOnly -> "打招呼草稿生成中…"' in IME, "面板状态区分「打招呼草稿生成中」")
check("runOnce(manual = true, reengage = reengage, greetOnly = greetOnly)" in IME,
      "面板的打招呼走同一套 ReplyRunner（去重/日志/闸门都生效）")

print("\n【7】不能引入自动发送 / 多条连发")
check("clearOwnDraft(it)" in IME[IME.find("private fun generate("): IME.find("private fun generate(") + 1200],
      "点打招呼前先清掉自己上次的草稿，避免新旧叠在一起")
check("greetingTotal = 0" not in gr and "greetingTotal" not in gr,
      "打招呼不设置 greetingTotal（续发游标不会被它启动）")

print()
if FAILS:
    print("FAIL %d 项：" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    sys.exit(1)
print("全部通过：打招呼模式（读降级平台一句开场白 + 本地去重 + 不自动发送）判据")
