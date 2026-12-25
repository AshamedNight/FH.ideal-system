#!/usr/bin/env python3
"""平台配置自检：profiles.json 里登记的每个平台，够不够"托管"。

接新平台最容易自我欺骗的地方不是写错选择器（那个跑一次 verify_dump_profile 就露馅），
而是**少写了一组**：读消息的配了、发送落点的没配、箭头入口没配。
编译通过、运行不崩、界面上也看不出来 —— 一直到真机上演示跑起来，才发现
"没有下一个未读就不知道往哪走"或者"明明有 28 条未读却说没有"。

这个脚本只查**结构完整性**，不查选择器对不对（那要 dump，见 verify_dump_profile.py）：
  1. message / input 必须都有 —— 少了任何一个，这个平台连"读+填"都做不到。
     例外是**搜索专用平台**（见 SEARCH_ONLY_PKGS）：它不进会话页，演示里走
     「搜索 → 点开岗位 → 申请职位」主循环，本来就不该有 message/input。
     但放行必须两头夹：配置里搜索链路字段要齐、代码里要有对应的 Step 接线，
     光把包名写进名单不构成放行（否则就是给任何缺配置的平台开后门）；
  2. `sendEdgeTap` 的平台必须同时配 `nextUnread` 和 `unreadCount` —— 这类平台的发送键
     是画出来的、输入框不进树，`能不能发`和`还有没有未读`全靠这两个锚点说话；
  3. `FLAT_ROW_PKGS`（NodeQuery.kt 里那份集合）里的每个包都必须登记 —— 白名单里
     加了包名却没有对应配置，症状就是「文字读得到、纯表情全丢」，不报错；
  4. 基线样本（SAMPLES）必须能被 verify_dump_profile 判绿 —— 这条是回归：
     改了选择器要让**真机 dump** 重新过关，而不是只让配置"看起来还在"。

用法：python tools/verify_platform_profiles.py
退出码非 0 = 配置有缺项（或某份基线 dump 已经读不通了）。
"""

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILES = ROOT / "app/src/main/assets/profiles.json"
NODEQUERY = ROOT / "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt"

# 基线样本：改了选择器要重新过这几份真机 dump。
# 加新平台时**加一行 + 落一份 dump 到 dumps/**，不要只写配置。
#
# 每个平台都要**三份**：聊天页空框 / 聊天页有字 / 会话列表。
# 少了列表页那份，"行容器 id 写错"根本不会被发现 —— 聊天页那份照样绿。
# 2026-12-08 欢友就是这样：聊天页选择器整份沿用同城全对，列表页的行容器
# 却叫 `#cl_content` 而不是 `#ll_root_view`，照抄会一行都不命中。
SAMPLES = {
    "dumps/同城聊天页.txt": "com.huwei.fox",
    "dumps/同城聊天页-有字.txt": "com.huwei.fox",
    "dumps/同城消息列表.txt": "com.huwei.fox",
    "dumps/欢友聊天页.txt": "com.pangdaishu.huanyou",
    "dumps/欢友聊天页-有字.txt": "com.pangdaishu.huanyou",
    "dumps/欢友消息列表.txt": "com.pangdaishu.huanyou",
    # Soul 只放聊天页：消息列表页的行对无障碍不可见（没有 listItem 可配），
    # verify_dump_profile 在列表页上判不了「能托管」，不进 SAMPLES。
    "dumps/soul聊天页-有消息.txt": "cn.soulapp.android",
    # 普通真人聊天页（2026-12-19）：消息正文 id 是 #content_text 而非 #tv_content。
    "dumps/soul聊天页-普通聊天.txt": "cn.soulapp.android",
}

# 列表页 / 聊天页配对：用来反证 `listItem` 只在列表页命中。
LIST_CHAT = [
    ("com.huwei.fox", "dumps/同城消息列表.txt",
     ["dumps/同城聊天页.txt", "dumps/同城聊天页-有字.txt"]),
    ("com.pangdaishu.huanyou", "dumps/欢友消息列表.txt",
     ["dumps/欢友聊天页.txt", "dumps/欢友聊天页-有字.txt"]),
    # BOSS 的列表行容器**没有 id**（裸 ViewGroup），`listItem` 只能登记行里的
    # `#tv_name` —— 所以它进 LIST_CHAT（两头夹）但**不进 SAMPLES**：
    # SAMPLES 要求 verify_dump_profile 判绿，而 BOSS 的「未读行」那一项判不出来
    # （`#badge_view` 恒在且是空的，红点是画上去的）。这是平台能力缺失，不是配置错。
    ("com.hpbr.bosszhipin", "dumps/boss消息列表.txt",
     ["dumps/boss聊天页.txt", "dumps/boss聊天页-有字.txt"]),
]

CAPTURE = ROOT / "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"
FEATURES = ROOT / "app/src/main/java/com/autoreply/app/core/Features.kt"
SELECTOR = ROOT / "app/src/main/java/com/autoreply/app/platform/Selector.kt"

# 搜索专用平台：不进聊天页、不读消息、不填输入框，演示里走的是
# 「搜索关键词 → 点开结果 → 点申请/沟通按钮 → 认成功页」这条主循环。
# 58 同城（`com.wuba`）就是这类：点「申请职位」只弹「投递成功」，没有对话框。
#
# 每个条目 = (包名 → (配置必填字段, 代码里的 Step 函数名, 开关名, 作用域包名))。
# **只写进这张表不构成放行**：下面 [1] 会逐项验配置字段 + 代码接线，
# 少一半照样红。少这道两头夹，任何人往表里丢一个包名就能让缺配置的平台蒙混过关。
SEARCH_ONLY = {
    "com.wuba": (
        ("searchEntry", "searchInput", "jobList", "jobResults", "jobTabBar", "jobTab",
         "jobCard", "jobTitle", "jobChatButton", "jobDetail", "applySuccess", "applySuccessClose"),
        "wubaSearchStep", "WUBA_SEARCH", "WUBA_PKGS",
    ),
}

fails = []


def check(ok, msg):
    print(("  ok   " if ok else "  FAIL ") + msg)
    if not ok:
        fails.append(msg)


def _strip_kotlin(text):
    """剥掉 Kotlin 的行注释/块注释与字符串内容，只留代码骨架用来判分支/顺序。

    判据必须查**代码**而不是注释：这一项目里注释写得比代码长，不剥的话
    「注释里提过这个词」会让一条本来该红的判据变绿。
    """
    out = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            i = text.find("\n", i)
            if i < 0:
                break
            continue
        if c == "/" and nxt == "*":
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if c == '"':
            if text[i:i + 3] == '"""':
                j = text.find('"""', i + 3)
                i = n if j < 0 else j + 3
            else:
                i += 1
                while i < n and text[i] != '"':
                    i += 2 if text[i] == "\\" else 1
                i += 1
            out.append('""')
            continue
        if c == "'":
            i += 1
            while i < n and text[i] != "'":
                i += 2 if text[i] == "\\" else 1
            i += 1
            out.append("''")
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _kt_fun_body(code, name):
    """取 Kotlin 函数 `fun <name>(...) { ... }` 的花括号内代码（配对大括号）。

    code 需先经 [_strip_kotlin] 处理。找不到返回空串。
    """
    m = re.search(r"fun\s+" + re.escape(name) + r"\s*\(", code)
    if not m:
        return ""
    i = code.find("{", m.end())
    if i < 0:
        return ""
    depth, j = 0, i
    while j < len(code):
        if code[j] == "{":
            depth += 1
        elif code[j] == "}":
            depth -= 1
            if depth == 0:
                return code[i + 1:j]
        j += 1
    return ""


