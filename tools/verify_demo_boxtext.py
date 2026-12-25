#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「框里有没有字」只能有一份判据，而且形状不能单独作证。

## 2026-12-11 用户

「昨天新抓取的那个 720 的设备，现在可以自动发送了，但是发送之后不能自动点击下一条未读」

## 真因：这台机器上「形状」永远说"有字"

`inputRowTail` 的前提是「空框时右端那格贴屏幕右缘，有字时才空出一格」。
三份真机 dump 摆在一起，这个前提在**窄屏上不成立**（本脚本第 4 节会现算）：

| dump | 机器 | 形态 | 表情键右距 | 占屏宽 | row_tail |
|---|---|---|---|---|---|
| `检测问题欢友.txt`   | 720x1600  | **空框** | 160px | **22.2%** | SEND ← 错 |
| `欢友有消息dump.txt` | 1080x2248 | **有字** | 201px | **18.6%** | SEND |
| `欢友dump.txt`       | 1080x2248 | 空框     | 33px  | 3.1%     | NO_SEND |

22.2% > 18.6% —— 窄屏**空框**时的右边距，比宽屏**有字**时还大。
所以 `RIGHT_EDGE_RATIO` 取任何单值都会把其中一台判错：调到 0.25 能把 720 判对
（720 空框 22.2% < 25%），但 1080 有字（18.6%）也跟着变成 NO_SEND → 填了字不发送。
**这条判据不能靠调比例修**，这是本脚本把三个数字钉进判据的原因。

后果不是"点不中发送键"（那已在 2026-12-10 用 `sendSlotPoint` 修掉），而是：
720 上每发完一条，下一轮都以为框里还留着没发出去的那句 → `demoSendWhatIsThere`
→ 消息区里已经有这句 → `demoSkipDraft` → 本轮 return，
**永远走不到下面那句"点下一个未读"**。1080 那台空框判 NO_SEND，从没暴露。

## 判据分四段

1. `demoBoxHasText` 存在，且三段判据齐全：读得到内容 → 比内容；右端没发送位 → 没字；
   否则 → **只认我们自己的账**（`demoDraftText` / `demoSkippedDraft`），不许直接 true。
2. 四个出口全部走它，旧的「`!= NO_SEND` 就算有字」写法归零。
3. `demoConfirmSent` 必须销账（`demoDraftText = ""`，且在 `demoSent++` 之前）——
   不销账的话，刚发出去那句还挂在账上，下一轮会被消息区的历史重新认成"框里那句"。
4. 三份 dump 现算，钉住 22.2% > 18.6%。

## 反向验证（写完必须做，否则等于没写）

    a. `demoBoxHasText` 末行改成 `return true`                → 第 1 段红（形状又单独作证了）
    b. 删掉 `demoConfirmSent` 里的 `demoDraftText = ""`        → 第 3 段红（账不销）
    c. batchStep 那处改回 `inputRowTail(...) != NO_SEND`       → 第 2 段红
    d. `RIGHT_EDGE_RATIO` 改成 0.25（想把 720 修对）           → 第 4 段红（1080 有字判反）
    e. 把 `demoDraftText.isNotBlank() ||` 删掉，只留 skipped   → 第 1 段红
