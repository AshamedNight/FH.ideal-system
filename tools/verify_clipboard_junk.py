# -*- coding: utf-8 -*-
"""验算剪贴板兜底去垃圾（觅友/他趣读不到树时的唯一上下文来源）。

背景（2026-12-19）：
  - 觅友真机聊天页（dumps/觅友聊天页.txt）整棵树只有 1 个空 View：消息气泡是
    自绘 View，不进无障碍树；RecyclerView 里只有广告卡文字。读不到消息。
  - 用户处理记录出现「上下文：树 0 条 / 通知 0 条 / 剪贴板 1 条」，
    模型回「这啥，应用名啊？你是从哪儿看到这个的」—— 剪贴板里是包名/应用标识，
    ClipboardPeerText.sanitize 没挡住纯 ASCII 标识串，被当成对方原话喂给模型。
  - 修复：过滤包名/类名/下划线标识串/代码关键字/纯 ASCII 标识符/平台名本身；
    真正的中文聊天原话、带空格的英文短句仍放行。

本机没有 JDK，判据是源码结构断言 + Python 复算同一套过滤规则。
"""

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = ROOT / "app/src/main/java/com/autoreply/app"
CLIP = (MAIN / "platform/ClipboardPeerText.kt").read_text(encoding="utf-8")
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


print("【1】ClipboardPeerText：代码串/标识串/平台名不再进上下文")
check('private val PACKAGE_LIKE = Regex("^[A-Za-z][A-Za-z0-9_]*(\\\\.[A-Za-z0-9_]+)+$")' in CLIP,
      "PACKAGE_LIKE：带点的纯 ASCII 包名/类名（com.jiaoliuqu.fengyue）")
check('private val SNAKE_CODE = Regex("^[A-Za-z0-9]+(_[A-Za-z0-9]+)+$")' in CLIP,
      "SNAKE_CODE：下划线标识串（cn_soulapp_android / auto_reply）")
check("private val ASCII_TOKEN = Regex(" in CLIP and "text.length >= 6" in CLIP,
      "ASCII_TOKEN：≥6 的纯 ASCII 标识串，短英文词（hello）仍放行")
check("CODE_HINT" in CLIP and "autoreply|auto_reply|buildconfig|applicationid|pkg=|viewid|classname" in CLIP,
      "CODE_HINT：代码/自动化关键字（含 pkg=、autoreply）")
check("if (PACKAGE_LIKE.matches(text)) return null" in CLIP
      and "if (SNAKE_CODE.matches(text)) return null" in CLIP
      and "if (CODE_HINT.containsMatchIn(text)) return null" in CLIP
      and "if (ASCII_TOKEN.matches(text) && text.length >= 6) return null" in CLIP,
      "四条规则都真的在 sanitize 里生效")
check("private fun isPlatformIdentity(text: String): Boolean" in CLIP
      and "if (isPlatformIdentity(text)) return null" in CLIP,
      "平台名/包名本身（「觅友」「com.jiaoliuqu.fengyue」）被当作身份串挡掉")
id_blk = CLIP[CLIP.find("private fun isPlatformIdentity("):]
check("Profiles.supported()" in id_blk and "label.isNotEmpty() && text == label" in id_blk,
      "身份串判定覆盖所有已登记平台的 label 与包名")
# 原有防线不能被改坏
for keep in [
    "if (text.isEmpty() || text.length > 300) return null",
    "if (SINGLE_ASCII_ALNUM.matches(text)) return null",
    "if (text == config.lastClipboardDraft.trim()) return null",
    'if (text.startsWith("# pkg=") || text.contains("当前窗口（排查用）")) return null',
    "if (PURE_LONG_DIGITS.matches(text)) return null",
    "if (text.lines().size > 4) return null",
]:
    check(keep in CLIP, "原有过滤保留：" + keep[:42])

print("\n【2】Python 复算同一套规则（与 Kotlin 源码逐条对应）")
PACKAGE_LIKE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$")
SNAKE_CODE = re.compile(r"^[A-Za-z0-9]+(_[A-Za-z0-9]+)+$")
ASCII_TOKEN = re.compile(r"^[A-Za-z0-9_./:@#\-]+$")
CODE_HINT = re.compile(r"(?i)(autoreply|auto_reply|buildconfig|applicationid|pkg=|viewid|classname)")
PURE_LONG_DIGITS = re.compile(r"^\d{8,}$")
SINGLE_ASCII_ALNUM = re.compile(r"^[A-Za-z0-9]$")
PLATFORM_IDS = set()
LABELS = set()
for pkg, v in PROFILES.items():
    if pkg.startswith("_") or not isinstance(v, dict):
        continue
    PLATFORM_IDS.add(pkg)
    if v.get("label"):
        LABELS.add(v["label"])


def sanitize_like(text):
    text = (text or "").strip()
    if text == "" or len(text) > 300:
        return None
    if SINGLE_ASCII_ALNUM.match(text):
        return None
    if PACKAGE_LIKE.match(text):
        return None
    if SNAKE_CODE.match(text):
        return None
    if CODE_HINT.search(text):
        return None
    if ASCII_TOKEN.match(text) and len(text) >= 6:
        return None
    if text in PLATFORM_IDS or text in LABELS:
        return None
    if text.startswith("# pkg=") or "当前窗口（排查用）" in text:
        return None
    if text.lower().startswith("http://") or text.lower().startswith("https://"):
        return None
    if PURE_LONG_DIGITS.match(text):
        return None
    if len(text.splitlines()) > 4:
        return None
    return text


junk = [
    "com.jiaoliuqu.fengyue",
    "cn.soulapp.android",
    "android.widget.EditText",
    "AutoReplyImeService",
    "auto_reply",
    "cn_soulapp_android",
    "activity_main",
    "pkg=com.jiaoliuqu.fengyue",
    "BuildConfig",
    "觅友",
    "他趣",
    "Soul",
    "12345678",
    "https://example.com/a",
    "# pkg=com.jiaoliuqu.fengyue   应用名=觅友",
]
good = [
    "你好",
    "在吗？",
    "这啥，应用名啊？你是从哪儿看到这个的",
    "hello",
    "good morning",
    "OK",
    "周末中午",
    "你是不是也点的智能招呼",
]
for j in junk:
    check(sanitize_like(j) is None, f"垃圾串被挡住：{j!r}")
for g in good:
    check(sanitize_like(g) == g, f"聊天原话放行：{g!r}")

print("\n【3】觅友配置：读侧降级、写侧仍走输入法、别配 message 选择器")
fm = PROFILES.get("com.jiaoliuqu.fengyue", {})
check(fm.get("readFallback") is True, "觅友 readFallback=true（树里读不到消息）")
check(fm.get("message") in (None, []), "觅友不配 message 选择器（节点树只有广告卡，不误读）")
check(any(s.get("value") == "editContent" for s in (fm.get("input") or [])),
      "觅友 input 仍含 #editContent（findFocus 能拿到，写侧正常）")
note = fm.get("_note", "")
check("dumps/觅友聊天页.txt" in note and "广告卡" in note,
      "觅友备注写入 2026-12-19 复抓结论（仍只有 1 个空 View）")
check("ClipboardPeerText" in note and "TYPING_SIM" in note,
      "备注说明剪贴板垃圾过滤与分段打字")

print()
if FAILS:
    print("失败 %d 项：" % len(FAILS))
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("全部通过。")
