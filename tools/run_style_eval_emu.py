#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在模拟器上跑固定评测题：用 App 的真 ReplyEngine 生成草稿，再用 style_eval 打分。

为什么走模拟器 + debug 入口：
  - 真机上 93 题里大部分是「打招呼」阶段，测试面太窄；模拟器能直接把固定题
    的上下文喂给 App 的真引擎（buildSystem / 清洗 / 禁忌重写 / 分条全都走真的）。
  - 电脑上用 Python 复刻提示词迟早和 App 分叉，测的就不是 App 了。

依赖：模拟器已启动（bash tools/local-dev.sh emu）、**评测专用** debug 包已装好
（`EVAL_BUILD=1 bash tools/local-dev.sh build`：只有它会并入 eval 的 distribution.json，
关掉分发锁定好填本地网关；默认 build 保留内置地址，能直接发布/日常装）；
模型接口与 Key 从 relay/relay.env 的 UPSTREAM_KEY 读（不落盘、不打印）。

用法：
    python tools/run_style_eval_emu.py                 # 93 题全跑 + 打分
    python tools/run_style_eval_emu.py --limit 6       # 先试跑 6 题
    python tools/run_style_eval_emu.py --model deepseek-chat
产物（都在 corpus/eval/runs/<时间>/，/corpus/ 已 gitignore）：
    raw.jsonl     EvalActivity 的逐题原始输出（含错误/来源/token）
    drafts.jsonl  转成 style_eval 的草稿格式（只含成功题）
    report.json   style_eval score 的 JSON 报告
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PKG = "com.autoreply.app"
ACT = PKG + "/" + PKG + ".eval.EvalActivity"


