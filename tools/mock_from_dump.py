#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把一份真机/模拟器的界面 dump 转成「假平台可用的场景」+「选择器命中报告」。

## 为什么需要它

mockplatform 现在的界面是手画的：id 是仓库自己定的（left_bubble / et_input），
层级是猜的。于是它只能验"我们自己的链路"，验不了"真平台的选择器到底能不能命中" ——
而后者才是 profiles.json 里那些 id 的来源，一旦猜错，真机上就是"点了没反应"。

这个脚本做三件事，对应三个真实需求：

    1. dump → scene.json     假平台照这个重建界面（层级、id、文案、位置都是真的）
    2. dump → ids_gen.xml    把 dump 里出现的 id 名变成假平台**本包的资源**
    3. dump → 命中报告        拿 profiles.json 里该平台的选择器在 dump 上跑一遍

第 3 件是关键：它就是"选择器到底命中没有"的判据，而且是**离线**判的 ——
不用先构建界面、不用装 App、不用等 CI。

## 为什么 id 名能跨包命中

`Selector.matches` 比的是 `viewIdResourceName.substringAfterLast('/')`，**只比 id 名**，
不比包名（Selector.kt 里写明了理由：写全名换渠道包就失效）。所以假平台只要声明同名
资源 id，真平台的 profile 就能在它上面命中。这是整个"高保真假平台"方案的唯一前提，
所以脚本第一件事就是校验这个前提还成立（见 check 4）。

## 用法

    python tools/mock_from_dump.py dump.txt --pkg com.mosheng
    python tools/mock_from_dump.py --selfcheck
    python tools/mock_from_dump.py dump.txt --pkg com.mosheng --write   # 真的写文件

输入自动识别两种格式：
    - NodeDumper 文本（App 里导出，`# pkg=` 开头）—— 真机路径
    - uiautomator XML（`adb shell uiautomator dump` 拉下来的）—— 本机自证路径
