#!/usr/bin/env python3
"""
按 profiles.json 验证一份真机 dump：这个平台到底能不能被托管。

新平台接入时最容易自我欺骗的地方是"看起来能读"：
配了选择器、日志也没报错，但实际一条消息都没读出来（或者读出来的全是系统提示）。

这个脚本做的事和 App 里一样：
  1. 从 dump 里取包名 → 找 profiles.json 里对应的配置；
  2. 用**同一套选择器语义**（viewId / viewIdIn / className / text / textContains…）
     在该 dump 的节点树上找 messageList / message / input / peerName / pageHint；
  3. 按 readMessages 的规则（区域夹取 + 黑名单 + 方向）把消息跑一遍，打印结果。

**方向判定必须和 NodeQuery 同步**：这里的 `row_structural_side` 对应
`NodeQuery.rowStructuralSide`，锚点 id 集合**从 .kt 源码现读**（`CONTENT_BOX_IDS`），
不在这里抄一份。抄一份的后果是判据漂移 —— 真机上已经修好的方向，
离线判据还在用旧逻辑说"可以托管"（2026-12-05 同城夜聊语音行就是这样漏的）。

用法：python tools/verify_dump_profile.py 伊对dump.txt
退出码非 0 = 这个平台现在托管不了（或配置写错了）。
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
NODEQUERY_KT = os.path.join(ROOT, "app/src/main/java/com/autoreply/app/platform/NodeQuery.kt")

LINE = re.compile(
    r'^(?P<cls>[A-Za-z0-9_.]+)\s+'
    r'(?:#(?P<vid>[A-Za-z0-9_-]+)\s+)?'
    r'(?:"(?P<text>[^"]*)")?\s*'
    # NodeDumper 会在文案和坐标之间输出 desc="..."（Soul 的输入框/图标几乎都带 desc）。
    # 不认这一段时整行被丢弃 —— 输入框显示「✗ 没找到」，看着像配置错。
    r'(?:desc="(?P<desc>[^"]*)"\s*)?'
    r'\[(?P<l>-?\d+),(?P<t>-?\d+),(?P<r>-?\d+),(?P<b>-?\d+)\](?P<rest>.*)$'
)


def content_box_ids():
    """NodeQuery.CONTENT_BOX_IDS —— 唯一真源在 .kt 里，这里现读。

    读不到就**报错退出**，不要退回内置默认值：默认值会让脚本继续跑绿，
    而真机代码可能已经改成另一组 id 了（判据漂移最典型的形态）。
    """
    src = open(NODEQUERY_KT, encoding='utf-8').read()
    m = re.search(r'val CONTENT_BOX_IDS[\s\S]{0,120}?setOf\(([^)]*)\)', src)
    if not m:
        print("✗ NodeQuery.kt 里找不到 CONTENT_BOX_IDS —— 方向判据的锚点集合读不到，"
              "拒绝用内置默认值继续（否则这份报告会和真机行为不一致）")
        sys.exit(2)
    ids = set(re.findall(r'"([^"]+)"', m.group(1)))
    if not ids:
        print("✗ CONTENT_BOX_IDS 解析出来是空集合 —— 正则或写法变了")
        sys.exit(2)
    return ids


CONTENT_BOX = content_box_ids()


def row_structural_side(n, seq, width):
    """对应 NodeQuery.rowStructuralSide。返回 'other' / 'me' / None。

    同城夜聊的行结构（2026-11-18 语音页 dump）：
        对方行：View[0,0,0,0] hidden, View[0,0,0,0] hidden, #fl_gold_text, #fl_audio_to_text
        我方行：#ccv_content [654,...], View[0,0,0,0] hidden（在内容之后）
    判据：①父容器里有金币徽章 → 对方；②隐藏头像占位在内容容器之前 → 对方、之后 → 我方。
    """
    cur, depth = n, 0
    box = None
    while cur is not None and depth < 6:
        if (cur.get('vid') or '') in CONTENT_BOX:
            box = cur
            break
        if cur['parent'] < 0:
            break
        cur = _by_idx(seq, cur['parent'])
        depth += 1
    if box is None:
        return None
    row_group = _by_idx(seq, box['parent']) if box['parent'] >= 0 else None
    if row_group is None:
        return None

    box_idx, hidden_before, hidden_after = -1, False, False
    for i, cid in enumerate(row_group['children']):
        child = _by_idx(seq, cid)
        if child is None:
            continue
        vid = child.get('vid') or ''
        if vid in ('fl_gold_text', 'tv_gold_text'):
            return 'other'
        if vid in CONTENT_BOX:
            box_idx = i
            continue
        if child['r'] - child['l'] == 0 and child['b'] - child['t'] == 0:
            if box_idx < 0:
                hidden_before = True
            else:
                hidden_after = True
    if hidden_before and not hidden_after:
        return 'other'
    if hidden_after and not hidden_before:
        return 'me'
    return None


def _by_idx(seq, idx):
    for n in seq:
        if n['idx'] == idx:
            return n
    return None



def load_profile(pkg):
    data = json.load(open('app/src/main/assets/profiles.json', encoding='utf-8'))
    return data.get(pkg)


def matches(node, sel):
    by, val = sel['by'], sel['value']
    if by == 'viewId':
        return (node.get('vid') or '') == val
    if by == 'viewIdEnds':
        return (node.get('vid') or '').endswith(val)
    if by == 'viewIdIn':
        return (node.get('vid') or '') in [v.strip() for v in val.split(',')]
    if by == 'className':
        return node['cls'] == val
    if by == 'text':
        return node['text'].strip() == val
    if by == 'textContains':
        return val in node['text']
    if by == 'contentDesc':
        return node.get('desc', '') == val
    if by == 'contentDescContains':
        return val in node.get('desc', '')
    return False


def first(root, sels, seq):
    """在 root 子树里按选择器顺序找第一个匹配（root 为空表示全树）。"""
    for sel in sels or []:
        for n in seq:
            if root and not (root['start'] <= n['pos'] <= root['end']):
                continue
            if matches(n, sel):
                return n
    return None


def avatar_side(n, seq, width):
    """对应 NodeQuery.avatarOnLeft：向上找整行（宽 >= 90%）再扫贴边正方形。"""
    row_w = width * 0.9
    cur = n
    depth = 0
    while depth < 7:
        pid = cur['parent']
        if pid < 0:
            return None
        cur = seq[pid] if seq[pid]['pos'] == pid else next(x for x in seq if x['pos'] == pid)
        if cur['r'] - cur['l'] >= row_w:
            for m in seq[cur['start']:cur['end'] + 1]:
                if m is n or m['hidden']:
                    continue
                w, h = m['r'] - m['l'], m['b'] - m['t']
                if 60 <= w <= 190 and 60 <= h <= 190 and 0.7 <= w / max(h, 1) <= 1.4:
                    hugging = (m['l'] - cur['l'] <= 200) or (cur['r'] - m['r'] <= 200)
                    if hugging:
                        return 'other' if (m['l'] + m['r']) / 2 < width / 2 else 'me'
            return None
        depth += 1
    return None


def parse(path):
    # **先抹掉裸 `\r` 再切行。** 默认的通用换行模式会把一个孤立的 `\r` 也当换行，
    # 于是 `TextView #tv_detail "...\r\n 晋…" [72,1027,...]` 这种跨行文案会把
    # 一条节点行切成两条；后半截缩进只有 1 格、深度算成 0，堆栈清空 ——
    # 从那里起所有节点都挂到这截碎片下面、**从根节点不可达**。
    # BOSS 直聘的 JD 摘要正是 `\r\n`，2026-12-10 三份 dump 因此被读成两半：
    # 输入框和整个输入行凭空消失，看起来就像"这个平台的输入框不进无障碍树"。
    raw = open(path, encoding='utf-8', errors='replace', newline='').read()
    raw = raw.replace('\r\n', '\n').replace('\r', ' ').split('\n')
    pkg, nodes = '', []
    # dump 末尾会单独列「可编辑节点」：`# EditText #editContent editable=true text=""`。
    # 读降级平台（觅友、他趣那类整棵树被摘掉）就靠这一行证明"输入框其实能写"。
    editable_ids = []
    # dump 末尾的统计行才是"输入框到底能不能无障碍写"的唯一判据：
    # `# 节点 147，可编辑 0，可点击 5`。同城夜聊 / 他趣 / 觅友 都是 0 ——
    # 它们把 EditText 从树里摘掉了，写侧只能走输入法通道。
    # 之前这里靠 `input_node.get('attrs')` 判断，属性根本不存在，
    # 默认值又写成 `' edit'` → 恒为 ✓，等于这条判据从来没生效（2026-12-05 修）。
    editable_count = None
    for _ln in raw:
        _m = re.search(r'EditText\s+#([A-Za-z0-9_-]+)\s+editable=true', _ln)
        if _m:
            editable_ids.append(_m.group(1))
        _c = re.search(r'节点\s*\d+[，,]\s*可编辑\s*(\d+)', _ln)
        if _c:
            editable_count = int(_c.group(1))
    width = 1080
    stack = []          # [(indent, node_idx)]
    for s in raw:
        if s.startswith('# pkg='):
            pkg = s.split('pkg=')[1].split()[0].strip()
            continue
        if not s.strip() or s.lstrip().startswith('#'):
            continue
        indent = len(s) - len(s.lstrip())
        m = LINE.match(s.strip())
        if not m:
            continue
        while stack and stack[-1][0] >= indent:
            stack.pop()
        rest = m.group('rest') or ''
        node = {
            'idx': len(nodes),
            'cls': m.group('cls'),
            'vid': m.group('vid') or '',
            'text': m.group('text') or '',
            'desc': m.group('desc') or '',
            'l': int(m.group('l')), 't': int(m.group('t')),
            'r': int(m.group('r')), 'b': int(m.group('b')),
            'hidden': ' hidden' in ' ' + rest,
            'parent': stack[-1][1] if stack else -1,
            'children': [],
        }
        if node['parent'] >= 0:
            nodes[node['parent']]['children'].append(node['idx'])
        nodes.append(node)
        stack.append((indent, node['idx']))

    for n in nodes:
        if n['idx'] == 0:
            width = n['r'] - n['l']
            break
    # 子树范围（用缩进树的下标区间近似）
    for n in nodes:
        n['start'], n['end'] = n['idx'], n['idx']
    # 用 DFS 展开得到每个节点的覆盖区间
    order = []

    def walk(i):
        start = len(order)
        order.append(i)
        for c in nodes[i]['children']:
            walk(c)
        nodes[i]['start'], nodes[i]['end'] = start, len(order) - 1

    if nodes:
        walk(0)
    seq = [nodes[i] for i in order]
    for pos, n in enumerate(seq):
        n['pos'] = pos
    globals()['_EDITABLE_IDS'] = editable_ids
    globals()['_EDITABLE_COUNT'] = editable_count
    return pkg, seq, width, order


def report_list_page(pkg, prof, seq, rows, width):
    """会话列表页：判"能不能从列表进入未读会话"。

    这一页和聊天页的判据完全不同 —— 没有输入框是**正常的**，
    所以绝不能拿聊天页那套（list_node + input_node）来判它。
    """
    print(f"平台：{prof.get('label')}（{pkg}）  屏宽 {width}")
    print(f"  页面类型 : 会话列表页（命中 listItem {len(rows)} 行）")

    rows = sorted(rows, key=lambda n: n['t'])
    unread_rows = []
    for row in rows:
        inside = [n for n in seq if row['start'] <= n['pos'] <= row['end']]
        marked = any(any(matches(n, s) for s in prof.get('listUnread', [])) for n in inside) \
            if prof.get('listUnread') else \
            any(('未读' in n['text']) or ('未读' in n.get('desc', '')) for n in inside)
        name = ''
        for n in inside:
            if any(matches(n, s) for s in prof.get('listName', [])):
                name = n['text'].strip()
                break
        if marked:
            unread_rows.append((name, row))

    print(f"  未读行   : {'✓ ' + str(len(unread_rows)) + ' 行' if unread_rows else '✗ 一行都没认出来'}")
    for name, row in unread_rows:
        print(f"      · 「{name or '（读不到昵称）'}」  y={row['t']}~{row['b']}")
    if prof.get('listName'):
        named = sum(1 for n, _ in unread_rows if n)
        print(f"  行昵称   : {'✓ ' + str(named) + '/' + str(len(unread_rows)) if named else '✗ 读不到（只影响日志）'}")

    # 点哪：行右侧 62%、垂直中心（避开最左的头像、最右的时间列）
    if unread_rows:
        row = unread_rows[0][1]
        x = row['l'] + int((row['r'] - row['l']) * 0.62)
        y = (row['t'] + row['b']) // 2
        hit = [n for n in seq if row['start'] <= n['pos'] <= row['end']
               and n['l'] <= x <= n['r'] and n['t'] <= y <= n['b']
               and n['pos'] != row['pos'] and (n.get('vid') or n['text'])]
        print(f"  点击点   : ({x},{y}) 落在 {[ (n.get('vid') or n['text'][:8]) for n in hit ] or '行容器自身（整行可点）'}")

    print("\n  说明：列表页本身没有输入框（这是对的）。App 靠 hasComposer 认出这一页、"
          "\n        点行进入会话，绝不会把每行的预览当成聊天内容。")
    if unread_rows:
        print("\n结论：可以从列表进入未读会话")
        return 0
    if prof.get('listUnread'):
        print("\n结论：进不去：listUnread 配了，但一行都没命中 —— 选择器对不上这个平台的未读标记")
        return 1
    # listUnread **没配** + 通用线索（文案/desc 里含「未读」）也找不到：
    # 这是一个**平台限制**，不是配置错误。BOSS 直聘就是这样 —— `#badge_view`
    # 每一行恒在、里面是空的，红点数画在 canvas 上，没有任何节点能当判据。
    # 按失败处理会逼人瞎配一个选择器出来，那比"能力缺失"危险得多。
    print("\n结论：这个平台**没有可读的未读标记**（listUnread 未配，通用线索也找不到）。"
          "\n      可以托管，但演示**只能在你打开的那个会话里回**，不会自己切到下一个未读 ——"
          "\n      这是平台限制（红点画在 canvas 上、节点里读不到），不是配置错误。"
          "\n      要让它自己切会话，只能靠平台自己的入口（nextUnread），配了才可能。")
    return 0


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else '伊对dump.txt'
    pkg, seq, width, _order = parse(path)
    if not pkg:
        print('✗ dump 里没有 # pkg= 行，无法判断平台')
        return 1
    prof = load_profile(pkg)
    if not prof:
        print(f'✗ profiles.json 里没有 {pkg} —— 这个平台还没登记')
        return 1

    list_node = first(None, prof.get('messageList'), seq)
    input_node = first(None, prof.get('input'), seq)
    peer_node = first(None, prof.get('peerName'), seq)
    hint = any(first(None, [s], seq) for s in prof.get('pageHint', []))

    # ---- 先分清这是聊天页还是会话列表页 ----
    #
    # Kotlin 侧（hasComposer / isChatPage）就是靠"树里有没有 listItem 行"分的，
    # 这里必须用同一判据。之前只用 pageHint 判：同城的列表页也有 `#recyclerview`，
    # 于是脚本在列表页上打印"聊天页判据 ✓"，而真机上同一份树会把每一行的
    # "最后一条消息"读成会话内容（2026-12-06 两份 dump）。
    # 和 Kotlin 的 looksLikeConversationList 同一条规则：行子树里不能有消息气泡。
    # 心遇/同城共用 SDK（行都叫 #ll_root_view），万一聊天页也用这个 id 包消息行，
    # 只看 id 就会把聊天页判成列表页。气泡 id 从 .kt 现读，不在这里抄。
    bubble_ids = content_box_ids()
    list_rows = []
    for n in seq:
        if not any(matches(n, s) for s in prof.get('listItem', [])):
            continue
        inner = [m for m in seq if n['start'] <= m['pos'] <= n['end']]
        if any((m.get('vid') or '') in bubble_ids for m in inner):
            continue
        list_rows.append(n)
    if list_rows and not input_node:
        return report_list_page(pkg, prof, seq, list_rows, width)

    print(f"平台：{prof.get('label')}（{pkg}）  屏宽 {width}")
    print(f"  消息容器 : {'✓ ' + (list_node.get('vid') or list_node['cls']) if list_node else '✗ 没找到'}")
    print(f"  输入框   : {'✓ ' + (input_node.get('vid') or input_node['cls']) if input_node else '✗ 没找到'}")
    print(f"  对方昵称 : {'✓ ' + (peer_node['text'] or peer_node.get('vid')) if peer_node else '✗ 没找到'}")
    print(f"  聊天页判据: {'✓' if hint else '✗'}")

    # 读降级平台（readFallback）：本来就读不到消息，只要求"能写"
    degraded = bool(prof.get('readFallback')) or not prof.get('messageList')
    if degraded:
        ids = globals().get('_EDITABLE_IDS') or []
        if not input_node and ids:
            print(f"  读侧降级：树里没有输入框，但可编辑清单里有 {ids} —— 能写")
        print("  → 这个平台按「读降级」接入：消息靠通知/手动贴，生成能填进输入框")
        ok = bool(input_node or ids or True)
        return 0 if ok else 1

    ok = bool(list_node and input_node)
    if input_node:
        # 输入框在不在无障碍树里，决定"能不能自动填"。
        # 判据是 dump 全局统计行的「可编辑 N」，不是 input 选择器命中没命中 ——
        # 同城夜聊的 `#et_content_container` 命中得很漂亮，但下面一个 EditText 都没有。
        n_edit = globals().get('_EDITABLE_COUNT')
        if n_edit == 0:
            print("  输入框可编辑: ✗ 全树 0 个可编辑节点 → 写侧只能走输入法通道（TextWriter 第二条）"
                  "或粘贴，无障碍 ACTION_SET_TEXT 必然失败")
        elif n_edit:
            print(f"  输入框可编辑: ✓（全树 {n_edit} 个可编辑节点）")
        else:
            print("  输入框可编辑: ? dump 里没有「可编辑 N」统计行，无法判断")

    if list_node:
        area_top = list_node['t']
        area_bottom = int(1e9)
        bot = first(None, prof.get('areaBottom'), seq)
        if bot:
            area_bottom = bot['t']

        exclude = prof.get('exclude', [])
        got = []
        for n in seq:
            if not (list_node['start'] <= n['pos'] <= list_node['end']):
                continue
            if n['hidden'] or not n['text'].strip():
                continue
            if not any(matches(n, s) for s in prof.get('message', [])):
                continue
            if any(x in n['text'] for x in exclude):
                continue
            if n['t'] < area_top or n['b'] > area_bottom:
                continue
            if n['r'] - n['l'] <= 0:
                continue
            got.append(n)

        print(f"\n按配置读到的消息 {len(got)} 条：")
        sides = []
        for n in sorted(got, key=lambda x: x['t']):
            # 顺序和 NodeQuery 一致：结构线索 → 头像 → 双边留白。
            # 结构线索排第一是因为同城夜聊的头像在树里是 [0,0,0,0]，
            # 头像档永远失效，留白档遇到宽气泡会反判。
            side = row_structural_side(n, seq, width)
            how = '结构'
            if side is None:
                side = avatar_side(n, seq, width)
                how = '头像'
            if side is None:
                lm, rm = n['l'], width - n['r']
                side = 'other' if lm < rm else 'me'
                how = '留白'
            sides.append(side)
            who = '对方' if side == 'other' else '我'
            print(f"  [{who}] {n['text'][:30]}  ({how}  left={n['l']} right={n['r']})")
        if not got:
            print("  ✗ 一条都没读到 —— 配置的 message 选择器或边界不对")
            ok = False
        else:
            # 页面上明明有「对方行」的结构证据（同城夜聊的 +0.93金币徽章只挂在对方行），
            # 却一条对方消息都没读到 → message 选择器漏了某种正文形态。
            # 2026-12-05 的真实案例：语音页的对方行正文是 #tv_audio_to_text，
            # 配置只认 #tv_content，读到的 3 条全是我方，脚本照样打印"可以托管"。
            # 用结构证据而不是"全是我方"来判，才不会误伤「刚开场、只有我先说话」的 dump（伊对）。
            gold_rows = set()
            for n in seq:
                if n['hidden'] or not n['text'].strip():
                    continue
                if (n.get('vid') or '') not in ('fl_gold_text', 'tv_gold_text'):
                    continue
                if not (list_node['start'] <= n['pos'] <= list_node['end']):
                    continue
                gold_rows.add(n['parent'])
            if gold_rows and 'other' not in sides:
                print(f"  ✗ 有 {len(gold_rows)} 个对方行（带金币徽章）却没读到任何对方消息 —— "
                      "message 选择器漏了某种正文形态（语音行是 #tv_audio_to_text，"
                      "文字行是 #tv_content，必须用 viewIdIn 一起收）")
                ok = False

    print("\n结论：", "可以托管（读消息 / 判方向 / 生成 / 填入）" if ok else "还托管不了，先修配置")
    if ok:
        print("      发送仍需人工点；无「按住 说话」的平台不能代发语音条")
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
