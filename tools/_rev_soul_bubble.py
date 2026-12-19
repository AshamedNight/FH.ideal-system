#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Soul 主页浮签判据的反向验证（临时镜像树）。

  R1  hasEntry 不看当前页（主页没按钮也显示）
  R2  浮签不看 profileChat 配置（所有平台都出现）
  R3  聊天页也显示浮签
  R4  用 TYPE_APPLICATION_OVERLAY（要悬浮窗权限）
  R5  条件不满足也不隐藏
  R6  wake 不合并事件（每个事件重扫）
  R7  浮签里混进坐标点击（越界）
  R8  浮签里出现循环（自动轮转）
  R9  进私聊后不调 greetFromBubble（浮签白点）
  R10 greetFromBubble 退化成普通回复（greetOnly=false）
  R11 generate 没有并发守卫（连点两次跑两轮）
  R12 generateBusy 不复位（点一次永久卡住）
  R13 服务断开不隐藏浮签
  R14 无障碍事件不唤醒浮签
  R15 hide 不撤排着的回调
  R16 不校验目标 App 是否在前台
"""
import os, shutil, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUB = "app/src/main/java/com/autoreply/app/platform/ProfileGreetBubble.kt"
PC = "app/src/main/java/com/autoreply/app/platform/ProfileChat.kt"
IME = "app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt"
CAP = "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"
REL = [BUB, PC, IME, CAP, "app/src/main/AndroidManifest.xml", "tools/verify_soul_bubble.py"]

CASES = [
    ("R1  hasEntry 不看当前页", PC,
     "profile.profileChat.isNotEmpty() && findVisible(root, profile.profileChat) != null",
     "profile.profileChat.isNotEmpty()"),
    ("R2  浮签不看 profileChat 配置", BUB,
     "val need = profile != null && profile.profileChat.isNotEmpty() &&",
     "val need = profile != null &&"),
    ("R3  聊天页也显示浮签", BUB,
     "            !NodeQuery.hasComposer(root, profile) &&\n            !NodeQuery.isChatPage(root, profile) &&\n",
     "            true &&\n"),
    ("R4  用 TYPE_APPLICATION_OVERLAY", BUB,
     "WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,",
     "WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,"),
    ("R5  条件不满足也不隐藏", BUB,
     "        if (!need) {\n            hide(service)\n            return\n        }",
     "        if (!need) return"),
    ("R6  wake 不合并事件", BUB,
     "        if (pending != null) return\n",
     ""),
    ("R7  浮签混进坐标点击", BUB,
     "        busy = true\n",
     "        busy = true\n        com.autoreply.app.platform.TextWriter.tapAt(service, 1f, 1f)\n"),
    ("R8  浮签里出现循环", BUB,
     "        if (busy) return\n        busy = true\n",
     "        while (true) { break }\n        if (busy) return\n        busy = true\n"),
    ("R9  进私聊后不调 greetFromBubble", BUB,
     "                        ime.greetFromBubble()\n",
     "                        Unit\n"),
    ("R10 greetFromBubble 退化成普通回复", IME,
     "        generate(clearFirst = true, greetOnly = true, toast = true)\n",
     "        generate(clearFirst = true, greetOnly = false, toast = true)\n"),
    ("R11 generate 没有并发守卫", IME,
     "        if (generateBusy) {\n",
     "        if (false) {\n"),
    ("R12 generateBusy 不复位", IME,
     "            mainHandler.post {\n                generateBusy = false\n",
     "            mainHandler.post {\n"),
    ("R13 服务断开不隐藏浮签", CAP,
     "    override fun onUnbind(intent: Intent?): Boolean {\n        com.autoreply.app.platform.ProfileGreetBubble.hide(this)\n",
     "    override fun onUnbind(intent: Intent?): Boolean {\n"),
    ("R14 无障碍事件不唤醒浮签", CAP,
     "            com.autoreply.app.platform.ProfileGreetBubble.wake(this)\n",
     ""),
    ("R15 hide 不撤排着的回调", BUB,
     "        pending?.let { mainHandler.removeCallbacks(it) }\n",
     ""),
    ("R16 不校验目标 App 是否在前台", BUB,
     "            (activePkg.isEmpty() || activePkg == pkg) &&\n",
     "            true &&\n"),
]


def newline_of(path):
    data = open(path, "rb").read()
    return "\r\n" if b"\r\n" in data else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_soul_bubble.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("✗")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_soul_bubble_")
    try:
        for rel in REL:
            src = os.path.join(ROOT, rel)
            to = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(src, to)
        code, red = run(dst)
        print("原样：%s" % ("绿（判据可跑）" if code == 0 else "红 %d 项 —— 判据本身有问题" % len(red)))
        if code != 0:
            for r in red: print("   " + r)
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
        if rc3 != 0: misses += 1
        return 0 if misses == 0 else 1
    finally:
        shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
