#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""评测集判据的反向验证（临时镜像树，不含真实语料）。

逐条把 style_eval.py 改坏一处 → 跑 verify_style_eval.py 必须变红且输出含 ✗；
还原后必须回绿。全部用例靠合成语料/静态检查触发，不需要 素材/。

  R1  对方末句洗完变空时仍切题（context 不一定以对方文字结尾）
  R2  纯贴纸回复也收进 reply
  R3  context 不再截到最近 12 条
  R4  overlap 永远 False
  R5  id 不带会话号（跨会话撞车）
  R6  context 顺序反过来
  R7  草稿不按换行拆多条
  R8  avg_len 算成最长一条
  R9  AI 腔命中数写死 0
  R10 问句占比写死 0
  R11 带语气词占比写死 0
  R12 score_item 把 real / draft 写反
  R13 达标判断恒真（pass_pct 永远 100）
  R14 heldout 不拆（等于全部）
  R15 未知 id 不报错
  R16 重复 id 不报错（后写覆盖）
  R17 txt 行数对不上默默截断
  R18 草稿文件不存在不先报错
  R19 template 导出丢掉 context
  R20 load_items 把 EVAL_DIR 根下的草稿也当题集
  R21 草稿缺 draft 时不再兼容 text/reply 键
  R22 SETS_DIR 不再指向 sets 子目录
  R23 题集写到 corpus 之外
  R24 baseline 子命令改名
