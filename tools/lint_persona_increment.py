#!/usr/bin/env python3
"""
人设「增量体检」：从女娲（alchaincyf/nuwa-skill）的「增量筛」搬来的一条判据。

判据原文是一句话：
    「不看这份文档的模型，会不会也这么说？会，就压缩或删掉。」

为什么值得单独做成工具：这句话是人设「太正经、像 AI」的机制级解释。
模型的先验里已经装着「25 岁女生 = 温柔、接地气、不端着、带点小幽默」，
我们再把这些词写进 identity，等于**什么都没加**——token 付了，信息量是零，
模型最后还是只能演它的先验。真人之所以像真人，靠的是先验里没有的那部分：
橘子堆到地上、貂蝉玩了 7 年、11 点多就睡、哈尔滨适合旅游不适合工作。

所以这里不数「写了多少字」，数的是**有多少条是模型自己写不出来的**。

四类，只有最后一类是问题：

  具体设定  有数字、专名、地名、可感的物 → 增量，是这个人独有的
  行为守则  「遇到 X 就 Y」的做法           → 不是增量，但有用（教动作）
  通用禁令  「不编造」「不装懂」这类          → 不是增量，是安全网
  空泛形容  「松弛自然、接地气、不端着」      → 零增量，模型本来就会写

守则和通用禁令**不计入增量率的分母**。它们的作用是防漂移（别写成客服），
不是建人设；把它们算进「废话」会让这个指标失去意义——删掉它们人设只会更差。

增量率 = 具体设定 / (具体设定 + 空泛形容)
  它的含义是：这份人设里"描述性格"的那部分，有多少是真的在描述**这个人**。
  不衡量「够不够丰满」（那是 check_persona_richness.py 的事），
  只衡量「有没有说废话」。

这是「具体度」的代理指标，不是真的让裸模型写一遍再比对——那种做法要联网、
要 key、每次结果还不一样，跑不进 precheck。代理指标的已知盲区：
把「初识慢热、熟了话多」判成空泛是对的，但把某些确实有区分度的抽象描述
（比如「不评判别人」）也判成空泛，需要人来看一眼再决定。所以默认只报告，
加 --strict 才返回非零。

用法：
    python tools/lint_persona_increment.py            # 报告，永远返回 0
    python tools/lint_persona_increment.py --strict    # 空泛条数超阈值时返回 1
"""
import glob
import json
import re
import sys

# ---------------------------------------------------------------- 词表
#
# 这些词不是「坏词」，是**模型先验里就有的词**。判断依据只有一条：
# 随便换一个人设，这句还成立吗？成立，就是零增量。
#
# 维护方式：跑出新的人设后，如果模型把某句写得特别顺、特别像「人设模板」，
# 把那句里的形容词补进来。词表变长不会误伤具体句子——具体句子靠
# 数字/专名/地名过的关，不靠形容词多少。
GENERIC_WORDS = [
    "松弛", "自然", "接地气", "不端着", "随和", "温柔", "慢热", "粘人",
    "活泼", "健谈", "开朗", "直爽", "真诚", "实在", "踏实", "靠谱",
    "善良", "体贴", "细心", "幽默", "大方", "从容", "淡定", "通透",
    "有分寸", "独立", "自信", "阳光", "热情", "稳重", "成熟", "冷静",
    "理智", "感性", "敏感", "坦率", "不做作", "三观正", "有想法", "有主见",
    "好奇", "好学", "上进", "自律", "佛系", "慵懒", "拖延", "社恐",
    "内向", "外向", "亲和", "亲切", "耐心", "认真", "干脆", "利落",
    "有趣", "反差", "调皮", "可爱", "普通", "正常人", "有生活",
]

# 可感的日常具体物：出现即说明这句在讲**某件事**，不是在讲性格。
CONCRETE_NOUNS = [
    "橘子", "蛋糕", "披萨", "咖啡", "拿铁", "火锅", "牛肉", "炒年糕",
    "猫", "狗", "娃娃", "拼豆", "手工", "火车票", "机票", "玩偶", "打油诗",
    "王者", "貂蝉", "爬山", "散步", "做饭", "夜班", "病房", "病历",
    "易经", "八字", "紫微", "占星", "英语六级", "副业", "硬件", "大数据",
]

# 地名：判断「有没有落到具体的地方」。后缀式兜底，避免城市名写不全。
LOC_SUFFIX = ("市", "区", "县", "路", "街", "省", "镇", "站", "村")
LOC_NAMES = (
    "淄博", "济南", "上海", "哈尔滨", "云南", "广州", "苏州", "嘉兴",
    "西藏", "文山", "红河", "张店", "历城", "华山", "北京路",
)

# 守则的语法标记：出现这些，说明这句在讲「不许做什么」，不是「她是什么人」。
GUARD_MARKS = (
    "不用", "不说", "不要", "绝不", "不主动", "不擅自", "不许", "不发",
    "不编造", "不透露", "不打听", "不兜售", "不装", "别", "禁止", "避免",
)
GUARD_HEADS = ("不", "绝", "勿", "别")

