#!/usr/bin/env python3
"""
FactExtractor 的规则复刻 + 样例验证。

为什么需要：抽事实是"错了也不报错"的那类逻辑 —— 抽成"她 3 岁"、
或者把"我妹 28"记成"她 28"，界面上完全看不出来，只会让模型一本正经地说错话。
本机没有 JDK 跑不了单元测试，所以照项目惯例用 Python 复刻同一套正则，
拿几种真实会出现的句子钉住行为。

对应源码：app/src/main/java/com/autoreply/app/core/memory/FactExtractor.kt
改那边的正则，必须同步改这里，否则这个脚本只是"假通过"。
"""

import re

MIN_CONFIDENCE = 0.7

CITIES = ["淄博", "济南", "青岛", "潍坊", "烟台", "临沂", "济宁", "泰安", "威海",
          "北京", "上海", "广州", "深圳", "杭州", "南京", "苏州", "成都", "重庆", "武汉"]

JOBS = ["美容", "美甲", "护士", "医生", "老师", "销售", "客服", "会计", "服务员",
        "工厂", "快递", "外卖", "电商", "主播", "保险", "房产", "银行", "餐饮", "文员"]

AGE = re.compile(r"(\d{1,2})\s*岁")
AGE_ALT = re.compile(r"今年\s*(\d{1,2})")
AVOID = re.compile(r"(讨厌|不喜欢|受不了|别叫|别问|反感)([\u4e00-\u9fa5A-Za-z]{1,6})")


class Turn:
    def __init__(self, text, from_other):
        self.text = text
        self.from_other = from_other


def extract(turns, self_identity=""):
    """返回 {key: (value, confidence, src)}。"""
    mine = self_identity.replace("\n", " ")
    out = {}

    def put(key, value, conf, src):
        if not value.strip() or key in out:
            return
        out[key] = (value, conf, src[:30])

    for t in turns:
        if not t.from_other:
            continue
        s = t.text

        if "age" not in out:
            m = AGE.search(s) or AGE_ALT.search(s)
            if m:
                age = int(m.group(1))
                if 14 <= age <= 60:
                    put("age", f"{age} 岁", 0.9, s)

        if "city" not in out:
            for c in CITIES:
                if c in s:
                    put("city", c, 0.8, s)
                    break

        if "job" not in out:
            for j in JOBS:
                if j in s:
                    put("job", "做" + j, 0.7, s)
                    break

        if "marriage" not in out:
            if "离婚" in s or "离异" in s:
                put("marriage", "离异", 0.9, s)
            elif "已婚" in s or "结过婚" in s:
                put("marriage", "已婚", 0.9, s)
            elif "单身" in s or "没对象" in s:
                put("marriage", "单身", 0.7, s)

        if "kid" not in out:
            for kid in ["女儿", "儿子", "孩子", "娃"]:
                if kid in s:
                    km = re.search(kid + r"[^。！\n]{0,6}?(\d{1,2})\s*岁", s)
                    put("kid", f"有{kid} {km.group(1)} 岁" if km else f"有{kid}", 0.8, s)
                    break

        if "want" not in out:
            if any(w in s for w in ["找对象", "找老公", "找老婆", "结婚"]):
                put("want", "想找对象", 0.8, s)
            elif any(w in s for w in ["无聊", "寂寞", "找人聊", "陪聊"]):
                put("want", "想找人聊天", 0.7, s)

        if "avoid" not in out:
            am = AVOID.search(s)
            if am:
                put("avoid", f"不喜欢「{am.group(2)}」", 0.8, s)

    # 命中人设的城市/职业 → 降成 0.5（不进提示词，但留在库里标"不确定"）
    def tainted(v):
        core = v[1:] if v.startswith("做") else v
        return bool(core.strip()) and core.strip() in mine

    for k in ("city", "job"):
        if k in out and tainted(out[k][0]):
            v, _conf, src = out[k]
            out[k] = (v, 0.5, src)
    return out


IDENTITY = "我叫小陈，32 岁，在淄博做美容，早九晚九。"

CASES = [
    # (说明, 句子(我=对方), 期望 {key: (value, conf)}, 身份)
    ("自介三连", "我今年28岁，离异，有个女儿3岁",
     {"age": ("28 岁", 0.9), "marriage": ("离异", 0.9), "kid": ("有女儿 3 岁", 0.8)}, ""),
    ("同城同行要说的话 → 降置信", "我在淄博做美容",
     {"city": ("淄博", 0.5), "job": ("做美容", 0.5)}, IDENTITY),
    ("不同城 → 正常置信", "我在济南做护士",
     {"city": ("济南", 0.8), "job": ("做护士", 0.7)}, IDENTITY),
    ("雷区", "讨厌被叫美女", {"avoid": ("不喜欢「被叫美女」", 0.8)}, ""),
    ("诉求", "平时挺无聊的，想找人聊", {"want": ("想找人聊天", 0.7)}, ""),
    ("孩子的年龄不能算成她本人", "我3岁", {}, ""),
]


EVENT_WORDS = ["面试", "复试", "体检", "复查", "考试", "答辩", "上课", "加班", "出差",
               "请假", "搬家", "看房", "相亲", "见家长", "生日", "纪念日", "发工资",
               "交房租", "手术", "培训", "比赛", "入职", "辞职", "报班", "驾照"]

DAY = 86_400_000