# `search_only_gaps` 的字段解析检查也要覆盖 jobResults（2026-12-16 加）。


data = json.loads(PROFILES.read_text(encoding="utf-8"))
plats = {k: v for k, v in data.items() if not k.startswith("_")}
cap_src = CAPTURE.read_text(encoding="utf-8")
feat_src = FEATURES.read_text(encoding="utf-8")
sel_src = SELECTOR.read_text(encoding="utf-8")


def search_only_gaps(pkg, p):
    """搜索专用平台的缺口清单，空 = 放行。配置字段 + 代码接线两头夹。"""
    spec = SEARCH_ONLY.get(pkg)
    if spec is None:
        return None  # 不是搜索专用平台，走常规判据
    fields, step, feature, pkgs_const = spec
    gaps = [f"缺配置字段 {k}" for k in fields if not p.get(k)]
    # 代码侧：Step 必须真存在、真接进 batchStep、真有 demoActive 闸（替你出手要有闸）
    if f"private fun {step}(" not in cap_src:
        gaps.append(f"CaptureService 没有 {step}()")
    if f"{step}(root, profile, cfg)" not in cap_src:
        gaps.append(f"{step} 没接进 batchStep")
    if "if (!demoActive) return" not in cap_src:
        gaps.append("搜索主循环缺 demoActive 闸")
    if f"Feature.{feature}" not in cap_src:
        gaps.append(f"没查 Feature.{feature} 开关")
    if f"val {pkgs_const}" not in feat_src or f'"{pkg}"' not in feat_src:
        gaps.append(f"Features.{pkgs_const} 没登记 {pkg}")
    # 新字段必须真的被解析（写了字段不解析 = 摆设，listItem 就是这么栽的）
    for k in ("applySuccess", "applySuccessClose", "jobResults", "jobTabBar", "jobTab"):
        if f'{k} = o.selectors("{k}")' not in sel_src:
            gaps.append(f"Selector 没解析 {k}")
    return gaps


# ---------------------------------------------------------------------------
print("[1] 每个平台都得能读消息、能填输入框（搜索专用平台除外）")
# ---------------------------------------------------------------------------
for pkg, p in plats.items():
    gaps = search_only_gaps(pkg, p)
    if gaps is not None:
        check(not gaps,
              f"{pkg}（{p.get('label') or '无 label'}）搜索专用：配置+接线齐全"
              if not gaps else f"{pkg} 想走搜索专用放行，但 {'; '.join(gaps)}")
        continue
    # 读降级平台（他趣 / 觅友）：树里读不到消息，靠通知和用户粘贴补上下文，
    # 配置里本来就不该有 message —— 只要求"能写"。
    need = ("input",) if p.get("readFallback") else ("message", "input")
    miss = [k for k in need if not p.get(k)]
    if miss:
        check(False, f"{pkg}: 缺 {'/'.join(miss)} —— 这个平台连读+填都做不到")
    else:
        tag = "读降级" if p.get("readFallback") else "message/input"
        check(True, f"{pkg}（{p.get('label') or '无 label'}）{tag} 都在")

# ---------------------------------------------------------------------------
print("[2] sendEdgeTap 的平台必须有「箭头入口」和「总未读」")
# ---------------------------------------------------------------------------
# 为什么专挑这一档：这类平台的发送键是**画出来的**（不在无障碍树里），输入框也不进树。
# 于是两个最基本的问题在界面上没有任何直接证据：
#   · 「还有没有别的未读」→ 只能看那颗箭头（nextUnread）；
#   · 「我们到底有没有未读」→ 只能看顶栏那个数字（unreadCount）。
# 少了任一个，演示要么走不动，要么把"我没找到入口"说成"平台没有未读"。
edge_plats = [pkg for pkg, p in plats.items()
              if p.get("sendEdgeTap") and not pkg.startswith("com.mock.")]
if not edge_plats:
    check(False, "没有任何真平台开 sendEdgeTap —— 字段是不是被改掉了？")
# 假平台不算：它是拿来验落点坐标的沙盒，没有顶栏总未读那一格。
for pkg in edge_plats:
    p = plats[pkg]
    miss = [k for k in ("nextUnread", "unreadCount") if not p.get(k)]
    if miss:
        check(False, f"{pkg}: sendEdgeTap 开着，却没有 {'/'.join(miss)}")
    else:
        check(True, f"{pkg}: 箭头入口 + 总未读都配了")

# ---------------------------------------------------------------------------
print("[3] NodeQuery 的行扫描白名单里的包，必须都登记过")
# ---------------------------------------------------------------------------
try:
    src = NODEQUERY.read_text(encoding="utf-8")
    m = re.search(r"val FLAT_ROW_PKGS\s*=\s*setOf\(([^)]*)\)", src)
    if not m:
        check(False, "NodeQuery.kt 里找不到 FLAT_ROW_PKGS —— 字段改名了？判据要跟着改")
        flat = set()
    else:
        flat = set(re.findall(r'"([^"]+)"', m.group(1)))
        check(bool(flat), f"FLAT_ROW_PKGS 解析到 {len(flat)} 个包")
except FileNotFoundError:
    check(False, "找不到 NodeQuery.kt")
    flat = set()

for pkg in sorted(flat):
    check(pkg in plats, f"{pkg} 在 FLAT_ROW_PKGS 里，profiles.json "
                        + ("有登记" if pkg in plats else "**没登记** —— 纯表情消息会被静默丢掉"))

