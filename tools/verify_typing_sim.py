# -*- coding: utf-8 -*-
"""验算「模拟打字（一句话分多段上屏）」与读降级平台整句合并。

背景（2026-12-19）：
  - 觅友真机输入框里出现两行「这啥，应用名啊？ / 你是从哪儿看到这个的」：
    读降级平台（他趣/觅友）没法靠我方消息条数推进断句，ReplyRunner 把
    SentenceSplitter 切出的两段用 "\\n" 拼回一条 → 看起来像"分段输入"，
    其实只是一句话里多了个换行。
  - 用户要的是：一句话拆成多次写入发送框（像在打字），写完后自己点发送。
  - 实现：Feature.TYPING_SIM（输入方式组，默认开）。输入法 commit() 不再
    一次 commitText 整句，而是切成 1~3 个字的小段、随机间隔 90~260ms
    （标点后多停一拍）逐段上屏；写完才回读校验/记自账。
    演示点发送前等 isTyping() 结束，避免只发出前半句。
  - 读不到树的平台：断句段用 "" 拼回原句（不再插换行）；用户自写的多条
    开场白仍保留换行。

本机没有 JDK，判据是对源码的结构断言 + Python 复算切段不丢字。
"""

import pathlib
import random
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = ROOT / "app/src/main/java/com/autoreply/app"
IME = (MAIN / "ime/AutoReplyImeService.kt").read_text(encoding="utf-8")
CAP = (MAIN / "capture/CaptureService.kt").read_text(encoding="utf-8")
RUNNER = (MAIN / "platform/ReplyRunner.kt").read_text(encoding="utf-8")
FEAT = (MAIN / "core/Features.kt").read_text(encoding="utf-8")

FAILS = []


def check(cond, msg):
    if cond:
        print("  ✓ " + msg)
    else:
        FAILS.append(msg)
        print("  ✗ " + msg)


def mask_kotlin(text):
    """把注释和字符串内容替换成空格（保留长度与换行），只在掩码上找花括号。"""
    out = list(text)
    i, n = 0, len(text)
    state = "code"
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
    """marker 所在函数/语句块（原始文本切片，保留字符串字面量）。"""
    masked = mask_kotlin(text)
    i = masked.find(marker)
    if i < 0:
        return ""
    j = block_end(masked, i)
    if j < 0:
        return ""
    return text[i : j + 1]


print("【1】Feature.TYPING_SIM：输入方式组、默认开、真的接到输入法")
m = re.search(r"\n\s+TYPING_SIM\(\n(.*?)\n\s+\),", FEAT, re.S)
check(m is not None, "Features.kt 注册了 TYPING_SIM")
if m:
    blk = m.group(1)
    check('"typing_sim"' in blk and "FeatureGroup.INPUT" in blk,
          "id=typing_sim，位于「输入方式」组")
    check("onByDefault = false" not in blk,
          "默认开（onByDefault 走默认 true）—— 不改沿用旧包的用户也会分段打字")
    check("模拟打字" in blk, "标题写的是「模拟打字」")
check("Feature.TYPING_SIM" in IME, "AutoReplyImeService 真的查了 Feature.TYPING_SIM")

print("\n【2】输入法：commit 分支——整句一次 vs 分段打字")
c_use = fun_block(IME, "fun commit(")
check("useTypedCommit(text)" in c_use, "commit() 按 useTypedCommit(text) 分支")
c_if = c_use.find("if (useTypedCommit(text))")
c_start = c_use.find("startTyping(ic, text, wrotePkg)", c_if)
c_sync = c_use.find("ic.commitText(text, 1)", c_if)
check(0 <= c_if < c_start < c_sync,
      "分段分支先 startTyping，整句 commitText(text,1) 只在 else 分支（顺序不能反）")
check(c_use.find("ic.commitText(text, 1)") == c_sync,
      "commit() 里没有提前把整句一次提交掉")
check("lastCommitted = text" not in c_use[c_if:c_start],
      "分段分支不立即设 lastCommitted=整句（由 finishTyping 收尾）")