"""

import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SE = "tools/style_eval.py"
SF = "tools/style_fingerprint.py"
VP = "tools/voice_profile.py"
VER = "tools/verify_style_eval.py"
GI = ".gitignore"
MIRROR = [SE, SF, VP, VER, GI]

CASES = [
    ("R1 对方末句洗完变空仍切题", SE,
     'if ctx and reply and ctx[-1]["role"] == REAL:',
     'if ctx and reply:'),
    ("R2 纯贴纸回复也收进 reply", SE,
     '                    if txt:\n                        reply.append(txt)',
     '                    if True:\n                        reply.append(txt)'),
    ("R3 context 不再截断", SE,
     'if len(ctx) > CONTEXT_TURNS:',
     'if False:'),
    ("R4 overlap 永远 False", SE,
     'overlap = any(len(r) >= MIN_OVERLAP_LEN and r in sample_set for r in p["reply"])',
     'overlap = False'),
    ("R5 id 不带会话号", SE,
     '"id": "%s#s%02d#t%02d" % (persona, p["session"] + 1, p["turn"] + 1),',
     '"id": "%s#t%02d" % (persona, p["turn"] + 1),'),
    ("R6 context 顺序反过来", SE,
     'ctx.append({"role": t.get("role"), "text": txt})',
     'ctx.insert(0, {"role": t.get("role"), "text": txt})'),
    ("R7 草稿不按换行拆", SE,
     'return [x.strip() for x in (draft or "").splitlines() if x.strip()]',
     'return [draft.strip()] if (draft or "").strip() else []'),
    ("R8 avg_len 算成最长一条", SE,
     '"avg_len": round(sum(lens) / float(len(lens)), 2),',
     '"avg_len": max(lens),'),
    ("R9 AI 腔命中数写死 0", SE,
     '"ai_hits": sum(len(s["ai"]) for s in scores),',
     '"ai_hits": 0,'),
    ("R10 问句占比写死 0", SE,
     'qs = [1 if vp.six_dims([m])["q_pct"] > 0 else 0 for m in msgs]',
     'qs = [0 for m in msgs]'),
    ("R11 带语气词占比写死 0", SE,
     'pas = [1 if any(w in m for w in vp.MOOD_WORDS) else 0 for m in msgs]',
     'pas = [0 for m in msgs]'),
    ("R12 real / draft 写反", SE,
     '"real": real, "draft": draft, "has_draft": draft["n_msgs"] > 0}',
     '"real": draft, "draft": real, "has_draft": draft["n_msgs"] > 0}'),
    ("R13 达标判断恒真", SE,
     'if ok_len and ok_score and r["draft"]["ai_hits"] == 0:',
     'if True:'),
    ("R14 heldout 不拆", SE,
     '"heldout": _agg([r for r in rows if not r.get("overlap")]),',
     '"heldout": _agg(rows),'),
    ("R15 未知 id 不报错", SE,
     'if iid not in known:',
     'if False:'),
    ("R16 重复 id 不报错", SE,
     'if iid in out:\n                raise SystemExit("草稿文件里 id 重复：%s" % iid)',
     'if False:\n                raise SystemExit("草稿文件里 id 重复：%s" % iid)'),
    ("R17 txt 行数对不上截断", SE,
     'if len(lines) != len(all_items):',
     'if False:'),
    ("R18 草稿不存在不先报错", SE,
     'if not os.path.exists(path):\n        raise SystemExit("草稿文件不存在：%s" % path)',
     'if False:\n        raise SystemExit("草稿文件不存在：%s" % path)'),
    ("R19 template 丢掉 context", SE,
     '"context": it["context"], "draft": ""}',
     '"persona": it["persona"], "draft": ""}'),
    ("R20 load_items 读到 EVAL_DIR 根", SE,
     'for p in sorted(glob.glob(os.path.join(SETS_DIR, "*.jsonl"))):',
     'for p in sorted(glob.glob(os.path.join(EVAL_DIR, "*.jsonl"))):'),
    ("R21 草稿缺 draft 不兼容 text 键", SE,
     'd = obj.get("reply", obj.get("text", ""))',
     'd = ""'),
    ("R22 SETS_DIR 不指向 sets", SE,
     'SETS_DIR = os.path.join(EVAL_DIR, "sets")',
     'SETS_DIR = EVAL_DIR'),
    ("R23 题集写到 corpus 之外", SE,
     'EVAL_DIR = os.path.join(ROOT, "corpus", "eval")',
     'EVAL_DIR = os.path.join(ROOT, "eval_out")'),
    ("R24 baseline 子命令改名", SE,
     'sub.add_parser("baseline"',
     'sub.add_parser("base"'),
]


def newline_of(path):
    data = open(path, "rb").read()
    return "\r\n" if b"\r\n" in data else "\n"


def run(dst):
    p = subprocess.run([sys.executable, os.path.join(dst, VER)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       cwd=dst)
    fails = [ln.strip()[2:] for ln in p.stdout.splitlines() if ln.strip().startswith("✗")]
    return p.returncode, fails, p.stdout + p.stderr


def main():
    dst = tempfile.mkdtemp(prefix="rev_style_eval_")
    try:
        for rel in MIRROR:
            src = os.path.join(ROOT, rel)
            to = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copyfile(src, to)
        code, red, out = run(dst)
        print("原样：%s" % ("绿（判据可跑）" if code == 0 else "红 %d 项 —— 判据本身有问题" % len(red)))
        if code != 0:
            for r in red:
                print("   " + r)
            if not red:
                print(out[-800:])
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
                rc2, red2, out2 = run(dst)
                if rc2 != 0 and red2:
                    print("%s → 红 %d 项 ✓（%s）" % (name, len(red2), red2[0][:56]))
                else:
                    print("%s → 仍然绿 ✗（判据没抓到，rc=%s）" % (name, rc2))
                    if not red2:
                        print("   " + out2[-300:].replace("\n", " | "))
                    misses += 1
            finally:
                with open(path, "w", encoding="utf-8", newline=nl) as f:
                    f.write(orig)
        rc3, _, _ = run(dst)
        print("全部还原后：%s" % ("绿 ✓" if rc3 == 0 else "红 ✗"))
        if rc3 != 0:
            misses += 1
        return 0 if misses == 0 else 1
    finally:
        shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
