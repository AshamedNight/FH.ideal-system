#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""风格指纹脚本（tools/style_fingerprint.py）的判据。

为什么需要：风格指纹是给「模仿得像不像」当尺子的：
  - 它必须**确定性**（同一份语料跑两次一样、不调模型、不联网）；
  - 六维口径必须和 tools/voice_profile.py / App 一致（只留一份实现，别复制）；
  - 指纹只留统计量，**不能把真实聊天原句带出去**；
  - 解析要认两种格式：素材整理的 `我：/对方：`（含同一行 `/ 对方：`、`[被遮挡]`、
    `[捂脸哭×3]` 贴纸）和 App 导出的 `[13:45] 昵称 我：…`（带逐条时间）；
  - 打分要能把口语短句排在一本正经的 AI 腔前面。

真实语料（素材/、dumps/logs/、corpus/）在 .gitignore 里，CI 上可能没有：
没有时第【5】节打印跳过；前四节用合成语料自证，永远会跑。
"""

import glob
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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


spec = importlib.util.spec_from_file_location("vpf", VP_PATH)
vp = importlib.util.module_from_spec(spec)
sys.modules["vpf"] = vp
spec.loader.exec_module(vp)

spec = importlib.util.spec_from_file_location("sf", SF_PATH)
sf = importlib.util.module_from_spec(spec)
sys.modules["sf"] = sf
spec.loader.exec_module(sf)

src = read(SF_PATH)

# ---------------------------------------------------------------- 1 静态契约
print("【1】静态契约：确定性 / 不联网 / 复用 voice_profile 口径 / 产物不入库")
check("import voice_profile as vp" in src and "vp.six_dims(" in src and "vp.klen(" in src,
      "六维和字数口径直接复用 voice_profile（不复制第二份实现）")
for bad in ("requests", "urllib", "http.client", "openai", "socket", "subprocess"):
    check(bad not in src, "不依赖 %s（不联网）" % bad)
for bad in ("random", "time.time", "datetime", "uuid", "time_ns"):
    check(bad not in src, "不用 %s（保证确定性）" % bad)
check("json.dump(fp, f, ensure_ascii=False" in src and "indent=2" in src,
      "指纹落盘 UTF-8 可读、带缩进（可 diff）")
check('os.path.join(ROOT, "corpus", "fingerprints")' in src and "/corpus/" in read(os.path.join(ROOT, ".gitignore")),
      "指纹只写到 corpus/fingerprints，且 .gitignore 已忽略 /corpus/")
check("raw *= 0.75" in src and "AI_PHRASES" in src, "命中 AI 腔词会降权（×0.75）")
args_ok = subprocess.run([sys.executable, SF_PATH, "--help"], capture_output=True,
                         text=True, encoding="utf-8", errors="replace")
for flag in ("--persona", "--corpus", "--write", "--check", "--json", "--score", "--rank"):
    check(flag in args_ok.stdout, "CLI 提供 %s" % flag)
check(args_ok.returncode == 0, "--help 正常退出")

# ---------------------------------------------------------------- 2 解析（合成语料）
print("【2】解析：素材格式 / 同行多说话人 / 贴纸 / 遮挡 / App 导出 log 时间")
SYN = """# 合成语料：只用于判据，不是真人
[2026年1月1日 10:00 开场]
对方：你好
我：你好呀
我：你多大呀？
对方：我30了
我：我靠，我25了。
我：哈哈，你真会聊呀
[2026年1月1日 11:00 第二段]
对方：在吗
我：[捂脸哭×3]
我：咋啦 / 对方：没事
我：（引用：在吗）嗯嗯
我：你是做什[被遮挡：么的]
我：哈哈，那就这样吧
"""
segs = sf.parse_corpus_text(SYN)
check(len(segs) == 1 and segs[0][0] is None and len(segs[0][1]) == 2,
      "素材格式：1 份语料 / 2 段（按 [日期] 分段线）+ 无逐条时间 → persona=None")
s1, s2 = segs[0][1]
r1 = [t["role"] for t in s1["turns"]]
r2 = [t["role"] for t in s2["turns"]]
check(r1 == ["对方", "我", "我", "对方", "我", "我"], "第一段角色序列完整：对方/我/我/对方/我/我")
check(len(r2) == 7 and r2.count("对方") == 2 and r2.count("我") == 5,
      "同一行 `我：咋啦 / 对方：没事` 拆成两个人（第二段 2 对方 + 5 我）")

tx, st, mk = sf.clean_raw("（引用：在吗）嗯嗯")
check(tx == "嗯嗯" and not st, "引用前缀 `（引用：…）` 去掉")
tx2, st2, mk2 = sf.clean_raw("[捂脸哭×3]")
check(tx2 == "" and st2 == ["捂脸哭×3"], "贴纸单独成句 → 正文空 + 记为贴纸")
tx3, st3, mk3 = sf.clean_raw("你是做什[被遮挡：么的]")
check(tx3 == "你是做什" and not st3 and mk3, "[被遮挡] 剥掉且不算贴纸（不猜被挡住的字）")

LOG = """[10:00] 装潢设计 对方：你好
[10:02] 装潢设计 我：在的
[10:03] 装潢设计 我：咋啦
[10:05] 装潢设计 对方：没事
[11:00] 装潢设计 对方：又来
[11:01] 装潢设计 我：嗯
# ---- 人设：小陈同学 #abcd ----
[11:05] 心泽 对方：在吗
[11:06] 心泽 我：在呀
"""
lsegs = sf.parse_corpus_text(LOG)
check(len(lsegs) == 2 and lsegs[1][0] == "小陈同学",
      "App 导出 log 按 `# ---- 人设：… #hash` 切人设段")
check(len(lsegs[0][1]) == 2, "同一对象隔 >30 分钟算新的一段（10:05→11:00 分开）")
lfp = sf.build_fingerprint("小陈同学", [{"path": "mem.txt", "sessions": lsegs[1][1]}])
dl = lfp.get("delay") or {}
check(dl.get("n") == 1 and dl.get("median_min") == 1, "带逐条时间时能算出回复间隔（1 分钟）")
lfp0 = sf.build_fingerprint("装潢设计", [{"path": "mem.txt", "sessions": lsegs[0][1]}])
check((lfp0.get("delay") or {}).get("n") == 2, "跨段/对方连发不被算成多次回复（两段各 1 次）")

# ---------------------------------------------------------------- 3 指纹内容
print("【3】指纹：体积/长短/分段/标点/语气词/口癖/表情 复算 + 不泄漏原句")
fp = sf.build_fingerprint("合成人设", [{"path": "syn.txt", "sessions": segs[0][1]}])
for k in ("schema", "persona", "sources", "volume", "length", "burst", "six", "punct",
          "particles", "openers", "ngrams", "emoji", "delay"):
    check(k in fp, "指纹有 %s 字段" % k)
check(fp["schema"] == 1 and "别手改" in fp["_note"], "schema=1 且 _note 提醒自动生成别手改")

v = fp["volume"]
check(v["my_msgs"] == 9 and v["text_msgs"] == 8 and v["sticker_only"] == 1 and v["chars"] == 40,
      "我方 9 条（有字 8 / 纯贴纸 1）/ 40 字：%s" % v)
ln = fp["length"]
check(ln["median"] == 4.5 and ln["mean"] == 5.0 and ln["p25"] == 2 and ln["p90"] == 8 and ln["max"] == 8,
      "句长：中位 4.5 / 均 5.0 / p25 2 / p90 8 / 最长 8：%s" % ln)
check(abs(ln["buckets"]["1-4"] - 50.0) < 0.05 and abs(ln["buckets"]["5-10"] - 50.0) < 0.05,
      "长度分桶 1-4: 50%% / 5-10: 50%%：%s" % ln["buckets"])
br = fp["burst"]
check(br["runs"] == 4 and br["single_pct"] == 0.0 and br["max_run"] == 3 and abs(br["avg_run"] - 2.25) < 0.01,
      "分段：4 轮 / 单发 0%% / 平均 2.25 条 / 最长 3 条：%s" % br)
check(br["dist"]["2"] == 75.0 and br["dist"]["3+"] == 25.0, "连发分布 2 条 75%% / 3+ 25%%")

six = fp["six"]
vsix = vp.six_dims([tx for tx, _, _ in [sf.clean_raw(t["raw"]) for ss in segs[0][1]
                                        for t in ss["turns"] if t["role"] == "我"] if tx])
check(six["q_pct"] == vsix["q_pct"] and six["period_end_pct"] == vsix["period_end_pct"]
      and six["emoji_pct"] == vsix["emoji_pct"],
      "six 与 voice_profile.six_dims 逐项一致（q_pct=%.1f）" % six["q_pct"])
check(ln["mean"] == round(vsix["len_mean"], 1), "length.mean 与 six_dims.len_mean 同值")
check(isinstance(six["top_mood"], list) and all(isinstance(x, list) for x in six["top_mood"]),
      "top_mood 是 JSON 数组（不是 tuple）")

pu = fp["punct"]
check(pu["q_mark_pct"] == 12.5 and pu["comma_pct"] == 37.5 and pu["period_any_pct"] == 12.5
      and pu["no_end_punct_pct"] == 75.0,
      "标点：问号 12.5%% / 逗号 37.5%% / 句号 12.5%% / 无标点收尾 75%%：%s" % pu)
pa = fp["particles"]
check(pa["per100"] == 25.0 and pa["msg_pct"] == 75.0 and pa["end_pct"] == 75.0,
      "语气词：25/百字 / 带语气词消息 75%% / 句尾 75%%：%s" % pa)
endp = dict(pa["end_top"])
check(endp.get("呀") == 3 and endp.get("吧") == 1, "句尾语气词 top：呀×3、吧×1")
op = dict(fp["openers"]["top"])
check(op.get("哈哈") == 2 and op.get("我靠") == 1, "句首口头禅：哈哈×2、我靠×1")
ng = dict(fp["ngrams"]["top"])
check(ng.get("哈哈") == 2, "2 字高频片段能抓到「哈哈」×2：%s" % fp["ngrams"]["top"])
em = fp["emoji"]
check(abs(em["sticker_pct"] - 11.1) < 0.06 and dict(em["sticker_top"]).get("捂脸哭×3") == 1,
      "贴纸占比 11.1%%、贴纸 top 有「捂脸哭×3」")
check(fp["delay"] is None, "素材格式没有逐条时间 → delay=None")
check(json.dumps(fp, ensure_ascii=False) == json.dumps(sf.build_fingerprint(
    "合成人设", [{"path": "syn.txt", "sessions": sf.parse_corpus_text(SYN)[0][1]}]), ensure_ascii=False),
    "同一份语料算两次完全一样（确定性）")

PRIV = "这是一句用来检查不会泄漏进指纹的独一无二长句子"
pfp = sf.build_fingerprint("隐私", [{"path": "p.txt", "sessions": sf.parse_corpus_text(
    "我：" + PRIV + "\n我：嗯嗯\n")[0][1]}])
dump = json.dumps(pfp, ensure_ascii=False)
check(PRIV not in dump and "独一无二" not in dump, "指纹不含整句原话（只留统计和 ≤4 字片段）")

# ---------------------------------------------------------------- 4 打分/重排
print("【4】打分：口语短句排在 AI 腔前面；句号/波浪/AI 词降权；重排降序")
# 合成语料本身无句号收尾、无波浪、无感叹号、带语气词、短句，正好用来测习惯惩罚
good = sf.score_text(fp, "哈哈，你咋啦呀")
long_ai = sf.score_text(fp, "您好，请问您今天过得怎么样呢？")
plain_ai = sf.score_text(fp, "很高兴认识你，希望你今天生活愉快。")
check(good["score"] > long_ai["score"] + 15 and good["score"] > plain_ai["score"] + 15,
      "像语料的口语短句 %.1f 明显高于 AI 腔 %.1f / %.1f" % (good["score"], long_ai["score"], plain_ai["score"]))
check(not good["ai"] and "您好" in long_ai["ai"] and "请问" in long_ai["ai"] and "很高兴" in plain_ai["ai"],
      "AI 腔词命中记录正确（好句无、AI 句有）")
check(good["parts"]["particles"] > long_ai["parts"]["particles"],
      "语气词分项：口语短句 > 不带语气词的 AI 句")
check(good["parts"]["opener"] > 0.9, "开头命中口头禅（哈哈）拿满分项")
no_period = sf.score_text(fp, "哈哈，你咋啦呀")
with_period = sf.score_text(fp, "哈哈，你咋啦呀。")
with_wave = sf.score_text(fp, "哈哈，你咋啦呀~")
check(with_period["parts"]["punct"] < no_period["parts"]["punct"]
      and with_wave["parts"]["punct"] < no_period["parts"]["punct"],
      "语料几乎不打句号/波浪 → 候选用了就扣标点分（%.2f < %.2f）"
      % (with_period["parts"]["punct"], no_period["parts"]["punct"]))
short = sf.score_text(fp, "哈哈，你咋啦呀")
long_txt = sf.score_text(fp, "其实我觉得你这个问题问得特别特别好，我们可以慢慢聊一聊")
check(short["parts"]["length"] > long_txt["parts"]["length"],
      "句长分项：接近中位数的短句 > 明显超长的句子")
check(sf.score_text(fp, "")["score"] == 0.0, "空文本 0 分")
cands = ["您好，请问您今天过得怎么样呢？", "哈哈，你咋啦呀", "很高兴认识你，希望你今天生活愉快。"]
ranked = sf.rank_texts(fp, cands)
check(len(ranked) == 3 and ranked[0][1] == "哈哈，你咋啦呀"
      and ranked[0][0] >= ranked[1][0] >= ranked[2][0],
      "重排：3 条候选里口语短句排第一，分数降序")

# ---------------------------------------------------------------- 5 真实语料（本机有才跑）
print("【5】真实语料与基线（.gitignore 里；本机没有就跳过）")
real = [(rel, name) for rel, name in sf.DEFAULT_MAP if os.path.exists(os.path.join(ROOT, rel))]
if not real:
    print("  （本机没有素材/ 下的真实语料，跳过）")
else:
    pdir = os.path.join(ROOT, "app", "src", "main", "assets", "personas")
    for rel, name in real:
        segs2 = sf.parse_corpus_text(read(os.path.join(ROOT, rel)))
        sessions = [ss for _, sss in segs2 for ss in sss]
        f = sf.build_fingerprint(name, [{"path": rel, "sessions": sessions}])
        check(f["volume"]["my_msgs"] >= 30,
              "%s：真实语料我方消息 %d 条（≥30，分位数才有意义）" % (name, f["volume"]["my_msgs"]))
        check(1 <= f["length"]["median"] <= 30 and 0 <= f["burst"]["single_pct"] <= 100,
              "%s：句长中位 %s、单发占比 %s%% 在合理范围"
              % (name, f["length"]["median"], f["burst"]["single_pct"]))
        dump2 = json.dumps(f, ensure_ascii=False)
        longest = max((sf.clean_raw(t["raw"])[0] for ss in sessions for t in ss["turns"]
                       if t["role"] == "我"), key=lambda x: len(x))
        check(len(longest) > 10 and longest not in dump2,
              "%s：最长的我方原句（%d 字）没进指纹" % (name, len(longest)))
        bp = os.path.join(sf.OUT_DIR, name + ".json")
        if not os.path.exists(bp):
            check(False, "%s：缺基线 corpus/fingerprints/%s.json（跑 --write）" % (name, name))
        else:
            old = json.loads(read(bp))
            check(old == json.loads(json.dumps(f, ensure_ascii=False)),
                  "%s：基线 corpus/fingerprints/%s.json 是最新的" % (name, name))
        pp = sf._persona_path(name)
        if pp:
            dr = sf.drift_against_persona(f, json.loads(read(pp)))
            check(not dr.get("error") and len(dr["rows"]) >= 10
                  and all("warn" in r and "corpus" in r and "sample" in r for r in dr["rows"]),
                  "%s：人设样板漂移表 %d 维" % (name, len(dr["rows"])))
            # 2026-12-21：两份人设样板已按指纹改短（few_shot 原来比真人长一倍）。
            # 这里把「0 维漂移」钉成门：以后改 few_shot/dialogues 若是又把样板写长、
            # 语气词写少，会在这里红，而不是等真机聊天才发现模型又变回模板腔。
            check(dr.get("warn_count") == 0,
                  "%s：人设样板与真实语料 0 维漂移（当前 %d 维：%s）"
                  % (name, dr.get("warn_count", -1),
                     "、".join(r["label"] for r in dr.get("rows", []) if r.get("warn")) or "无"))
    chk = subprocess.run([sys.executable, SF_PATH, "--check"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    check(chk.returncode == 0 and "✓" in chk.stdout, "CLI --check 对当前基线返回 0")

print("")
if fails:
    print("✗ 未通过 %d 项：" % len(fails))
    for f in fails:
        print("   - " + f)
    sys.exit(1)
print("✓ 全部通过（%d 项）" % len(oks))
sys.exit(0)
