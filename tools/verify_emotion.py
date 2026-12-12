#!/usr/bin/env python3
"""
验证情绪层（core/persona/Emotion.kt）与「你们之前聊过」的闸门。

## 为什么要单独验

情绪判定全是关键词表，**判错不报错**：把「好家伙」判成敷衍、把「积累」判成累，
出来的回复就会对着平静的一句话加油添醋 —— 屏幕上看不出是规则错了，只觉得"怪"。
和 verify_fact_extractor.py 一样，用同样几种真实会出现的句子钉住规则。

## 为什么从 .kt 源码里读词表，而不是在 Python 里抄一份

抄一份就会漂移：改了 Kotlin 忘了改脚本，这里永远是绿的（假通过）。
所以词表用正则从源码里抽，抽不到就直接失败 —— 那是脚本本身该修了。

用法：python tools/verify_emotion.py
"""
import re
import sys
import json
from pathlib import Path

KT = Path("app/src/main/java/com/autoreply/app/core/persona/Emotion.kt")
ENGINE = Path("app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt")


def fail(msg):
    print(f"  ✗ {msg}")
    return False


def read_words(src, name):
    """从 `SAD_WORDS = listOf(...)` / `COLD_WHOLE = setOf(...)` 里抽字符串。"""
    m = re.search(rf"{name}\s*=\s*(?:listOf|setOf)\((.*?)\)\s*\n", src, re.S)
    if not m:
        return None
    return [s for s in re.findall(r'"([^"]*)"', m.group(1)) if s]


def mood_of(text, words):
    """复刻 Emotion.moodOf：顺序 SAD → ANNOYED → TIRED → HAPPY → COLD。"""
    t = text.strip()
    if not t:
        return "NEUTRAL"
    for key in ("SAD_WORDS", "ANNOYED_WORDS", "TIRED_WORDS", "HAPPY_WORDS"):
        if any(w in t for w in words[key]):
            return key.replace("_WORDS", "")
    bare = t.strip("，。！？、～~… \t\n")
    if len(bare) <= 3 and bare in words["COLD_WHOLE"]:
        return "COLD"
    return "NEUTRAL"


def ago_text(days):
    if days >= 60:
        return f"{days // 30} 个月前"
    if days >= 21:
        return "半个多月前"
    if days >= 14:
        return "两周前"
    return f"{days} 天前"


def recap_line(first_days, last_days):
    """复刻 SessionStore.recapLine 的闸门（不含 SQL 部分）。"""
    if first_days < 2 or last_days < 2:
        return ""
    return f"第一次聊是{ago_text(first_days)}，上次聊是{ago_text(last_days)}。"


