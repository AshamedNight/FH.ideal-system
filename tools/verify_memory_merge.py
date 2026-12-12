#!/usr/bin/env python3
"""
ConversationMemory.merge 的算法复刻 + 场景验证。

为什么用 Python 复刻：本机没有 JDK/Android SDK，跑不了单元测试；
而"接缝"这类纯逻辑错误在真机上的表现是"聊长了回复对不上"，很难一眼看出来。
这里把同一套判定写成 Python，用几个真实形状的窗口跑一遍，
断言"该续的续上、该忽略的不倒退、换人必须重置"。

对应源码：app/src/main/java/com/autoreply/app/core/llm/ConversationMemory.kt
改那边时记得同步改这里，否则这个脚本会变成假的"已通过"。
"""

MAX_TURNS = 120
OVERLAP_MAX = 8


class Turn:
    def __init__(self, text, from_other):
        self.text = text
        self.from_other = from_other

    def key(self):
        return (self.text.strip(), self.from_other)

    def __repr__(self):
        return ("对方:" if self.from_other else "我方:") + self.text


def same(a, b):
    return a.key() == b.key()


def tail_overlap(cached, fresh):
    k_max = min(OVERLAP_MAX, len(cached), len(fresh))
    for k in range(k_max, 0, -1):
        if all(same(cached[len(cached) - k + i], fresh[i]) for i in range(k)):
            return k
    return 0


def is_older_window(fresh, cached):
    if len(fresh) > len(cached):
        return False
    j = 0
    for t in fresh:
        while j < len(cached) and not same(cached[j], t):
            j += 1
        if j >= len(cached):
            return False
        j += 1
    return True


def merge(cached, fresh):
    """返回 (结果列表, 判定标签)。"""
    fresh = [t for t in fresh if t.text.strip()]
    if not fresh:
        return list(cached), "空读"
    if not cached:
        return fresh[-MAX_TURNS:], "初始化"

    k = tail_overlap(cached, fresh)
    if k > 0:
        out = cached + fresh[k:]
        return out[-MAX_TURNS:], f"尾部重叠 {k}"

    if is_older_window(fresh, cached):
        return list(cached), "旧窗口（用户翻历史，保持不动）"

    anchor = cached[-1]
    at = -1
    for i in range(len(fresh) - 1, -1, -1):
        if same(fresh[i], anchor):
            at = i
            break
    if at >= 0:
        out = cached + fresh[at + 1:]
        return out[-MAX_TURNS:], f"锚点 #{at}"

    return fresh[-MAX_TURNS:], "对不上 → 重置"


def t(*pairs):
    return [Turn(s, o) for s, o in pairs]


def show(case, got, want, tag):
    ok = [x.key() for x in got] == [x.key() for x in want]
    print(("  ✓ " if ok else "  ✗ ") + f"{case}  [{tag}]")
    if not ok:
        print("      期望:", want)
        print("      实际:", got)
    return ok


