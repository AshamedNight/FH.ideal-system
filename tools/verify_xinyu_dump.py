#!/usr/bin/env python3
"""
用心遇的真实 dump 验证「哪些文字会被当成聊天消息」。

为什么要有这个脚本：心遇改版后消息节点没有 id，只能靠四条规则往外筛 ——
「区域夹取 + 长度/黑名单 + 跳过 WebView 挂件 + 左右位置」。任何一条配错，
表现都不是报错，而是**草稿在回答一句根本不是人说的话**（例如「回复赚积分」），
或者**把我方刚说的话当成对方说的**再回一遍。这两种只能对着真 dump 才看得出来。

用法：python tools/verify_xinyu_dump.py [dump文件] [--verbose]
退出码非 0 = 有噪音漏进来了，或方向判错。
"""
import json
import re
import sys

ARGS = [a for a in sys.argv[1:] if not a.startswith('-')]
DUMP = ARGS[0] if ARGS else '心遇dump.txt'
VERBOSE = '--verbose' in sys.argv

# ---- 与 NodeQuery.kt 保持一致 ----
SHORT_NOTICE_HINTS = ["回复赚积分", "回复领积分", "回复得积分", "回复可赚积分", "赚积分",
                      "积分奖励", "获得积分", "积分到账", "已得积分", "奖励积分", "预计可得",
                      "邀请合种", "爱情树", "爱情小树苗",
                      "对方正在输入", "正在输入", "查看更多", "展开全文",
                      "未及时回复", "积分退回", "下一个未读"]
PLUS_POINTS = re.compile(
    r"(?:[+＋]\s*\d+(?:\.\d+)?\s*(?:积分|金币)|(?:获得|奖励|可得|已得|赚|返)\s*[+＋]?\s*\d+(?:\.\d+)?\s*(?:积分|金币)|(?:积分|金币)\s*[+＋]\s*\d+(?:\.\d+)?)"
)
BARE_REWARD = re.compile(r"^\d+(?:\.\d+)?\s*(?:积分|金币)$")
SYSTEM_SENDERS = ["缘分小助手", "缘分天使", "丘比特", "爱聊猫", "系统消息", "平台助手"]
SYSTEM_NOTICE_HINTS = ["红包奖励", "金币收益", "金币", "额外红包",
                       "积分奖励", "获得积分", "兑换现金", "牵线成功", "提高男生回复率", "提高回复率",
                       "爱情树", "爱情小树苗", "邀请合种", "合种爱情树", "爱情树勋章",
                       "分钟内回复", "有效内容",
                       "试试热聊", "还没回复", "别错过缘分", "加深他对你的印象", "主动发一句",
                       "搭讪礼物", "回赠礼物", "去录制", "录制交友宣言", "解锁", "领取",
                       "互聊", "亲密度", "养火花", "免费畅聊", "一键申请加入", "深聊红包"]
TIME_ONLY = re.compile(r"^(\d{1,2}:\d{2}(:\d{2})?|今天\s*\d{1,2}:\d{2}|昨天\s*\d{1,2}:\d{2}|"
                       r"刚刚|\d+\s*分钟前|\d{4}-\d{2}-\d{2}\s*\d{1,2}:\d{2})$")
DATE_ONLY = re.compile(r"^(\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2})$")

PROFILES = json.load(open('app/src/main/assets/profiles.json', encoding='utf-8'))
XINYU = PROFILES['com.netease.moyi']
EXCLUDE = XINYU.get('exclude', [])
RATIO = XINYU.get('mineMinLeftRatio', 1 / 3)

LINE = re.compile(
    r'^(?P<cls>[A-Za-z0-9_.]+)\s+'
    r'(?:#(?P<vid>[A-Za-z0-9_-]+)\s+)?'
    r'(?:"(?P<text>[^"]*)")?\s*'
    r'\[(?P<l>-?\d+),(?P<t>-?\d+),(?P<r>-?\d+),(?P<b>-?\d+)\]'
)


def is_other(l: int, r: int, width: int, ratio: float) -> bool:
    """方向判据：双边留白（对应 NodeQuery.doubleMarginIsOther）。

    我方右缘贴右 → 右留白 < 左留白。长消息左留白变大、右留白变小，判据更准；
    这正是单边 left 阈值做不到的地方（11 字 left=312 已贴着 0.26）。
    """
    lm, rm = l, width - r
    if abs(lm - rm) < width * 0.05 and ratio > 0:
        return lm < int(width * ratio)
    return lm < rm