"""

import io
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from check_read_flow import batch_chat
from verify_assistant_greeting import func_body, strip_comments  # noqa: E402
from verify_send_anchor import (  # noqa: E402
    RIGHT_EDGE, all_nodes, input_box, parse_dump, right_side_buttons, row_tail,
)

CAP = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/capture/CaptureService.kt")
NQ = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt")
PROFILES = os.path.join(ROOT, "app/src/main/assets/profiles.json")
DUMP_720_EMPTY = os.path.join(ROOT, "检测问题欢友.txt")
DUMP_1080_FILLED = os.path.join(ROOT, "欢友有消息dump.txt")
DUMP_1080_EMPTY = os.path.join(ROOT, "欢友dump.txt")

fails = []


def ok(msg):
    print("  ✓ " + msg)


def bad(msg):
    print("  ✗ " + msg)
    fails.append(msg)


def read(path):
    return io.open(path, encoding="utf-8", newline="").read()


def main():
    cap = read(CAP)
    nq = read(NQ)

    print("== 1. 「框里有没有字」只有一份判据 ==")
    body = func_body(cap, "demoBoxHasText")
    if not body:
        bad("没有 demoBoxHasText —— 判据又散回各处了")
    else:
        ok("demoBoxHasText 存在")
        # 读得到内容 → 以内容为准
        if not re.search(r"if\s*\(\s*text\s*!=\s*null\s*\)\s*return\s+text\.isNotEmpty\(\)", body):
            bad("读得到输入框内容时没有直接按内容判 —— 这是最硬的一条证据，不能被形状盖过去")
        else:
            ok("读得到内容：以内容为准")
        # 右端没有发送位 → 一定没字
        if not re.search(r"InputRowTail\.NO_SEND\)\s*return\s+false", body):
            bad("右端只有表情键时没直接判「没字」—— 这一排压根没有发送位，框里不可能有字")
        else:
            ok("右端没有发送位 → 没字")
        # 只认我们自己的账
        if not re.search(
            r"return\s+demoDraftText\.isNotBlank\(\)\s*\|\|\s*demoSkippedDraft\.isNotBlank\(\)",
            body,
        ):
            bad("读不到内容时没有「只认我们自己的账」—— 这一条就是 720 那台的病根")
        else:
            ok("读不到内容 → 只认 demoDraftText / demoSkippedDraft")
        # 不许无条件 true
        if re.search(r"return\s+true\b", body):
            bad("demoBoxHasText 里有 return true：读不到内容时不许默认「有字」")
        else:
            ok("没有无条件 return true")

    print("== 2. 判据真值表（Python 复刻，七种真机形态） ==")
    # 逻辑照抄 demoBoxHasText 的三行；第 1 节已经钉住 .kt 就是这三行。
    def box_has_text(text, tail, draft, skipped):
        if text is not None:
            return len(text) > 0
        if tail == "NO_SEND":
            return False
        return bool(draft) or bool(skipped)

    table = [
        # (说明, text, tail, 当前草稿, 跳过的那句, 期望)
        ("720 空框（这次 bug 的现场）", None, "SEND", "", "", False),
        ("720 框里有我们写的字", None, "SEND", "刚腾出手，你说", "", True),
        ("720 空框、账里只剩上一条跳过的", None, "SEND", "", "上一条", True),
        ("1080 空框", None, "NO_SEND", "", "", False),
        ("1080 有字", None, "SEND", "在的，你说", "", True),
        ("读得到内容且为空（BOSS / 假平台）", "", "SEND", "", "", False),
        ("读得到内容且有字", "测试", "SEND", "测试", "", True),
    ]
    n_bad = 0
    for label, text, tail, draft, skipped, want in table:
        got = box_has_text(text, tail, draft, skipped)
        if got != want:
            bad("真值表：%s 应为 %s，算出来 %s" % (label, want, got))
            n_bad += 1
    if n_bad == 0:
        ok("七种形态全部与期望一致（空框一律「没字」，只有账上有句才算有字）")

    print("== 3. 四个出口都走这一份判据 ==")
    # 「右端不是表情键」当「框里有字」是错的（窄屏上空框也是 SEND）。
    # 反方向 `== NO_SEND` 是安全的：那一排真没发送位 = 一定没字（demoAwaitFill 用它
    # 判「草稿没上屏」，这是正当用法，不能一起打掉）。
    if re.search(r"inputRowTail\([^)]*\)\s*!=\s*NodeQuery\.InputRowTail\.NO_SEND", cap, re.S):
        bad("还有地方拿「右端不是表情键」直接当「框里有字」（旧的四处之一）")
    else:
        ok("旧写法（!= NO_SEND 当有字）已归零")
    if re.search(r"else\s+true\b", cap):
        bad("还有地方「读不到内容就 else true」—— 720 那台就是被这一句卡住的")
    else:
        ok("旧写法（读不到就 else true）已归零")

    sites = {
        "onImeDraftCleared": "迟到的「被清空」回调",
        "batchStep": "切会话前 / 箭头不见时",
        "demoSendWhatIsThere": "发框里剩下的字",
    }
    for fn, what in sites.items():
        b = batch_chat(strip_comments(cap)) if fn == "batchStep" else (func_body(cap, fn) or "")
        n = b.count("demoBoxHasText(")
        if n == 0:
            bad("%s（%s）没有调用 demoBoxHasText" % (fn, what))
        elif fn == "batchStep" and n < 2:
            bad("batchStep 只调了 %d 次 demoBoxHasText —— 它有两处判（切会话前、箭头不见时）" % n)
        else:
            ok("%s（%s）：调用 %d 次" % (fn, what, n))

    print("== 4. 确认发出时必须销账 ==")
    conf = func_body(cap, "demoConfirmSent") or ""
    if not conf:
        bad("demoConfirmSent 不存在")
    elif 'demoDraftText = ""' not in conf:
        bad(
            "确认发出后没清 demoDraftText —— 刚发出去那句还挂在账上，"
            "下一轮 demoSeenOwnDraft 会拿消息区的历史把它重新认成「框里那句」"
        )
    elif conf.find('demoDraftText = ""') > conf.find("demoSent++"):
        bad("清账在 demoSent++ 之后：中间 return 会漏（先销账，再计数）")
    else:
        ok("demoConfirmSent 先销账、再计数")

    print("== 5. 三份真机 dump 现算：比例分不开（所以不能调参修） ==")
    prof = json.load(io.open(PROFILES, encoding="utf-8"))["com.pangdaishu.huanyou"]
    measured = {}
    # dump 不入库（.gitignore 的 /dumps/ 与根目录 *.txt）：CI 干净检出里三份都没有 → 跳过不报红
    if not all(os.path.exists(p) for p in (DUMP_720_EMPTY, DUMP_1080_FILLED, DUMP_1080_EMPTY)):
        print("  skip 欢友三份 dump 不在本机（dump 不入库，CI 上属正常）")
    for label, path, want_tail in (
        ("720 空框", DUMP_720_EMPTY, "SEND"),
        ("1080 有字", DUMP_1080_FILLED, "SEND"),
        ("1080 空框", DUMP_1080_EMPTY, "NO_SEND"),
    ):
        if not os.path.exists(path):
            # dump 不入库：缺一份 → 跳过这一份（不报红），在、却读不出来才是回归
            print("  skip 缺 dump：%s" % os.path.basename(path))
            continue
        nodes = parse_dump(path)
        root = nodes[0]
        got = row_tail(nodes, root, prof)
        btns = right_side_buttons(nodes, root, prof)
        box = input_box(nodes, root, prof)
        if not btns or box is None:
            bad("%s：读不到输入行（dump 形态变了？）" % label)
            continue
        margin = root.width - btns[-1].box[2]
        ratio = 100.0 * margin / root.width
        measured[label] = (got, ratio, root.width, box.box)
        if got != want_tail:
            bad(
                "%s 的形状判据算出来是 %s（应为 %s）—— 这份 dump 就是那条判据的证据，改了它这条就没意义了"
                % (label, got, want_tail)
            )
        else:
            ok("%s（%d 宽）：row_tail = %s，表情键右距 %dpx = %.1f%%"
               % (label, root.width, got, margin, ratio))

    if len(measured) == 3:
        empty720 = measured["720 空框"][1]
        filled1080 = measured["1080 有字"][1]
        if not empty720 > filled1080:
            bad(
                "720 空框(%.1f%%) 不再大于 1080 有字(%.1f%%) —— 若真变成这样，"
                "说明这台机器已经不是「形状判不了」的那种布局，"
                "本文档与 demoBoxHasText 的注释要重写，别硬套" % (empty720, filled1080)
            )
        else:
            ok(
                "720 空框 %.1f%% > 1080 有字 %.1f%% —— 任何单一比例都会误判其中一台"
                "（这就是为什么修法是「加第二个证人」，不是「调 RIGHT_EDGE_RATIO」）"
                % (empty720, filled1080)
            )
        # 现常量在这三份上的结论必须与上面一致（防止有人改常量把 1080 改坏）
        if abs(RIGHT_EDGE - 0.10) > 1e-9:
            bad(
                "RIGHT_EDGE_RATIO 现在是 %.3f（2026-12-06 量出来的是 0.10）。"
                "调它会让 1080 有字（18.6%%）判成 NO_SEND → 填了字不发送；"
                "720 那台不是靠比例修的" % RIGHT_EDGE
            )
        else:
            ok("RIGHT_EDGE_RATIO 仍是 0.10（没有被拿去凑 720 那台）")

    print("== 6. 界线常量仍然只定义一份 ==")
    n_nq = len(re.findall(r"RIGHT_EDGE_RATIO\s*=\s*[\d.]+f?", nq))
    n_cap = len(re.findall(r"RIGHT_EDGE_RATIO\s*=\s*[\d.]+f?", cap))
    if n_nq != 1 or n_cap != 0:
        bad("RIGHT_EDGE_RATIO 定义在 NodeQuery %d 处、CaptureService %d 处（只许 1/0）" % (n_nq, n_cap))
    else:
        ok("RIGHT_EDGE_RATIO 只在 NodeQuery 定义一次")

    print()
    if fails:
        print("未通过 %d 项：" % len(fails))
        for f in fails:
            print("  - " + f)
        sys.exit(1)
    print("全部通过。")


if __name__ == "__main__":
    main()