# 假朋友：这些词是别的词的一部分，命中不算抽象词。
# 「偏好奇幻」里的「好奇」不是性格词，「敏感」在「过敏」里也不是。
FALSE_FRIENDS = {
    "好奇": ("偏好奇",),
    "敏感": ("过敏", "敏感词"),
    "自然": ("大自然",),
    "普通": ("普通话",),
}

# 数字/书名/Latin 这些是「模型编不出来的锚点」。有锚点的句子直接算具体。
RE_DIGIT = re.compile(r"\d")
RE_CN_NUM = re.compile(r"[一二三四五六七八九十两]{1,3}(?=[岁点天年条个块年级])")
RE_BOOK = re.compile(r"《[^》]{1,20}》")
# 至少 3 个字母才算：2 个字母的 AI / OK / UP 是语气词级别，当锚点会误判
# （「不说做 AI」是守则，不是设定）。
RE_LATIN = re.compile(r"[A-Za-z]{3,}")
RE_MBTI = re.compile(r"\b(INFP|INFJ|INTJ|INTP|ENFP|ENFJ|ENTJ|ENTP|ISFP|ISFJ|ISTJ|ISTP|ESFP|ESFJ|ESTJ|ESTP)\b")
RE_QUOTE = re.compile(r"[「『][^」』]{2,20}[」』]")
# 「遇到 X 时，用 Y」是守则的正面写法（挡、拒、转移不用否定词），
# 不认这种句式的话，一半守则会被漏进「中性」。
RE_COND = re.compile(r"(遇到|面对|当|要是|如果|对方)[^，。；]{0,24}(时|的时候)?[，,]")

MAX_SENT = 160  # 一句话超过这个长度，提示拆


def split_sentences(text):
    """按句号/分号/换行切。identity 是一大段，必须切细才能逐条判。"""
    parts = re.split(r"[。；\n]", text)
    return [p.strip() for p in parts if len(p.strip()) >= 6]


def spec_hits(s):
    """具体度：数字、书名、Latin、引号台词、地名、可感物。"""
    hits = []
    if RE_DIGIT.search(s) or RE_CN_NUM.search(s):
        hits.append("数字")
    if RE_BOOK.search(s):
        hits.append("书名")
    if RE_LATIN.search(s):
        hits.append("英文")
    if RE_QUOTE.search(s):
        hits.append("原话")
    for n in LOC_NAMES:
        if n in s:
            hits.append("地名:" + n)
            break
    else:
        for suf in LOC_SUFFIX:
            if re.search(r"[\u4e00-\u9fa5]{2}" + suf, s):
                hits.append("地名后缀:" + suf)
                break
    for n in CONCRETE_NOUNS:
        if n in s:
            hits.append("具体物:" + n)
            break
    return hits


def gen_words(s):
    """命中的抽象词。同一个词只算一次，避免「自然自然自然」刷分。"""
    seen = []
    for w in GENERIC_WORDS:
        if w not in s or w in seen:
            continue
        if any(bad in s for bad in FALSE_FRIENDS.get(w, ())):
            continue
        seen.append(w)
    return seen


def guard_count(s):
    """守则标记的个数。两个以上，几乎一定是规则而不是形容。"""
    return sum(1 for m in GUARD_MARKS if m in s)


def classify(s):
    """返回 (类别, 证据列表)。

    顺序很重要，是踩过坑之后定的：

      1. 有锚点（数字/专名/地名/可感物）就是具体设定。优先级最高，因为
         「在北京路那边做副业规划师」即使是规则句式，也是模型编不出来的。
      2. 守则标记多于形容词 → 守则。守则不是废话，是防漂移的护栏。
      3. 形容词多于守则标记 → 混合句。这种句子的典型长相是
         「松弛自然、接地气、不端着……绝不发嗲」：一句里塞五个形容词
         外加一条禁令。该拆成两条，形容词删掉，禁令进 never_say。
      4. 只有形容词，没有锚点也没有禁令 → 空泛。这才是真废话。
    """
    spec, gen = spec_hits(s), gen_words(s)
    g = guard_count(s)
    # 引号里的内容要分清是「她真这么说过」还是「她绝不这么说」。
    # never_say 里「不用『我理解你的感受』」的引号是被禁止的台词，
    # 当锚点用会把整条禁令算成具体设定，还让它进互换测试。
    if g and spec == ["原话"]:
        spec = []
    if spec:
        return "具体设定", spec
    if g and (len(gen) <= 1 or g >= len(gen)):
        return "行为守则", [f"守则标记 {g} 个"]
    if g and len(gen) > g:
        return "混合句", gen
    # 没有否定词、但句式是守则的（「遇到 X 时，用 Y 挡掉」「不迎合……」）
    if not gen and (s[:1] in GUARD_HEADS or RE_COND.search(s)):
        return "行为守则", ["守则句式"]
    if gen:
        return "空泛形容", gen
    return "中性", []


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def norm(s):
    """跨人设重复判断用：去掉标点和空格，只比字。"""
    return re.sub(r"[\s，。、；：！？「」『』《》（）()\"'~～…—\-]", "", s)


