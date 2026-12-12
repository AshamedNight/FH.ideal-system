#!/usr/bin/env python3
"""
验证「语义接地」层（core/llm/Grounding.kt）：对方问的是一件事，回复有没有答在点上。

## 为什么单独立一个脚本

真机反馈的原始例子是「对方问天气，回答的是吃饭了」。这类错误**编译能过、运行不报错、
日志里全是正常的 token 数** —— 它只是答了句废话，任何静态检查都抓不到。
唯一能钉住的办法是拿真实会出现的句子跑一遍判定。

## 为什么从 .kt 源码里抽词表，而不是在 Python 里另抄一份

和 tools/verify_emotion.py 同一条理由：抄一份就会漂移，改了 Kotlin 忘了改脚本，
这里永远是绿的（假通过）。所以词表用正则从源码抽，抽不到直接失败。

## 判据的取舍（这部分不是"越多越好"）

误伤一条好回复（判成跑题→逼模型重写）比漏判一条差回复更贵：多花一次调用，
还会把原本对的语气改坏。所以下面每一条"应当放行"的用例都和"应当拦下"同等重要。

用法：python tools/verify_grounding.py
"""
import re
import sys
from pathlib import Path

GROUNDING = Path("app/src/main/java/com/autoreply/app/core/llm/Grounding.kt")
ENGINE = Path("app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt")

AVOID = None
TOPICS = None
QUESTION_TAIL = None
QUESTION_HEAD = None
GREETING = None


def fail(msg):
    print(f"  ✗ {msg}")
    return False


def _list_literal(src, name):
    """抽 `name = listOf(...)` / `name = setOf(...)` 里的字符串。"""
    m = re.search(rf"{name}\s*=\s*(?:listOf|setOf)\((.*?)\)\s*\n", src, re.S)
    if not m:
        return None
    return [s for s in re.findall(r'"([^"]*)"', m.group(1)) if s]


def load(src):
    """抽出 TOPICS / AVOID / QUESTION_TAIL / QUESTION_HEAD / GreetingWords。"""
    global AVOID, TOPICS, QUESTION_TAIL, QUESTION_HEAD, GREETING

    AVOID = _list_literal(src, "AVOID")
    QUESTION_TAIL = _list_literal(src, "QUESTION_TAIL")
    QUESTION_HEAD = _list_literal(src, "QUESTION_HEAD")
    GREETING = _list_literal(src, "GreetingWords")

    # TOPICS 是 listOf(TopicRule(label=..., triggers=listOf(...), answerChars=listOf(...)))
    block = re.search(r"TOPICS\s*=\s*listOf\((.*?)\n    \)\n", src, re.S)
    if not block:
        return False
    topics = []
    for m in re.finditer(
        r'TopicRule\(\s*label\s*=\s*"([^"]*)",\s*triggers\s*=\s*listOf\((.*?)\),\s*'
        r'answerChars\s*=\s*listOf\((.*?)\),\s*\)',
        block.group(1),
        re.S,
    ):
        label, trig, ans = m.group(1), m.group(2), m.group(3)
        topics.append(
            (
                label,
                [s for s in re.findall(r'"([^"]*)"', trig) if s],
                [s for s in re.findall(r'"([^"]*)"', ans) if s],
            )
        )
    TOPICS = topics
    return bool(topics)


def is_question(text):
    """复刻 Grounding.isQuestion。"""
    t = text.strip()
    if not t:
        return False
    if "？" in t or "?" in t:
        return True
    if t in (GREETING or []):
        return False
    # 正反问「冷不冷」：同一个字夹着「不」再说一遍（必须排在招呼之后，「在不在」是招呼）
    if re.search(r"([\u4e00-\u9fa5])不\1", t):
        return True
    bare = t.rstrip("。，！!… ")
    if any(bare.endswith(x) for x in (QUESTION_TAIL or [])):
        return True
    return any(x in bare for x in (QUESTION_HEAD or []))


def off_topic(reply, peer):
    """复刻 Grounding.offTopic。返回 None 表示放行。"""
    if not reply.strip() or not peer.strip():
        return None
    if not is_question(peer):
        return None
    topic = None
    for label, trig, ans in TOPICS or []:
        if any(t in peer for t in trig):
            topic = (label, ans)
            break
    if topic is None:
        return None
    label, ans = topic
    if any(a in reply for a in ans):
        return None
    if any(a in reply for a in (AVOID or [])):
        return None
    bare = reply.strip("，。！!？！?… ")
    if len(bare) <= 4:
        return None
    return f"没回答对方问的{label}这件事"


