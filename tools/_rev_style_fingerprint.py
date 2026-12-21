#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""风格指纹判据的反向验证（临时镜像树）。

逐条把 style_fingerprint.py（或 .gitignore）改坏一处 → 跑 verify_style_fingerprint.py
必须变红且输出含 ✗；还原后必须回绿。任何一条「改坏了还绿」都说明判据没咬住。

  R1  关掉同行多说话人拆分（`我：… / 对方：…`）
  R2  [被遮挡] 不再特殊处理
  R3  纯贴纸消息不计入
  R4  p90 分位算错
  R5  单发占比写死 100
  R6  最长连发写死 1
  R7  不算回复间隔
  R8  人设分段线不切人设
  R9  six.q_pct 被覆盖（不再和 voice_profile 一致）
  R10 高频片段永远返回空
  R11 句首口头禅永远返回空
  R12 句尾语气词占比写死 0
  R13 带语气词消息占比写死 0（打分分项失效）
  R14 贴纸占比写死 0
  R15 指纹里塞进整句原文（泄漏）
  R16 AI 腔词识别关掉
  R17 AI 腔降权倍率改回 1.0
  R18 语料里没有的标点习惯不再扣分
  R19 句长分项写死 1.0
  R20 重排改成升序
  R21 无标点收尾占比写死 0
  R22 --score 参数改名
  R23 .gitignore 不再忽略 /corpus/
"""

import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SF = "tools/style_fingerprint.py"
VP = "tools/voice_profile.py"
VER = "tools/verify_style_fingerprint.py"
GI = ".gitignore"
MIRROR = [SF, VP, VER, GI]

CASES = [
    ("R1 关掉同行多说话人拆分", SF,
     'RE_INLINE_SPLIT = re.compile(r"\\s+/\\s+(?=(?:对方|我)[：:])")',
     'RE_INLINE_SPLIT = re.compile(r"@@never@@")'),
    ("R2 [被遮挡] 不再特殊处理", SF,
     'if any(h in tok for h in HIDE_MARKS):',
     'if False:'),
    ("R3 纯贴纸消息不计入", SF,
     'sticker_only = sum(1 for tx, st in raw_msgs if not tx and st)',
     'sticker_only = 0'),
    ("R4 p90 分位算错", SF,
     '"p90": _rank(s, 0.9),',
     '"p90": s[0],'),
    ("R5 单发占比写死 100", SF,
     '"single_pct": _pct(sum(1 for r in runs if r == 1), n),',
     '"single_pct": 100.0,'),
    ("R6 最长连发写死 1", SF,
     '"max_run": max(runs),',
     '"max_run": 1,'),
    ("R7 不算回复间隔", SF,
     'if 0 <= d <= 360:',
     'if False:'),
    ("R8 人设分段线不切人设", SF,
     'cur_persona = m.group(1).strip()',
     'cur_persona = None'),
    ("R9 six.q_pct 被覆盖", SF,
     'six["len_p25"] = ln["p25"]',
     'six["q_pct"] = 0.0'),
    ("R10 高频片段永远返回空", SF,
     'return [[g, c] for g, c in keep[:top]]',
     'return []'),
    ("R11 句首口头禅永远返回空", SF,
     'return {"top": [[w, c] for w, c in top if c > 0]}',
     'return {"top": []}'),
    ("R12 句尾语气词占比写死 0", SF,
     '"end_pct": _pct(end_hits, n),',
     '"end_pct": 0.0,'),
    ("R13 带语气词消息占比写死 0", SF,
     '"msg_pct": _pct(msg_hits, n),',
     '"msg_pct": 0.0,'),
    ("R14 贴纸占比写死 0", SF,
     '"sticker_pct": _pct(sticker_hits, total),',
     '"sticker_pct": 0.0,'),
    ("R15 指纹里塞进整句原文", SF,
     '        "persona": persona,\n',
     '        "persona": persona,\n        "leak": texts,\n'),
    ("R16 AI 腔词识别关掉", SF,
     'ai = [w for w in AI_PHRASES if w in s]',
     'ai = []'),
    ("R17 AI 腔降权倍率改回 1.0", SF,
     'raw *= 0.75',
     'raw *= 1.0'),
    ("R18 没有的标点习惯不再扣分", SF,
     'return 0.0  # 语料里几乎不用的习惯，候选用了就是明显不像',
     'return 1.0'),
    ("R19 句长分项写死 1.0", SF,
     'p_len = math.exp(-0.5 * ((L - med) / float(iqr)) ** 2)',
     'p_len = 1.0'),
    ("R20 重排改成升序", SF,
     'scored.sort(key=lambda x: (-x[0], x[1]))',
     'scored.sort(key=lambda x: (x[0], x[1]))'),
    ("R21 无标点收尾占比写死 0", SF,
     '"no_end_punct_pct": _pct(no_end, n),',
     '"no_end_punct_pct": 0.0,'),
    ("R22 --score 参数改名", SF,
     'ap.add_argument("--score"',
     'ap.add_argument("--sc"'),
    ("R23 .gitignore 不再忽略 /corpus/", GI,
     '\n/corpus/\n',
     '\n'),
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
    dst = tempfile.mkdtemp(prefix="rev_style_fp_")
    try:
        for rel in MIRROR:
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
                    print("%s → 红 %d 项 ✓（%s）" % (name, len(red2), red2[0][:56]))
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
