#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
爱聊「系统灰框把消息顶出视口 → 读不到消息」这条链的接线检查。

## 真机事实（dumps/爱聊对话dump.txt）

`#system_info` 是居中灰条，**不匹配任何气泡 id**（left_iv_text / right_iv_text / left_tv / right_tv）：

    TextView #system_info "🔷爱聊猫发现你俩今天很有缘~"
    TextView #system_info "完成真人认证，获得优先推荐，助你快速脱单~"

所以它不会被当成消息读（好事），但它**占一条消息的高度**：连着两三条就把真实消息
顶出视口，读消息直接读空。旧链路的症状是日志只有一句「选择器一个都没命中」——
像配置坏了，其实配置一点问题没有。

## 这条链有四道接缝，每一道都能编译过、CI 全绿、行为不对

1. 配置里没有 `notice` → 数不出来，诊断只能继续瞎猜；
2. `notice` 没被解析 → 同上，而且更隐蔽（JSON 里有、代码里没有）；
3. 上滑救援只给"手动点生成"用 → **自动回复这条路照样读空**，而灰框恰恰是在
   收到通知那一刻插进来的；
4. 救援的判据从「有真人说的话」退化成「非空」 → 滑一页只捞到另一张卡，
   拿它顶掉上一份读数，等于用一句广告去回一段对话。