def main():
    ok = True

    if not GROUNDING.is_file():
        return fail(f"找不到 {GROUNDING}")
    src = GROUNDING.read_text(encoding="utf-8")

    if not load(src):
        return fail("TOPICS 没从源码里抽出来（改了写法就要同步改这个脚本）")
    for name, got in (
        ("AVOID", AVOID),
        ("QUESTION_TAIL", QUESTION_TAIL),
        ("QUESTION_HEAD", QUESTION_HEAD),
        ("GreetingWords", GREETING),
    ):
        if not got:
            ok = fail(f"{name} 没抽出来")
    if not ok:
        print("\n未通过：先让脚本能读到词表")
        return 1

    # ---- 必须拦下：用户报的那个原始 bug ----
    must_catch = [
        ("问天气答吃饭（原始 bug）", "今天天气咋样", "还没吃，等会儿点个外卖"),
        ("问冷问答上班", "外面冷不冷", "今天上班上到九点，累死了"),
        ("问吃饭答天气", "你吃饭了吗", "今天挺热的，三十多度"),
        ("问几点答吃面", "现在几点了", "刚煮了碗面，好吃"),
        ("问睡没睡答看剧", "睡了吗", "在看《天道》，挺好看的"),
        ("下雨天问带伞答自己没带", "今天下雨了吗", "我就爱这种天气，适合在家躺着"),
    ]
    for desc, peer, reply in must_catch:
        got = off_topic(reply, peer)
        ok = (got is not None) and ok
        print(("  ✓ " if got else "  ✗ ") + f"拦下：{desc}" + ("" if got else "（没拦住，模型会照发这句废话）"))

    # ---- 必须放行：这些是好回复，拦了就是误伤 ----
    must_pass = [
        ("正常答天气", "今天天气咋样", "挺冷的，出门得穿厚点"),
        ("正常答冷", "外面冷不冷", "冷，风挺大，你那边呢"),
        ("正常答吃", "你吃饭了吗", "还没呢，等会儿煮点面"),
        ("正常答几点", "现在几点了", "快十一点了，你还不睡"),
        # 显式承认不知道：这是本层最希望模型学会的写法，绝不能判成跑题
        ("承认不知道", "今天天气咋样", "没注意看，一整天都在屋里"),
        ("承认没出门", "下雨了吗", "没出门，不太清楚"),
        # 只冒一个反应 = 没听清，比编一个答案诚实
        ("只给了个反应", "你吃饭了吗", "啊？"),
        # 反问式接话：把问题递回去，也是真人写法
        ("反问回去", "今天天气咋样", "你那边咋样？我这边阴着"),
        # 不是问句：对方在报事，不该套"必须正面回答"
        ("对方在报事", "今天好冷啊", "可不是，我刚出门差点冻回去"),
        ("对方在打招呼", "在吗", "在的，咋啦"),
        # 工作类不判：正确答案太发散，关键词一定会误伤
        ("工作类不判", "你做什么工作的", "电商运营，天天跟数字打交道"),
        ("位置类不判", "你现在在哪呢", "济南历城区华山这边"),
    ]
    for desc, peer, reply in must_pass:
        got = off_topic(reply, peer)
        ok = (got is None) and ok
        print(("  ✓ " if got is None else "  ✗ ") + f"放行：{desc}" + ("" if got is None else f"（被误判成「{got}」）"))

    # ---- 问句判定：招呼不能被当成提问 ----
    q_cases = [
        ("带问号", "今天天气咋样？", True),
        ("吗字尾", "你吃饭了吗", True),
        ("咋样尾", "外面天气咋样", True),
        ("什么", "你在做什么", True),
        # 正反问：最口语的一类问法，尾字判据对它完全无效（「冷不冷」是以「冷」收尾的）
        ("正反问 冷不冷", "外面冷不冷", True),
        ("正反问 热不热", "今天热不热", True),
        ("正反问 好不好", "明天一起吃饭好不好", True),
        ("在吗不算提问", "在吗", False),
        ("在不在是招呼不是提问", "在不在", False),
        ("你好不算提问", "你好", False),
        ("报事不是提问", "今天好冷", False),
        ("陈述句", "我刚下班到家", False),
    ]
    for desc, text, want in q_cases:
        got = is_question(text)
        ok = (got == want) and ok
        print(("  ✓ " if got == want else "  ✗ ") + f"isQuestion：{desc}" + ("" if got == want else f"（实际 {got}，应为 {want}）"))

    # ---- 接线：写了判定却没调用，等于没写 ----
    eng = ENGINE.read_text(encoding="utf-8") if ENGINE.is_file() else ""
    wiring = [
        ("破功检测里调了 offTopic", "Grounding.offTopic(" in eng),
        ("对方提问时给出正面回答的要求", 'Grounding.isQuestion(lastOther.text)' in eng),
        ("这条要求排在 buildUser 文末（权重最高处）",
         eng.find("# 他在问你一件事") > eng.find("# 这几条是这条线上必须守的") if "# 他在问你一件事" in eng else False),
        ("system 里那句全局的「带一点自己的信息」已经不在",
         "带一点自己的信息" not in eng.split("# 关于提问")[0] or "对方只是打了个招呼" in eng),
        ("打招呼才要求补充自己的信息", "对方只是打了个招呼" in eng),
        ("offTopic 的原因前缀与 OFF_TOPIC 常量一致",
         'OFF_TOPIC = "没回答"' in eng and 'startsWith(OFF_TOPIC)' in eng),
    ]
    for desc, cond in wiring:
        ok = cond and ok
        print(("  ✓ " if cond else "  ✗ ") + "接缝：" + desc)

    print("\n通过" if ok else "\n未通过：先改 Grounding.kt / ReplyEngine.kt")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
