#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""判据：模拟器离线评测夹具（debug 专用 EvalActivity + run_style_eval_emu.py）。

守住四件事：
  1. 评测入口只在 debug 包（main 里没有、release 清单不注册），不会混进分发包；
  2. debug 构建的 distribution.json 关掉分发锁定（否则设置里的地址/Key 不生效，
     评测会悄悄走成包内中转）；main 的分发配置保持原样（enabled=true 由 verify_dist_embed 看）；
  3. EvalActivity 只调 ReplyEngine.generate 拿草稿：不点发送、不碰平台、不写别的文件，
     人设串了要报错，失败只对 429/网络做有限退避；
  4. 驱动脚本不把 Key 写进仓库/打印出来，产物只落 corpus/eval/runs/。
"""

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def exists(rel):
    return os.path.exists(os.path.join(ROOT, rel))


KT = "app/src/debug/java/com/autoreply/app/eval/EvalActivity.kt"
DEBUG_MAN = "app/src/debug/AndroidManifest.xml"
MAIN_MAN = "app/src/main/AndroidManifest.xml"
DEB_DIST = "app/src/debug/assets/distribution.json"
EVAL_DIST = "app/src/eval/assets/distribution.json"
MAIN_DIST = "app/src/main/assets/distribution.json"
GRADLE = "app/build.gradle.kts"
DRV = "tools/run_style_eval_emu.py"

fails = []
oks = []


def check(cond, msg):
    if cond:
        oks.append(msg)
        print("✓ " + msg)
    else:
        fails.append(msg)
        print("✗ " + msg)


print("【1】入口只在 debug")
check(exists(KT), "EvalActivity 在 app/src/debug 源集里")
check(not exists("app/src/main/java/com/autoreply/app/eval/EvalActivity.kt"),
      "app/src/main 里没有 EvalActivity（release 不编它）")
kt = read(os.path.join(ROOT, KT))
dm = read(os.path.join(ROOT, DEBUG_MAN))
mm = read(os.path.join(ROOT, MAIN_MAN)) if exists(MAIN_MAN) else ""
check("EvalActivity" in dm and 'android:exported="true"' in dm,
      "debug 清单注册 EvalActivity 且 exported（adb 能启动）")
check("EvalActivity" not in mm and ".eval." not in mm,
      "main 清单里没有评测入口（分发包不会多一个导出 Activity）")
check("<application>" in dm and "evals" not in dm, "debug 清单只加 Activity，不作别的改动")

print("【2】分发开关只在显式 EVAL_BUILD=1 的评测包关（默认 debug / 发布包必须内置地址）")
import json
main = json.loads(read(os.path.join(ROOT, MAIN_DIST)))
ev = json.loads(read(os.path.join(ROOT, EVAL_DIST)))
gradle = read(os.path.join(ROOT, GRADLE))
check(not exists(DEB_DIST),
      "app/src/debug/assets/distribution.json 不存在（#232/#233 回归：默认 debug 包被关掉分发，设置页地址留空）")
check(ev.get("enabled") is False,
      "评测专用 app/src/eval/assets/distribution.json enabled=false（本地可自填接口与 Key）")
check(main.get("enabled") is True, "main 的 distribution.json 仍是 enabled=true（不动分发包）")
check('val evalBuild = (System.getenv("EVAL_BUILD") ?: "").trim() == "1" || project.hasProperty("evalBuild")' in gradle,
      "只有 EVAL_BUILD=1 或 -PevalBuild 才算评测构建")
line = 'sourceSets.getByName("debug").assets.srcDir(layout.projectDirectory.dir("src/eval/assets"))'
p_if = gradle.find("if (evalBuild) {")
p_src = gradle.find(line)
check(0 <= p_if < p_src and line in gradle,
      "评测 distribution 只在 if (evalBuild) 分支里并入 debug assets")
check("src/debug/assets" not in gradle and "assets/distribution.json" not in gradle,
      "构建脚本没有把评测覆盖写回默认 debug 源集")
check("if (cfg.distributionEnabled)" in kt and "FAILED" in kt,
      "评测入口发现分发模式开着会直接报错（不静默走包内中转）")
p_guard = kt.find("if (cfg.distributionEnabled)")
p_set = kt.find("cfg.llmBaseUrl =")
check(0 <= p_guard < p_set, "分发检查在写接口地址之前")

print("【3】EvalActivity 只生成草稿，不发送、不碰平台")
check("ReplyEngine(cfg, persona)" in kt and ".generate(turns, peer = id)" in kt,
      "走 App 真引擎 ReplyEngine.generate（不是复刻提示词）；peer 用题 id")
check("lastAskByPeer" in kt and "companion" in kt, "注释写明为什么 peer 不能固定（提问表跨实例共享）")
check("cfg.drillMode = false" in kt, "强制关演练模式（必须走真模型）")
check("PersonaLoader.load(this, cfg)" in kt and "cfg.personaJson = pj" in kt,
      "按题切换人设走 PersonaLoader（和 App 同一套加载）")
check("JSONObject(pj).optString(\"name\")" in kt and "persona.name != wantName" in kt,
      "加载到的人设名和人设 JSON 里写的不一致 → 报错（防止静默用错人设）")
check("val engine = ReplyEngine(cfg, persona)" in kt and "for (tryNo in 1..6)" in kt,
      "每题新建引擎（提问间隔按会话隔离）+ 最多 6 次重试")
check('val retryable = failed.reason.contains("429") ||' in kt and
      'if (failed.reason.contains("429")) 30_000L else 8_000L * tryNo' in kt,
      "退避判定本身含 429（不是只在上一次 429 时等 30s）")
check('failed.reason.contains("请求失败")' in kt and 'failed.reason.contains("HTTP 5")' in kt,
      "网络失败/5xx 也在重试条件里")
for bad in ["performGlobalAction", "tapAt(", "dispatchGesture", "ReplyRunner",
            "InputConnection", "sendMessage", "send(", "ProfileChat", "CaptureService"]:
    check(bad not in kt, "EvalActivity 里没有 %s" % bad)
writes = re.findall(r"(\w+)\s*\.\s*writeText\(", kt) + re.findall(r"(\w+)\s*\.\s*appendText\(", kt)
check(set(writes) == {"out"}, "只写 eval_out.jsonl（writeText/appendText 只落在 out 上）：%s" % sorted(set(writes)))
check('File(filesDir, "eval_in.json")' in kt and 'File(filesDir, "eval_out.jsonl")' in kt,
      "输入/输出都在 App 私有 filesDir 下")

print("【4】驱动脚本不泄 Key、产物不出 corpus")
drv = read(os.path.join(ROOT, DRV))
check("api_key" not in drv.lower() or not re.search(r"print\([^\n]*api_key", drv),
      "不打印 Key")
check("relay.env" in drv and "UPSTREAM_KEY" in drv, "deepseek 直连路径读 relay/relay.env，不把 Key 写死在脚本里")
check("WB2API_CONFIG" in drv and "config.json" in drv, "网关路径读 D:/wb2api/config.json（可用环境变量换路径）")
check("cn:deepseek-v4-flash" in drv, "网关默认模型 cn:deepseek-v4-flash")
check("http://10.0.2.2:7863/v1" in drv, "模拟器经 10.0.2.2:7863 访问宿主网关")
check("corpus" in drv and '"runs"' in drv.replace("'", '"'), "产物落 corpus/eval/runs/（已 gitignore）")
check("eval_out.jsonl" in drv and "eval_in.json" in drv and "style_eval.py" in drv,
      "驱动：推题 → 拉结果 → 交给 style_eval score")
check("--limit" in drv and "--timeout" in drv and "--no-score" in drv,
      "支持 --limit 试跑 / --timeout / --no-score")
check("--ids" in drv and "--scene" in drv and "--scene-set" in drv,
      "支持 --ids 按题号重跑 / --scene 全局场景 / --scene-set 同题多场景对比")
check("--repeat" in drv and "_rep" in drv and "-x%d" in drv,
      "支持 --repeat N 同题重复采样（观察生成稳定性），目录带 -xN 后缀")
check('os.environ.get("EVAL_SETS_DIR")' in drv,
      "驱动支持 EVAL_SETS_DIR 指定补充题集目录（默认 corpus/eval/sets）")
check("sceneMode" in drv and "baseId" in drv and "_baseId" in drv,
      "驱动把 sceneMode 传进去，并用 baseId 记回原题号（场景矩阵时 id 是 题号@场景）")
check("scene" in kt and "defaultScene" in kt and "optString(\"sceneMode\", \"normal\")" in kt,
      "EvalActivity 会读全局 sceneMode，且允许每题带 scene 覆盖")
check("cfg.sceneMode = scene" in kt, "每题开跑前按题设置 cfg.sceneMode（真引擎读的就是它）")
check("\"scene\", sceneUsed" in kt or "'scene', sceneUsed" in kt or "sceneUsed" in kt,
      "输出里记下这题实际用的场景（排查/对比有用）")
for bad in ["open(outdir\\", "git add", "git commit", "corpus/eval/sets"]:
    check(bad not in drv, "驱动里不出现 %s" % bad)


print("【5】行为复算")


def wait_plan(failures):
    """按 EvalActivity 的规则复算每轮等待（毫秒）。failures: ['429','网络',...]。"""
    waits = []
    for try_no, kind in enumerate(failures, 1):
        if try_no == 6:
            break
        if kind != "retry":
            break
        # 调用方已按 429 / 其他区分：这里由 wait_for 处理
    return waits


def retry_sleeps(reasons):
    """复算：reasons 是每次生成的失败原因（None=成功）。返回等待秒数列表。"""
    out = []
    for try_no, reason in enumerate(reasons, 1):
        if reason is None:
            break
        retryable = ("429" in reason) or ("请求失败" in reason) or ("HTTP 5" in reason)
        if not retryable or try_no == 6:
            break
        out.append(30 if "429" in reason else 8 * try_no)
    return out


check(retry_sleeps(["429", "429", None]) == [30, 30], "连续两次 429 后成功 → 等 30s、30s")
check(retry_sleeps(["请求失败", None]) == [8], "网络失败 → 等 8s")
check(retry_sleeps(["HTTP 502", "HTTP 502", "HTTP 502"]) == [8, 16, 24], "5xx 连败 → 8/16/24s 退避")
check(retry_sleeps(["429"] * 9) == [30] * 5, "最多试 6 次（5 次等待），不会无限重试")
check(retry_sleeps(["Boundary: 借钱", None]) == [], "禁用/边界类失败不重试")

# 题集新鲜度（CI 没有真实语料时跳过）
sets_dir = os.path.join(ROOT, "corpus", "eval", "sets")
if os.path.isdir(sets_dir):
    import glob
    items = []
    for f in sorted(glob.glob(os.path.join(sets_dir, "*.jsonl"))):
        for line in read(f).splitlines():
            if line.strip():
                items.append(json.loads(line))
    from collections import Counter
    c = Counter(it.get("persona") for it in items)
    check(len(items) == 93 and c.get("小陈同学") == 49 and c.get("小张-淄博") == 44,
          "本地题集 93 题（小陈 49 / 小张 44）：%s" % dict(c))
    check(all(it["context"][-1]["role"] == "对方" for it in items),
          "每题上下文都以对方的话结尾（评的是「接对方这句」）")
else:
    print("  （没有 corpus/eval/sets，跳过题集检查）")

print("\n%d 项通过，%d 项失败" % (len(oks), len(fails)))
sys.exit(1 if fails else 0)