def adb_path(*args, stdin_data=None, check=False):
    local = os.environ.get("ANDROID_LOCAL", "D:/android-local")
    adb = os.path.join(local, "sdk", "platform-tools", "adb.exe")
    if not os.path.exists(adb):
        adb = "adb"
    p = subprocess.run([adb] + list(args), input=stdin_data,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if check and p.returncode != 0:
        raise RuntimeError("adb %s 失败: %s" % (args[:2], p.stderr.decode("utf-8", "replace")[:200]))
    return p


def resolve_model(args):
    """返回 (baseUrl, key, model)。

    优先用本机 wb2api 网关（D:/wb2api/config.json 的 api_key，模型 cn:deepseek-v4-flash，
    模拟器里走 10.0.2.2:7863）—— relay.env 里的上游 Key 已失效，网关的账号池还能用。
    --provider deepseek 时退回 relay.env 的 UPSTREAM_KEY + api.deepseek.com。
    """
    if args.provider == "deepseek":
        return (args.base_url or upstream_base(), upstream_key(),
                args.model or "deepseek-chat")
    cfg_path = os.environ.get("WB2API_CONFIG", "D:/wb2api/config.json")
    if os.path.exists(cfg_path):
        with open(cfg_path, "r", encoding="utf-8") as f:
            key = json.load(f).get("api_key", "")
        if key:
            return (args.base_url or "http://10.0.2.2:7863/v1", key,
                    args.model or "cn:deepseek-v4-flash")
    if args.base_url:
        return (args.base_url, upstream_key(), args.model or "deepseek-chat")
    raise SystemExit("没有可用的本机网关配置（D:/wb2api/config.json），也没给 --provider deepseek")


def upstream_key():
    env = os.path.join(ROOT, "relay", "relay.env")
    with open(env, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line.startswith("UPSTREAM_KEY="):
                return line.split("=", 1)[1].strip()
    raise SystemExit("relay/relay.env 里没有 UPSTREAM_KEY")


def upstream_base():
    env = os.path.join(ROOT, "relay", "relay.env")
    with open(env, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line.startswith("UPSTREAM="):
                return line.split("=", 1)[1].strip() or "https://api.deepseek.com/v1"
    return "https://api.deepseek.com/v1"


def load_items(persona_filter="", limit=0, ids=None):
    import glob
    sets_dir = os.environ.get("EVAL_SETS_DIR") or os.path.join(ROOT, "corpus", "eval", "sets")
    files = sorted(glob.glob(os.path.join(sets_dir, "*.jsonl")))
    if not files:
        raise SystemExit("没有题集：先 python tools/style_eval.py build")
    items = []
    for f in files:
        name = os.path.basename(f)[:-6]
        if persona_filter and name != persona_filter:
            continue
        with open(f, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                it = json.loads(line)
                items.append({
                    "id": it["id"],
                    "persona": it.get("persona", name),
                    "context": [{"role": t["role"], "text": t["text"]}
                                for t in it.get("context", [])],
                })
    if ids:
        want = set(ids)
        items = [it for it in items if it["id"] in want]
    # 两个平台轮着来：先各 1 题、再各 2 题……这样试跑几题也能看到两个人设
    def _tnum(it):
        # 真实语料 id 形如 小陈同学#s02#t05 → 按 t 号排；自造题（补充#…/#lian#…）没有 #tNN
        tok = it["id"].split("#t")[-1] if "#t" in it["id"] else ""
        try:
            return int(tok)
        except ValueError:
            return 0
    items.sort(key=lambda it: (_tnum(it), it["id"], it["persona"]))
    if limit:
        items = items[:limit]
    return items


def build_personas(items):
    out = {}
    for it in items:
        p = it["persona"]
        if p in out:
            continue
        path = os.path.join(ROOT, "app", "src", "main", "assets", "personas", p + ".json")
        if not os.path.exists(path):
            raise SystemExit("没有人设文件：%s" % path)
        with open(path, "r", encoding="utf-8") as f:
            out[p] = f.read()
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题（试跑用）")
    ap.add_argument("--persona", default="", help="只跑某一个人设")
    ap.add_argument("--model", default="", help="默认网关的 cn:deepseek-v4-flash；--provider deepseek 时 deepseek-chat")
    ap.add_argument("--base-url", default="")
    ap.add_argument("--provider", choices=["gateway", "deepseek"], default="gateway")
    ap.add_argument("--timeout", type=int, default=2400, help="等评测完成的最长秒数")
    ap.add_argument("--no-score", action="store_true")
    ap.add_argument("--ids", default="", help="只跑这些题号（逗号分隔），用于重跑失败题/抽查")
    ap.add_argument("--scene", default="normal",
                    help="全部题统一用的场景模式：normal/hangu/buzou/liao/yue/lian")
    ap.add_argument("--scene-set", default="",
                    help="把每道题在多个场景下各跑一遍（逗号分隔，如 normal,lian,yue），"
                         "用于同一题对比不同场景；产物目录会按场景分")
    ap.add_argument("--tag", default="", help="给产物目录加后缀（如 model 名）")
    ap.add_argument("--outdir", default="", help="直接指定产物目录（默认 corpus/eval/runs/<时间>[-tag]）")
    ap.add_argument("--repeat", type=int, default=1,
                    help="同一题同一场景重复跑 N 次（看生成是否稳定，如 3）")
    args = ap.parse_args(argv)

    ids = [x.strip() for x in args.ids.split(",") if x.strip()]
    scene = args.scene.strip() or "normal"
    scene_set = [x.strip() for x in args.scene_set.split(",") if x.strip()]
    # 题 × 场景 × 次数，统一展开；--limit 按原题数限制（不能把展开后的行截断）
    base_items = load_items(args.persona, args.limit, ids=ids)
    if not base_items:
        raise SystemExit("没有题可跑")
    scenes = scene_set if scene_set else [scene]
    items = []
    for it in base_items:
        for sc in scenes:
            for rep in range(1, max(1, args.repeat) + 1):
                row = dict(it)
                row["_baseId"] = it["id"]
                row["_case"] = it["id"] + "@" + sc + ("#r%d" % rep if args.repeat > 1 else "")
                row["scene"] = sc
                row["_rep"] = rep
                items.append(row)
    personas = build_personas(items)

    # 设备检查
    dev = adb_path("devices").stdout.decode("utf-8", "replace")
    if "emulator-" not in dev and "device" not in dev:
        raise SystemExit("没有在跑的模拟器（先 bash tools/local-dev.sh emu）")

    base_url, api_key, model = resolve_model(args)
    payload = json.dumps({
        "baseUrl": base_url,
        "key": api_key,
        "model": model,
        "sceneMode": scene,
        "personas": personas,
        "items": items,
    }, ensure_ascii=False).encode("utf-8")

    # 清数据（免得上一次的人设本地编辑/记忆干扰），再把输入推进私有目录
    adb_path("shell", "pm", "clear", PKG)
    adb_path("shell", "run-as %s mkdir -p files" % PKG)
    p = adb_path("shell", "run-as %s sh -c 'cat > files/eval_in.json'" % PKG,
                 stdin_data=payload)
    if p.returncode != 0:
        raise SystemExit("推送 eval_in.json 失败：%s" % p.stderr.decode("utf-8", "replace")[:300])

    adb_path("logcat", "-c")
    adb_path("shell", "am", "start", "-n", ACT)
    print("已启动 %s，共 %d 题，等它跑完…" % (ACT, len(items)))

    t0 = time.time()
    done = False
    total = len(items)
    while time.time() - t0 < args.timeout:
        time.sleep(8)
        raw = adb_path("shell", "run-as %s cat files/eval_out.jsonl" % PKG)
        text = raw.stdout.decode("utf-8", "replace")
        lines = [l for l in text.splitlines() if l.strip()]
        if lines:
            last = lines[-1]
            if '"_done"' in last:
                done = True
                break
        el = int(time.time() - t0)
        print("  %3ds  已出 %d/%d 题" % (el, len(lines), total), flush=True)
    if not done:
        print("超时：还没等到 _done（可能最后一题卡在 30s 超时或进程被杀）")

    raw_text = adb_path("shell", "run-as %s cat files/eval_out.jsonl" % PKG).stdout.decode("utf-8", "replace")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    suffix = ""
    if args.tag:
        suffix += "-" + re.sub(r"[^0-9A-Za-z_.-]+", "_", args.tag)[:40]
    if scene_set:
        suffix += "-scenes_" + "_".join(scene_set)
    elif scene != "normal":
        suffix += "-scene_" + scene
    if args.repeat > 1:
        suffix += "-x%d" % args.repeat
    outdir = args.outdir or os.path.join(ROOT, "corpus", "eval", "runs", stamp + suffix)
    os.makedirs(outdir, exist_ok=True)
    meta = {"model": model, "scene": scene, "scene_set": scene_set, "repeat": args.repeat,
            "provider": args.provider, "count": len(items),
            "ids": [it.get("_baseId", it.get("id")) for it in items]}
    with open(os.path.join(outdir, "meta.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
        f.write("\n")
    raw_path = os.path.join(outdir, "raw.jsonl")
    with open(raw_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(raw_text)

    rows = []
    for l in raw_text.splitlines():
        l = l.strip()
        if not l:
            continue
        try:
            o = json.loads(l)
        except Exception:
            continue
        rows.append(o)
    oks = [r for r in rows if r.get("ok") is True]
    bad = [r for r in rows if "id" in r and not r.get("ok")]
    print("\n结果：成功 %d / 共 %d 题，失败 %d" % (len(oks), total, len(bad)))
    from collections import Counter
    print("来源：", dict(Counter(r.get("source") for r in oks)))
    asks = sum(1 for r in oks if r.get("askNote", "").startswith("会问"))
    print("提问命中：%d / %d（%.0f%%）" % (asks, len(oks), 100.0 * asks / max(1, len(oks))))
    tin = sum(r.get("tokensIn", 0) for r in oks)
    tout = sum(r.get("tokensOut", 0) for r in oks)
    print("tokens：in %d / out %d（按每题累计重写）" % (tin, tout))
    for b in bad[:10]:
        print("  失败：%s → %s" % (b.get("id"), b.get("error")))
    if bad:
        with open(os.path.join(outdir, "failed.jsonl"), "w", encoding="utf-8", newline="\n") as f:
            for b in bad:
                f.write(json.dumps(b, ensure_ascii=False) + "\n")

    drafts_path = os.path.join(outdir, "drafts.jsonl")
    with open(drafts_path, "w", encoding="utf-8", newline="\n") as f:
        for r in oks:
            base = r.get("baseId") or r["id"]
            f.write(json.dumps({"id": base, "draft": r["draft"]}, ensure_ascii=False) + "\n")

    adb_path("shell", "am", "force-stop", PKG)

    if oks and not args.no_score:
        report = os.path.join(outdir, "report.json")
        cmd = [sys.executable, os.path.join(HERE, "style_eval.py"), "score",
               "--drafts", drafts_path, "--json", report, "--limit", "6"]
        p = subprocess.run(cmd)
        print("\n目录：%s" % outdir)
        return p.returncode
    print("\n目录：%s" % outdir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