"""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "app", "src", "main", "java", "com", "autoreply", "app")
ASSET = os.path.join(ROOT, "app", "src", "main", "assets", "profiles.json")
DUMP = os.path.join(ROOT, "dumps", "爱聊对话dump.txt")

fail = 0


def bad(msg):
    global fail
    fail += 1
    print("  FAIL " + msg)


def ok(msg):
    print("  ok   " + msg)


def read(p):
    if not os.path.exists(p):
        bad("文件不存在：" + os.path.relpath(p, ROOT))
        return ""
    with open(p, encoding="utf-8") as f:
        return f.read()


def slice_between(s, start, end):
    i = s.find(start)
    if i < 0:
        return ""
    j = s.find(end, i + len(start))
    return s[i:j if j > 0 else len(s)]


print("== 1. 真机 dump 里确有这个节点（先有证据，再有选择器） ==")
# 注意：`/dumps/` 在 .gitignore 里（真机 dump 含真实聊天内容，绝不入库）。
# 这一段是**本机加强**，不是 CI 门禁：clone 下来没有样本 → 跳过并说清楚，
# 不要报红。样本在、却没有 #system_info → 这才是回归，必须红。
if not os.path.exists(DUMP):
    print("  skip dumps/爱聊对话dump.txt 不在本机（dump 不入库，CI 上属正常）")
else:
    dump = read(DUMP)
    if "system_info" not in dump:
        bad("dump 里没有 #system_info —— 选择器是猜的")
    else:
        ok("dump 里 #system_info 命中 %d 处" % dump.count("system_info"))

print("== 2. 配置：爱聊登记了 notice（且只认这个 id） ==")
try:
    with open(ASSET, encoding="utf-8") as f:
        d = json.load(f)
except Exception as e:
    bad("profiles.json 读不动：%s" % e)
    d = {}
mos = d.get("com.mosheng") or {}
notice = mos.get("notice") or []
vals = [x.get("value") for x in notice if isinstance(x, dict)]
if not notice:
    bad("爱聊没登记 notice —— 灰框数不出来，读空时只能继续写「选择器一个都没命中」")
elif "system_info" not in vals:
    bad("notice 里没有 system_info（填的是 %s）" % vals)
else:
    ok("notice = %s" % vals)

print("== 3. 解析与使用：字段要真的被读、被用 ==")
sel = read(os.path.join(J, "platform", "Selector.kt"))
if "val notice: List<Selector>" not in sel:
    bad("PlatformProfile 没有 notice 字段")
elif 'o.selectors("notice")' not in sel:
    bad('没有 o.selectors("notice")：JSON 里写了也不生效（静默失效的典型）')
else:
    ok("字段 + 解析都在")

nq = read(os.path.join(J, "platform", "NodeQuery.kt"))
nq_notice = slice_between(nq, "private fun noticeNodes(", "fun noticeCount(")
if not nq_notice:
    bad("没有 noticeNodes()")
else:
    if "messageScope(root, profile)" not in nq_notice:
        bad("noticeNodes 没在消息作用域里找（顶栏/输入区同名 id 会被算进来）")
    if "isEmpty()) continue" not in nq_notice:
        bad("noticeNodes 没滤空文案（占位节点不占高度，算进来会虚高）")
    if "out.any { it == n" not in nq_notice:
        bad("noticeNodes 没去重（同一个节点被两个选择器命中会数成 2 条）")
    if all(x in nq_notice for x in ("messageScope", "isEmpty()) continue", "out.any")):
        ok("作用域内 · 滤空 · 去重")

if "fun noticeCount(" not in nq:
    bad("没有 noticeCount()：诊断和救援都拿不到这个数")

cover = slice_between(nq, "fun noticeCoverHint(", "private fun noticeNodes(")
if "noticeNodes(root, profile)" not in cover:
    bad("noticeCoverHint 没用配置里的 notice —— 只能靠文案猜，爱聊这两句都不含推销词")
else:
    # 顺序也要对：确定的 id 必须**先判**，否则启发式先返回一个别的卡，等于没用。
    i_exact = cover.find("noticeNodes(root, profile)")
    i_heur = cover.find("looksLikeSystemNotice")
    if i_heur > 0 and i_exact > i_heur:
        bad("noticeNodes 判在启发式之后 —— 先命中别的卡就直接 return 了")
    else:
        ok("先按登记的 id 判，再退回文案启发式")

diag = slice_between(nq, "fun emptyDiagnosis(", "fun loadingHint(")
if "noticeCount(root, profile)" not in diag:
    bad("读空诊断没带灰框条数：用户看到「全被当系统提示排掉了」却不知道有几条灰框挤着")
else:
    ok("读空诊断会说出灰框条数")

print("== 4. 自动回复这条路也要救（不能只给「点生成」救） ==")
rr = read(os.path.join(J, "platform", "ReplyRunner.kt"))
rescue = slice_between(rr, "val onlyAssistantGreeting = messages.isNotEmpty()",
                       "// 上下文来源计数")
if not rescue:
    bad("找不到上滑救援那段")
else:
    # 不能拿"第一个 { 之前"当条件头：`messages.all { it.fromAssistant }` 本身就有大括号，
    # 切割会停在它前面，`&& manual` 正好被切掉 —— 判据就永远是绿的（踩过）。
    # 也不能用固定字符数（`rescue[:400]`）：注释一变，条件就被推出窗口，
    # 2026-12-12 就这么让「救援挂回 manual」重新变绿过一次。直接查整块。
    head = rescue
    if "&& manual" in head or "&&manual" in head:
        bad("救援还挂在 manual 上：自动回复读空就直接报「没读到消息」，"
            "而灰框恰恰是在收到通知那一刻插进来的")
    if "NodeQuery.searchPeerWord(" not in rescue:
        bad("救援没走 NodeQuery.searchPeerWord —— 自己再写一份循环的话，"
            "演示主循环那边页数/判据会和这里不一致")
    if "val covered = !hasPeerWord" not in rescue:
        bad("救援触发条件只有「读空/全招呼」—— 读到消息、却没有对方的话"
            "（灰框最典型的形态）一次都不会翻")
    if "again.any { !it.fromAssistant }" in rescue:
        bad("救回来的判据退化成「不是代发招呼」—— 它对**我方气泡**也成立，"
            "一页旧的我方消息就能让它收工，接着照样「没有对方的话」")
    if "again.count { it.fromOther && !it.fromAssistant }" not in nq:
        bad("翻页找人的实现里没有「有真人说的话」（fromOther && !fromAssistant）")
    if "noticeCount(root, profile)" not in rescue:
        bad("救援日志没带灰框条数：出问题时看不出是哪种卡顶的")
    if all(x in rescue for x in ("searchPeerWord", "covered", "noticeCount(root, profile)")):
        ok("自动/手动都救 · 走同一份翻页实现 · 只认真人说的话 · 日志说清几条灰框")
print()
if fail:
    print("爱聊灰框判据未通过 %d 项" % fail)
    raise SystemExit(1)
print("爱聊灰框判据通过")
