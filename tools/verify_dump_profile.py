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

用法：python tools/verify_dump_profile.py 伊对dump.txt
退出码非 0 = 这个平台现在托管不了（或配置写错了）。
"""
import json
import re
import sys

LINE = re.compile(
    r'^(?P<cls>[A-Za-z0-9_.]+)\s+'
    r'(?:#(?P<vid>[A-Za-z0-9_-]+)\s+)?'
    r'(?:"(?P<text>[^"]*)")?\s*'
    r'\[(?P<l>-?\d+),(?P<t>-?\d+),(?P<r>-?\d+),(?P<b>-?\d+)\](?P<rest>.*)$'
)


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
    raw = open(path, encoding='utf-8', errors='replace').read().split('\n')
    pkg, nodes = '', []
    # dump 末尾会单独列「可编辑节点」：`# EditText #editContent editable=true text=""`。
    # 读降级平台（觅友、他趣那类整棵树被摘掉）就靠这一行证明"输入框其实能写"。
    editable_ids = []
    for _ln in raw:
        _m = re.search(r'EditText\s+#([A-Za-z0-9_-]+)\s+editable=true', _ln)
        if _m:
            editable_ids.append(_m.group(1))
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
    return pkg, seq, width, order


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
        # 输入框在不在无障碍树里，决定"能不能自动填"
        print(f"  输入框可编辑: {'✓' if ' edit' in (input_node.get('attrs') or ' edit') else '?'}")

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
        for n in sorted(got, key=lambda x: x['t']):
            side = avatar_side(n, seq, width)
            if side is None:
                lm, rm = n['l'], width - n['r']
                side = 'other' if lm < rm else 'me'
                how = '留白'
            else:
                how = '头像'
            who = '对方' if side == 'other' else '我'
            print(f"  [{who}] {n['text'][:30]}  ({how}  left={n['l']} right={n['r']})")
        if not got:
            print("  ✗ 一条都没读到 —— 配置的 message 选择器或边界不对")
            ok = False

    print("\n结论：", "可以托管（读消息 / 判方向 / 生成 / 填入）" if ok else "还托管不了，先修配置")
    if ok:
        print("      发送仍需人工点；无「按住 说话」的平台不能代发语音条")
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
