#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
verify_platform_noise.py 的反向验证：**原样绿 + 6 处变异必须红**。

规矩和 precheck 里其它 _rev_ 一样：全在临时镜像树里改，绝不碰真文件。
一个判据如果只会绿，那它就不是判据，是一段打印。
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL_RE = os.path.join("app", "src", "main", "java", "com", "autoreply", "app", "core", "llm", "ReplyEngine.kt")
REL_CS = os.path.join("app", "src", "main", "java", "com", "autoreply", "app", "capture", "CaptureService.kt")
VERIFY = os.path.join(ROOT, "tools", "verify_platform_noise.py")


def mirror(dst):
    for rel in (REL_RE, REL_CS):
        p = os.path.join(dst, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        shutil.copyfile(os.path.join(ROOT, rel), p)


def patch(dst, rel, old, new, count=1):
    p = os.path.join(dst, rel)
    with open(p, "rb") as f:
        raw = f.read()
    text = raw.decode("utf-8")
    if old not in text:
        raise SystemExit("变异锚点没找到（%s）：%s" % (os.path.basename(rel), old[:60]))
    text = text.replace(old, new, count)
    with open(p, "wb") as f:
        f.write(text.encode("utf-8"))


def run(dst):
    env = dict(os.environ)
    env["AR_ROOT"] = dst
    r = subprocess.run([sys.executable, VERIFY], capture_output=True, text=True, env=env, encoding="utf-8")
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def case(name, mutations, want_red=True):
    dst = tempfile.mkdtemp(prefix="arnoise-")
    try:
        mirror(dst)
        for rel, old, new in mutations:
            patch(dst, rel, old, new)
        code, out = run(dst)
        red = code != 0
        if red == want_red:
            print("  ok   %-46s → %s" % (name, "红（判据抓到了）" if red else "绿（原样）"))
            return True
        print("  FAIL %-46s → %s" % (name, "本该红却绿" if want_red else "本该绿却红"))
        for line in out.splitlines():
            if "FAIL" in line:
                print("        " + line.strip())
        return False
    finally:
        shutil.rmtree(dst, ignore_errors=True)


allok = True
print("== 原样：应当全绿 ==")
allok &= case("未改动的镜像树", [], want_red=False)

print()
print("== 六处变异：应当全红 ==")
allok &= case(
    "① 替身文本换回平台的名字",
    [(REL_RE, 'val ASSISTANT_TURN_TEXT = "（对方打了个招呼）"', 'val ASSISTANT_TURN_TEXT = "来自缘分小助手"')],
)
allok &= case(
    "② ctxText 退回不看 fromAssistant",
    [(REL_RE, "if (t.fromAssistant) ASSISTANT_TURN_TEXT else t.text", "t.text")],
)
allok &= case(
    "③ 「最近的对话」退回直出原文",
    [(REL_RE, "ctxText(t).replace(\"\\n\", \" \")", "t.text.replace(\"\\n\", \" \")")],
)
allok &= case(
    "④ 「# 注意」又引用代发招呼原文",
    [(REL_RE, '"对方那边刚递过来一句招呼（内容只有一句招呼，没有别的话）。"',
              '"这是平台替对方推过来的一句招呼（「${lastOther.text.take(12)}」）。"')],
)
allok &= case(
    "⑤ 去掉「对方说过就放行」",
    [(REL_RE, "text.contains(w) && !peerSaid.contains(w)", "text.contains(w)")],
)
allok &= case(
    "⑥ 去掉生成后的失败出口",
    [(REL_RE, """                if (jargon != null) {
                    // 两次都带着平台用语 → 这一轮不生成。上层会像"没写进去"那样往下走，
                    // 不会把这句话发出去。
                    lastHit = "提到平台机制「$jargon」"
                    continue
                }""", "")],
)
allok &= case(
    "⑦ 账又在验证之前清（重复发送）",
    [(REL_CS, """        val clicked = NodeQuery.clickNextUnread(""",
                """        if (demoActive) demoServedPeer = ""
        val clicked = NodeQuery.clickNextUnread(""")],
)

print()
print("反向验证：%s" % ("全部符合预期" if allok else "有不符合预期的项"))
raise SystemExit(0 if allok else 1)
