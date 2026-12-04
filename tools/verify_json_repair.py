#!/usr/bin/env python3
"""
工坊「模型提炼」的 JSON 解析：语义用例 + Kotlin 侧接缝。

## 为什么要有这个脚本

用户报的错是「模型没有返回合法 JSON（片段：{"anchors":[{"k":"称呼","v":"对方」。
那句话里的片段**永远是 JSON 的开头**，看一百遍也看不出真原因（字数用完了），
而修法有三种、方向完全相反。改完之后如果只靠真机试一次，等于没验。

## 两件事

1. **语义用例**：把同一套算法用 Python 写一遍（本机无 JDK），喂 11 个样本，
   包括被截断在数组中间、字符串中间、只剩开头。断言"救回来的是不是那份数据"。
   Kotlin 那份和这份是等价实现 —— 所以另一半必须查接缝，否则改坏了也绿。
2. **接缝**：不查"名字存在"（这个项目里查名字的判据假绿过），查**调用顺序**
   —— `extractJsonObject` 的定义位置必须早于 `closeJson(...)` 的调用，
   调用又必须早于 `closeJson` 的定义。少任何一环就说明那段代码根本没接上。
"""
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
KT_UI = os.path.join(HERE, "..", "app", "src", "main", "java", "com", "autoreply", "app", "ui")
KT_LLM = os.path.join(HERE, "..", "app", "src", "main", "java", "com", "autoreply", "app", "core", "llm")


# ---------- 与 StudioActivity.kt 等价的实现（改一边必须改另一边） ----------

def cut_points(s):
    """元素边界（} ]）优先，同组内从后往前；逗号组排后面。"""
    boundary, comma = [], []
    in_str = esc = False
    for i, c in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c in "}]":
            boundary.append(i + 1)
        elif c == ",":
            comma.append(i + 1)
    return list(reversed(boundary)) + list(reversed(comma))


def close_json(prefix):
    stack = []
    in_str = esc = False
    for c in prefix:
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            stack.append("}")
        elif c == "[":
            stack.append("]")
        elif c in "}]":
            if not stack or stack.pop() != c:
                return None
    sb = list(prefix)
    if in_str:
        sb.append('"')
    while stack:
        close = stack.pop()
        while sb and (sb[-1] == "," or sb[-1].isspace()):
            sb.pop()
        sb.append(close)
    return "".join(sb)


def normalize(text):
    try:
        o = json.loads(text)
    except Exception:
        return None
    if not isinstance(o, dict) or not o:
        return None
    return o


def extract_json_object(raw):
    s = raw.strip()
    start = s.find("{")
    if start < 0:
        return None
    body = s[start:]
    for junk in ("```json", "```JSON", "```"):
        body = body.replace(junk, "")
    body = body.replace("\u201c", '"').replace("\u201d", '"')
    r = normalize(body)
    if r:
        return r
    r = normalize(body.rstrip().rstrip(","))
    if r:
        return r
    for cut in cut_points(body):
        fixed = close_json(body[:cut])
        if fixed is None:
            continue
        r = normalize(fixed)
        if r:
            return r
    return None


# ---------- 用例 ----------

CASES = [
    # (说明, 输入, 期望的 dict / None)
    ("干净 JSON", '{"a":1}', {"a": 1}),
    ("Markdown 围栏", '```json\n{"a":1}\n```', {"a": 1}),
    ("前面有废话", '好的，结果如下：\n{"a":1}', {"a": 1}),
    ("全角引号", '{\u201ca\u201d:1}', {"a": 1}),
    ("尾逗号", '{"a":1,}', {"a": 1}),
    (
        "截断在数组元素中间：丢掉半条，留下完整的那条",
        '{"anchors":[{"k":"称呼","v":"小陈"},{"k":"年龄","v":"2',
        {"anchors": [{"k": "称呼", "v": "小陈"}]},
    ),
    ("截断在纯值数组尾部", '{"a":1,"b":[1,2,', {"a": 1, "b": [1, 2]}),
    ("截断在字符串值中间", '{"a":"完整","b":"半', {"a": "完整"}),
    (
        "截断得只剩开头：只剩 key 也照收，工坊会把无值的过滤掉",
        '{"anchors":[{"k":"称呼","v":"对方',
        {"anchors": [{"k": "称呼"}]},
    ),
    ("根本不是 JSON", "抱歉，我不能这样做。", None),
    ("空对象没有意义", "{}", None),
]


