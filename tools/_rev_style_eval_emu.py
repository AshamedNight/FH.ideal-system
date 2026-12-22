#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""反向验证 verify_style_eval_emu.py：逐条把夹具改坏，判据必须变红；还原后变绿。"""

import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
VERIFY = os.path.join(HERE, "verify_style_eval_emu.py")

FILES = [
    "app/src/debug/java/com/autoreply/app/eval/EvalActivity.kt",
    "app/src/debug/AndroidManifest.xml",
    "app/src/main/AndroidManifest.xml",
    "app/src/eval/assets/distribution.json",
    "app/src/main/assets/distribution.json",
    "app/build.gradle.kts",
    "tools/run_style_eval_emu.py",
    "tools/verify_style_eval_emu.py",
]


def run(verify_path):
    p = subprocess.run([sys.executable, verify_path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return p.returncode, p.stdout.decode("utf-8", "replace")


def mutate(tree, rel, old, new, count=1):
    p = os.path.join(tree, rel)
    s = open(p, encoding="utf-8").read()
    if old not in s:
        raise SystemExit("锚点不存在：%s :: %s" % (rel, old[:60]))
    s2 = s.replace(old, new, count)
    open(p, "w", encoding="utf-8", newline="").write(s2)
    return p, s


CASES = [
    ("R1 评测入口混进 main",
     lambda t: copy_main(t, "app/src/main/java/com/autoreply/app/eval/EvalActivity.kt")),
    ("R2 debug 清单 exported 改 false",
     lambda t: mutate(t, "app/src/debug/AndroidManifest.xml",
                      'android:exported="true"', 'android:exported="false"')),
    ("R3 评测分发开关打开",
     lambda t: mutate(t, "app/src/eval/assets/distribution.json",
                      '"enabled": false', '"enabled": true')),
    ("R3b 默认 debug 又塞回一份 distribution.json",
     lambda t: write_extra(t, "app/src/debug/assets/distribution.json", '{"enabled": false}\n')),
    ("R4 main 分发开关被关掉",
     lambda t: mutate(t, "app/src/main/assets/distribution.json",
                      '"enabled": true', '"enabled": false')),
    ("R5 去掉分发模式守卫",
     lambda t: mutate(t, "app/src/debug/java/com/autoreply/app/eval/EvalActivity.kt",
                      "if (cfg.distributionEnabled) {", "if (false) {")),
    ("R6 引擎改成空 peer（提问状态串题）",
     lambda t: mutate(t, "app/src/debug/java/com/autoreply/app/eval/EvalActivity.kt",
                      "peer = id)", 'peer = "")')),
    ("R7 429 只等 5 秒",
     lambda t: mutate(t, "app/src/debug/java/com/autoreply/app/eval/EvalActivity.kt",
                      "30_000L", "5_000L")),
    ("R8 评测入口里调用手势",
     lambda t: mutate(t, "app/src/debug/java/com/autoreply/app/eval/EvalActivity.kt",
                      'private const val TAG = "Eval"',
                      'private const val TAG = "Eval"\n        private fun nope() = performGlobalAction(0)')),
    ("R9 写错文件（写到 in 上）",
     lambda t: mutate(t, "app/src/debug/java/com/autoreply/app/eval/EvalActivity.kt",
                      "out.appendText(result.toString()", "input.appendText(result.toString()")),
    ("R10 驱动里打印 Key",
     lambda t: mutate(t, "tools/run_style_eval_emu.py",
                      "    base_url, api_key, model = resolve_model(args)",
                      "    base_url, api_key, model = resolve_model(args)\n    print(api_key)")),
    ("R11 网关路径不再可配",
     lambda t: mutate(t, "tools/run_style_eval_emu.py",
                      'os.environ.get("WB2API_CONFIG", "D:/wb2api/config.json")',
                      '"D:/wb2api/config.json"')),
    ("R12 模拟器地址写成回环",
     lambda t: mutate(t, "tools/run_style_eval_emu.py",
                      "http://10.0.2.2:7863/v1", "http://127.0.0.1:7863/v1")),
    ("R13 演练模式没关",
     lambda t: mutate(t, "app/src/debug/java/com/autoreply/app/eval/EvalActivity.kt",
                      "cfg.drillMode = false", "cfg.drillMode = true")),
    ("R14 不校验人设名",
     lambda t: mutate(t, "app/src/debug/java/com/autoreply/app/eval/EvalActivity.kt",
                      "if (wantName.isNotEmpty() && persona.name != wantName) {",
                      "if (false) {")),
    ("R15 重试次数缩成 3 次",
     lambda t: mutate(t, "app/src/debug/java/com/autoreply/app/eval/EvalActivity.kt",
                      "for (tryNo in 1..6)", "for (tryNo in 1..3)")),
    ("R16 重试条件去掉 429",
     lambda t: mutate(t, "app/src/debug/java/com/autoreply/app/eval/EvalActivity.kt",
                      'failed.reason.contains("429") ||\n', "")),
    ("R17 评测覆盖不设 EVAL_BUILD 条件（默认 debug 也关分发）",
     lambda t: mutate(t, "app/build.gradle.kts",
                      "    if (evalBuild) {", "    if (true) {")),
]


def write_extra(tree, rel, text):
    p = os.path.join(tree, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


def copy_main(tree, dst_rel):
    src = os.path.join(tree, "app/src/debug/java/com/autoreply/app/eval/EvalActivity.kt")
    dst = os.path.join(tree, dst_rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    return dst, None


def main():
    tmp = tempfile.mkdtemp(prefix="rev_emu_")
    try:
        for rel in FILES:
            s = os.path.join(ROOT, rel)
            d = os.path.join(tmp, rel)
            os.makedirs(os.path.dirname(d), exist_ok=True)
            shutil.copyfile(s, d)
        rc, out = run(os.path.join(tmp, "tools", "verify_style_eval_emu.py"))
        if rc != 0:
            print("原始镜像就不过：\n" + out[-1200:])
            return 1
        print("原始镜像：绿（rc=0）")
        ok = True
        for name, fn in CASES:
            backup = {}
            try:
                fn(tmp)
                rc, out = run(os.path.join(tmp, "tools", "verify_style_eval_emu.py"))
                red = rc != 0 and "✗" in out
                print(("  红 " if red else "  仍然绿 ✗ ") + name)
                if not red:
                    ok = False
            finally:
                # 还原：把全部文件从原仓库重新拷一遍
                for rel in FILES:
                    shutil.copyfile(os.path.join(ROOT, rel), os.path.join(tmp, rel))
                for extra in ["app/src/main/java/com/autoreply/app/eval/EvalActivity.kt",
                              "app/src/debug/assets/distribution.json"]:
                    if os.path.exists(os.path.join(tmp, extra)):
                        os.remove(os.path.join(tmp, extra))
        rc, out = run(os.path.join(tmp, "tools", "verify_style_eval_emu.py"))
        print("还原后：" + ("绿（rc=0）" if rc == 0 else "红！\n" + out[-800:]))
        ok = ok and rc == 0
        return 0 if ok else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
