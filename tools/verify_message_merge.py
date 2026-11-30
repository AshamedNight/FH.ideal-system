#!/usr/bin/env python3
"""
验证「多轮 messages」的组装规则。

三条规则都是会被网关直接 400 或让模型误解的地方，靠肉眼看代码看不出对错：

1. 连续同向气泡必须合并（对方连发三条 = 一次打断，不是三句话）；
2. `system` 之后第一条必须是 `user`（DeepSeek 等会报
   `assistant message cannot be first`）；
3. 相邻两条不能同角色，最后一条必须是 `user`（不然模型是在续写自己的话）。

对应 Kotlin 里的 `ReplyEngine.mergeConsecutive` / `buildHistory`。
"""
import sys


class Turn:
    def __init__(self, text, from_other):
        self.text = text
        self.from_other = from_other


def merge_consecutive(turns):
    out = []
    for t in turns:
        text = t.text.strip()
        if not text:
            continue
        if out and out[-1].from_other == t.from_other:
            out[-1] = Turn(out[-1].text + "\n" + text, t.from_other)
        else:
            out.append(Turn(text, t.from_other))
    return out


def build_history(turns):
    out = []
    for t in merge_consecutive(turns):
        role = "user" if t.from_other else "assistant"
        text = t.text.strip()
        if not text:
            continue
        if not out and role == "assistant":
            continue
        if out and out[-1][0] == role:
            out[-1] = (role, out[-1][1] + "\n" + text)
        else:
            out.append((role, text))
    if out and out[-1][0] == "user":
        out.pop()
    return out


CASES = []


def check(desc, cond, detail=""):
    CASES.append((desc, cond, detail))


def main():
    # 1) 对方连发三条 → 合并成一条 user
    turns = [Turn("在吗", True), Turn("忙不忙", True), Turn("在干嘛", True)]
    merged = merge_consecutive(turns)
    check("三条对方气泡合并成一条", len(merged) == 1 and "\n" in merged[0].text,
          f"实际 {len(merged)} 条")

    # 2) 交替：对方 我方 对方 我方
    turns = [Turn("你好", True), Turn("你好啊", False), Turn("在干嘛", True), Turn("刚下班", False)]
    merged = merge_consecutive(turns)
    check("交替气泡不被合并", len(merged) == 4, f"实际 {len(merged)} 条")

    # 3) 开头是我方 → 历史首条不能是 assistant
    turns = [Turn("我先说的", False), Turn("她回的", True)]
    hist = build_history(turns)
    check("system 后首条不是 assistant", not hist or hist[0][0] == "user", str(hist))

    # 4) 末条是对方 → 从历史里去掉（tail user 已经引用）
    turns = [Turn("在吗", True), Turn("在", False), Turn("那你在干嘛", True)]
    hist = build_history(turns)
    check("末条对方的从历史移除", not hist or hist[-1][0] == "assistant", str(hist))

    # 5) 严格交替
    turns = [Turn("a", True), Turn("b", False), Turn("c", True), Turn("d", False), Turn("e", True)]
    hist = build_history(turns)
    roles = [r for r, _ in hist]
    ok = all(roles[i] != roles[i + 1] for i in range(len(roles) - 1))
    check("相邻不同角色", ok, str(roles))

    # 6) 只有我方消息 → 历史为空（不能以 assistant 开头）
    hist = build_history([Turn("我在", False), Turn("我在啊", False)])
    check("全是我方 → 历史为空", hist == [], str(hist))

    ok_all = True
    for desc, cond, detail in CASES:
        print(("  ✓ " if cond else "  ✗ ") + desc + ("" if cond else f"  ({detail})"))
        ok_all = ok_all and cond
    print("\n通过" if ok_all else "\n未通过：先改 buildHistory / mergeConsecutive")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