def main():
    ok = True

    if not KT.is_file():
        return fail(f"找不到 {KT}")

    src = KT.read_text(encoding="utf-8")
    words = {}
    for name in ("SAD_WORDS", "ANNOYED_WORDS", "TIRED_WORDS", "HAPPY_WORDS", "COLD_WHOLE"):
        got = read_words(src, name)
        if not got:
            ok = fail(f"{name} 没从源码里抽出来（改了写法就要同步改这个脚本）")
        words[name] = got or []
    if not ok:
        print("\n未通过：先让脚本能读到词表")
        return 1

    cases = [
        ("喊累", "今天累死了，还没下班", "TIRED"),
        ("加班", "又加班到现在", "TIRED"),
        ("闷烦", "烦死了，被领导骂了一顿", "ANNOYED"),
        ("吐槽离谱", "这事也太离谱了", "ANNOYED"),
        ("难受", "我妈住院了，我好难受", "SAD"),
        ("想哭", "今天真的想哭", "SAD"),
        ("开心", "我中奖了，太开心了", "HAPPY"),
        ("笑", "哈哈这个太逗了", "HAPPY"),
        ("单字敷衍", "嗯", "COLD"),
        ("带标点敷衍", "好的。", "COLD"),
        ("空串", "   ", "NEUTRAL"),
        ("只是报事", "我今天去买菜了", "NEUTRAL"),
        ("问到哪了", "你现在在哪呢", "NEUTRAL"),
        # 回归：contains 会把「好家伙」判成敷衍（"好"在 COLD 集合里），
        # 所以冷淡只能用"整条等于"来判。小陈的口头禅就是「好家伙哈」。
        ("口头禅不算冷淡", "好家伙哈", "NEUTRAL"),
        ("高兴里带好字", "好啊太棒了", "HAPPY"),
    ]
    for desc, text, want in cases:
        got = mood_of(text, words)
        ok = (got == want) and ok
        print(("  ✓ " if got == want else "  ✗ ") + f"moodOf：{desc}" + ("" if got == want else f"（实际 {got}，应为 {want}）"))

    # ---- 关系时间线的闸门：不够就一句都不说 ----
    recaps = [
        ("今天刚认识", 0, 0, ""),
        ("昨天刚认识", 1, 1, ""),
        ("隔了三天，但今天刚聊过", 10, 0, ""),
        ("隔了几天没聊", 12, 3, "第一次聊是12 天前，上次聊是3 天前。"),
        ("认识很久", 80, 4, "第一次聊是2 个月前，上次聊是4 天前。"),
        ("半年没聊", 200, 100, "第一次聊是6 个月前，上次聊是3 个月前。"),
    ]
    for desc, first, last, want in recaps:
        got = recap_line(first, last)
        ok = (got == want) and ok
        print(("  ✓ " if got == want else "  ✗ ") + f"recap：{desc}" + ("" if got == want else f"（实际 {got!r}，应为 {want!r}）"))

    # ---- 提示词接缝：三处必须真的挂上，否则就是"写了模块没调用" ----
    eng = ENGINE.read_text(encoding="utf-8") if ENGINE.is_file() else ""
    checks = [
        ("system 里挂上情绪层", "Emotion.systemBlock" in eng),
        ("user 里挂上情绪同频", "Emotion.userHint" in eng),
        ("喊累/难受时不提问", "Emotion.needsComfort(mood)" in eng),
        ("recap 进了 buildUser", "if (recap.isNotBlank())" in eng),
        ("分档边界 35/69", ("lv <= 35" in src) and ("lv <= 69" in src)),
        # 情绪层原来只吃 tone.emotion（强度），反应词表全体共用 → 两个人设一个味道。
        # 现在三个参数必须齐全：强度、声音、脾气，少一个就是"写了字段没人读"。
        ("情绪层三个参数都传了（强度/声音/脾气）",
         re.search(r"Emotion\.systemBlock\(\s*persona\.tone\.emotion,\s*persona\.voice,\s*persona\.emotionPattern\s*\)", eng) is not None),
        # 传进去还不够，得真的渲染出来 —— 否则字段在，提示词里一个字都没有（静默失效）。
        ("脾气真的渲染进了 system 文本", "pattern.render()" in src and "pattern.hasAny()" in src),
    ]
    for desc, cond in checks:
        ok = cond and ok
        print(("  ✓ " if cond else "  ✗ ") + "接缝：" + desc)

    # ---- 两个人设的声音必须真的不一样 ----
    # 用户的原话是「目前模仿的程度还是一般」—— 而曾经所有角色共用一套反应词，
    # 强度对了、人没变。这一条直接钉住"不许再回到同一个味道"。
    personas_dir = Path("app/src/main/assets/personas")
    voices = {}
    corpora = {}
    patterns = {}
    banned_says = []
    for p in sorted(personas_dir.glob("*.json")):
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            ok = fail(f"{p.name} 不是合法 JSON")
            continue
        v = obj.get("voice") or {}
        voices[p.stem] = [x for x in (v.get("reactions") or []) if isinstance(x, str) and x.strip()]
        # 脾气：四档里至少要有三档写了东西。缺一档意味着"她碰上那种事没反应"，
        # 模型就会拿通用反应填上去 —— 那正是这一段要治的病。
        ep = obj.get("emotion_pattern") or {}
        patterns[p.stem] = {k: (ep.get(k) or "").strip()
                            for k in ("happy", "annoyed", "sad", "tired")}
        # 这个人自己的语料：few_shot 的答案 + dialogues 里 role=self 的句子
        # + tone.catchphrases（口头禅是人设作者写进规格里的，算有出处）
        corpus = " ".join((e.get("a") or "") for e in (obj.get("few_shot") or []))
        for dl in obj.get("dialogues") or []:
            for t in dl.get("turns") or []:
                if (t.get("role") or "") == "self":
                    corpus += " " + (t.get("text") or "")
        corpus += " " + " ".join(
            x for x in ((obj.get("tone") or {}).get("catchphrases") or []) if isinstance(x, str)
        )
        corpora[p.stem] = corpus
        # never_say 里的引号有两种：禁止词（「亲」「宝」）是合法的，
        # 整句示范（「不知道唉，我不是济南人唉」）会被模型当模板照抄 —— 后者必须抓。
        # 区分口径：引号内出现标点且够长，就是一句话，不是词。
        for idx, rule in enumerate(obj.get("never_say") or [], 1):
            if not isinstance(rule, str):
                continue
            bad = [q for q in re.findall(r"「([^」]+)」", rule)
                   if len(q) >= 8 and re.search(r"[，。！？；]", q)]
            for q in bad:
                banned_says.append(f"{p.stem} never_say 第{idx}条：{q}")
        voices[p.stem + "\u0000parts"] = [x for x in (v.get("particles") or []) if isinstance(x, str) and x.strip()]

    for name, rs in list(voices.items()):
        if name.endswith("\u0000parts"):
            continue
        cond = len(rs) >= 4
        ok = cond and ok
        print(("  ✓ " if cond else "  ✗ ") + f"voice：{name} 有 {len(rs)} 个自己的反应词" +
              ("" if cond else "（少于 4 个，模型会挑不出花样，退回通用腔）"))
        # 词必须有出处：写一个这个人从没说过的话，模型会当成"通用反应词"用，
        # 结果又回到所有人都一样的腔调 —— 那正是这一段要治的病。
        corpus = corpora.get(name, "")
        stray = [w for w in rs if w not in corpus]
        cond2 = not stray
        ok = cond2 and ok
        print(("  ✓ " if cond2 else "  ✗ ") + f"voice：{name} 的反应词都能在他自己的语料里找到" +
              ("" if cond2 else f"（这几个没出现过：{'、'.join(stray)}）"))

    if len([k for k in voices if not k.endswith("\u0000parts")]) >= 2:
        dup = False
        names = [k for k in voices if not k.endswith("\u0000parts")]
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                a, b = set(voices[names[i]]), set(voices[names[j]])
                if a and a == b:
                    dup = True
                    ok = fail(f"{names[i]} 和 {names[j]} 的反应词完全一样")
        if not dup:
            print("  ✓ voice：各人设的反应词互不相同")

    # ---- 脾气必须写全，且两个人不能一个脾气 ----
    for name, ep in patterns.items():
        filled = [k for k, v in ep.items() if v]
        cond = len(filled) >= 3
        ok = cond and ok
        print(("  ✓ " if cond else "  ✗ ") + f"emotion_pattern：{name} 写了 {len(filled)}/4 档" +
              ("" if cond else f"（缺：{'、'.join(k for k in ep if k not in filled)}）"))
        # 写台词（带「」引号）会被模型原样搬进输出，这一步只想要行为描述。
        quoted = [k for k, v in ep.items() if "「" in v]
        cond2 = not quoted
        ok = cond2 and ok
        print(("  ✓ " if cond2 else "  ✗ ") + f"emotion_pattern：{name} 写的是行为不是台词" +
              ("" if cond2 else f"（{'、'.join(quoted)} 里带了引号台词，会被照抄）"))

    if len(patterns) >= 2:
        names = list(patterns)
        same = False
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                if patterns[names[i]] == patterns[names[j]]:
                    same = True
                    ok = fail(f"{names[i]} 和 {names[j]} 的脾气一模一样")
        if not same:
            print("  ✓ emotion_pattern：各人设的脾气互不相同")

    # ---- never_say 只写规矩，不写"可以这么说"的示范句 ----
    cond = not banned_says
    ok = cond and ok
    print(("  ✓ " if cond else "  ✗ ") + "never_say：引号里只有禁用词，没有整句示范" +
          ("" if cond else "（这几处会被模型当模板抄进输出）：\n      " + "\n      ".join(banned_says)))

    # ---- 破功检测放宽：一个感叹号/四个哈不许再被判破功 ----
    style = Path("app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt").read_text(encoding="utf-8")
    for desc, cond in [
        ("BIG_EXCLAIM 是三个以上", '[!！]{3,}' in style),
        ("BIG_LAUGH 是六个以上", '哈{6,}' in style),
        ("不再有 `!!` 直接判死", 'text.contains("!!")' not in style),
    ]:
        ok = cond and ok
        print(("  ✓ " if cond else "  ✗ ") + "放宽：" + desc)

    print("\n通过" if ok else "\n未通过：先改 Emotion.kt / ReplyEngine.kt")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
