#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""评测集脚本（tools/style_eval.py）的判据。

为什么需要：评测集是「改人设/换模型/加候选重排到底有没有变好」的尺子，尺子自己得准：
  - 切题只收「对方说完 → 我连续回了一串」的题，context 以对方结尾、纯贴纸/打码不进；
  - 题 id 稳定且唯一（同一份语料跑两次一样）；
  - overlap 标得对：reply 有原句在提示词样板里出现过的，单独分组，别冒充没见过的题；
  - 打分复用 style_fingerprint.score_text / voice_profile 口径，不复制第二份实现；
  - 草稿文件未知 id / 重复 id / txt 行数对不上要直接报错，不默默截断；
  - 题集只写本地 corpus/eval/sets/（/corpus/ 已 gitignore），且不调模型、不联网。

真实语料在 .gitignore 里，CI 上可能没有：第【5】节本机没有素材就跳过；前四节用合成语料自证。
"""

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SE_PATH = os.path.join(ROOT, "tools", "style_eval.py")
SF_PATH = os.path.join(ROOT, "tools", "style_fingerprint.py")
VP_PATH = os.path.join(ROOT, "tools", "voice_profile.py")
fails, oks = [], []


def check(cond, msg):
    if cond:
        oks.append(msg)
        print("  ✓ " + msg)
    else:
        fails.append(msg)
        print("  ✗ " + msg)


def read(p):
    with io.open(p, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


vp = load_mod("vp_eval", VP_PATH)
sf = load_mod("sf_eval", SF_PATH)
se = load_mod("se_eval", SE_PATH)
src = read(SE_PATH)

# ---------------------------------------------------------------- 1 静态契约
print("【1】静态契约：确定性 / 不联网 / 复用指纹口径 / 题集不入库")
check("import style_fingerprint as sf" in src and "sf.score_text(" in src and "sf.build_fingerprint" not in src,
      "打分直接调 style_fingerprint.score_text（不复制第二份打分实现）")
check("import voice_profile as vp" in src and "vp.six_dims(" in src and "vp.klen(" in src and "vp.MOOD_WORDS" in src,
      "句长/问句/语气词口径直接复用 voice_profile")
for bad in ("requests", "urllib", "http.client", "openai", "socket", "subprocess"):
    check(bad not in src, "不依赖 %s（不联网、不调模型）" % bad)
for bad in ("random", "time.time", "datetime", "uuid", "time_ns"):
    check(bad not in src, "不用 %s（同一份语料/草稿跑两次一样）" % bad)
check('os.path.join(ROOT, "corpus", "eval")' in src and 'SETS_DIR = os.environ.get("EVAL_SETS_DIR") or os.path.join(EVAL_DIR, "sets")' in src,
      "题集落盘只在 corpus/eval/sets/（草稿/模板/报告在 corpus/eval/ 根，不会混成题集）；EVAL_SETS_DIR 只作补充题集的显式覆盖")
check("/corpus/" in read(os.path.join(ROOT, ".gitignore")),
      ".gitignore 已忽略 /corpus/（题集含真实原句，不入库）")
check("PASS_SCORE_RATIO = 0.85" in src and "PASS_LEN_TOL = 0.5" in src,
      "达标参考线写死为常量（改阈值是一次显式改动）")
h = subprocess.run([sys.executable, SE_PATH, "--help"], capture_output=True,
                   text=True, encoding="utf-8", errors="replace")
for flag in ("build", "baseline", "template", "score"):
    check(flag in h.stdout, "CLI 提供子命令 %s" % flag)
check(h.returncode == 0, "--help 正常退出")

# ---------------------------------------------------------------- 2 切题（合成语料）
print("【2】切题：只收「对方说完 → 我连发一串」；context 截断；贴纸不进；overlap 标注")
SYN = """# 合成语料：只用于判据，不是真人
[2026年1月1日 10:00 开场]
对方：你好
我：你好呀
我：你多大呀？
对方：我30了
我：我靠，你才30呀
我：哈哈
[2026年1月1日 11:00 第二段]
对方：在吗
我：[捂脸哭×3]
我：咋啦
"""
segs = sf.parse_corpus_text(SYN)
sessions = segs[0][1]
items = se.build_items("合成人设", sessions, samples=["我靠，你才30呀"])
check(len(items) == 3, "两段语料切出 3 道题（开场 2 + 第二段 1）：%d" % len(items))
i1, i2, i3 = items
check(i1["context"] == [{"role": "对方", "text": "你好"}],
      "第 1 题 context 就是对方那句「你好」")
check(i1["context"][-1]["role"] == "对方" and all(x["context"][-1]["role"] == "对方" for x in items),
      "每道题 context 都以对方结尾（不会拿自己上一轮的话当输入）")
check(i1["reply"] == ["你好呀", "你多大呀？"],
      "reply 是这轮连发的一串，按原顺序：%s" % i1["reply"])
check([x["text"] for x in i2["context"]] == ["你好", "你好呀", "你多大呀？", "我30了"],
      "第 2 题 context 带完整前文（含我方之前说的两句）")
check(i3["context"] == [{"role": "对方", "text": "在吗"}] and i3["reply"] == ["咋啦"],
      "第二段独立切题；纯贴纸 `[捂脸哭×3]` 不进 reply")
check([x["id"] for x in items] == ["合成人设#s01#t02", "合成人设#s01#t05", "合成人设#s02#t02"],
      "id 稳定带会话/轮次：%s" % [x["id"] for x in items])
check(len({x["id"] for x in items}) == 3, "id 在题集里唯一")
check([x["overlap"] for x in items] == [False, True, False],
      "只有原样出现在提示词样板里的那题标 overlap（第 2 题含「我靠，你才30呀」）")
again = se.build_items("合成人设", sf.parse_corpus_text(SYN)[0][1], samples=["我靠，你才30呀"])
check(json.dumps(again, ensure_ascii=False) == json.dumps(items, ensure_ascii=False),
      "同一份语料切两次完全一样（确定性）")

# 长会话：20 轮一问一答，最后一题 context 只留 CONTEXT_TURNS 条
long_turns = []
for k in range(20):
    long_turns.append({"role": "对方", "raw": "问%d" % k, "ts": None})
    long_turns.append({"role": "我", "raw": "答%d" % k, "ts": None})
long_sessions = [{"label": "长", "turns": long_turns}]
litems = se.build_items("长会话", long_sessions, samples=[])
last = litems[-1]
check(len(last["context"]) == se.CONTEXT_TURNS == 12,
      "长会话最后一题 context 截到最近 %d 条" % se.CONTEXT_TURNS)
check(last["context"][-1]["text"] == "问19" and last["context"][0]["text"] == "答13",
      "截断是留最近 12 条（答13…问19），不是留开头")
check(last["context_trimmed"] > 0 and litems[0]["context_trimmed"] == 0,
      "context_trimmed 记录丢了多少条（首题 0、末题 >0）")

# 只有我方发、没有对方前文 → 不收
only_mine = [{"label": "x", "turns": [{"role": "我", "raw": "在吗"}, {"role": "我", "raw": "你好"}]}]
check(se.build_items("无人", only_mine, samples=[]) == [],
      "没有对方前文的我的消息不切题（不是回复）")
# 贴纸-only 回复整轮不收
sticker_only = [{"label": "x", "turns": [{"role": "对方", "raw": "在吗"}, {"role": "我", "raw": "[捂脸哭×3]"}]}]
check(se.build_items("贴纸", sticker_only, samples=[]) == [],
      "我整轮只回了贴纸 → 没有可评的文字，不切题")
# 对方最后一句是纯贴纸 → 洗完 context 停在我方上一句，这种题不收
sticker_ctx = [{"label": "x", "turns": [
    {"role": "对方", "raw": "你好"}, {"role": "我", "raw": "嗯"},
    {"role": "对方", "raw": "[表情]"}, {"role": "我", "raw": "咋啦"}]}]
sc_items = se.build_items("贴纸上下文", sticker_ctx, samples=[])
check(len(sc_items) == 1 and sc_items[0]["reply"] == ["嗯"],
      "对方最后一句是纯贴纸 → 不切这一题（保证 context 以对方文字结尾）")

# ---------------------------------------------------------------- 3 打分/汇总复算
print("【3】打分与汇总：指标口径、AI 腔降权、达标线、三组拆分")
synfp = sf.build_fingerprint("合成人设", [{"path": "syn.txt", "sessions": sessions}])
m = se.msg_metrics(synfp, ["你好呀", "你多大呀？"])
check(m["n_msgs"] == 2 and abs(m["avg_len"] - 4.0) < 0.01 and m["q_pct"] == 50.0
      and m["particle_pct"] == 100.0 and m["ai_hits"] == 0,
      "msg_metrics：2 条、均长 4.0、问句 50%%、带语气词 100%%：%s" % m)
check(se.split_draft("甲\n乙\n\n 丙 ") == ["甲", "乙", "丙"],
      "草稿按换行拆成多条（空行/首尾空白去掉）")
bad = "您好，请问您今天过得怎么样呢？我很高兴认识你。"
row_same = se.score_item(synfp, i1, "\n".join(i1["reply"]))
row_ai = se.score_item(synfp, i1, bad)
check(row_same["draft"]["avg_score"] == row_same["real"]["avg_score"]
      and row_same["draft"]["avg_len"] == row_same["real"]["avg_len"],
      "草稿 = 真实回复 → 分数/句长完全一致（尺子自洽）")
check(row_ai["draft"]["ai_hits"] >= 2 and row_ai["draft"]["avg_score"] < row_same["real"]["avg_score"] - 15,
      "AI 腔长句：命中 AI 词 %d 个且分明显更低（%.1f < %.1f）"
      % (row_ai["draft"]["ai_hits"], row_ai["draft"]["avg_score"], row_same["real"]["avg_score"]))
check(se.score_item(synfp, i1, "   \n ")["has_draft"] is False,
      "空草稿 has_draft=False（不参与汇总，也不会拉低平均分）")

rows = [row_same, dict(row_ai, overlap=True)]
s = se.summarize(rows)
check(s["all"]["n"] == 2 and s["heldout"]["n"] == 1 and s["overlap"]["n"] == 1,
      "汇总拆成 全部 2 / 未见 1 / 见过 1")
check(abs(s["all"]["pass_pct"] - 50.0) < 0.01 and s["all"]["ai_msgs"] == 1,
      "达标率复算：一条原样(过) + 一条 AI 长句(不过) = 50%%、AI 条数 1")
check(s["all"]["score_ratio"] < 1.0 and s["all"]["draft_len"] > s["all"]["real_len"],
      "汇总比值方向正确（草稿分更低、句长更长）")
check(se.summarize([se.score_item(synfp, i1, "")])["all"]["n"] == 0,
      "全是空草稿时汇总 n=0（不除零）")
check(set(s["by_persona"]) == {"合成人设"}, "按人设分组保留 persona 键")

# ---------------------------------------------------------------- 4 草稿读取 / CLI
print("【4】草稿读取与 CLI：未知 id / 重复 id / txt 行数对不上都报错；模板/打分跑通")
tmp = tempfile.mkdtemp(prefix="se_test_")
old_eval, old_sets, old_out = se.EVAL_DIR, se.SETS_DIR, se.sf.OUT_DIR
try:
    se.EVAL_DIR = tmp
    se.SETS_DIR = os.path.join(tmp, "sets")
    # style_eval 里 import 的是独立模块对象 style_fingerprint，要改它的 OUT_DIR
    se.sf.OUT_DIR = os.path.join(tmp, "fp")
    se.write_items("合成人设", items)
    se.sf.write_fingerprint(synfp)
    got = se.load_items()
    check(list(got) == ["合成人设"] and len(got["合成人设"]) == 3,
          "write_items/load_items 往返：sets/ 下 3 题读回")
    # 在 corpus/eval 根放一个草稿文件，不应被 load_items 当成题集
    with open(os.path.join(tmp, "drafts-x.jsonl"), "w", encoding="utf-8") as f:
        f.write('{"id":"x","draft":"y"}\n')
    check(len(se.load_items()["合成人设"]) == 3, "corpus/eval 根下的草稿文件不会被 load_items 误当题集")

    allit = se.flatten(se.load_items())
    jl = os.path.join(tmp, "d.jsonl")
    with open(jl, "w", encoding="utf-8") as f:
        f.write(json.dumps({"id": allit[0]["id"], "draft": "你好呀\n你多大呀？"}, ensure_ascii=False) + "\n")
        f.write(json.dumps({"id": allit[1]["id"], "text": "我靠，你才30呀"}, ensure_ascii=False) + "\n")
    d = se.read_drafts(jl, allit)
    check(d[allit[0]["id"]] == "你好呀\n你多大呀？" and d[allit[1]["id"]] == "我靠，你才30呀",
          "JSONL 草稿按 id 对上；draft 缺省时兼容 text/reply 键")

    bad_files = {
        "未知 id": '{"id":"合成人设#s99#t99","draft":"x"}\n',
        "重复 id": (json.dumps({"id": allit[0]["id"], "draft": "a"}) + "\n"
                  + json.dumps({"id": allit[0]["id"], "draft": "b"}) + "\n"),
        "坏 JSON": '{id:oops}\n',
        "缺 id": '{"draft":"x"}\n',
    }
    for label, body in bad_files.items():
        p = os.path.join(tmp, "b.jsonl")
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)
        raised = False
        try:
            se.read_drafts(p, allit)
        except SystemExit:
            raised = True
        check(raised, "草稿文件%s → 直接报错（不默默跳过）" % label)

    tx = os.path.join(tmp, "d.txt")
    with open(tx, "w", encoding="utf-8", newline="\r\n") as f:
        f.write("你好呀\n\n咋啦\n")
    d = se.read_drafts(tx, allit)
    check(d[allit[0]["id"]] == "你好呀" and d[allit[1]["id"]] == "" and d[allit[2]["id"]] == "咋啦",
          "txt 草稿按顺序对齐，CRLF 不串行、空行表示这题没填")
    with open(tx, "w", encoding="utf-8") as f:
        f.write("你好呀\n咋啦\n")
    raised = False
    try:
        se.read_drafts(tx, allit)
    except SystemExit:
        raised = True
    check(raised, "txt 行数(2) ≠ 题数(3) → 报错（不 zip 截断）")

    # CLI 全流程（在临时目录里跑，不碰真实 corpus/eval）
    tpl = os.path.join(tmp, "tpl.jsonl")
    rc = se.main(["template", "--out", tpl])
    lines = [json.loads(x) for x in read(tpl).splitlines() if x.strip()]
    check(rc == 0 and len(lines) == 3 and all("context" in x and x["draft"] == "" for x in lines),
          "CLI template：3 题模板带 id/persona/context、draft 留空")
    jl2 = os.path.join(tmp, "d2.jsonl")
    with open(jl2, "w", encoding="utf-8") as f:
        for k, it in enumerate(items):
            f.write(json.dumps({"id": it["id"], "draft": "\n".join(it["reply"]) if k < 2 else bad},
                               ensure_ascii=False) + "\n")
    rep = os.path.join(tmp, "rep.json")
    rc = se.main(["score", "--drafts", jl2, "--limit", "3", "--json", rep])
    data = json.loads(read(rep))
    check(rc == 0 and data["summary"]["all"]["n"] == 3 and data["summary"]["all"]["ai_msgs"] >= 1,
          "CLI score：3 题全评完、JSON 报告写盘、AI 腔被记到")
    check(len(data["rows"]) == 3 and data["rows"][0]["draft"]["avg_score"] == data["rows"][0]["real"]["avg_score"],
          "CLI score 明细逐题带 real/draft 两组指标")
    rc_bad, err_kind = 0, ""
    try:
        rc_bad = se.main(["score", "--drafts", os.path.join(tmp, "nope.jsonl")])
    except SystemExit:
        rc_bad, err_kind = 1, "SystemExit"
    except Exception as e:  # 裸 FileNotFoundError = 没给人话，也算不通过
        rc_bad, err_kind = 1, type(e).__name__
    check(rc_bad != 0 and err_kind == "SystemExit" and not os.path.exists(os.path.join(tmp, "nope.jsonl")),
          "CLI score 草稿路径不存在 → 明确报错退出（不是裸 FileNotFoundError）")
finally:
    se.EVAL_DIR, se.SETS_DIR, se.sf.OUT_DIR = old_eval, old_sets, old_out
    shutil.rmtree(tmp, ignore_errors=True)

# ---------------------------------------------------------------- 5 真实语料（本机有才跑）
print("【5】真实语料题集（.gitignore 里；本机没有素材就跳过）")
real = [(rel, name) for rel, name in sf.DEFAULT_MAP if os.path.exists(os.path.join(ROOT, rel))]
if not real:
    print("  （本机没有素材/ 下的真实语料，跳过）")
else:
    built = se.build_all()
    on_disk = se.load_items()
    check(len(on_disk) >= 2 and set(on_disk) == set(built),
          "sets/ 下题集与当前语料切出的人设一致：%s" % sorted(on_disk))
    total = 0
    for name in sorted(built):
        items_r = built[name]
        total += len(items_r)
        held = sum(1 for x in items_r if not x["overlap"])
        check(len(items_r) >= 30 and held >= 20,
              "%s：%d 题（未见 %d / 见过 %d），够做评测" % (name, len(items_r), held, len(items_r) - held))
        check(len({x["id"] for x in items_r}) == len(items_r),
              "%s：题 id 唯一" % name)
        check(all(x["context"] and x["context"][-1]["role"] == "对方" and x["reply"] for x in items_r),
              "%s：每题都有 context（以对方结尾）和 reply" % name)
        check(on_disk.get(name) == items_r,
              "%s：磁盘上的 corpus/eval/sets/%s.jsonl 与当前语料切出的一致（不是过期题集）" % (name, name))
        samples = set(se.persona_samples(name))
        ov_ok = all(x["overlap"] == any(len(r) >= se.MIN_OVERLAP_LEN and r in samples for r in x["reply"])
                    for x in items_r)
        check(ov_ok, "%s：overlap 标记与样板原句重算一致" % name)
    check(50 <= total <= 200, "总题量 %d 在 50~200（够跑又不至于太慢）" % total)
    check("/corpus/" in read(os.path.join(ROOT, ".gitignore")),
          "真实题集只在本地 corpus/（已 gitignore）")

print("")
if fails:
    print("✗ 未通过 %d 项：" % len(fails))
    for f in fails:
        print("   - " + f)
    sys.exit(1)
print("✓ 全部通过（%d 项）" % len(oks))
sys.exit(0)