两种都转成同一个 Node 模型，所以后面的判据只有一份。
"""

import io
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SELECTOR_KT = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/platform/Selector.kt")
PROFILES = os.path.join(ROOT, "app/src/main/assets/profiles.json")
SCENE_DIR = os.path.join(ROOT, "mockplatform/src/main/assets/scenes")
IDS_OUT = os.path.join(ROOT, "mockplatform/src/main/res/values/ids_gen.xml")

ok_n = 0
bad_n = 0


def ok(msg):
    global ok_n
    ok_n += 1
    print("  ✓ %s" % msg)


def bad(msg):
    global bad_n
    bad_n += 1
    print("  ✗ %s" % msg)


def read(p):
    with io.open(p, encoding="utf-8") as f:
        return f.read()


# ---------------------------------------------------------------------------
# Node 模型
# ---------------------------------------------------------------------------

class Node(object):
    __slots__ = ("depth", "cls", "id", "idpkg", "text", "desc", "box", "click", "edit",
                 "noimp", "hidden", "trunc")

    def __init__(self, depth, cls):
        self.depth = depth
        self.cls = cls
        self.id = ""
        self.idpkg = ""
        self.text = ""
        self.desc = ""
        self.box = (0, 0, 0, 0)
        self.click = False
        self.edit = False
        self.noimp = False
        self.hidden = False
        self.trunc = False

    def short_cls(self):
        return self.cls.split(".")[-1]

    def as_dict(self):
        d = {"d": self.depth, "cls": self.short_cls(), "box": list(self.box)}
        if self.id:
            d["id"] = self.id
        if self.text:
            d["text"] = self.text
        if self.desc:
            d["desc"] = self.desc
        if self.click:
            d["click"] = True
        if self.edit:
            d["edit"] = True
        if self.noimp:
            d["noimp"] = True
        if self.hidden:
            d["hidden"] = True
        if self.trunc:
            d["trunc"] = True
        return d


# ---------------------------------------------------------------------------
# NodeDumper 文本 → Node
# ---------------------------------------------------------------------------

# 一行长这样（见 NodeDumper.appendNode）：
#   TextView #left_bubble "你好" desc="头像" [10,20,110,60] click edit noimp hidden
# 前面每层缩进两个空格。
RE_DUMP_LINE = re.compile(
    r'^(?P<indent> *)'
    r'(?P<cls>[A-Za-z0-9_.$]+)'
    r'(?: #(?P<id>[^ "]+))?'
    r'(?: "(?P<text>[^"]*)")?'
    r'(?: desc="(?P<desc>[^"]*)")?'
    r' \[(?P<box>-?\d+,-?\d+,-?\d+,-?\d+)\]'
    r'(?P<flags>.*)$'
)


def parse_nodedumper(text):
    nodes = []
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        m = RE_DUMP_LINE.match(raw)
        if not m:
            continue
        n = Node(len(m.group("indent")) // 2, m.group("cls"))
        n.id = m.group("id") or ""
        t = m.group("text") or ""
        # NodeDumper 把超过 40 字的文本裁掉并补一个省略号，要记住这件事：
        # 场景里不能把这个「…」当成正文渲染出来。
        if t.endswith("…"):
            n.trunc = True
            t = t[:-1]
        n.text = t
        n.desc = m.group("desc") or ""
        n.box = tuple(int(x) for x in m.group("box").split(","))
        flags = m.group("flags")
        n.click = " click" in flags
        n.edit = " edit" in flags
        n.noimp = " noimp" in flags
        n.hidden = " hidden" in flags
        nodes.append(n)
    return nodes


# ---------------------------------------------------------------------------
# uiautomator XML → Node
# ---------------------------------------------------------------------------

RE_XML_NODE = re.compile(r'<node\b([^>]*?)/?>')
RE_ATTR = re.compile(r'([\w:-]+)="([^"]*)"')
RE_BOUNDS = re.compile(r'\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]')


def _attr(attrs, key, default=""):
    return attrs.get(key, default)


def parse_uiautomator(xml):
    """顶层 <node> 的嵌套用 XML 解析器做（属性值里可能有 '>'，正则切不动）。"""
    import xml.etree.ElementTree as ET
    out = []
    try:
        root = ET.fromstring(xml)
    except Exception:
        # uiautomator 偶尔吐出 XML declaration + 多余字符，退一步手工找 <hierarchy>
        i = xml.find("<hierarchy")
        if i < 0:
            return out
        root = ET.fromstring(xml[i:])

    def walk(el, depth):
        for child in el:
            if child.tag != "node":
                continue
            a = child.attrib
            rid = _attr(a, "resource-id")
            if rid.startswith("android:id/"):
                continue
            cls = _attr(a, "class", "View")
            n = Node(depth, cls)
            if ":" in rid and "/" in rid:
                n.idpkg = rid.split(":")[0]
            n.id = rid.split("/")[-1]
            n.text = _attr(a, "text")
            n.desc = _attr(a, "content-desc")
            m = RE_BOUNDS.search(_attr(a, "bounds"))
            if m:
                n.box = tuple(int(x) for x in m.groups())
            n.click = _attr(a, "clickable") == "true"
            n.edit = "EditText" in cls or "edit" in cls.lower()
            n.noimp = _attr(a, "naf") == "true"
            n.hidden = _attr(a, "visible-to-user") == "false"
            out.append(n)
            walk(child, depth + 1)

    # uiautomator 拍的是**整窗**：decor / action_bar / statusBar 都在里面，
    # 而真机 NodeDumper 从 rootInActiveWindow 起，没有这些。两者要能互换，
    # 场景就只能取「应用内容区」：直接定位 android:id/content，从它开始遍历。
    # 同时整枝丢掉 action_bar —— 否则 action bar 里那个标题 TextView 会被
    # 当成内容区节点，凭空多出一层（重建后节点数和原 dump 对不上）。
    base = root
    for el in root.iter("node"):
        if el.attrib.get("resource-id", "") == "android:id/content":
            base = el
            break

    walk(base, 0)
    return out


def parse_any(text):
    if text.lstrip().startswith("<"):
        return parse_uiautomator(text), "uiautomator"
    return parse_nodedumper(text), "nodedumper"


# ---------------------------------------------------------------------------
# Selector 匹配 —— 与 Selector.kt 一一对应
# ---------------------------------------------------------------------------

BY_HANDLED = ("viewId", "viewIdEnds", "viewIdIn", "className", "text",
              "textContains", "contentDesc", "contentDescContains")


def matches(node, sel):
    by, value = sel.get("by", ""), sel.get("value", "")
    if by == "viewId":
        return node.id == value
    if by == "viewIdEnds":
        return node.id.endswith(value)
    if by == "viewIdIn":
        return node.id in [v.strip() for v in value.split(",")]
    if by == "className":
        return node.cls == value
    if by == "text":
        return node.text.strip() == value
    if by == "textContains":
        return value in node.text
    if by == "contentDesc":
        return node.desc == value
    if by == "contentDescContains":
        return value in node.desc
    return False


def kt_by_types():
    """从 Selector.kt 抽它真正支持的 by 类型。

    不写死在这里：Kotlin 加了新类型而 Python 没跟上时，命中报告会**静默少报**
    （那条选择器永远不命中，看起来像"配置写错了"）。这类漂移只能靠对表发现。
    """
    src = read(SELECTOR_KT)
    return [m for m in re.findall(r'^\s*"(\w+)" ->', src, re.M)]


SELECTOR_LISTS = ("messageList", "message", "input", "pageHint", "nextUnread",
                  "send", "peerName")


def hit_report(nodes, profile):
    """每条选择器在整棵树上找，报告命中节点。"""
    lines = []
    total = 0
    miss = 0
    for key in SELECTOR_LISTS:
        sels = profile.get(key) or []
        if not sels:
            continue
        for i, sel in enumerate(sels):
            total += 1
            hit = None
            for n in nodes:
                if matches(n, sel):
                    hit = n
                    break
            tag = "%s[%d] %s:%s" % (key, i, sel.get("by"), sel.get("value"))
            if hit is None:
                miss += 1
                lines.append("  ✗ %s —— 没命中" % tag)
            else:
                lines.append("  ✓ %s → %s%s%s [%d]" % (
                    tag, hit.short_cls(),
                    (" #" + hit.id) if hit.id else "",
                    (' "%s"' % hit.text[:12]) if hit.text else "",
                    hit.depth))
    return lines, total, miss


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

def scene_json(nodes, pkg, label, fmt):
    # 只保留可见节点：noimp/hidden 的节点在真机上也读不到，
    # 重建时留着会让假平台"看起来有、却读不到"，反而掩盖真问题。
    kept = []
    for n in nodes:
        if n.hidden:
            continue
        d = n.as_dict()
        d["d"] = n.depth
        kept.append(d)
    return {
        "_note": "由 tools/mock_from_dump.py 从 %s 格式的 dump 生成，别手改。" % fmt,
        "pkg": pkg,
        "label": label,
        "source": fmt,
        "nodes": kept,
    }


def existing_ids():
    """已经在 ids.xml 里声明过的 id 名 —— 再声明一遍就是「资源重复定义」，编译直接失败。"""
    p = os.path.join(ROOT, "mockplatform/src/main/res/values/ids.xml")
    if not os.path.exists(p):
        return set()
    # 不按 `type="id" name="..."` 整段匹配：属性顺序各家不同，
    # 现有文件写的是 `name="x" type="id"`，按顺序匹配会**静默漏掉全部已有 id**，
    # 于是生成器把同名 id 又声明一遍 —— AGP 报 already defined，编译失败。
    return set(re.findall(r'<item\b[^>]*\bname="([^"]+)"', read(p)))


def ids_xml(nodes, pkg="", merge_existing=False):
    """只收「属于这个 App」的 id 名：系统装饰窗口的 id 声明进假平台没有意义。

    merge_existing：写盘时要 True —— 生成器每次只看到**一个**平台的 dump，
    直接覆盖会让上一个平台的 id 消失，而场景文件还在（"点开重建就少一堆节点"，
    且不报错）。多平台共存靠累积，不靠"最后跑的那个"。
    """
    have = existing_ids()
    names = []
    seen = set(have)
    if merge_existing and os.path.exists(IDS_OUT):
        for old in re.findall(r'<item\b[^>]*\bname="([^"]+)"', read(IDS_OUT)):
            if old not in seen:
                seen.add(old)
                names.append(old)
    for n in nodes:
        if not n.id:
            continue
        if n.idpkg and n.idpkg != pkg:
            continue
        if n.id not in seen:
            seen.add(n.id)
            names.append(n.id)
    body = "".join('    <item name="%s" type="id" />\n' % n for n in sorted(names))
    return ("<?xml version=\"1.0\" encoding=\"utf-8\"?>\n"
            "<!-- 由 tools/mock_from_dump.py 生成，别手改。\n"
            "     这些 id 名来自真平台 dump；假平台声明同名资源，\n"
            "     真 profiles.json 里的 viewId 选择器才可能在它上面命中。 -->\n"
            "<resources>\n%s</resources>\n" % body), sorted(names)


# ---------------------------------------------------------------------------
# 自检
# ---------------------------------------------------------------------------

def selfcheck():
    print("== 1. dump 行解析往返 ==")
    line = '  TextView #left_bubble "你好啊" desc="头像" [10,20,110,60] click edit'
    ns = parse_nodedumper(line)
    n = ns[0] if ns else None
    if n and n.depth == 1 and n.cls == "TextView" and n.id == "left_bubble" \
            and n.text == "你好啊" and n.desc == "头像" and n.box == (10, 20, 110, 60) \
            and n.click and n.edit and not n.noimp:
        ok("缩进/ id / 文本 / desc / 坐标 / 标志位全对")
    else:
        bad("解析结果不对：%r" % (n.as_dict() if n else None))

    print("\n== 2. 没有 id、没有文本的节点 ==")
    ns = parse_nodedumper("FrameLayout [0,0,1080,2340]")
    if ns and ns[0].id == "" and ns[0].text == "" and ns[0].box == (0, 0, 1080, 2340):
        ok("空 id / 空文本不会错位")
    else:
        bad("空字段解析错位")

    print("\n== 3. 截断标记 ==")
    ns = parse_nodedumper('TextView #t "%s…" [0,0,1,1]' % ("字" * 40))
    if ns and ns[0].trunc and len(ns[0].text) == 40:
        ok("超过 40 字：去掉省略号并标 trunc")
    else:
        bad("截断处理不对")

    print("\n== 4. by 类型与 Selector.kt 对齐 ==")
    kt = set(kt_by_types())
    py = set(BY_HANDLED)
    if kt == py:
        ok("Kotlin 支持 %d 种，Python 覆盖一致" % len(kt))
    else:
        bad("对不上：Kotlin 多 %s / Python 多 %s" % (sorted(kt - py), sorted(py - kt)))

    print("\n== 5. viewId 只比名字，不比包名（方案的唯一前提） ==")
    src = read(SELECTOR_KT)
    if "viewIdResourceName?.substringAfterLast('/') == value" in src:
        ok("viewId 比较的是 substringAfterLast('/')")
    else:
        bad("Selector.kt 的 viewId 匹配规则变了 —— 假平台同名 id 可能不再命中")

    print("\n== 6. 两种格式给同一份树 ==")
    a = parse_nodedumper('LinearLayout #ll_messages [0,0,1080,1200]\n'
                         '  TextView #left_bubble "早" [40,10,300,60]\n')
    b = parse_uiautomator(
        '<hierarchy><node class="android.widget.LinearLayout" resource-id="com.mock.chat.a:id/ll_messages"'
        ' bounds="[0,0][1080,1200]"><node class="android.widget.TextView"'
        ' resource-id="com.mock.chat.a:id/left_bubble" text="早" bounds="[40,10][300,60]"/>'
        '</node></hierarchy>')
    if [x.as_dict() for x in a] == [x.as_dict() for x in b]:
        ok("uiautomator XML 与 NodeDumper 文本得到同一份节点表")
    else:
        print("   nodedumper=%s" % [x.as_dict() for x in a])
        print("   uiautomator=%s" % [x.as_dict() for x in b])
        bad("两种格式结果不一致")

    print("\n== 7. id 去重与排序 ==")
    ns = parse_nodedumper('A #b [0,0,1,1]\nB #a [0,0,1,1]\nC #b [0,0,1,1]')
    _, names = ids_xml(ns)
    if names == ["a", "b"]:
        ok("去重并排序：%s" % names)
    else:
        bad("id 提取不对：%s" % names)

    print("\n== 8. 命中的选择器要能报出节点 ==")
    ns = parse_nodedumper('TextView #left_iv_text "早" [0,0,1,1]\nEditText #et_input "" [0,0,2,2]')
    lines, total, miss = hit_report(ns, {"message": [{"by": "viewIdEnds", "value": "_iv_text"}],
                                         "input": [{"by": "viewId", "value": "et_input"}]})
    if total == 2 and miss == 0:
        ok("2 条全部命中")
    else:
        bad("命中报告不对：%d 条里漏 %d" % (total, miss))

    print("\n== 9. 系统装饰 id 不进资源表 ==")
    # 探针名必须是不存在于 ids.xml 的（否则会被去重逻辑吃掉，这条就永远空跑）。
    ns = parse_uiautomator(
        '<hierarchy>'
        '<node class="android.view.ViewGroup" resource-id="android:id/content" bounds="[0,0][9,9]">'
        '<node class="android.widget.ScrollView" resource-id="com.mock.chat.a:id/mock_probe_id" bounds="[0,0][9,9]"/>'
        '</node></hierarchy>')
    _, names = ids_xml(ns, "com.mock.chat.a")
    if names == ["mock_probe_id"]:
        ok("android:id/* 被排除，只留本包的 id")
    else:
        bad("系统 id 混进来了：%s" % names)

    print("\n== 10. 跨包同名 id 能命中（高保真假平台的唯一前提） ==")    # 真平台的 dump 里 id 是 com.mosheng:id/et_input，假平台声明的是自己的
    # com.mock.chat.a:id/et_input。两边包名不同、id 名相同 —— Selector 必须命中。
    ns = parse_uiautomator(
        '<hierarchy><node class="android.widget.EditText"'
        ' resource-id="com.mosheng:id/et_input" bounds="[0,0][9,9]"/></hierarchy>')
    lines, total, miss = hit_report(ns, {"input": [{"by": "viewId", "value": "et_input"}]})
    if total == 1 and miss == 0:
        ok("包名不同、id 名相同 → 命中")
    else:
        bad("跨包同名 id 没命中 —— 假平台方案失效")

    print("\n== 11. 不重复声明已有 id（重复定义 = 编译失败） ==")
    # left_bubble 已经写在 mockplatform/res/values/ids.xml 里；
    # 生成器再声明一次，AGP 会报 "Resource id/left_bubble is already defined"。
    ns = parse_nodedumper('A #left_bubble [0,0,1,1]\nB #only_new [0,0,1,1]')
    xml, names = ids_xml(ns, "")
    if names == ["only_new"] and "left_bubble" not in xml:
        ok("已有 id 被跳过，只声明新的")
    else:
        bad("会重复声明：%s" % names)

    print("\n" + "-" * 52)
    if bad_n:
        print("自检未通过：%d 项不对（通过 %d）" % (bad_n, ok_n))
        return 1
    print("自检通过：%d 项" % ok_n)
    return 0


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def label_of(pkg, profiles):
    p = profiles.get(pkg)
    return (p or {}).get("label") or pkg


def main(argv):
    if "--selfcheck" in argv:
        return selfcheck()

    args = [a for a in argv[1:] if not a.startswith("--")]
    if not args:
        print("用法：python tools/mock_from_dump.py <dump 文件> [--pkg 包名] [--write]")
        print("     python tools/mock_from_dump.py --selfcheck")
        return 2

    path = args[0]
    text = read(path)
    nodes, fmt = parse_any(text)

    # 包名优先用 dump 里自带的那行；uiautomator XML 不写包名，
    # 但每个 resource-id 都带前缀（com.mock.chat.a:id/xxx），从那里推。
    pkg = ""
    m = re.search(r"^# pkg=(\S+)", text, re.M)
    if m:
        pkg = m.group(1)
    if not pkg:
        # 取众数，且排除 android —— 系统装饰窗口的 `android:id/content` 往往排在最前面，
        # 直接取第一个匹配会把包名推成 `android`，然后整个命中报告就静默跳过了。
        from collections import Counter
        cand = Counter(n.idpkg for n in nodes if n.idpkg and n.idpkg != "android")
        if cand:
            pkg = cand.most_common(1)[0][0]
    if "--pkg" in argv:
        pkg = argv[argv.index("--pkg") + 1]

    print("源：%s（%s 格式）" % (os.path.basename(path), fmt))
    print("包名：%s" % (pkg or "（dump 里没有，请用 --pkg）"))
    print("节点：%d（可见 %d）" % (len(nodes), len([n for n in nodes if not n.hidden])))
    if not nodes:
        print("没解析出任何节点 —— 先确认输入文件是不是 dump。")
        return 1

    profiles = json.loads(read(PROFILES))
    profiles = profiles.get("profiles") or profiles
    if pkg and pkg in profiles:
        lines, total, miss = hit_report(nodes, profiles[pkg])
        print("\n== 选择器命中（profiles.json[%s]）==" % pkg)
        for l in lines:
            print(l)
        print("  —— %d 条里命中 %d，漏 %d" % (total, total - miss, miss))
        if miss:
            print("  漏的那些：要么选择器写错，要么结构猜错 —— 对着上面的真实 id 改。")
    elif pkg:
        print("\n== profiles.json 里还没有 %s ==" % pkg)
        print("  先把这个 dump 的 id 清单当成新 profile 的原料：")
    else:
        print("\n（没给包名，跳过命中报告）")

    _, names = ids_xml(nodes, pkg)
    print("\n== id 清单（%d 个）==" % len(names))
    print("  " + ", ".join(names[:24]) + (" …" if len(names) > 24 else ""))

    if "--write" in argv:
        pkg_dir = (pkg or "unknown").replace(".", "_")
        os.makedirs(SCENE_DIR, exist_ok=True)
        sp = os.path.join(SCENE_DIR, pkg_dir + ".json")
        with io.open(sp, "w", encoding="utf-8") as f:
            f.write(json.dumps(scene_json(nodes, pkg, label_of(pkg, profiles) if pkg else "",
                                          fmt), ensure_ascii=False, indent=1))
        print("\n写了场景：%s" % os.path.relpath(sp, ROOT))
        xml, _ = ids_xml(nodes, pkg, merge_existing=True)
        with io.open(IDS_OUT, "w", encoding="utf-8") as f:
            f.write(xml)
        print("写了 id 资源：%s" % os.path.relpath(IDS_OUT, ROOT))
    else:
        print("\n（加 --write 才会真的写文件）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
