#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Soul 主页「私聊打招呼」判据的反向验证（临时镜像树）。

  R1  profileChat 配空（主页找不到私聊按钮）
  R2  Selector 不解析 profileChat（字段是摆设）
  R3  PlatformProfile 不声明 profileChat
  R4  ProfileChat 不拒绝没配 profileChat 的平台
  R5  ProfileChat 不点私聊（只看不点）
  R6  ProfileChat 不等聊天页出现（点完直接当成功）
  R7  ProfileChat 里混进发送配置（越界）
  R8  面板所有平台都显示「私聊打招呼」
  R9  面板去掉「私聊打招呼」按钮
  R10 没进聊天页也照样生成草稿
  R11 私聊打招呼退化成普通回复（greetOnly=false）
  R12 ProfileChat 改成坐标盲点（不用选择器）
"""

import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROFILES = "app/src/main/assets/profiles.json"
SEL = "app/src/main/java/com/autoreply/app/platform/Selector.kt"
PC = "app/src/main/java/com/autoreply/app/platform/ProfileChat.kt"
IME = "app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt"
DUMPS = ["dumps/soul首页-广场.txt"]
REL = [PROFILES, SEL, PC, IME, "tools/verify_soul_profile.py"] + DUMPS

PROFILE_CHAT_JSON = (
    '    "profileChat": [\n'
    "      {\n"
    '        "by": "text",\n'
    '        "value": "私聊"\n'
    "      },\n"
    "      {\n"
    '        "by": "contentDesc",\n'
    '        "value": "私聊"\n'
    "      }\n"
    "    ]"
)

CASES = [
    ("R1  profileChat 配空", PROFILES, PROFILE_CHAT_JSON, '    "profileChat": []'),
    ("R2  Selector 不解析 profileChat", SEL,
     '                    profileChat = o.selectors("profileChat"),\n', ""),
    ("R3  PlatformProfile 不声明 profileChat", SEL,
     "    val profileChat: List<Selector> = emptyList(),\n", ""),
    ("R4  ProfileChat 不拒绝没配的平台", PC,
     '        if (profile.profileChat.isEmpty()) return "这个平台没配主页私聊入口"\n', ""),
    ("R5  ProfileChat 不点私聊", PC,
     '        if (!TextWriter.tapNode(service, btn)) return "「私聊」点不动（手势没派发出去）"\n', ""),
    ("R6  ProfileChat 不等聊天页出现", PC,
     "        val end = SystemClock.uptimeMillis() + WAIT_MS\n"
     "        while (SystemClock.uptimeMillis() < end) {",
     "        val end = 0L\n        if (false) {"),
    ("R7  ProfileChat 混进发送配置", PC,
     "        if (!TextWriter.tapNode(service, btn))",
     "        if (profile.send.isEmpty()) return \"\"\n        if (!TextWriter.tapNode(service, btn))"),
    ("R8  面板所有平台都显示私聊打招呼", IME,
     "            if (hopProfile != null && hopProfile.profileChat.isNotEmpty()) {",
     "            if (hopProfile != null) {"),
    ("R9  面板去掉私聊打招呼按钮", IME,
     '                hopRow += panelCard("私聊打招呼") { profileChatGreet() }\n', ""),
    ("R10 没进聊天页也照样生成", IME,
     '                if (r.startsWith("已进")) {',
     "                if (true) {"),
    ("R11 私聊退化成普通回复（greetOnly=false）", IME,
     '                if (r.startsWith("已进")) {\n'
     "                    // 进聊天页了：接着走「打招呼」——只填草稿、不发送、本地已招呼去重。\n"
     "                    generate(clearFirst = true, greetOnly = true)",
     '                if (r.startsWith("已进")) {\n'
     "                    // 进聊天页了：接着走「打招呼」——只填草稿、不发送、本地已招呼去重。\n"
     "                    generate(clearFirst = true, greetOnly = false)"),
    ("R12 ProfileChat 改成坐标盲点", PC,
     "        val btn = findVisible(root, profile.profileChat)\n"
     '            ?: return "找不到「私聊」按钮（当前不是用户主页，或按钮没有文案）"\n'
     '        if (!TextWriter.tapNode(service, btn)) return "「私聊」点不动（手势没派发出去）"',
     "        if (!TextWriter.tapAt(service, 700f, 2000f)) return \"盲点失败\""),
]


def newline_of(path):
    data = open(path, "rb").read()
    return "\r\n" if b"\r\n" in data else "\n"


def run(dst):
    p = subprocess.run(
        [sys.executable, os.path.join(dst, "tools", "verify_soul_profile.py")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("✗")]
    return p.returncode, red, out


def main():
    dst = tempfile.mkdtemp(prefix="rev_soul_profile_")
    try:
        for rel in REL:
            src = os.path.join(ROOT, rel)
            to = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(src, to)

        code, red, out = run(dst)
        print("原样：%s" % ("绿（判据可跑）" if code == 0 else "红 %d 项 —— 判据本身有问题" % len(red)))
        if code != 0:
            for r in red:
                print("   " + r)
            return 1

        misses = 0
        for name, rel, old, new in CASES:
            path = os.path.join(dst, rel)
            nl = newline_of(path)
            with open(path, encoding="utf-8") as f:
                orig = f.read()
            if old not in orig:
                print("%s → MISS（镜像里找不到要改的那段）" % name)
                misses += 1
                continue
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(orig.replace(old, new, 1))
            code, red, _ = run(dst)
            hit = code != 0 and red
            print("%s → %s%s" % (
                name, "✓ 变红" if hit else "✗ 仍然绿（判据没咬住）",
                ("：" + red[0]) if red else "",
            ))
            if not hit:
                misses += 1
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(orig)

        code, red, _ = run(dst)
        print("\n全部还原后复跑：%s" % ("通过" if code == 0 else "仍有 %d 项红" % len(red)))
        return 1 if (code != 0 or misses) else 0
    finally:
        shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