def similar(a, b):
    """两行是否「换个名字就能互换」。用最长公共子串占比，不用编辑距离——
    人设句子长短差很大，编辑距离会把长句短句判成不相似。"""
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return 0.0
    if na in nb or nb in na:
        return 1.0
    # 动态规划求最长公共子串
    best = 0
    prev = [0] * (len(nb) + 1)
    for i in range(1, len(na) + 1):
        cur = [0] * (len(nb) + 1)
        for j in range(1, len(nb) + 1):
            if na[i - 1] == nb[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best / min(len(na), len(nb))


def main():
    strict = "--strict" in sys.argv
    files = sorted(glob.glob("app/src/main/assets/personas/*.json"))
    if not files:
        print("  （没有找到人设文件，跳过）")
        return 0

    # 每条 (所属人设, 字段, 序号, 原文, 类别, 证据)
    records = []
    for path in files:
        try:
            d = load(path)
        except Exception as e:
            print(f"  ✗ {path} 解析失败：{e}")
            return 1
        who = d.get("name") or path.rsplit("/", 1)[-1]
        # identity 切句；rules / never_say 本身就是一条一条的
        for i, s in enumerate(split_sentences(d.get("identity") or "")):
            records.append((who, "identity", i, s) + classify(s))
        for field in ("rules", "never_say"):
            for i, s in enumerate(d.get(field) or []):
                if isinstance(s, str) and s.strip():
                    records.append((who, field, i, s.strip()) + classify(s.strip()))

    # ------------------------------------------------------------ 报告
    print()
    print("人设增量体检（女娲「增量筛」的本地版）")
    print("判据：不看这份文档的模型，会不会也这么说？会，就是零增量。")
    print()

    bad_total = 0
    by_who = {}
    for r in records:
        by_who.setdefault(r[0], []).append(r)

    for who, rows in by_who.items():
        cnt = {}
        for r in rows:
            cnt[r[4]] = cnt.get(r[4], 0) + 1
        solid = cnt.get("具体设定", 0)
        rule = cnt.get("行为守则", 0)
        mixed = cnt.get("混合句", 0)
        vague = cnt.get("空泛形容", 0)
        mid = cnt.get("中性", 0)
        # 增量率只算「描述」部分：守则与禁令是安全网，不进分母
        rate = solid / (solid + vague) * 100 if (solid + vague) else 0.0
        print(f"{who}   具体 {solid} · 守则 {rule} · 混合 {mixed} · 空泛 {vague} · 中性 {mid}"
              f"   增量率 {rate:.0f}%")

        for code, label in (
            ("空泛形容", "空泛（模型本来就会写，删掉或换成一个动作）"),
            ("混合句", "混合句（守则 + 一堆形容词挤在一句，拆成两条）"),
        ):
            hit = [r for r in rows if r[4] == code]
            if not hit:
                continue
            print(f"  {label}：")
            for r in hit:
                print(f"    [{r[1]}#{r[2]}] {r[3][:64]}")
                print(f"        抽象词：{' / '.join(r[5])}")
            bad_total += len(hit)

        over = [r for r in rows if len(r[3]) > MAX_SENT]
        if over:
            print(f"  过长（>{MAX_SENT} 字，提示词预算会被它吃掉）：{len(over)} 条")
            for r in over:
                print(f"    [{r[1]}#{r[2]}] {len(r[3])} 字")

    # ------------------------------------------------ 跨人设互换测试
    #
    # 这是唯一**可证伪**的一条：如果 A 人设的某句，B 人设原样能用，
    # 那它一定不是 A 独有的。不需要模型、不需要判断力，纯事实。
    #
    # 但**守则要排除**。第一版没排除，结果把小陈和小张的
    # 「不说教、不用『我理解你的感受』这类 AI 套话」报成了 77% 可互换——
    # 那是误报：安全网本来就该每份人设都有，就像每个 Activity 都要判空，
    # 你不能因为两处代码一样就说其中一处是废话。
    # 互换测试只对「描述这个人的句子」有意义。
    print()
    names = list(by_who)
    dup = 0
    for x in range(len(names)):
        for y in range(x + 1, len(names)):
            for a in by_who[names[x]]:
                for b in by_who[names[y]]:
                    if a[4] == "行为守则" or b[4] == "行为守则":
                        continue
                    sim = similar(a[3], b[3])
                    if sim >= 0.75:
                        dup += 1
                        print(f"  互换无差别（相似度 {sim:.0%}）")
                        print(f"    {names[x]} [{a[1]}#{a[2]}] {a[3][:50]}")
                        print(f"    {names[y]} [{b[1]}#{b[2]}] {b[3][:50]}")
    if dup == 0:
        print("  跨人设互换测试：两份人设没有可互换的句子 ✓")

    print()
    print(f"合计：空泛 {bad_total} 条 · 可互换 {dup} 对")
    print("提示：守则与禁令不计入增量率 —— 它们防漂移，不建人设，删了只会更差。")
    print()
    if strict and (bad_total > 0 or dup > 0):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