# ---------------------------------------------------------------------------
print("[4] 基线 dump 仍能被配置读通")
# ---------------------------------------------------------------------------
# 注意：`/dumps/` 在 .gitignore 里（真机 dump 含真实聊天内容，绝不入库）。
# 所以这一段是**本机加强**，不是 CI 门禁：clone 下来没有样本 → 跳过并说清楚，
# 不要报红。样本在、却读不通 → 这才是回归，必须红。
for rel, pkg in SAMPLES.items():
    f = ROOT / rel
    if not f.exists():
        print(f"  skip {rel} 不在本机（dump 不入库，CI 上属正常）")
        continue
    if pkg not in plats:
        check(False, f"{rel} 对应的 {pkg} 没登记")
        continue
    r = subprocess.run([sys.executable, str(ROOT / "tools/verify_dump_profile.py"), str(f)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    tail = [ln.strip() for ln in (r.stdout or "").splitlines()
            if ln.strip().startswith(("结论", "[对方]", "[我]"))]
    check(r.returncode == 0, f"{Path(rel).name}："
                             + ("读得通" if r.returncode == 0 else "读不通 → " + " / ".join(tail[:2])))

# ---------------------------------------------------------------------------
print("[5] listItem 只在列表页命中，聊天页一行都不许命中")
# ---------------------------------------------------------------------------
# 为什么单独查这一条：`listItem` 是 `looksLikeConversationList` 的唯一依据，
# 而它一旦在聊天页也命中，后果是**演示每轮都在原地打转**（把聊天页判成列表页
# → 去"点开一个未读会话" → 点的还是当前这个会话）。反过来，命中 0 行的后果
# 更安静：列表上 39 条未读，程序说"没有未读"。
#
# 两个方向都不报错、不崩、日志也不红，所以只能靠真机 dump 两头夹。
#
# **判据不能用 verify_dump_profile 的"页面类型"那一行**：它只有在
# 「命中行 且 没有输入框」时才走列表页分支，聊天页永远命中 input ——
# 拿它当判据，聊天页那半段是恒绿的（2026-12-08 自己踩过）。
# 这里按 Kotlin 的同一条规则自己数：行子树里不能有消息气泡。
sys.path.insert(0, str(ROOT / "tools"))
import verify_dump_profile as _vdp  # noqa: E402


def _list_rows(path, prof):
    _pkg, seq, _w, _o = _vdp.parse(str(path))
    bubble = _vdp.content_box_ids()
    out = []
    for n in seq:
        if not any(_vdp.matches(n, s) for s in prof.get("listItem", [])):
            continue
        inner = [m for m in seq if n["start"] <= m["pos"] <= n["end"]]
        if any((m.get("vid") or "") in bubble for m in inner):
            continue
        out.append(n)
    return out


for pkg, list_dump, chat_dumps in LIST_CHAT:
    lf = ROOT / list_dump
    if not lf.exists():
        print(f"  skip {list_dump} 不在本机（dump 不入库，CI 上属正常）")
        continue
    rows = _list_rows(lf, plats[pkg])
    if not rows:
        check(False, f"{Path(list_dump).name}：listItem 一行都没命中 —— "
                     f"照抄别的平台的行容器 id 就是这个症状（列表 39 条，程序说没未读）")
    else:
        check(True, f"{Path(list_dump).name}：命中 {len(rows)} 行")
    for cd in chat_dumps:
        cf = ROOT / cd
        if not cf.exists():
            print(f"  skip {cd} 不在本机")
            continue
        n2 = len(_list_rows(cf, plats[pkg]))
        if n2:
            check(False, f"{Path(cd).name}：聊天页也命中了 {n2} 个 listItem —— "
                         f"{pkg} 的演示会在原地打转（把聊天页当成会话列表）")
        else:
            check(True, f"{Path(cd).name}：聊天页 0 命中")

# ---------------------------------------------------------------------------
print("[6] BOSS 直聘：发送键两态同形、空框读到的是占位文案（2026-12-10 三份 dump）")
# ---------------------------------------------------------------------------
# 这四条全部是从 dump 里量出来的，而且**每一条都和同城/欢友相反**：
#   · 空框的右端是「加号」（#mMoreIcon），框里一有字变成「小飞机」——
#     **同一个矩形** [948,2109,1032,2193]、右距都是 48px。同城那套
#     「贴不贴屏幕右缘就是有没有字」在这里恒成立，判不出任何东西；
#   · 输入框空着时 text 读到的是「和Ta聊一聊~」，而 hintText 是空的 ——
#     `hintText` 那道挡不住，必须靠 inputPlaceholder；
#   · 输入框宽度两态不变（147~825），表情键也不消失不挪位；
#   · 列表页顶部有个真的 EditText 搜索框（#et_input），所以
#     「树里有可编辑节点 = 聊天页」在 BOSS 上会失效。
sys.path.insert(0, str(ROOT / "tools"))
import verify_send_anchor as V6  # noqa: E402

BOSS = "com.hpbr.bosszhipin"
boss_prof = plats.get(BOSS)
_pairs = [("dumps/boss聊天页.txt", "空框"), ("dumps/boss聊天页-有字.txt", "有字")]

if boss_prof is None:
    check(False, f"profiles.json 里没有 {BOSS}")
else:
    shapes = {}
    missing = 0
    for path, tag in _pairs:
        f = ROOT / path
        if not f.exists():
            print(f"  skip {path} 不在本机（dump 不入库，CI 上属正常）")
            missing += 1
            continue
        ns = V6.parse_dump(str(f))
        root = ns[0]
        box = V6.input_box(ns, root, boss_prof)
        anchor = V6.send_anchor(ns, root, boss_prof)
        shapes[tag] = (box.box if box else None, anchor.box if anchor else None)
    if missing == len(_pairs):
        print("  skip 两份聊天页 dump 都不在本机，[6] 只剩接线判据")
    elif len(shapes) == 2:
        b1, b2 = shapes["空框"], shapes["有字"]
        check(b1[0] is not None and b1[0] == b2[0],
              f"两态的输入框是同一个矩形 {b1[0]}：BOSS 有字也不变窄，"
              f"所以「宽度变了就是有字」这类判据在这里不成立")
        check(b1[1] is not None and b1[1] == b2[1],
              f"两态的发送锚点是同一个矩形 {b1[1]}：空框那格是加号、有字是小飞机，"
              f"**形状完全一样** —— inputRowTail 在这里会一直回 SEND，"
              f"判「有没有字」只能读输入框内容")
    else:
        check(False, "只找到一份聊天页 dump：两态同形这件事无法反证")

    # 占位文案：空框那份 dump 的 EditText 文案必须**正好**是 inputPlaceholder 里的一条。
    # 不查这一句的后果是连锁的：inputText 返回「和Ta聊一聊~」→ 上层以为已有草稿 →
    # 不再填入，还去点发送（框里一个字都没有）。
    holders = boss_prof.get("inputPlaceholder") or []
    check(bool(holders), f"{BOSS} 必须登记 inputPlaceholder —— 空框时 text 读到的是占位文案，"
                         f"而 hintText 是空的，原来那道挡不住")
    f0 = ROOT / _pairs[0][0]
    if f0.exists() and holders:
        ns = V6.parse_dump(str(f0))
        box = V6.input_box(ns, ns[0], boss_prof)
        raw = (box.text or "").strip() if box else ""
        check(raw in holders,
              f"空框那一份的输入框文案「{raw}」必须与 inputPlaceholder 里的一条逐字相等"
              f"（登记的是 {holders}）—— 不等的话占位会漏成一版草稿")

    # 列表页必须定位不到输入框：BOSS 的搜索框也是 EditText，但 id 不一样。
    # 这一条保证 hasComposer 在两页之间判得对（列表页 false / 聊天页 true）。
    fl = ROOT / "dumps/boss消息列表.txt"
    if fl.exists():
        ns = V6.parse_dump(str(fl))
        check(V6.input_box(ns, ns[0], boss_prof) is None,
              "列表页定位不到输入框（搜索框 #et_input 不算）—— 靠这条 hasComposer 才分得清两页")
    else:
        print("  skip dumps/boss消息列表.txt 不在本机")

    # 不许开 sendEdgeTap：它是给「发送键画着、不在树里」的平台准备的兜底。
    # BOSS 的发送键**在树里**（裸 ImageView / #mMoreIcon），开这个反而把
    # inputRowTail 从 UNKNOWN 变成恒 SEND（两态同形），于是心跳每 8 秒空转一圈。
    check(not boss_prof.get("sendEdgeTap"),
          f"{BOSS} 不许开 sendEdgeTap：发送键在树里现读就拿得到（sendAnchor），"
          f"开了之后 inputRowTail 会恒回 SEND")

    # listUnread 必须留空：`#badge_view` 每一行**恒在**（里面是个空 TextView），
    # 红点数画在 canvas 上。配上它 = 8 行全被当成未读 → 演示挨个点进去，
    # 连「XX 发布了新职位」那条广告行也点。宁可"不自己切会话"，也不能乱点。
    check(not (boss_prof.get("listUnread") or []),
          f"{BOSS} 的 listUnread 必须留空：#badge_view 每行恒在且是空的，"
          f"配上它会把整页当未读挨个点（含广告行）")

    # 按配置到底读得到几条消息 —— message / messageList 写错的话这是唯一会红的地方
    # （SAMPLES 里没有 BOSS，见 LIST_CHAT 那段注释）。
    for path, tag in _pairs:
        f = ROOT / path
        if not f.exists():
            continue
        out = subprocess.run(
            [sys.executable, str(ROOT / "tools/verify_dump_profile.py"), str(f)],
            capture_output=True, text=True, encoding="utf-8", errors="replace").stdout or ""
        m = re.search(r"按配置读到的消息 (\d+) 条", out)
        n = int(m.group(1)) if m else -1
        check(n >= 1, f"{Path(path).name}：按配置读到 {n} 条消息（{tag}）—— 0 条说明 "
                      f"message/messageList 对不上这一页，程序会一直以为「对方没说话」")

    # 「读到 ≥1 条」还不够：换成 `className=TextView` 也能读到一条（读的是顶栏昵称或
    # JD 摘要），条数判据照样绿 —— 这就是典型的假绿。所以再钉一层：`message`
    # 命中的节点 id **必须全部落在真实消息节点上**。
    for path, tag in _pairs:
        f = ROOT / path
        if not f.exists():
            continue
        ns = V6.parse_dump(str(f))
        ids = {n.vid for n in V6.all_nodes(ns[0])
               if any(V6.sel_matches(s, n) for s in (boss_prof.get("message") or []))}
        check(ids <= {"tv_content_text"},
              f"{Path(path).name}：message 命中的节点是 {sorted(ids)} —— 只许是 "
              f"tv_content_text（消息区里还混着系统提示 #tv_text、时间分隔、职位卡片 "
              f"#tv_detail，命中它们等于把 JD 摘要当成对方说的话）")
    no_msg_hits = [p for p, _ in _pairs if (ROOT / p).exists()
                   and not any(n.vid == "tv_content_text" for n in V6.all_nodes(V6.parse_dump(str(ROOT / p))[0]))]
    check(not no_msg_hits, f"聊天页 dump 里一条 #tv_content_text 都没有：{no_msg_hits}")

    # ---- 双向会话：方向判定在 BOSS 上到底成不成立（2026-12-14 实测） ----
    # 之前三份 dump 全是「HR 先开口」，没有一份是我方已经回过话的会话，
    # 于是「谁说的」这一环一直是**推算**。这份补上之后盯两件事：
    #   · 三条消息的左界必须 156 / 156 / 537（最后一条是我方，气泡右移）；
    #   · 「已读 / 送达」只挂在我方那两条里面，对方那条没有 —— 结构线索就是这个。
    fb = ROOT / "dumps/boss聊天页-双向.txt"
    if not fb.exists():
        print("  skip dumps/boss聊天页-双向.txt 不在本机（方向判据只在有 dump 时跑）")
    else:
        ns = V6.parse_dump(str(fb))
        root = ns[0]
        msgs = sorted([n for n in V6.all_nodes(root) if n.vid == "tv_content_text"],
                      key=lambda n: n.box[1])
        lefts = [n.box[0] for n in msgs]
        check(lefts == [156, 156, 537],
              f"双向会话三条消息左界 {lefts}：期望 [156, 156, 537] —— 我方那条右移 381px，"
              f"这就是「我方/对方」在这台上的可见差别")
        status = sorted([n for n in V6.all_nodes(root) if n.vid == "mMsgTvStatus"],
                        key=lambda n: n.box[1])
        stext = [n.text for n in status]
        check(stext == ["已读", "送达"],
              f"行内状态标记 {stext}：期望 ['已读', '送达'] —— 它们只出现在**我方**消息里，"
              f"对方那条没有。换成别的平台照抄这条会红")
        if len(msgs) == 3 and stext == ["已读", "送达"]:
            mine = [msgs[0], msgs[2]]
            check(all(any(m.box[1] <= s.box[1] <= m.box[3] + 60 for s in status) for m in mine),
                  "「已读/送达」必须落在我方那两条消息的纵向范围里（±60px）—— "
                  "挂到对方那条下面说明线索用反了，会把对方的话读成自己的")

# 接线判据：字段写在 JSON 里没用，得真的被解析、真的被 inputText 用到。
SEL_SRC = (ROOT / "app/src/main/java/com/autoreply/app/platform/Selector.kt").read_text(encoding="utf-8")
NQ_SRC = (ROOT / "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt").read_text(encoding="utf-8")
check('inputPlaceholder = o.strings("inputPlaceholder")' in SEL_SRC,
      "PlatformProfile 真的解析了 inputPlaceholder（写了字段不解析 = 摆设，listItem 就是这么栽的）")
check("profile.inputPlaceholder.any { it == t }" in NQ_SRC,
      "inputText 真的用了它（解析了不判 = 占位照样漏成一版草稿）")


# ---------------------------------------------------------------------------
print("[7] 交换微信：三个落点各有判据，且都来自真机 dump")
# ---------------------------------------------------------------------------
# 这三下是全项目**唯一会动到用户社交账户**的点击（其余最重的是"发一句话"）。
# 点错一下 = 把微信号交给不相干的人，而且平台侧**没有撤销入口**。
# 所以这一节不查"字段在不在"，查的是"每一道判据都真的能挡住误点"：
#   · 确认弹窗必须先对得上标题（「确认」这两个字在 BOSS 里到处都有）；
#   · 同意按钮只按 id 找，且必须落在对方那张卡片里（卡片里还有「拒绝」）；
#   · 代码里**一次都不许出现「拒绝」** —— 替人拒绝比替人同意伤人得多。
BOSS_PKG = "com.hpbr.bosszhipin"
boss = plats.get(BOSS_PKG) or {}
EX_FIELDS = ("exchangeAsk", "exchangeConfirm", "exchangeConfirmHint",
             "exchangeAccept", "exchangeAcceptHint")
missing = [k for k in EX_FIELDS if not boss.get(k)]
check(not missing,
      "BOSS 登记了交换微信的五个字段" if not missing
      else f"BOSS 缺交换微信字段：{missing} —— 缺任何一个，演示里这两下都不该动")


def raw_lines(rel):
    f = ROOT / rel
    return f.read_text(encoding="utf-8", errors="replace").splitlines() if f.exists() else []


def indent_of(line):
    return len(line) - len(line.lstrip(" "))


def clickable_ancestor(rel, needle):
    """在 dump 里找含 needle 的那一行，往上找到第一个缩进更浅、带 click 的行。"""
    lines = raw_lines(rel)
    idx = [i for i, l in enumerate(lines) if needle in l]
    if not idx:
        return None
    i = idx[0]
    depth = indent_of(lines[i])
    for j in range(i - 1, -1, -1):
        if indent_of(lines[j]) < depth:
            if "click" in lines[j]:
                return lines[j].strip()
            depth = indent_of(lines[j])
    return None


# ---- 落点 1：顶部「换微信」（自己不可点，父容器才是 click 节点）----
# 注意：`/dumps/` 在 .gitignore 里（真机 dump 含真实聊天内容，绝不入库）。
# 所以这一整段是**本机加强**，不是 CI 门禁：clone 下来没有样本 → 跳过并说清楚，
# 不要报红。样本在、却对不上 → 这才是回归，必须红。
EX_DUMPS = ("dumps/boss交换微信-对方请求卡片.txt", "dumps/boss交换微信-确认弹窗.txt")
_ex_missing = [rel for rel in EX_DUMPS if not (ROOT / rel).exists()]
ask_sel = boss.get("exchangeAsk") or []
check(any(sel.get("by") == "text" and sel.get("value") == "换微信" for sel in ask_sel),
      "exchangeAsk 按文案「换微信」找（这四个入口没有 id，只有 #mTextView）")

# ---- 落点 2：弹窗「确认」----
acc_sel = boss.get("exchangeAccept") or []
check(bool(acc_sel) and all(sel.get("by") == "viewId" for sel in acc_sel),
      "exchangeAccept 只用 viewId（用 text=同意 会命中别处，用 text 碰运气还会点到拒绝）")
check(all(sel.get("value") != "tv_dialog_btn_left" for sel in acc_sel),
      "exchangeAccept 没有指向「拒绝」那个 id")

if _ex_missing:
    print(f"  skip 交换微信 dump 不在本机（{len(_ex_missing)}/{len(EX_DUMPS)} 份缺失，dump 不入库，CI 上属正常）")
else:
    parent = clickable_ancestor("dumps/boss交换微信-对方请求卡片.txt", '"换微信"')
    check(parent is not None,
          f"「换微信」的父容器才是 click 节点（dump 里往上找到：{parent}）"
          if parent else "「换微信」往上找不到带 click 的祖先 —— 直接点文案节点什么都不会发生")

    lines = raw_lines("dumps/boss交换微信-确认弹窗.txt")
    confirm_lines = [l.strip() for l in lines if '"确认"' in l]
    check(len(confirm_lines) == 1 and "click" in confirm_lines[0],
          f"弹窗里「确认」是一个可点裸 TextView：{confirm_lines}"
          if confirm_lines else "确认弹窗 dump 里找不到「确认」按钮")
    check(all("#" not in l.split(' [')[0] for l in confirm_lines),
          "「确认」没有 viewId —— 所以只能按文案找，必须靠标题兜住（exchangeConfirmHint）")
    check(any("确定与对方交换微信吗" in l for l in lines),
          "确认弹窗的标题「确定与对方交换微信吗」就在 dump 里 —— 这就是 exchangeConfirmHint 的依据")
    check(any("取消" in l for l in lines),
          "弹窗里同时有「取消」—— 代码里靠它确认「这是个要不要做的确认框」")
    # 我们自己的选择器在这一页上只能命中一个「确认」：多命中一个就可能按到别的确认框
    hits_confirm = [l for l in lines
                    if any(sel.get("by") == "text" and '"%s"' % sel.get("value") in l
                           for sel in (boss.get("exchangeConfirm") or []))]
    check(len(hits_confirm) == 1,
          f"按 exchangeConfirm 在弹窗页上只命中 1 个（实际 {len(hits_confirm)} 个）")

    # ---- 落点 3：对方请求卡片上的「同意」----
    card_rel = "dumps/boss交换微信-对方请求卡片.txt"
    ns = V6.parse_dump(str(ROOT / card_rel))
    root = ns[0]
    nodes = V6.all_nodes(root)
    agree = [n for n in nodes if n.vid == "tv_dialog_btn_right"]
    refuse = [n for n in nodes if n.vid == "tv_dialog_btn_left"]
    check(len(agree) == 1 and agree[0].text == "同意",
          f"#tv_dialog_btn_right 在请求卡片页上唯一且文案是「同意」："
          f"{[(n.vid, n.text) for n in agree]}")
    check(len(refuse) == 1 and refuse[0].text == "拒绝",
          "同一张卡片里还有 #tv_dialog_btn_left「拒绝」—— 两个只差一个 id，"
          "所以 exchangeAccept **绝不能**用文案选择器")

    if agree:
        # 卡片文案必须在「同意」上方 6 层之内（dump 里是 #ll_card_view > #ll_content > #tv_text）
        box = agree[0].box
        hint = (boss.get("exchangeAcceptHint") or [""])[0]
        holders = [n for n in nodes if hint and hint in (n.text or "")]
        ok = any(h.box[1] <= box[1] and h.box[0] <= box[0] and h.box[2] >= box[2] for h in holders)
        check(bool(holders) and ok,
              f"「同意」上方有卡片文案「{hint}」—— 子树的绝对位置夹得住它，"
              f"这就是 ancestorContains 那道闸的 dump 依据")

# ---- 接线：字段被解析、NodeQuery 真的用了判断 ----
for key, fn in (("exchangeAsk", "exchangeAsk = o.selectors(\"exchangeAsk\")"),
                ("exchangeConfirm", "exchangeConfirm = o.selectors(\"exchangeConfirm\")"),
                ("exchangeConfirmHint", "exchangeConfirmHint = o.strings(\"exchangeConfirmHint\")"),
                ("exchangeAccept", "exchangeAccept = o.selectors(\"exchangeAccept\")"),
                ("exchangeAcceptHint", "exchangeAcceptHint = o.strings(\"exchangeAcceptHint\")")):
    check(fn in SEL_SRC, f"PlatformProfile 解析了 {key}（写了字段不解析 = 摆设）")


def func_body(name):
    i = NQ_SRC.find("fun " + name)
    if i < 0:
        return ""
    j = NQ_SRC.find("\n    }", i)
    return NQ_SRC[i:j if j > 0 else i + 2000]


ask_body = func_body("exchangeAskNode")
conf_body = func_body("exchangeConfirmNode")
acc_body = func_body("exchangeAcceptNode")
check(bool(ask_body) and "clickableAnchor" in ask_body,
      "exchangeAskNode 往上找可点祖先（BOSS 的 TextView 自己不收点击）")
check(bool(conf_body) and "exchangeConfirmHint" in conf_body,
      "exchangeConfirmNode 先核对弹窗标题 —— 少了它，「确认」可能按到投递/改简历的确认框")
check(bool(conf_body) and '"取消"' in conf_body or "取消" in conf_body,
      "exchangeConfirmNode 还要求同屏有「取消」（有取消才是要不要做的确认框）")
check(bool(acc_body) and "exchangeAcceptHint" in acc_body,
      "exchangeAcceptNode 要求卡片文案对得上 —— 少了它别处的「同意」也会被点")
check("uniqueMatch" in ask_body and "uniqueMatch" in acc_body,
      "两处都用 uniqueMatch：命中多个就返回 null（分不清是哪个时不点）")

# ---- 接线：演示里真的调了，而且有闸 ----
CS = (ROOT / "app/src/main/java/com/autoreply/app/capture/CaptureService.kt").read_text(encoding="utf-8")
i_step = CS.find("private fun demoExchangeStep")
i_confirm = CS.find("private fun demoExchangeConfirm")
step = CS[i_step:i_confirm] if i_step > 0 < i_confirm else ""
check(i_step > 0 and i_confirm > i_step, "CaptureService 里有 demoExchangeStep / demoExchangeConfirm")
check("if (!demoActive) return false" in step,
      "交换这一步只在演示里跑（它不是「填一句草稿」，是替你出手）")
check("Feature.EXCHANGE_ACCEPT" in step and "Feature.EXCHANGE_ASK" in step,
      "两项插件开关都在这一步里查了")
# 平台作用域（2026-12-14 晚）：这两项只对 BOSS 成立。用户的要求是
# "开了限制才可以用；不开、或者不在这个平台上，哪怕把 BOSS 的包名填进「目标应用」也不生效"。
# 所以两道都要在：**硬包名闸**（appliesTo）+ **开关按平台算**（featureOn）。
check("Feature.EXCHANGE_ASK.appliesTo(pkg)" in step,
      "这一步先按包名拦（appliesTo）—— 别的平台上有长得一样的「同意」（隐私弹窗、授权页），"
      "认错一次就是替人在别处点了同意")
check("featureOn(Feature.EXCHANGE_ACCEPT, pkg)" in step
      and "featureOn(Feature.EXCHANGE_ASK, pkg)" in step,
      "两个开关都按**当前平台**算（featureOn）—— 单参 feature() 等于任何平台都算开着")
# 「确认」是 1.2 秒后单独跑的一拍，中间用户可能切走了。作用域要再查一次 ——
# 前台换成别的应用时，那个「确认」弹窗不是我们点出来的，标题对不上就会走
# "把弹窗收掉"那条路，收拾别人的弹窗比不动它危险。
confirm = CS[i_confirm:i_confirm + 1500]
check("Feature.EXCHANGE_ASK.appliesTo(pkg)" in confirm,
      "「确认」那一拍再查一次包名作用域（1.2 秒内可能已经切到别的应用）")
check("exchangeDonePeer == peer" in step and "exchangeDonePeer = peer" in step,
      "同一个会话只动一次（按昵称记账）—— 点两下就是发两份交换申请，撤不回来")
check("exchangeRequestShown" in step,
      "对方已经发来请求时不再自己发起（重复申请会被平台拒，也算骚扰）")
call = CS.find("if (demoExchangeStep()) return")
i_confirm_sent = CS.find("private fun demoConfirmSent")
check(i_confirm_sent > 0 and call > i_confirm_sent,
      "demoExchangeStep 挂在「这条确认发出之后」那一拍上（排在别处就会在没发出去的会话上换微信）")

# **一次都不许出现「拒绝」**：替人拒绝比替人同意伤人得多，而且同样撤不回来。
cs_no_comment = re.sub(r"//[^\n]*|/\*.*?\*/", "", CS, flags=re.S)
check("拒绝" not in cs_no_comment,
      "CaptureService 里一次都没提「拒绝」（只会点同意/确认，绝不替人拒绝）")


# ---------------------------------------------------------------------------
print("[8] 58 同城「搜索并投递」：搜索专用平台的不变量（2026-12-16 五份 dump）")
# ---------------------------------------------------------------------------
# 58 和别的平台最不一样的一点：它**没有聊天页**——点「申请职位」只弹「投递成功」
# 提示页，不进对话框。所以：
#   · profiles 里不该有 message/input（有也读不到，照抄同城那套还会误点）；
#   · 但搜索链路字段一个都不能少，且必须真被解析、真接进主循环；
#   · 「投递成功」必须靠成功页确认（不是数条数、更不是点完就算），且要点 X 关掉。
wuba = plats.get("com.wuba") or {}
check(bool(wuba), "profiles.json 登记了 com.wuba（58同城）")
if wuba:
    check(not wuba.get("message") and not wuba.get("input"),
          "58 的 message/input 留空 —— 它不进对话框，照抄同城那套会话选择器会误点")
    check(not wuba.get("searchSubmit"),
          "58 的 searchSubmit 留空 —— 搜索页没有提交按钮，靠键盘搜索键；配了会去点不存在的按钮")
    check(not wuba.get("sendEdgeTap"),
          "58 不开 sendEdgeTap —— 它不是「发送键画着不在树里」那类平台")
    gaps = search_only_gaps("com.wuba", wuba)
    check(not gaps,
          "58 搜索链路：字段齐全 + 代码接线齐全" if not gaps
          else f"58 搜索链路有缺口：{'; '.join(gaps)}")
    # 投递成功页：靠 #tvRecommendTitle 或文案认；关掉靠 #ivClose。
    ok_sel = wuba.get("applySuccess") or []
    check(any(s.get("by") == "viewId" and s.get("value") == "tvRecommendTitle" for s in ok_sel)
          and any(s.get("by") == "text" and s.get("value") == "投递成功" for s in ok_sel),
          "applySuccess 同时登记 #tvRecommendTitle 和文案「投递成功」（id 或文案任一命中）")
    check(any(s.get("by") == "viewId" and s.get("value") == "ivClose" for s in (wuba.get("applySuccessClose") or [])),
          "applySuccessClose 认 #ivClose —— 投递成功后必须关掉弹页才能继续下一个岗位")

    # 返回键必须覆盖两个页面：投递成功页关掉 X 后可能回详情页（#ivBack），
    # 也可能直接回搜索结果页（#sys_actb_back_nav）。只配一个会在另一页报「找不到返回按钮」停演示。
    jb_vals = {s.get("value") for s in (wuba.get("jobBack") or []) if s.get("by") == "viewId"}
    check("ivBack" in jb_vals and "sys_actb_back_nav" in jb_vals,
          "jobBack 同时认详情页 #ivBack 和结果页 #sys_actb_back_nav —— "
          "投递成功关掉弹页后可能直接回结果页，只配 ivBack 会停演示")

    # ---- 结果页识别 + 「不点返回 / 不点搜索」（2026-12-16 真机 bug）----
    # 症状：结果页刚提交还在加载（只剩顶栏、整屏空白）时 #recycler_list 不在树里，
    # 而顶栏关键词框 #sys_sach_search_hint 是 EditText → 被当成搜索输入页反复点搜索提交，
    # 页面永远停在加载中；从首页进入的流程最后则撞「找不到返回按钮」停演示。
    # 判据钉住四件事：配置有结果页标记、NodeQuery 有 jobResultsPage 且通用搜索框排掉
    # searchHint、wubaSearchStep 把结果页判在详情页/输入页之前、结果页分支绝不点返回/重搜。
    jr_vals = {s.get("value") for s in (wuba.get("jobResults") or []) if s.get("by") == "viewId"}
    check({"sys_actb_back_nav", "sys_actb_search_bar", "recycler_list"} <= jr_vals,
          "jobResults 登记了结果页标记（布局 A）#sys_actb_back_nav / #sys_actb_search_bar / #recycler_list")
    # 2026-12-16 15:33 重抓的搜索结果页（布局 B，从首页搜索入口进来走这套）：
    # 顶栏 #top_search_layout > #back_btn + TextView #search_text「法务」、#tab_layout、
    # #complex_search_refresh_all > RecyclerView #recycleView，卡片仍是 #clTopLayout > #tv_title。
    # 这页没有布局 A 的任何一个 id —— 不补就会把结果页当成「其它页面/详情页」。
    check({"top_search_layout", "search_text", "complex_search_refresh_all", "recycleView"} <= jr_vals,
          "jobResults 登记了布局 B 结果页标记 #top_search_layout / #search_text / "
          "#complex_search_refresh_all / #recycleView")
    jl_vals = {s.get("value") for s in (wuba.get("jobList") or []) if s.get("by") == "viewId"}
    check({"recycleView", "recycler_list"} <= jl_vals,
          "jobList 同时认布局 B #recycleView 和布局 A #recycler_list —— 只认一个时另一套布局读不到卡片")
    sh_vals = {s.get("value") for s in (wuba.get("searchHint") or []) if s.get("by") == "viewId"}
    check("search_text" in sh_vals and "sys_sach_search_hint" in sh_vals,
          "searchHint 同时认布局 B 当前关键词 #search_text 和布局 A #sys_sach_search_hint")
    se_vals = {s.get("value") for s in (wuba.get("searchEntry") or []) if s.get("by") == "viewId"}
    check("search_text" in se_vals,
          "searchEntry 登记全部页顶部关键词 #search_text（可点重进输入页；换词重搜时要有入口）")

    # ---- 两个标签页：全部（默认落地）→ 点「找工作」标签切到职位结果页（2026-12-16 用户确认）----
    # 上一版 #215 跑通的是「找工作」页；搜索后默认显示的「全部」页不能投递，必须切 tab。
    # 两套页面标记都要保留：全部页要被认出来才有机会切 tab，找工作页才是实际投递的页。
    jtbar_vals = {s.get("value") for s in (wuba.get("jobTabBar") or []) if s.get("by") == "viewId"}
    check("tab_layout" in jtbar_vals,
          "jobTabBar 登记全部页标签栏 #tab_layout —— 只在标签栏里找「找工作」，别处同文案不算 tab")
    jt_sel = wuba.get("jobTab") or []
    check(any(s.get("by") == "text" and s.get("value") == "找工作" for s in jt_sel),
          "jobTab 登记文案「找工作」（#tab_layout 里 #tv_tab_title 的文本；#15:33 dump 确认）")
    check("jobTab" in sel_src and "jobTabBar" in sel_src
          and 'jobTabBar = o.selectors("jobTabBar")' in sel_src
          and 'jobTab = o.selectors("jobTab")' in sel_src,
          "Selector 解析 jobTabBar / jobTab")
    # 新版结果页卡片上有 #tv_job_name（和详情页同名）—— jobDetail 若含它，
    # jobDetailPage 会在结果页为 true → wubaSearchOnDetailWait 等 4 拍 → 找不到返回按钮停演示。
    jd_vals = {s.get("value") for s in (wuba.get("jobDetail") or []) if s.get("by") == "viewId"}
    check("tv_desc" in jd_vals and "tv_job_name" not in jd_vals,
          "jobDetail 只认详情页正文 #tv_desc，不含 #tv_job_name（布局 B 结果页卡片上也有它）")
    check("back_btn" not in jb_vals,
          "jobBack 不含布局 B 结果页的 #back_btn —— 结果页上绝不点返回（用户明确要求）")
    check(not any(s.get("value") in ("ll_search_container", "iv_back", "tv_search")
                  for s in (wuba.get("jobResults") or [])),
          "jobResults 不含首页/详情页的节点（ll_search_container / iv_back / tv_search）—— "
          "认错会把首页当结果页")

    nq_nc = _strip_kotlin(NQ_SRC)
    jrp_body = _kt_fun_body(nq_nc, "jobResultsPage")
    check("profile.jobResults" in jrp_body and "isVisibleToUser" in jrp_body,
          "NodeQuery.jobResultsPage 真的按 profile.jobResults 的可见标记判结果页")
    si_body = _kt_fun_body(nq_nc, "searchInputNode")
    check("profile.searchHint.any" in si_body,
          "searchInputNode 的通用兜底排掉 searchHint 节点 —— 结果页顶栏关键词框不能再被当成搜索输入框")

    cs_nc = _strip_kotlin(CS)
    step_body = _kt_fun_body(cs_nc, "wubaSearchStep")
    i_res = step_body.find("NodeQuery.jobResultsPage(root, profile)")
    i_det = step_body.find("NodeQuery.jobChatButton(root, profile)")
    i_detp = step_body.find("NodeQuery.jobDetailPage(root, profile)")
    i_inp = step_body.find("NodeQuery.searchInputNode(root, profile)")
    i_ent = step_body.find("NodeQuery.searchEntryNode(root, profile)")
    check(0 < i_res < i_det and 0 < i_res < i_detp and 0 < i_res < i_inp and 0 < i_res < i_ent,
          "wubaSearchStep 先认结果页（jobResultsPage），排在详情页/详情等待/搜索输入页/搜索入口之前")
    res_branch = step_body[i_res:i_det] if 0 < i_res < i_det else ""
    check("wubaSearchOnResults(" in res_branch and "return" in res_branch,
          "结果页分支直接走 wubaSearchOnResults 并 return（不会再落到详情/输入分支）")

    res_body = _kt_fun_body(cs_nc, "wubaSearchOnResults")
    i_acc = res_body.find("val accept =")
    acc_expr = res_body[i_acc:res_body.find("\n", i_acc)] if i_acc >= 0 else ""
    check(i_acc >= 0 and "hintMatches" in acc_expr and "shownNorm.isEmpty()" in acc_expr
          and "justSubmitted" in acc_expr,
          "wubaSearchOnResults：关键词读得到且对得上 / 读不到 / 刚提交过 都认下结果页 —— "
          "只有明确显示的是别的词才重搜（否则又掉回反复点搜索）")
    check("wubaSearchGoBack" not in res_body and "jobBackNode" not in res_body,
          "wubaSearchOnResults 里不点返回（结果页上该点的是 JD 卡片）")
    check("wubaSearchOnInput" not in res_body and "searchInputNode" not in res_body,
          "wubaSearchOnResults 里不碰搜索输入页")
    # 认下关键词之后（default 分支）绝不能再碰搜索条/提交：只允许「换关键词」那段点一次搜索条。
    i_cards = res_body.find("if (cards.isEmpty())")
    i_store = res_body.find("val store = wubaSearchStore()")
    accepted_part = res_body[i_cards:i_store] if 0 < i_cards < i_store else ""
    check(bool(accepted_part) and "searchEntryNode" not in accepted_part
          and "searchSubmitNode" not in accepted_part and "tapNode" not in accepted_part
          and "wubaSearchAdvanceKeyword()" in accepted_part,
          "认下结果页后卡片没出来只等（不点搜索条），等满上限才换下一个关键词")
    check(res_body.count("searchEntryNode") == 1,
          "结果页搜索条只在一处被碰：顶部显示的是别的关键词时的重搜分支")

    # ---- 「找工作」标签切页（2026-12-16 用户确认：58 搜索后默认在「全部」页，须切到「找工作」）----
    jt_body = _kt_fun_body(nq_nc, "jobTabNode")
    check("profile.jobTab" in jt_body and "if (profile.jobTabBar.isEmpty())" in jt_body
          and "profile.jobTabBar.any" in jt_body and "listOf(root)" in jt_body
          and "clickableAnchor" in jt_body,
          "NodeQuery.jobTabNode：在 jobTabBar 容器内按 jobTab 文案找 tab，返回可点祖先")
    jts_body = _kt_fun_body(nq_nc, "jobTabSelected")
    check("jobTabNode(root, profile)" in jts_body and "while (cur != null" in jts_body
          and "cur.isSelected" in jts_body
          and re.search(r"collect\(tab[^)]*\)\s*\{[^}]*isSelected", jts_body, re.S) is not None,
          "NodeQuery.jobTabSelected：通过 isSelected（自身/祖先/子节点）判「找工作」是否已选中")
    i_tab = step_body.find("NodeQuery.jobTabNode(root, profile)")
    i_rescall = step_body.find("wubaSearchOnResults(")
    check(i_res < i_tab < i_rescall,
          "wubaSearchStep：结果页分支先查 jobTabNode（找工作标签），再走 wubaSearchOnResults")
    tab_part = step_body[i_tab:i_rescall] if 0 < i_tab < i_rescall else ""
    switch_guarded = re.search(
        r"if\s*\(\s*tab\s*!=\s*null\s*&&\s*!NodeQuery\.jobTabSelected\(root, profile\)\s*\)\s*\{",
        tab_part) is not None
    switch_returns = re.search(
        r"scheduleWubaSearch\([^)]*\)\s*return\s*\}", tab_part, re.S) is not None
    check(switch_guarded and "tapNode(tab," in tab_part and "wubaTabTries++" in tab_part
          and switch_returns and "wubaSearchOnResults(" not in tab_part,
          "未选中「找工作」tab 时：点标签 → 排下一拍 → return，不点卡片/不点搜索/不点返回")
    limit_ok = re.search(
        r"if\s*\(\s*wubaTabTries\s*>=\s*WUBA_SEARCH_TAB_MAX\s*\)\s*\{[^}]*stopDemo\([^)]*\)[^}]*return",
        tab_part, re.S) is not None
    check(limit_ok and "WUBA_SEARCH_TAB_MAX" in tab_part,
          "点「找工作」标签有上限（WUBA_SEARCH_TAB_MAX），切不过去就 stopDemo 停下")
    rst_body = _kt_fun_body(cs_nc, "wubaSearchReset")
    adv_body = _kt_fun_body(cs_nc, "wubaSearchAdvanceKeyword")
    check("wubaTabTries = 0" in rst_body and "wubaTabTries = 0" in adv_body,
          "wubaTabTries 在 wubaSearchReset / wubaSearchAdvanceKeyword 里清零")

    gb_body = _kt_fun_body(cs_nc, "wubaSearchGoBack")
    i_guard = gb_body.find("NodeQuery.jobResultsPage(root, profile)")
    i_back = gb_body.find("NodeQuery.jobBackNode(root, profile)")
    check(0 < i_guard < i_back,
          "wubaSearchGoBack：在结果页上直接跳过不点返回（jobResultsPage 判在 jobBackNode 之前）")

    in_body = _kt_fun_body(cs_nc, "wubaSearchOnInput")
    check("wubaEntryTries = 0" not in in_body,
          "wubaSearchOnInput 提交后不清 wubaEntryTries —— 否则「结果页没认下→点搜索条→提交」会无限循环")
    m_ew = re.search(r"WUBA_SEARCH_EMPTY_WAIT_MAX\s*=\s*(\d+)", cs_nc)
    check(m_ew is not None and int(m_ew.group(1)) >= 8,
          "WUBA_SEARCH_EMPTY_WAIT_MAX ≥ 8（每拍 1.5 秒 ≈ 12 秒）—— 结果页加载慢时给足时间等卡片")

    # 接线判据：字段真被解析、成功页判定真用了它、投递真靠成功页计数。
    nq_src = NQ_SRC
    check("fun applySuccessPage(" in nq_src and "profile.applySuccess" in nq_src,
          "NodeQuery.applySuccessPage 真的用 profile.applySuccess 判成功页")
    check("wubaApplied++" in cap_src and "NodeQuery.applySuccessPage(root, profile)" in cap_src,
          "投递计数发生在「看到成功页」那一拍（不是点完按钮就 +1，也不是数消息条数）")
    check("noteSentOk()" in cap_src,
          "投递成功会调 noteSentOk() —— 让心跳的 sent/idleSec 动，后台不会把投递中的设备误标「卡住」")
    wuba_store = (ROOT / "app/src/main/java/com/autoreply/app/core/guard/WubaApplyStore.kt")
    wuba_store_src = wuba_store.read_text(encoding="utf-8") if wuba_store.exists() else ""
    check("WubaApplyStore" in cap_src and "WubaApplyStore.keyOf" in cap_src
          and '"wuba_apply_jobs"' in wuba_store_src,
          "投递去重走 WubaApplyStore 独立账本（SP 名在 Store 文件里）—— "
          "和 BOSS 打招呼分开，跨重启不重复投同一岗位")
    # 和 BOSS 共用关键词、但开关各自独立：不能因为开了 BOSS 搜索就让 58 也动。
    check("cfg.featureOn(Feature.WUBA_SEARCH, pkg)" in cap_src,
          "58 搜索走 featureOn(Feature.WUBA_SEARCH, pkg) —— 按当前平台算，不是全局 feature()")


print()
if fails:
    print(f"{len(fails)} 项不通过。")
    sys.exit(1)
print("平台配置自检全部通过。")