f_use = fun_block(IME, "private fun flushPending(")
check("useTypedCommit(pending)" in f_use and "startTyping(ic, pending, wrotePkg)" in f_use,
      "flushPending（焦点建立后补写挂起草稿）也走分段打字")

r_use = fun_block(IME, "fun replaceAll(")
check("useTypedCommit(text)" in r_use and "startTyping(ic, text, wrotePkg)" in r_use,
      "replaceAll（面板常用短语/开场白/语音）也走分段打字")
check(r_use.find("cancelTyping()") < r_use.find("lastFillBackedUp ="),
      "replaceAll 先停掉旧的分段打字（否则旧句后半段会插进新句）")

u_blk = fun_block(IME, "private fun useTypedCommit(")
check("text.length <= 1" in u_blk, "单个字不拆（拆成 1 段的打字没有意义）")
check("Feature.TYPING_SIM" in u_blk, "useTypedCommit 受 Feature.TYPING_SIM 控制")

print("\n【3】切段与节奏：1~3 个字一块、标点后多停、不丢字不劈 emoji")
b_blk = fun_block(IME, "private fun buildTypingChunks(")
check("1 + kotlin.random.Random.nextInt(3)" in b_blk, "每段 1~3 个字（随机）")
check("text.codePointAt(i)" in b_blk and "Character.toChars(cp)" in b_blk,
      "按 code point 切（emoji 代理对不会被劈成两半）")
check("if (s[0] in \"，。！？…,.!?;；:：\\n\") break" in b_blk,
      "遇到标点/换行就在本段收尾")
g_blk = fun_block(IME, "private fun typingGapMs(")
check("90L + kotlin.random.Random.nextLong(170L)" in g_blk,
      "段间基础停顿 90~260ms（随机）")
check("'。', '！', '？', '…', '!', '?', '.', '\\n' -> base + 160L + kotlin.random.Random.nextLong(220L)" in g_blk,
      "句末标点后多停 160~380ms（像想一下/收尾）")
check("'，', ',', '、', '；', ';', '：', ':' -> base + 120L + kotlin.random.Random.nextLong(160L)" in g_blk,
      "逗号类停顿多 120~280ms")

# Python 复算：按同一算法切段，拼回去必须与原文逐字符相等
PUNCT = set("，。！？…,.!?;；:：\n")


def split_like(text, rng):
    out, i = [], 0
    while i < len(text):
        want = 1 + rng.randrange(3)
        sb, n = [], 0
        while i < len(text) and n < want:
            ch = text[i]
            sb.append(ch)
            i += 1
            n += 1
            if ch in PUNCT:
                break
        if sb:
            out.append("".join(sb))
    return out


rng = random.Random(20261219)
samples = [
    "这啥，应用名啊？你是从哪儿看到这个的",
    "嗯嗯。在张店这边。常来没。",
    "好😄的，那就这么定了！",
    "哈哈哈哈哈",
]
lossless = True
chunks_ok = True
for s in samples:
    for _ in range(50):
        cs = split_like(s, rng)
        if "".join(cs) != s:
            lossless = False
        if len(cs) > 1 and any(c == "" for c in cs):
            chunks_ok = False
check(lossless, "复算 200 次切段：拼回去与原文逐字符相等（不丢字）")
check(chunks_ok, "切段不产生空段")

print("\n【4】上屏过程：逐段 commitText，最后一段才回读/记自账")
s_blk = fun_block(IME, "private fun startTyping(")
check("buildTypingChunks(text)" in s_blk and "typingActive = true" in s_blk,
      "startTyping 先切段并置 typingActive")
check("scheduleTypingStep(80L + kotlin.random.Random.nextLong(120L))" in s_blk,
      "startTyping 只排第一拍（80~200ms 后打第一段），不立即整句提交")
t_blk = fun_block(IME, "private fun typingStep(")
check("conn.commitText(chunk, 1)" in t_blk, "typingStep 每次只 commit 一小段 chunk")
check("typingTyped += chunk" in t_blk, "记录已经打出去的前缀（清草稿/中断按它删）")
check("scheduleTypingStep(typingGapMs(chunk))" in t_blk,
      "下一拍延迟由本段末尾（标点）决定")
