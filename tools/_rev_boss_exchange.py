#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「交换微信」判据的反向验证（2026-12-14）。

在**临时镜像树**里跑，不原地改真文件。每一处都改回"看起来能跑、其实是替你乱点"的写法。

B1 同意按钮改成按文案找 —— 同卡片里「拒绝」文案一模一样，点错就是替人拒绝
B2 同意按钮指向「拒绝」的 id —— 同上，而且是最直接的一种
B3 少了弹窗标题 —— 「确认」这两个字在 BOSS 里到处都有（投递/改简历/付款）
B4 NodeQuery 里不核对标题了 —— 配置写着、代码不用，等于没有这道闸
B5 把交换这一步从"发完之后"挪走 —— 没发出去的会话也会被换微信
B6 少了"一个会话只动一次" —— 派发成功但界面没反应时会点第二下，发两份申请
B7 少了演示闸 —— 平时填草稿也会顺手把微信号换出去
B8 代码里出现「拒绝」 —— 替人拒绝比替人同意伤人得多
B9 少了包名硬闸 —— 别的平台上长得一样的「同意」也会被点
B10 开关改成单参 feature —— 任何平台都算开着，等于整套功能四处生效
B11 「确认」那一拍不查作用域 —— 1.2 秒内切到别的应用，会去收拾别人的弹窗
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PROF = "app/src/main/assets/profiles.json"
NQ = "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt"
CS = "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"

COPY = [
    "tools/verify_platform_profiles.py",
    "tools/verify_send_anchor.py",
    "tools/verify_dump_profile.py",
    PROF,
    NQ,
    CS,
    "app/src/main/java/com/autoreply/app/platform/Selector.kt",
]

CASES = [
    ("B1 同意按钮改成按文案找（会点到「拒绝」）",
     PROF,
     '''    "exchangeAccept": [
      {
        "by": "viewId",
        "value": "tv_dialog_btn_right"
      }
    ],''',
     '''    "exchangeAccept": [
      {
        "by": "text",
        "value": "同意"
      }
    ],'''),

    ("B2 同意按钮指向「拒绝」的 id",
     PROF,
     '"value": "tv_dialog_btn_right"',
     '"value": "tv_dialog_btn_left"'),

    ("B3 少了弹窗标题（确认会按到别处）",
     PROF,
     '''    "exchangeConfirmHint": [
      "确定与对方交换微信吗"
    ],''',
     '''    "exchangeConfirmHint": [],'''),

    ("B4 NodeQuery 里不核对弹窗标题",
     NQ,
     "        if (!containsAnyText(root, profile.exchangeConfirmHint)) return null\n",
     ""),

    ("B5 交换这一步不再挂在「发完之后」",
     CS,
     "        if (demoExchangeStep()) return\n",
     ""),

    ("B6 少了「一个会话只动一次」",
     CS,
     "        if (peer.isNotEmpty() && exchangeDonePeer == peer) return false\n",
     ""),

    ("B7 少了演示闸（平时也会替你换微信）",
     CS,
     "    private fun demoExchangeStep(): Boolean {\n        if (!demoActive) return false\n",
     "    private fun demoExchangeStep(): Boolean {\n        if (false) return false\n"),

    ("B8 代码里出现「拒绝」",
     CS,
     'logAuto("演示：点了顶部「换微信」，等弹窗出来再点「确认」")',
     'logAuto("演示：点了顶部「拒绝」，等弹窗出来再点「确认」")'),

    # 2026-12-14 晚补：作用域。用户要求"BOSS 这一套只对 BOSS 生效，
    # 不开限制的话哪怕把包名填进「目标应用」也不可以用"。
    ("B9 少了包名硬闸（别的平台的「同意」也会被点）",
     CS,
     "        if (!Feature.EXCHANGE_ASK.appliesTo(pkg)) return false\n",
     ""),

    ("B10 开关改成单参 feature（任何平台都算开着）",
     CS,
     "        val acceptOn = cfg.featureOn(Feature.EXCHANGE_ACCEPT, pkg)\n"
     "        val askOn = cfg.featureOn(Feature.EXCHANGE_ASK, pkg)\n",
     "        val acceptOn = cfg.feature(Feature.EXCHANGE_ACCEPT)\n"
     "        val askOn = cfg.feature(Feature.EXCHANGE_ASK)\n"),

    ("B11 「确认」那一拍不再查作用域（1.2 秒后可能已在别的应用里）",
     CS,
     "        val profile = if (pkg != null && Feature.EXCHANGE_ASK.appliesTo(pkg)) {\n"
     "            Profiles.forPackage(pkg)\n"
     "        } else null\n",
     "        val profile = pkg?.let { Profiles.forPackage(it) }\n"),
]


def newline_of(p):
    with open(p, "rb") as f:
        return "\r\n" if b"\r\n" in f.read() else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_platform_profiles.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_boss_exchange_")
    try:
        for rel in COPY:
            src = os.path.join(ROOT, rel)
            to = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(src, to)
        # verify_platform_profiles 会 import 链上的其它工具模块（verify_send_anchor →
        # verify_assistant_greeting …）。少一个就是 ModuleNotFoundError，
        # 而那种红很容易被当成判据咬住了——所以要整目录拷过去。
        for name in os.listdir(os.path.join(ROOT, "tools")):
            if name.endswith(".py") and name not in COPY:
                shutil.copyfile(os.path.join(ROOT, "tools", name),
                                os.path.join(dst, "tools", name))
        # 判据要读真机 dump（它证明"字段不是猜的"），镜像里必须带上
        os.makedirs(os.path.join(dst, "dumps"), exist_ok=True)
        for name in os.listdir(os.path.join(ROOT, "dumps")):
            if name.endswith(".txt"):
                shutil.copyfile(os.path.join(ROOT, "dumps", name),
                                os.path.join(dst, "dumps", name))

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
            with open(path, encoding="utf-8") as f:
                s = f.read()
            if old not in s:
                print("%s → MISS（镜像里找不到要改的那段）" % name)
                misses += 1
                continue
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(s.replace(old, new, 1))
            code, red = run(dst)
            hit = code != 0 and red
            print("%s → %s%s" % (name, "✓ 变红" if hit else "✗ 仍然绿（判据没咬住）",
                                 ("：" + red[0]) if red else ""))
            if not hit:
                misses += 1
            with open(path, "w", encoding="utf-8", newline=nl) as f:
                f.write(s)

        code, red = run(dst)
        print("\n全部还原后复跑：%s" % ("通过" if code == 0 else "仍有 %d 项红" % len(red)))
        return 1 if (code != 0 or misses) else 0
    finally:
        shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