def looks_like_system_notice(t: str) -> bool:
    t = t.replace("\uFFFC", "").replace("\u00A0", " ").strip()
    if any(s in t for s in SYSTEM_SENDERS):
        return True
    if PLUS_POINTS.search(t) or BARE_REWARD.match(t):
        return True
    if len(t) < 14:
        return any(h in t for h in SHORT_NOTICE_HINTS)
    return any(h in t for h in SYSTEM_NOTICE_HINTS)


def is_real_message(t: str) -> bool:
    t = t.strip()
    if not t:
        return False
    if TIME_ONLY.match(t) or DATE_ONLY.match(t):
        return False
    return not looks_like_system_notice(t)


def main():
    raw = open(DUMP, encoding='utf-8', errors='replace').read().split('\n')

    width = 1080
    area_top, area_bottom = 0, 10 ** 9
    for s in raw:
        m = re.search(r'\[(\d+),(\d+),(\d+),(\d+)\]', s)
        if s.startswith('FrameLayout') and m:
            width = int(m.group(3))
            break
    for s in raw:
        m = re.search(r'\[(\d+),(\d+),(\d+),(\d+)\]', s)
        if not m:
            continue
        if '#header_container' in s:
            area_top = int(m.group(4))
        if '#bottom_container' in s:
            area_bottom = int(m.group(2))

    # 按缩进还原父子关系：WebView / HorizontalScrollView 里的文字（挂件、快捷语）全部不算
    kept, dropped, all_nodes = [], [], []
    stack = []   # [(indent, noise, 节点下标)]
    for s in raw:
        if not s.strip() or s.lstrip().startswith('#'):
            continue
        indent = len(s) - len(s.lstrip())
        m = LINE.match(s.strip())
        if not m:
            continue
        while stack and stack[-1][0] >= indent:
            stack.pop()
        parent_noise = stack[-1][1] if stack else False
        parent_index = stack[-1][2] if stack else -1
        cls = m.group('cls')
        noise = parent_noise or 'WebView' in cls or 'HorizontalScrollView' in cls

        text = (m.group('text') or '').strip()
        node = {
            'text': text, 'cls': cls, 'attrs': s,
            'l': int(m.group('l')), 't': int(m.group('t')),
            'r': int(m.group('r')), 'b': int(m.group('b')),
            'hidden': ' hidden' in ' ' + s,
            'parent': parent_index,
        }
        # 有文本没文本都留下：模式切换键、输入框这些**没有文本**的节点，
        # 空间规则（同高带 / 左侧）要用它们的坐标。
        all_nodes.append(node)
        # 父子栈必须**每个节点**都压（包括没文本的容器），否则
        # WebView 的 noise 标记传不到它的子孙，挂件文字会漏进消息里。
        stack.append((indent, noise, len(all_nodes) - 1))
        if not text:
            continue
        if node['hidden']:
            dropped.append((node, 'hidden'))
        elif noise:
            dropped.append((node, 'inside-webview'))
        elif node['r'] - node['l'] <= 0 or node['b'] - node['t'] <= 0:
            dropped.append((node, 'zero-size'))
        elif node['t'] < area_top or node['b'] > area_bottom:
            dropped.append((node, 'outside-area'))
        elif any(x in node['text'] for x in EXCLUDE):
            dropped.append((node, 'exclude'))
        elif not is_real_message(node['text']):
            dropped.append((node, 'system-notice'))
        else:
            node['mine'] = not is_other(node['l'], node['r'], width, RATIO)
            kept.append(node)

    kept.sort(key=lambda x: x['t'])

    print(f"区域 top={area_top} bottom={area_bottom}  屏宽={width}  "
          f"我方阈值 left>={int(width * RATIO)} (ratio={RATIO})")
    print(f"保留 {len(kept)} 条，丢弃 {len(dropped)} 条\n")
    print("会被当成对话的：")
    for n in kept:
        print(f"  [{'我' if n['mine'] else '对方'}] {n['text']}  (left={n['l']})")

    if VERBOSE:
        print("\n丢弃明细：")
        for n, why in dropped:
            print(f"  ({why:15}) {n['text'][:36]}")

    # ---- 语音模式那一页：验「按住 说话」能不能被定位到 ----
    #
    # 这条规则对应 CaptureService.holdToTalk()：文本含"按住"+含"说话/录音"。
    # **不受 area 过滤**（按钮在输入区里，正是被 area 排除的地方），
    # 所以从全部节点里找，而不是从 kept 里找。
    # ---- 模式切换键：和输入框同一水平带、整体在其左侧、可点击的最右节点 ----
    #
    # 对应 CaptureService.findModeSwitch()。语音模式和文字模式互斥，
    # 靠的是"输入框左边那颗键"——写死坐标会随分辨率偏，只能按这个空间关系找。
    switch_ok = True
    edit = next((n for n in all_nodes if n['cls'].endswith('EditText') and not n['hidden']), None)
    if edit:
        h = edit['b'] - edit['t']
        cands = [n for n in all_nodes
                 if 'click' in n['attrs'] and not n['hidden'] and n['r'] <= edit['l']
                 and min(n['b'], edit['b']) - max(n['t'], edit['t']) > h // 2 and n['r'] > n['l']]
        pick = max(cands, key=lambda n: n['r'], default=None)
        if pick:
            print(f"模式切换键：中心=({(pick['l'] + pick['r']) // 2},{(pick['t'] + pick['b']) // 2})"
                  f"  (候选 {len(cands)} 个，取最靠右)")
        else:
            print("✗ 找不到模式切换键（找不到就没法自动切到语音模式）")
            switch_ok = False

    # ---- 头像可达性：文字节点向上几层能碰到「整行容器」 ----
    #
    # 对应 avatarOnLeft 的 depth 上限。心遇实测是 5 层；原来写 4 层 → 永远返回 null，
    # 这个判据等于没生效，全靠双边留白兜着（2026-11-30 代码评审发现）。
    DEPTH_LIMIT = 7
    row_w = int(width * 0.9)
    worst = 0
    for n in kept:
        idx = all_nodes.index(n)
        d = 0
        cur = n
        while d <= 12:
            pidx = cur.get('parent', -1)
            if pidx < 0:
                break
            cur = all_nodes[pidx]
            d += 1
            if cur['r'] - cur['l'] >= row_w:
                worst = max(worst, d)
                break
        else:
            continue
    if worst:
        print(f"头像可达：最深 {worst} 层（上限 {DEPTH_LIMIT}）")
        if worst > DEPTH_LIMIT:
            print("✗ 层数超上限，头像判据会永远失效")

    voice_nodes = [n for n in all_nodes if not n['hidden'] and '按住' in n['text'] and
                   ('说话' in n['text'] or '录音' in n['text'])]
    voice_ok = True
    if voice_nodes:
        v = voice_nodes[0]
        cx, cy = (v['l'] + v['r']) // 2, (v['t'] + v['b']) // 2
        print(f"语音按钮：「{v['text']}」 中心=({cx},{cy})")
        if not (0 < cx < width and 0 < cy < 2400):
            print("✗ 语音按钮坐标异常，按下去会点空")
            voice_ok = False

    # 方向判据回归：长消息不能判反（P0-1）
    dir_cases = [
        ("我方 11 字（实测 312..840）", 312, 840, 1080, False),
        ("对方短句（240..480）", 240, 480, 1080, True),
        ("我方 25 字（200..1060，越过了旧阈值 0.26）", 200, 1060, 1080, False),
        ("对方中长（192..700）", 192, 700, 1080, True),
    ]
    dir_ok = True
    for desc, l, r, w, want_other in dir_cases:
        got_other = is_other(l, r, w, RATIO)
        if got_other != want_other:
            print(f"✗ 方向判错：{desc} → 判成{'对方' if got_other else '我'}")
            dir_ok = False
    print(f"方向用例：{len(dir_cases)} 条" + ("（全部通过）" if dir_ok else "（有失败）"))

    expect = {"我不忙啊": False, "周末不忙一般几点睡啊？": True,
              "不知道呢": False, "没有时间呢": False}
    ok = True
    got = {n['text']: n['mine'] for n in kept}
    for text, mine in expect.items():
        if text not in got:
            print(f"\n✗ 该读到的消息没读到：{text}")
            ok = False
        elif got[text] != mine:
            print(f"\n✗ 方向判错：{text} 应该是「{'我' if mine else '对方'}」")
            ok = False
    extra = [t for t in got if t not in expect]
    if extra:
        print("\n✗ 有不该出现的文字混进来了：", extra)
        ok = False
    if not voice_ok or not switch_ok or not dir_ok or (worst and worst > DEPTH_LIMIT):
        ok = False

    print("\n通过" if ok else "\n未通过：先改 NodeQuery / profiles.json 再重跑")
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