def run_cases():
    ok = True
    for name, raw, expect in CASES:
        got = extract_json_object(raw)
        if got != expect:
            ok = False
            print(f"  ✗ {name}")
            print(f"      输入 : {raw[:60]!r}")
            print(f"      期望 : {expect}")
            print(f"      实际 : {got}")
        else:
            print(f"  ✓ {name}")
    return ok


# ---------- Kotlin 侧接缝 ----------

def read(path):
    return io.open(path, encoding="utf-8").read()


def index_or_fail(src, needle, label, fails):
    i = src.find(needle)
    if i < 0:
        fails.append(f"找不到 {label}：{needle}")
    return i


def check_wiring():
    fails = []
    studio = read(os.path.join(KT_UI, "StudioActivity.kt"))
    llm = read(os.path.join(KT_LLM, "LlmClient.kt"))

    # 1. 截断修复真的接在同一份数据上（定义 → 调用 → 被调函数的定义）
    i_fn = index_or_fail(studio, "private fun extractJsonObject", "extractJsonObject 定义", fails)
    i_call = index_or_fail(studio, "closeJson(body.substring(0, cut))", "extractJsonObject 里调 closeJson", fails)
    i_def = index_or_fail(studio, "private fun closeJson", "closeJson 定义", fails)
    i_cut_call = index_or_fail(studio, "cutPoints(body)", "extractJsonObject 里调 cutPoints", fails)
    i_cut_def = index_or_fail(studio, "private fun cutPoints", "cutPoints 定义", fails)
    if -1 not in (i_fn, i_call, i_def) and not (i_fn < i_call < i_def):
        fails.append("closeJson 的调用没有落在 extractJsonObject 里（顺序不对）")
    if -1 not in (i_fn, i_cut_call, i_cut_def) and not (i_fn < i_cut_call < i_cut_def):
        fails.append("cutPoints 的调用没有落在 extractJsonObject 里（顺序不对）")

    # 2. 补括号前必须吃掉尾逗号，否则 `[1,2,` → `[1,2,]` 非法
    if i_def < 0:
        fails.append("没有 closeJson，跳过函数体检查")
    else:
        body_close = studio[i_def + len("private fun "):].split("private fun ")[0]
        if "deleteCharAt" not in body_close:
            fails.append("closeJson 里没有去掉尾逗号（补出来会是 [1,2,]）")

    # 3. cutPoints 必须让元素边界优先（混排会救出半条只有 key 的数据）
    if i_cut_def >= 0:
        body_cut = studio[i_cut_def:].split("\n    private fun ")[0]
        ret = [ln for ln in body_cut.split("\n") if "return" in ln and "boundary" in ln]
        if not ret:
            fails.append("cutPoints 里没有把 boundary 作为返回值")
        elif "sorted" in ret[0] or "comma" not in ret[0]:
            fails.append("cutPoints 的返回不是「元素边界优先、逗号在后」（混排会先命中逗号）")

    # 4. 失败分型：三个条件都要在，且都真的被用上
    for needle, label in [
        ("res.truncated", "explainExtractFailure 里的截断判定"),
        ("explainExtractFailure(res, maxTokens)", "Ok 分支调用分型"),
        ("looksLikeTokenLimit(res.reason)", "max_tokens 降级的触发条件"),
    ]:
        index_or_fail(studio, needle, label, fails)

    # 5. finish_reason 必须从服务端一路传到 Result.Ok
    for needle, label in [
        ('optString("finish_reason")', "LlmClient 读 finish_reason"),
        ('val finishReason: String = ""', "Result.Ok 带 finishReason"),
        ("Result.Ok(text, inTok, outTok, finish)", "Result.Ok 传入 finish"),
        ("val truncated: Boolean", "Ok.truncated 派生属性"),
    ]:
        index_or_fail(llm, needle, label, fails)
    if 'finishReason.equals("length", true)' not in llm:
        fails.append("truncated 的判据不是 finish_reason == length")

    return fails


def main():
    print("== 1. 截断修复的语义用例（Python 等价实现） ==")
    ok_cases = run_cases()
    print()
    print("== 2. Kotlin 侧接缝 + finish_reason 透传 ==")
    fails = check_wiring()
    if fails:
        for f in fails:
            print("  ✗ " + f)
    else:
        print("  ✓ 接线完整：extractJsonObject → closeJson/cutPoints，且 finish_reason 透传到分型")

    if ok_cases and not fails:
        print()
        print("✓ JSON 修复可用：截断时丢掉半条、保住前面所有完整内容")
        return 0
    print()
    print("✗ 未通过 —— 这份算法是用户点一次要花钱的路径，别带病 push。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
