#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""陌陌接入判据的反向验证（临时镜像树）。

  R1  配置里去掉 com.immomo.momo
  R2  label 不叫「陌陌」
  R3  去掉 readFallback（读侧降级）
  R4  input 的 viewId 写错
  R5  去掉 inputPlaceholder
  R6  pageHint 写错
  R7  peerName 写错
  R8  配了 listItem（列表行盲点）
  R9  配了 proactiveGreet
  R10 _note 不写未验证缺口
  R11 清单 queries 漏声明陌陌
  R12 ChatRiskGuard.SOCIAL_PKGS 漏加陌陌
  R13 labelOf 漏配陌陌
  R14 猜一个 message 选择器填进配置
  R15 设置页过滤掉陌陌不画勾选框
  R16 PlatformCatalog.builtIn 额外过滤掉陌陌
  R17 CaptureService 去掉 message 为空停连点/演示的闸门
  R18 陌陌误进高敏聊赚档
  R19 给陌陌配 send
  R20 占位文案写错
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROF = "app/src/main/assets/profiles.json"
MAN = "app/src/main/AndroidManifest.xml"
CAT = "app/src/main/java/com/autoreply/app/platform/PlatformCatalog.kt"
SET = "app/src/main/java/com/autoreply/app/ui/SettingsActivity.kt"
RISK = "app/src/main/java/com/autoreply/app/core/guard/ChatRiskGuard.kt"
CAP = "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"
VER = "tools/verify_momo_profile.py"
REL = [PROF, MAN, CAT, SET, RISK, CAP, VER]
DUMPS = ["dumps/陌陌消息列表.txt", "dumps/陌陌聊天页.txt", "dumps/陌陌动态页.txt"]

CASES = [
    ("R1 配置里去掉 com.immomo.momo", PROF,
     '  "com.immomo.momo": {',
     '  "com.immomo.other": {'),
    ("R2 label 不叫「陌陌」", PROF,
     '    "label": "陌陌",',
     '    "label": "Momo",'),
    ("R3 去掉 readFallback", PROF,
     '    "readFallback": true,\n    "messageList": [',
     '    "messageList": ['),
    ("R4 input 的 viewId 写错", PROF,
     '        "value": "message_ed_msgeditor"',
     '        "value": "message_ed_msgeditor_x"'),
    ("R5 去掉 inputPlaceholder", PROF,
     '    "inputPlaceholder": [\n      "请输入消息..."\n    ],\n',
     ''),
    ("R6 pageHint 写错", PROF,
     '    "pageHint": [\n      {\n        "by": "viewId",\n        "value": "message_chat_recycler_view"',
     '    "pageHint": [\n      {\n        "by": "viewId",\n        "value": "other_view"'),
    ("R7 peerName 写错", PROF,
     '        "value": "chat_user_name"',
     '        "value": "chat_user_name_x"'),
    ("R8 配了 listItem（列表行盲点）", PROF,
     '    "peerName": [\n      {\n        "by": "viewId",\n        "value": "chat_user_name"\n      }\n    ],\n    "exclude": []',
     '    "peerName": [\n      {\n        "by": "viewId",\n        "value": "chat_user_name"\n      }\n    ],\n    "listItem": [\n      {\n        "by": "viewId",\n        "value": "item_layout"\n      }\n    ],\n    "exclude": []'),
    ("R9 配了 proactiveGreet", PROF,
     '    "label": "陌陌",',
     '    "label": "陌陌",\n    "proactiveGreet": true,'),
    ("R10 _note 不写未验证缺口", PROF,
     '**普通文字气泡还没抓到过**',
     '**气泡**'),
    ("R11 清单 queries 漏声明陌陌", MAN,
     '        <!-- 陌陌 -->\n        <package android:name="com.immomo.momo" />\n',
     ''),
    ("R12 SOCIAL_PKGS 漏加陌陌", RISK,
     '        "com.immomo.momo",           // 陌陌\n',
     ''),
    ("R13 labelOf 漏配陌陌", RISK,
     '        "com.immomo.momo" -> "陌陌"\n',
     ''),
    ("R14 猜一个 message 选择器填进配置", PROF,
     '    "message": [],\n    "input": [\n      {\n        "by": "viewId",\n        "value": "message_ed_msgeditor"',
     '    "message": [{"by": "viewId", "value": "message_tv_content"}],\n    "input": [\n      {\n        "by": "viewId",\n        "value": "message_ed_msgeditor"'),
    ("R15 设置页过滤掉陌陌不画勾选框", SET,
     '            installedPlatforms.forEach { e ->',
     '            installedPlatforms.filter { it.pkg != "com.immomo.momo" }.forEach { e ->'),
    ("R16 PlatformCatalog.builtIn 额外过滤掉陌陌", CAT,
     '        return Profiles.supported()\n            .filter { isReal(it) }',
     '        return Profiles.supported()\n            .filter { isReal(it) && it != "com.immomo.momo" }'),
    ("R17 去掉 message 为空停连点/演示的闸门", CAP,
     '        if (profile.message.isEmpty() && !(demoActive && wubaSearchPlannedFor(cfg, profile.pkg))) {',
     '        if (false) {'),
    ("R18 陌陌误进高敏聊赚档", RISK,
     '        "com.huwei.fox",          // 同城夜聊（同源 SDK）\n    )',
     '        "com.huwei.fox",          // 同城夜聊（同源 SDK）\n        "com.immomo.momo",\n    )'),
    ("R19 给陌陌配 send", PROF,
     '    "label": "陌陌",',
     '    "label": "陌陌",\n    "send": [{"by": "text", "value": "发送"}],'),
    ("R20 占位文案写错", PROF,
     '      "请输入消息..."\n    ],',
     '      "请输入消息"\n    ],'),
]


def newline_of(path):
    data = open(path, "rb").read()
    return "\r\n" if b"\r\n" in data else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, VER)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    fails = [ln.strip()[2:] for ln in p.stdout.splitlines() if ln.strip().startswith("✗")]
    return p.returncode, fails


def main():
    dst = tempfile.mkdtemp(prefix="rev_momo_profile_")
    try:
        for rel in REL:
            src = os.path.join(ROOT, rel)
            to = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(src, to)
        for rel in DUMPS:
            src = os.path.join(ROOT, rel)
            if os.path.exists(src):
                to = os.path.join(dst, rel)
                os.makedirs(os.path.dirname(to), exist_ok=True)
                shutil.copyfile(src, to)
        code, red = run(dst)
        print("原样：%s" % ("绿（判据可跑）" if code == 0 else "红 %d 项 —— 判据本身有问题" % len(red)))
        if code != 0:
            for r in red:
                print("   " + r)
            return 1
        misses = 0
        for name, rel, old, new in CASES:
            path = os.path.join(dst, rel)
            nl = newline_of(path)
            orig = open(path, encoding="utf-8").read()
            if old not in orig:
                print("%s → MISS（镜像里找不到要改的那段）" % name)
                misses += 1
                continue
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(orig.replace(old, new, 1))
            try:
                rc2, red2 = run(dst)
                if rc2 != 0 and red2:
                    print("%s → 红 %d 项 ✓（%s）" % (name, len(red2), red2[0][:60]))
                else:
                    print("%s → 仍然绿 ✗（判据没抓到）" % name)
                    misses += 1
            finally:
                with open(path, "w", encoding="utf-8", newline=nl) as f:
                    f.write(orig)
        rc3, _ = run(dst)
        print("全部还原后：%s" % ("绿 ✓" if rc3 == 0 else "红 ✗"))
        if rc3 != 0:
            misses += 1
        return 0 if misses == 0 else 1
    finally:
        shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