def extract_followups(turns, now):
    """对应 FactExtractor.extractFollowups：只返回 [(text, dueAt)]。"""
    out = {}
    for t in turns:
        if not t.from_other:
            continue
        s = t.text.strip()
        if len(s) < 4 or len(s) > 60:
            continue
        if "？" in s or "?" in s or s.endswith("吗") or s.endswith("么"):
            continue
        hit = next((w for w in EVENT_WORDS if w in s), None)
        if "我" not in s and hit is None:
            continue

        if "大后天" in s:
            due = now + 3 * DAY
        elif "后天" in s:
            due = now + 2 * DAY
        elif "明天" in s:
            due = now + DAY
        elif "周末" in s:
            due = now + 3 * DAY          # 只在用例里粗略表示"未来一周内"
        elif "下周" in s:
            due = now + 7 * DAY
        elif "下个月" in s:
            due = now + 30 * DAY
        elif any(w in s for w in ["等会", "一会儿", "马上"]):
            due = now + 2 * 3_600_000
        elif "今晚" in s or "晚上" in s:
            due = now + 2 * 3_600_000
        elif hit is not None:
            due = now + DAY
        else:
            continue
        out[s[:40]] = due
    return list(out.items())


DETAIL_PREFIX = ["我妈", "我爸", "我弟", "我妹", "我哥", "我姐", "我爷爷", "我奶奶",
                 "我朋友", "我同事", "我老板", "我室友", "我闺蜜", "我对象", "我前任",
                 "我家", "我们店", "我那只", "我养的那只"]
DETAIL_BAD = {"我家里", "我家人", "我家这边", "我家那边",
              "我朋友们", "我同事们", "我朋友说", "我同事说"}


def extract_details(turns):
    """对应 FactExtractor.extractDetails：前缀后最多带 4 字。"""
    out = []
    for t in turns:
        if not t.from_other:
            continue
        s = t.text.replace("\n", " ").strip()
        if len(s) < 4:
            continue
        for pref in DETAIL_PREFIX:
            idx = s.find(pref)
            while idx >= 0:
                seg = s[idx:idx + len(pref) + 4].strip("，。！？、 ~…")
                if (len(seg) >= len(pref) + 1 and len(seg) <= 12
                        and not any(seg.startswith(b) for b in DETAIL_BAD)):
                    if seg not in out:
                        out.append(seg)
                idx = s.find(pref, idx + 1)
    return out


DETAIL_CASES = [
    ("我妈的血压最近又高了", "我妈的血压"),
    ("我家那只猫昨天又拆家", "我家那只猫"),
    ("我们店的房租涨了", "我们店的房租"),
]


FOLLOWUP_CASES = [
    ("明天要面试 → 明天问", "我明天要面试", True),
    ("后天搬家 → 后天问", "我后天要搬家", True),
    ("周末体检 → 未来一周内", "我周末要去体检", True),
    ("只说要考试（无时间）→ 明天", "最近在准备考试", True),
    ("她问我「你明天有空吗」→ 不是她的事", "你明天有空吗？", False),
    ("闲聊 → 不记", "哈哈好的", False),
]


def main():
    ok = True
    for desc, text, want, identity in CASES:
        got = extract([Turn(text, True)], identity)
        good = True
        for k, (v, conf) in want.items():
            if k not in got or got[k][0] != v or abs(got[k][1] - conf) > 1e-6:
                good = False
        # 期望表里没提到的高置信事实，不该冒出来
        for k, (v, conf, _s) in got.items():
            if k not in want and conf >= MIN_CONFIDENCE:
                good = False
        print(("  ✓ " if good else "  ✗ ") + f"{desc}：{text}")
        if not good:
            print("      期望:", want)
            print("      实际:", got)
            ok = False

    # 我方说的话不参与抽取（from_other=False）
    mine = extract([Turn("我在淄博做美容", False)], IDENTITY)
    good = not mine
    print(("  ✓ " if good else "  ✗ ") + "我方气泡不参与抽取")
    if not good:
        print("      实际:", mine)
    ok = ok and good

    # ---- 细节池（过几天回访用的具体名词）----
    for text, want in DETAIL_CASES:
        got = extract_details([Turn(text, True)])
        good = any(want in g for g in got) if got else False
        print(("  ✓ " if good else "  ✗ ") + f"细节：{text} → {want}")
        if not good:
            print("      实际:", got)
        ok = ok and good
    # 反例：没有信息量的、或不属于这些前缀的，不该被抽
    for text in ["我的意思是先这样", "我朋友们都说好", "我家里有点事"]:
        got = extract_details([Turn(text, True)])
        good = not got
        print(("  ✓ " if good else "  ✗ ") + f"细节反例：{text} 不抽")
        if not good:
            print("      实际:", got)
        ok = ok and good

    # ---- 跟进项（主动提问的素材）----
    NOW = 1_700_000_000_000
    for desc, text, should_have in FOLLOWUP_CASES:
        got = extract_followups([Turn(text, True)], NOW)
        good = bool(got) == should_have
        if good and got:
            due = got[0][1]
            # 时间点必须落在合理区间：不能早于现在，也不能超过 31 天
            good = NOW < due <= NOW + 31 * DAY
        print(("  ✓ " if good else "  ✗ ") + f"跟进：{desc}（{text}）")
        if not good:
            print("      实际:", got, "期望有没有:", should_have)
        ok = ok and good

    print()
    print("全部通过" if ok else "有样例不符，先修规则")
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    sys.exit(main())
