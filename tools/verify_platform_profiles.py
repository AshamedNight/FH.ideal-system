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

print()
if fails:
    print(f"{len(fails)} 项不通过。")
    sys.exit(1)
print("平台配置自检全部通过。")
