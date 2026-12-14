#!/usr/bin/env python3
"""平台配置自检：profiles.json 里登记的每个平台，够不够"托管"。

接新平台最容易自我欺骗的地方不是写错选择器（那个跑一次 verify_dump_profile 就露馅），
而是**少写了一组**：读消息的配了、发送落点的没配、箭头入口没配。
编译通过、运行不崩、界面上也看不出来 —— 一直到真机上演示跑起来，才发现
"没有下一个未读就不知道往哪走"或者"明明有 28 条未读却说没有"。

这个脚本只查**结构完整性**，不查选择器对不对（那要 dump，见 verify_dump_profile.py）：
  1. message / input 必须都有 —— 少了任何一个，这个平台连"读+填"都做不到；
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

fails = []


def check(ok, msg):
    print(("  ok   " if ok else "  FAIL ") + msg)
    if not ok:
        fails.append(msg)


data = json.loads(PROFILES.read_text(encoding="utf-8"))
plats = {k: v for k, v in data.items() if not k.startswith("_")}

# ---------------------------------------------------------------------------
print("[1] 每个平台都得能读消息、能填输入框")
# ---------------------------------------------------------------------------
for pkg, p in plats.items():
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

print()
if fails:
    print(f"{len(fails)} 项不通过。")
    sys.exit(1)
print("平台配置自检全部通过。")