check("finishTyping()" in t_blk, "最后一段打完调用 finishTyping")
check("boundPkg != typingPkg" in t_blk and "cancelTyping()" in t_blk,
      "中途切了 App/丢了焦点就收手，不把剩下的字写到别处")
fin_blk = fun_block(IME, "private fun finishTyping(")
check("lastCommitted = text" in fin_blk, "finishTyping 才把整句记为 lastCommitted")
check("noteFallbackSelfWrite(text, pkg)" in fin_blk, "finishTyping 整句记读降级自账")
check("verifyWritten(text)" in fin_blk, "finishTyping 整句写完后才回读校验")
check("refreshDraftLine()" in fin_blk, "finishTyping 刷新面板草稿行")
is_blk = fun_block(IME, "fun isTyping(")
check("typingActive" in is_blk and "typingPkg" in is_blk,
      "isTyping(pkg) 暴露给演示/Watchdog 判断（带包名）")
can_blk = fun_block(IME, "private fun cancelTyping(")
check("mainHandler.removeCallbacks(it)" in can_blk and "typingActive = false" in can_blk,
      "cancelTyping 真的撤掉定时器并复位状态")

print("\n【5】打断/清草稿：不会把旧句后半段插进新句")
cl_blk = fun_block(IME, "private fun clearOwnDraft(")
check("val inFlight = typingActive" in cl_blk and "typingTyped" in cl_blk,
      "clearOwnDraft 区分'已打出的半句'与整句")
check(cl_blk.count("cancelTyping()") >= 2, "clearOwnDraft 各出口都会取消进行中的打字")
for name, marker in [
    ("clearAll", "private fun clearAll("),
    ("backspace", "private fun backspace("),
    ("onFinishInputView", "override fun onFinishInputView("),
]:
    blk = fun_block(IME, marker)
    check("cancelTyping()" in blk, f"{name} 先取消进行中的分段打字")
p_blk = fun_block(IME, "private fun pasteFromClipboard(")
check("clearOwnDraft(ic)" in p_blk and "cancelTyping()\n        clearOwnDraft" not in p_blk,
      "pasteFromClipboard 走 clearOwnDraft（由它按半句删除并取消）")

print("\n【6】演示：分段打字没打完不点发送")
aw = fun_block(CAP, "private fun demoAwaitFill(")
check("isTyping() == true" in aw, "demoAwaitFill 等分段打字结束")
check(0 <= aw.find("isTyping() == true") < aw.find("val root = targetRoot()"),
      "demoAwaitFill 的等待在读取输入框之前")
rt = fun_block(CAP, "private fun demoAwaitRowText(")
check("isTyping() == true" in rt
      and 0 <= rt.find("isTyping() == true") < rt.find("val root = targetRoot()"),
      "demoAwaitRowText（看右端形状的平台）同样等打完")
ds = fun_block(CAP, "private fun demoDoSend(")
check("isTyping() == true" in ds and "demoDoSend(attempt)" in ds and "350L" in ds,
      "demoDoSend 打字中不点，350ms 后同 attempt 再查")
sn = fun_block(CAP, "fun scheduleNextSegment(")
check("isTyping() == true" in sn and "mainHandler.postDelayed(this, 250L)" in sn,
      "scheduleNextSegment 打字中不把半句当已填/已发")

print("\n【7】读不到树的平台：断句段不再拼出换行")
check('val sep = if (outcome.parts.isNotEmpty()) "\\n" else ""' in RUNNER,
      "用户自写的多条开场白（outcome.parts 非空）才保留换行")
check('listOf(rawParts.joinToString(sep))' in RUNNER,
      "模型回复的断句段（outcome.parts 为空）无分隔拼回整句")
check('listOf(rawParts.joinToString("\\n"))' not in RUNNER,
      "不再把断句段用 \\n 拼成输入框里的两行")
check("按段打字上屏" in RUNNER, "面板提示同步说明是「按段打字上屏」")

print()
if FAILS:
    print("失败 %d 项：" % len(FAILS))
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("全部通过。")
