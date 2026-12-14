#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「发送键被自己的键盘挡住」判据的反向验证。

在**临时镜像树**里跑，不原地改真文件。每一处都改回"看起来能跑、其实退回空点"的写法。
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL = [
    ("tools/verify_keyboard_cover.py", None),
    ("app/src/main/java/com/autoreply/app/capture/CaptureService.kt", None),
    ("app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt", None),
]
CS = "app/src/main/java/com/autoreply/app/capture/CaptureService.kt"
IME = "app/src/main/java/com/autoreply/app/ime/AutoReplyImeService.kt"

CASES = [
    # ── 遮挡判据整条退回"照点"：连点三次空，日志全绿 ──
    ("K1 不判遮挡（退回照点）",
     CS,
     "            val covered = target.node == null && imeTop > 0 && target.y >= imeTop\n",
     "            val covered = false\n"),

    # 树里那个方块也判遮挡 → ACTION_CLICK 本来不经过屏幕，白停一次
    ("K2 节点点击也算被挡",
     CS,
     "            val covered = target.node == null && imeTop > 0 && target.y >= imeTop\n",
     "            val covered = imeTop > 0 && target.y >= imeTop\n"),

    # 量不到面板时也当成被挡 → panelTopY 恒 -1 的机型上整条发送链停摆
    ("K3 量不到面板也判遮挡",
     CS,
     "            val covered = target.node == null && imeTop > 0 && target.y >= imeTop\n",
     "            val covered = target.node == null && target.y >= imeTop\n"),

    # 遮挡分支里还去 tapAt → 那一手正是被键盘吃掉的那一下
    ("K4 遮挡分支仍去点坐标",
     CS,
     '                    how = "改用输入法的「发送」动作（落点在我们自己的键盘上）"\n',
     '                    com.autoreply.app.platform.TextWriter.tapAt(this, target.x, target.y)\n'
     '                    how = "改用输入法的「发送」动作（落点在我们自己的键盘上）"\n'),

    # 「点发送」那行丢面板顶 y → 事后分不清「量错了」和「被挡住了」
    ("K5 点发送那行不写面板顶 y",
     CS,
     '                    "｜输入法面板顶 y=$imeTop"\n',
     '                    ""\n'),

    # 只认 SEND（回到 2026-12-13 之前的判据）→ 声明 GO/DONE 的平台一律判「点不动」
    ("K6 只认 actionSend",
     IME,
     "        return editorAction == EditorInfo.IME_ACTION_SEND ||\n"
     "            editorAction == EditorInfo.IME_ACTION_GO ||\n"
     "            editorAction == EditorInfo.IME_ACTION_DONE\n",
     "        return editorAction == EditorInfo.IME_ACTION_SEND\n"),

    # 又硬写 SEND → 平台声明的 GO/DONE 上，按下去的键不是它认的那个
    ("K7 硬写 SEND",
     IME,
     "        val act = editorAction\n"
     "        return runCatching { ic.performEditorAction(act) }.getOrDefault(false)\n",
     "        return runCatching { ic.performEditorAction(EditorInfo.IME_ACTION_SEND) }.getOrDefault(false)\n"),

    # 多行框也替他按回车 → 草稿被换行改坏
    ("K8 多行框也发",
     IME,
     "        if (inputMultiline) return false\n",
     "        if (false) return false\n"),

    # 删掉「收起自己的面板再点一次」这一档 → 退回「编辑器动作不通就停」
    ("K10 不收面板就停",
     CS,
     "                } else if (imeSvc != null && !demoHidImeForSend && imeSvc.hidePanel()) {\n",
     "                } else if (false) {\n"),

    # 收面板不限次数 → 收→判挡→再收，无限重排，界面永远在转
    ("K11 收面板不限次（死循环闸被拆）",
     CS,
     "                } else if (imeSvc != null && !demoHidImeForSend && imeSvc.hidePanel()) {\n",
     "                } else if (imeSvc != null && imeSvc.hidePanel()) {\n"),

    # 收起面板后不重排 → 面板收了但没人去点，用户看到的是「停了」
    ("K12 收了面板却不重排",
     CS,
     "                    armDemoSend(attempt, 500L)\n",
     "                    return\n"),

    # 键盘收起后不清位置 → 拿旧 y 当证据，下一次误判成被挡
    ("K9 面板收起后不清位置",
     IME,
     "        // 键盘收起来了，这个 y 已经没有意义：留着会让下一次判断拿旧位置当证据。\n"
     "        imePanelTop = -1\n"
     "        imePanelBottom = -1\n",
     "        // （反向：收起后不清）\n"),
]


def newline_of(path):
    with open(path, "rb") as f:
        raw = f.read()
    return "\r\n" if b"\r\n" in raw else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, "tools", "verify_keyboard_cover.py")],
                       capture_output=True, text=True, encoding="utf-8")
    out = (p.stdout or "") + (p.stderr or "")
    red = [l.strip() for l in out.splitlines() if l.strip().startswith("FAIL")]
    return p.returncode, red


def main():
    dst = tempfile.mkdtemp(prefix="rev_kb_cover_")
    try:
        for rel, _ in REL:
            src = os.path.join(ROOT, rel)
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
    raise SystemExit(main())