def main():
    ok = True

    # 1. 正常续聊：屏幕窗口顶部就是记忆的最后一条
    cached = t(("a", True), ("b", False), ("c", True))
    fresh = t(("c", True), ("d", False))
    got, tag = merge(cached, fresh)
    ok &= show("正常续聊", got, t(("a", True), ("b", False), ("c", True), ("d", False)), tag)

    # 2. 老了被顶上去：记忆很长，屏幕上只剩最后几轮 + 新的一句
    cached = t(*[(f"m{i}", i % 2 == 0) for i in range(10)])
    fresh = t(*[(f"m{i}", i % 2 == 0) for i in range(5, 10)], ("new", True))
    got, tag = merge(cached, fresh)
    ok &= show("窗口滑动", got, t(*[(f"m{i}", i % 2 == 0) for i in range(10)], ("new", True)), tag)

    # 3. 用户往上翻历史：这一屏全是"过去"，绝不能把记忆倒退回十分钟前
    cached = t(*[(f"m{i}", i % 2 == 0) for i in range(10)])
    fresh = t(("m2", True), ("m3", False), ("m4", True))
    got, tag = merge(cached, fresh)
    ok &= show("翻历史不倒退", got, cached, tag)

    # 4. 换人 / 消息被清理：三条判定全不成立 → 必须重置
    got, tag = merge(cached, t(("x", True), ("y", False)))
    ok &= show("换人重置", got, t(("x", True), ("y", False)), tag)

    # 5. 屏幕顶部多出一条更早的（记忆里没有）：重叠为 0，但锚点在中间 → 仍能续
    cached = t(("a", True), ("b", False), ("c", True))
    fresh = t(("x", True), ("a", True), ("b", False), ("c", True), ("d", False))
    got, tag = merge(cached, fresh)
    ok &= show("顶部多一条", got, t(("a", True), ("b", False), ("c", True), ("d", False)), tag)

    # 6. 同一句话被说过两次：只该续上后面真正的新消息，不能重复
    cached = t(("在吗", True), ("在", False), ("在吗", True))
    fresh = t(("在吗", True), ("聊会儿", False))
    got, tag = merge(cached, fresh)
    ok &= show("重复句子", got, t(("在吗", True), ("在", False), ("在吗", True), ("聊会儿", False)), tag)

    # 7. 同文不同向（我发的"好"和对方发的"好"）不能被当成同一条
    cached = t(("好", False))
    fresh = t(("好", True))
    got, tag = merge(cached, fresh)
    ok &= show("同文不同向", got, t(("好", True)), tag)

    # ---- 读降级平台（他趣/觅友）自记账 appendFallback / recordFallbackSelf ----
    def append_fallback(bucket, updated_at, incoming, now, reengage=False, unnamed=False, explicit_new_peer=False):
        ttl = 15 * 60_000 if unnamed else 30 * 60_000
        if updated_at > 0 and now - updated_at > ttl:
            bucket = []
        fresh = [x for x in incoming if x.text.strip()]
        if not fresh:
            return list(bucket), updated_at
        known_other = {x.text.strip() for x in bucket[-12:] if x.from_other}
        new_in = [x for x in fresh if (not x.from_other) or (x.text.strip() not in known_other)]
        if new_in:
            out = list(bucket)
            for x in new_in:
                if not out or not same(out[-1], x):
                    out.append(x)
            return out[-MAX_TURNS:], now
        if explicit_new_peer:
            out = list(bucket)
            tail = fresh[-1]
            if not out or not same(out[-1], tail):
                out.append(tail)
            return out[-MAX_TURNS:], now
        out = list(bucket)
        if not reengage and out and not out[-1].from_other:
            out.pop()
        if not out:
            out = fresh[-MAX_TURNS:]
        return out, now

    def record_fallback_self(bucket, text, now):
        clean = text.strip()
        if not clean:
            return list(bucket), now
        out = list(bucket)
        self_t = Turn(clean, False)
        if out and not out[-1].from_other:
            out[-1] = self_t
        else:
            out.append(self_t)
        return out[-MAX_TURNS:], now

    # 8. 三轮双边接续 + 旧通知重放去重
    b, ts = [], 0
    b, ts = append_fallback(b, ts, t(("在吗", True), ("你在干嘛", True)), 1000)
    b, ts = record_fallback_self(b, "刚忙完呀", 2000)
    b, ts = append_fallback(b, ts, t(("在吗", True), ("这么辛苦呀", True)), 3000)
    b, ts = record_fallback_self(b, "还行习惯了", 4000)
    b, ts = append_fallback(b, ts, t(("在吗", True), ("吃晚饭了吗", True)), 5000)
    ok &= show(
        "读降级三轮自记账+旧通知去重",
        b,
        t(("在吗", True), ("你在干嘛", True), ("刚忙完呀", False), ("这么辛苦呀", True), ("还行习惯了", False), ("吃晚饭了吗", True)),
        "fallback",
    )

    # 9. 用户没发出去点「换一句」重生成：应弹掉末尾旧草稿，不被拦成"最后一句是你发的"
    b2, ts2 = record_fallback_self(b, "还没呢你吃了没", 6000)
    b2, ts2 = append_fallback(b2, ts2, t(("在吗", True), ("吃晚饭了吗", True)), 7000, reengage=False)
    ok &= show("读降级换一句弹掉旧草稿", b2[-2:], t(("还行习惯了", False), ("吃晚饭了吗", True)), "regen")

    # 10. 对方隔轮再次回"嗯"，由新复制触发（explicit_new_peer=True）仍保留上一句我方发言
    b3, ts3 = [], 0
    b3, ts3 = append_fallback(b3, ts3, t(("嗯", True)), 1000, explicit_new_peer=True)
    b3, ts3 = record_fallback_self(b3, "咋了这么冷淡", 2000)
    b3, ts3 = append_fallback(b3, ts3, t(("嗯", True)), 3000, explicit_new_peer=True)
    ok &= show("读降级隔轮重复短词保留我方", b3, t(("嗯", True), ("咋了这么冷淡", False), ("嗯", True)), "explicit")

    # 11. 读降级破冰：保留末尾我方发言
    b4, ts4 = record_fallback_self(b3, "那我忙会儿去", 4000)
    b4, ts4 = append_fallback(b4, ts4, t(("嗯", True)), 5000, reengage=True)
    ok &= show("读降级破冰保留我方末句", b4[-2:], t(("嗯", True), ("那我忙会儿去", False)), "reengage")

    # 12. 无昵称活跃桶超 15 分钟自动清空防串人
    b5, ts5 = append_fallback(b4, ts4, t(("你好呀", True)), ts4 + 16 * 60_000, unnamed=True)
    ok &= show("读降级无昵称15分钟过期清空", b5, t(("你好呀", True)), "ttl")

    print()
    print("全部通过" if ok else "有场景不符，先修算法")
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    sys.exit(main())
