#!/usr/bin/env python3
"""
人设「有没有生活」检查：opinions / stories / humor 三段是否够用。

为什么值得单独查：这三段是"眼前一亮"的原料，但它们**缺了不会报错** ——
模型只是变回那个"接话 + 提问"的平机器人，你从日志里完全看不出来。
所以宁可在这里红一次。

标准（都来自实际效果，不是拍脑袋）：
- opinions ≥ 4 条：少于 4 条，模型反复用同一条，反而显得死板；
- stories ≥ 3 条：需要有得挑，否则每条都在讲同一个夜班；
- humor ≥ 3 条：三种手法各一条，缺一种就会滑回"讲段子"；
- 每条 ≤ 45 字：提示词是公共预算，一段长故事会挤掉样例。

用法：python tools/check_persona_richness.py
"""
import glob
import json
import sys

RULES = [("opinions", 4, "真实态度"), ("stories", 3, "生活碎片"), ("humor", 3, "幽默手法")]
MAX_LEN = 45


def main():
    files = glob.glob('app/src/main/assets/personas/*.json')
    if not files:
        print('  （没有找到人设文件，跳过）')
        return 0

    ok = True
    for path in files:
        try:
            d = json.load(open(path, encoding='utf-8'))
        except Exception as e:
            print(f'  ✗ {path} 解析失败：{e}')
            ok = False
            continue
        name = d.get('name') or path.rsplit('/', 1)[-1]
        problems = []
        for key, need, label in RULES:
            items = d.get(key) or []
            if len(items) < need:
                problems.append(f'{label}({key}) 只有 {len(items)} 条，至少要 {need} 条')
            for it in items:
                if not isinstance(it, str) or not it.strip():
                    problems.append(f'{label}({key}) 有空白条目')
                    break
                if len(it) > MAX_LEN:
                    problems.append(f'{label}({key}) 有一条 {len(it)} 字，超过 {MAX_LEN}：{it[:20]}…')
                    break
            if len(set(items)) != len(items):
                problems.append(f'{label}({key}) 有重复条目')

        if problems:
            ok = False
            print(f'  ✗ {name}')
            for p in problems:
                print(f'      - {p}')
        else:
            print(f'  ✓ {name}（态度 {len(d.get("opinions") or [])} / '
                  f'生活 {len(d.get("stories") or [])} / 幽默 {len(d.get("humor") or [])}）')

    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
