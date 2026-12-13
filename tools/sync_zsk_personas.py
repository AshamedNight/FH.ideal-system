#!/usr/bin/env python3
"""
将 Obsidian 知识库（默认 D:\\zsk\\wiki\\personas\\<人设名>\\）固定五篇 Markdown
确定性编译为 AutoReply 内置人设 JSON（app/src/main/assets/personas/<人设名>.json）。

设计目标：
1. Obsidian（D:\\zsk）是唯一事实源，不要求把 zsk 挪进 autoreply 仓库，避免隐私素材误入 Git；
2. 编译严格保持字段顺序与条目顺序，100% 保护上游 LLM Prefix Cache；
3. 支持 V1 与 V2 全部人设字段（含 core_tension / emotion_pattern / relationship_stages /
   strategies / topic_heat）；
4. 写入后可自动联动 tools/voice_profile.py 与 tools/export_voice_golden.py。

用法：
  python tools/sync_zsk_personas.py --check                # 仅校验 D:\\zsk 与仓库 JSON 是否一致
  python tools/sync_zsk_personas.py --write                # 编译写入 assets/personas/ 并校验声音基线
  python tools/sync_zsk_personas.py --write --sync-root    # 同时更新根目录 人设-<id>.json 导入副本
  python tools/sync_zsk_personas.py --zsk D:\\zsk --persona 小陈同学 --write

写入守卫（9.4.1 单向铁律）：仓库 JSON 里若存在 md 没写的字段或更多条目，--write 会中止并列出，
确认要删才加 --allow-drop；--bootstrap 只在新建人设时用一次。
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
from collections import OrderedDict
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
ASSETS_PERSONAS = REPO_ROOT / "app/src/main/assets/personas"
DEFAULT_ZSK = pathlib.Path(os.environ.get("ZSK_ROOT", r"D:\zsk"))


def read_text(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8")


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """解析 YAML 头部（简单 key: value 行）并返回 (meta, body)。"""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end < 0:
        return {}, text
    meta: dict[str, str] = {}
    for line in lines[1:end]:
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        val = v.strip()
        if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
            val = val[1:-1]
        meta[k.strip()] = val
    return meta, "\n".join(lines[end + 1 :])


def split_h2_sections(body: str) -> dict[str, str]:
    """按二级标题 `## ` 切分章节，返回 {标题全文: 正文}。"""
    sections: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []
    for line in body.splitlines():
        if line.startswith("## "):
            if current is not None:
                sections[current] = "\n".join(buf).strip()
            current = line[3:].strip()
            buf = []
        elif current is not None:
            buf.append(line)
    if current is not None:
        sections[current] = "\n".join(buf).strip()
    return sections


def find_section(sections: dict[str, str], prefix: str) -> str:
    for title, content in sections.items():
        if title == prefix or title.startswith(prefix):
            return content
    return ""


def extract_paragraphs(section: str) -> str:
    """提取普通段落（跳过引用块 `>` 与空行），按单换行拼接。"""
    paras: list[str] = []
    for line in section.splitlines():
        s = line.strip()
        if not s or s.startswith(">"):
            continue
        paras.append(s)
    return "\n".join(paras)


def extract_note(section: str) -> str:
    for line in section.splitlines():
        s = line.strip()
        m = re.match(r"^>\s*_note\s*[：:]\s*(.+)$", s)
        if m:
            return m.group(1).strip()
    return ""


def parse_md_table(section: str) -> list[list[str]]:
    """解析 Markdown 表格的数据行（跳过表头与分隔行）。"""
    rows: list[list[str]] = []
    in_table = False
    header_seen = False
    for line in section.splitlines():
        s = line.strip()
        if not s.startswith("|"):
            if in_table and rows:
                break
            continue
        cells = [c.strip().replace(r"\|", "|") for c in s.strip("|").split("|")]
        if not header_seen:
            header_seen = True
            in_table = True
            continue
        if all(re.fullmatch(r":?-+:?", c.replace(" ", "")) for c in cells):
            continue
        rows.append(cells)
    return rows


def parse_bullets(section: str) -> list[str]:
    out: list[str] = []
    for line in section.splitlines():
        s = line.strip()
        if s.startswith("- "):
            val = s[2:].strip()
            if val:
                out.append(val)
    return out


def split_tokens(raw: str) -> list[str]:
    """支持 ` / ` 或 `、` 切分的词表。"""
    s = raw.strip()
    if not s:
        return []
    # 去掉行尾括号说明（如「（一条最多一个）」）
    s = re.sub(r"（[^（）]*）\s*$", "", s).strip()
    if " / " in s:
        parts = s.split(" / ")
    elif "、" in s:
        parts = s.split("、")
    else:
        parts = [s]
    return [p.strip() for p in parts if p.strip()]


def parse_token_section(section: str) -> list[str]:
    """解析输入边界/禁忌词章节（支持多行 ` / ` 或 `、` 或 `- ` 列表）。"""
    out: list[str] = []
    for line in section.splitlines():
        s = line.strip()
        if not s or s.startswith(">"):
            continue
        if s.startswith("- "):
            s = s[2:].strip()
        out.extend(split_tokens(s))
    return out


def parse_number(raw: str) -> int | float:
    s = raw.strip()
    try:
        return int(s)
    except ValueError:
        return float(s)


def compile_persona_dir(persona_dir: pathlib.Path) -> OrderedDict[str, Any]:
    f00 = persona_dir / "00-人设总纲.md"
    f10 = persona_dir / "10-事实库.md"
    f20 = persona_dir / "20-红线.md"
    f30 = persona_dir / "30-语感样例.md"
    f40 = persona_dir / "40-态度与日常.md"
    for f in (f00, f10, f20, f30, f40):
        if not f.exists():
            raise FileNotFoundError(f"缺少必备文件：{f}")

    # ---- 00-人设总纲.md ----
    meta00, body00 = parse_frontmatter(read_text(f00))
    sec00 = split_h2_sections(body00)

    display_name = meta00.get("display_name") or meta00.get("name")
    if not display_name:
        title = meta00.get("title", "")
        display_name = title.split("·")[0].strip() if "·" in title else persona_dir.name
    root_note = meta00.get("note", "")

    identity = extract_paragraphs(find_section(sec00, "身份"))
    core_tension = extract_paragraphs(find_section(sec00, "核心反差"))

    tone_sec = find_section(sec00, "语气参数")
    tone_raw: dict[str, Any] = {}
    for row in parse_md_table(tone_sec):
        if len(row) >= 2:
            tone_raw[row[0]] = parse_number(row[1])
    catchphrases: list[str] = []
    for line in tone_sec.splitlines():
        m = re.match(r"^口头禅[^：:]*[：:]\s*(.+)$", line.strip())
        if m:
            catchphrases = split_tokens(m.group(1))
            break

    tone: OrderedDict[str, Any] = OrderedDict()
    for k in ("formal", "length", "emoji"):
        if k in tone_raw:
            tone[k] = tone_raw[k]
    tone["catchphrases"] = catchphrases
    for k in ("temperature", "frequency_penalty", "emotion"):
        if k in tone_raw:
            tone[k] = tone_raw[k]

    voice_sec = find_section(sec00, "声音")
    voice: OrderedDict[str, Any] = OrderedDict()
    voice_note = extract_note(voice_sec)
    if voice_note:
        voice["_note"] = voice_note
    reactions: list[str] = []
    particles: list[str] = []
    typing = ""
    for line in voice_sec.splitlines():
        s = line.strip()
        m = re.match(r"^-\s*\*\*反应词\*\*[：:]\s*(.+)$", s)
        if m:
            reactions = split_tokens(m.group(1))
        m = re.match(r"^-\s*\*\*句尾语气词\*\*[：:]\s*(.+)$", s)
        if m:
            particles = split_tokens(m.group(1))
        m = re.match(r"^-\s*\*\*打字习惯\*\*[：:]\s*(.+)$", s)
        if m:
            typing = m.group(1).strip()
    if reactions or particles or typing:
        voice["reactions"] = reactions
        voice["particles"] = particles
        voice["typing"] = typing

    emo_sec = find_section(sec00, "情绪反应方式")
    emotion_pattern: OrderedDict[str, Any] = OrderedDict()
    if emo_sec:
        emo_note = extract_note(emo_sec)
        if emo_note:
            emotion_pattern["_note"] = emo_note
        emo_map: dict[str, str] = {}
        for row in parse_md_table(emo_sec):
            if len(row) >= 2:
                emo_map[row[0]] = row[1]
        for k in ("happy", "annoyed", "sad", "tired"):
            if k in emo_map and emo_map[k]:
                emotion_pattern[k] = emo_map[k]

    rel_sec = find_section(sec00, "关系阶段分寸")
    relationship_stages: OrderedDict[str, str] = OrderedDict()
    if rel_sec:
        rel_map: dict[str, str] = {}
        for row in parse_md_table(rel_sec):
            if len(row) >= 2:
                rel_map[row[0]] = row[1]
        for k in ("newbie", "familiar", "close"):
            if k in rel_map and rel_map[k]:
                relationship_stages[k] = rel_map[k]

    # ---- 10-事实库.md ----
    _, body10 = parse_frontmatter(read_text(f10))
    sec10 = split_h2_sections(body10)
    knowledge: list[OrderedDict[str, Any]] = []
    for row in parse_md_table(find_section(sec10, "事实表")):
        if len(row) >= 4:
            topic = row[1].strip()
            keys = split_tokens(row[2])
            answer = row[3].strip()
            if not keys:
                raise ValueError(f"{f10} 条目「{topic}」缺少 keys（硬约束：每条必须填 keys）")
            knowledge.append(OrderedDict([("topic", topic), ("keys", keys), ("answer", answer)]))

    # ---- 20-红线.md ----
    _, body20 = parse_frontmatter(read_text(f20))
    sec20 = split_h2_sections(body20)
    rules = parse_bullets(find_section(sec20, "行为准则"))
    strategies = parse_bullets(find_section(sec20, "分场景应对策略"))
    never_say = parse_bullets(find_section(sec20, "绝不会这样"))
    boundaries = parse_token_section(find_section(sec20, "输入侧边界"))
    taboo_words = parse_token_section(find_section(sec20, "输出侧禁忌词"))

    # ---- 30-语感样例.md ----
    _, body30 = parse_frontmatter(read_text(f30))
    sec30 = split_h2_sections(body30)
    few_shot: list[OrderedDict[str, str]] = []
    for row in parse_md_table(find_section(sec30, "单轮问答样例")):
        if len(row) >= 3:
            few_shot.append(OrderedDict([("q", row[1]), ("a", row[2])]))

    dialogues: list[OrderedDict[str, Any]] = []
    dlg_sec = find_section(sec30, "真实多轮聊天切片")
    cur_scene: str | None = None
    cur_turns: list[OrderedDict[str, str]] = []
    for line in dlg_sec.splitlines():
        s = line.strip()
        if s.startswith("### "):
            if cur_scene is not None and cur_turns:
                dialogues.append(OrderedDict([("scene", cur_scene), ("turns", cur_turns)]))
            raw_title = s[4:].strip()
            m = re.match(r"^片段\s*\d+\s*[：:]\s*(.+)$", raw_title)
            cur_scene = m.group(1).strip() if m else raw_title
            cur_turns = []
        elif cur_scene is not None:
            m = re.match(r"^-\s*(对方|我方|我)[：:]\s*(.+)$", s)
            if m:
                role = "other" if m.group(1) == "对方" else "self"
                cur_turns.append(OrderedDict([("role", role), ("text", m.group(2).strip())]))
    if cur_scene is not None and cur_turns:
        dialogues.append(OrderedDict([("scene", cur_scene), ("turns", cur_turns)]))

    # ---- 40-态度与日常.md ----
    _, body40 = parse_frontmatter(read_text(f40))
    sec40 = split_h2_sections(body40)
    opinions = parse_bullets(find_section(sec40, "真实态度"))
    stories = parse_bullets(find_section(sec40, "生活碎片"))
    humor = parse_bullets(find_section(sec40, "幽默手法"))

    heat_sec = find_section(sec40, "话题冷热")
    topic_heat: OrderedDict[str, list[str]] = OrderedDict()
    if heat_sec:
        hot_lines: list[str] = []
        cold_lines: list[str] = []
        bucket: str | None = None
        for line in heat_sec.splitlines():
            s = line.strip()
            if s.startswith("### "):
                if "hot" in s or "来劲" in s:
                    bucket = "hot"
                elif "cold" in s or "无感" in s or "反感" in s:
                    bucket = "cold"
                else:
                    bucket = None
            elif s.startswith("- ") and bucket:
                (hot_lines if bucket == "hot" else cold_lines).append(s[2:].strip())
        if hot_lines or cold_lines:
            topic_heat["hot"] = hot_lines
            topic_heat["cold"] = cold_lines

    # ---- 按 V2 规范稳定顺序组装 JSON ----
    out: OrderedDict[str, Any] = OrderedDict()
    if root_note:
        out["_note"] = root_note
    out["name"] = display_name
    out["identity"] = identity
    if core_tension:
        out["core_tension"] = core_tension
    out["tone"] = tone
    if voice:
        out["voice"] = voice
    if emotion_pattern:
        out["emotion_pattern"] = emotion_pattern
    if relationship_stages:
        out["relationship_stages"] = relationship_stages
    out["knowledge"] = knowledge
    out["rules"] = rules
    if strategies:
        out["strategies"] = strategies
    out["never_say"] = never_say
    out["opinions"] = opinions
    if topic_heat:
        out["topic_heat"] = topic_heat
    out["stories"] = stories
    out["humor"] = humor
    out["boundaries"] = boundaries
    out["taboo_words"] = taboo_words
    out["few_shot"] = few_shot
    out["dialogues"] = dialogues
    return out


def semantic_diff(a: Any, b: Any, path: str = "") -> list[str]:
    """逐字段比较两份 JSON 的内容与数组顺序，忽略顶层非关键顺序差异。"""
    diffs: list[str] = []
    if type(a) is not type(b):
        if isinstance(a, (dict, OrderedDict)) and isinstance(b, (dict, OrderedDict)):
            pass
        else:
            diffs.append(f"{path}: 类型不同 {type(a).__name__} vs {type(b).__name__}")
            return diffs
    if isinstance(a, dict):
        ka, kb = set(a.keys()), set(b.keys())
        for k in sorted(ka - kb):
            diffs.append(f"{path}.{k}: 仅在 zsk 编译结果中存在")
        for k in sorted(kb - ka):
            diffs.append(f"{path}.{k}: 仅在仓库 JSON 中存在")
        for k in sorted(ka & kb):
            diffs.extend(semantic_diff(a[k], b[k], f"{path}.{k}" if path else k))
    elif isinstance(a, list):
        if len(a) != len(b):
            diffs.append(f"{path}: 长度不同 zsk={len(a)} vs repo={len(b)}")
        for i in range(min(len(a), len(b))):
            diffs.extend(semantic_diff(a[i], b[i], f"{path}[{i}]"))
    else:
        if a != b:
            diffs.append(f"{path}: 值不同\n    zsk : {a!r}\n    repo: {b!r}")
    return diffs


def json_only_paths(compiled: Any, existing: Any, path: str = "") -> list[str]:
    """只找「仓库 JSON 有、zsk 编译结果没有」的内容 —— 也就是 --write 会静默丢掉的东西。

    与 semantic_diff 的分工：semantic_diff 报「所有差异」（校验用），这里只报
    「写入会删掉什么」（守卫用）。值不同不算丢失（以 md 为准重写即可），
    但字段缺失、数组元素变少，都是真的会丢内容，必须拦。

    典型场景：有人直接手改 assets/personas/*.json 加了一条 knowledge 或几段 few_shot，
    但没同步回 md。此时 --write 会把它覆盖掉，且不会有任何提示。
    """
    out: list[str] = []
    if isinstance(compiled, dict) and isinstance(existing, dict):
        for k in sorted(set(existing) - set(compiled)):
            out.append(f"{path}.{k} 字段" if path else f"{k} 字段")
        for k in sorted(set(existing) & set(compiled)):
            out.extend(json_only_paths(compiled[k], existing[k], f"{path}.{k}" if path else k))
    elif isinstance(compiled, list) and isinstance(existing, list):
        if len(existing) > len(compiled):
            out.append(f"{path}: 仓库已有 {len(existing)} 项，zsk 只有 {len(compiled)} 项（写入会删掉 {len(existing) - len(compiled)} 项）")
        for i in range(min(len(compiled), len(existing))):
            out.extend(json_only_paths(compiled[i], existing[i], f"{path}[{i}]"))
    return out


def esc_cell(s: str) -> str:
    return s.replace("|", r"\|").replace("\n", " ")


def render_persona_markdown(
    persona_id: str,
    data: dict[str, Any],
    *,
    created: str = "2026-12-13",
    updated: str = "2026-12-13",
    existing_gaps: str = "",
) -> dict[str, str]:
    """将人设 JSON 渲染为符合 D:\\zsk\\agent.md §9 规范的固定五篇 Markdown。"""
    display_name = data.get("name", persona_id)
    root_note = data.get("_note", "")
    short_id = persona_id.split("-")[0]

    def rel_link(filename: str, label: str) -> str:
        return f"[[personas/{persona_id}/{filename}|{short_id}-{label}]]"

    # ---- 00-人设总纲.md ----
    tone = data.get("tone") or {}
    voice = data.get("voice") or {}
    emo = data.get("emotion_pattern") or {}
    rel_stages = data.get("relationship_stages") or {}
    tone_desc = {
        "formal": "越低越口语（0=纯口语，100=书面）",
        "length": "偏短（预留字段，实际由 App 上限控制）",
        "emoji": "偶尔一两个基础表情",
        "temperature": "生成温度",
        "frequency_penalty": "重复惩罚",
        "emotion": "情绪外露度（0~100）",
    }

    p00 = [
        "---",
        f"title: {display_name} · 人设总纲",
        "type: 人设",
        "status: 稳定",
        f"persona: {persona_id}",
        f"display_name: {display_name}",
    ]
    if root_note:
        p00.append(f'note: "{root_note.replace(chr(34), chr(39))}"')
    p00 += [
        f"created: {created}",
        f"updated: {updated}",
        f"sources: [{persona_id}.json]",
        "---",
        "",
        f"# {display_name} · 人设总纲",
        "",
        f"> {data.get('identity', '').splitlines()[0][:80]}",
        "",
        "## 身份（identity，原样进 prompt）",
        "",
    ]
    for para in data.get("identity", "").split("\n"):
        p00.append(para)
        p00.append("")

    if data.get("core_tension"):
        p00 += [
            "## 核心反差（core_tension）",
            "",
            data["core_tension"],
            "",
        ]

    p00 += [
        "## 语气参数（tone）",
        "",
        "| 字段 | 值 | 含义 |",
        "|---|---|---|",
    ]
    for k in ("formal", "length", "emoji", "temperature", "frequency_penalty", "emotion"):
        if k in tone:
            p00.append(f"| {k} | {tone[k]} | {tone_desc.get(k, '')} |")
    cp = tone.get("catchphrases") or []
    p00 += [
        "",
        f"口头禅（catchphrases，{len(cp)} 条）：{' / '.join(cp)}",
        "",
    ]

    if voice:
        p00 += ["## 声音（voice，决定\"像不像她\"而不只是\"像不像人\"）", ""]
        if voice.get("_note"):
            p00 += [f"> _note：{voice['_note']}", ""]
        p00.append(f"- **反应词**：{' / '.join(voice.get('reactions') or [])}")
        p00.append(f"- **句尾语气词**：{' / '.join(voice.get('particles') or [])}（一条最多一个）")
        p00.append(f"- **打字习惯**：{voice.get('typing', '')}")
        p00.append("")

    if emo:
        p00 += ["## 情绪反应方式（emotion_pattern）", ""]
        if emo.get("_note"):
            p00 += [f"> _note：{emo['_note']}", ""]
        p00 += ["| 场景 | 行为表现 |", "|---|---|"]
        for k in ("happy", "annoyed", "sad", "tired"):
            if emo.get(k):
                p00.append(f"| {k} | {esc_cell(emo[k])} |")
        p00.append("")

    if rel_stages:
        p00 += ["## 关系阶段分寸（relationship_stages，放 user 不破缓存）", ""]
        p00 += ["| 阶段 | 行为分寸 |", "|---|---|"]
        for k in ("newbie", "familiar", "close"):
            if rel_stages.get(k):
                p00.append(f"| {k} | {esc_cell(rel_stages[k])} |")
        p00.append("")

    p00 += [
        "## 编译映射",
        "",
        "| 本文章节 | JSON 字段 | 排序 |",
        "|---|---|---|",
        "| 身份（原样段落） | `identity` | 单字段，段落用 `\\n` 分隔，禁止改写 |",
        "| 核心反差（可选） | `core_tension` | 单字段 |",
        "| 语气参数表 + 口头禅 | `tone.*` | 固定字段序，口头禅保持原序 |",
        "| 声音三段 | `voice.reactions[]` / `particles[]` / `typing` | 保持原序 |",
        "| 情绪反应方式表（可选） | `emotion_pattern.*` | happy / annoyed / sad / tired |",
        "| 关系阶段分寸表（可选） | `relationship_stages.*` | newbie / familiar / close |",
        "",
        "## 相关",
        "",
        f"- {rel_link('10-事实库', '事实库')}",
        f"- {rel_link('20-红线', '红线')}",
        f"- {rel_link('30-语感样例', '语感样例')}",
        f"- {rel_link('40-态度与日常', '态度与日常')}",
        "",
    ]

    # ---- 10-事实库.md ----
    p10 = [
        "---",
        f"title: {display_name} · 事实库",
        "type: 人设",
        "status: 稳定",
        f"persona: {persona_id}",
        f"created: {created}",
        f"updated: {updated}",
        f"sources: [{persona_id}.json]",
        "---",
        "",
        f"# {display_name} · 事实库",
        "",
        "> 模型回\"她是谁、在哪、做什么、喜欢什么\"时，**只能从这里取**。这里没有的，就说\"不方便透露\"或\"不清楚\"，不许编。",
        "",
        "## 使用规则",
        "",
        "1. 每条 `answer` 必须能**直接念出来**：一句话、具体、不含\"可能/大概/应该\"。",
        "2. 行序即 prompt 顺序，**禁止重排**（引擎吃前缀缓存，顺序一动缓存全废）。",
        "3. `keys` 是轻量按需召回的检索索引：目前 ≤20 条全量常驻 `system`，未来扩充超 20 条时按 `keys` 召回 Top-K 进 `user`。",
        "4. 新增条目追加到表尾，不要插到中间。",
        "",
        "## 事实表",
        "",
        "| # | topic | keys | answer |",
        "|---|---|---|---|",
    ]
    for idx, item in enumerate(data.get("knowledge") or []):
        keys_str = "、".join(item.get("keys") or [])
        p10.append(f"| {idx} | {esc_cell(item.get('topic', ''))} | {esc_cell(keys_str)} | {esc_cell(item.get('answer', ''))} |")
    p10.append("")
    if existing_gaps:
        p10 += ["## 已知缺口（要补的）", "", existing_gaps.strip(), ""]
    else:
        p10 += [
            "## 已知缺口（要补的）",
            "",
            "- **口味与吃辣偏好 / 本地生活细节**：后续从真机聊天高频追问里按需追加到表尾，并补齐口语 `keys`。",
            "",
        ]
    p10 += [
        "## 编译映射",
        "",
        "| 本文章节 | JSON 字段 | 排序 |",
        "|---|---|---|",
        "| 事实表每一行 | `knowledge[{topic, keys, answer}]` | **严格按 # 升序**，禁止重排、禁止拆分 |",
        "",
        "## 相关",
        "",
        f"- {rel_link('00-人设总纲', '人设总纲')}",
        f"- {rel_link('20-红线', '红线')}",
        "",
    ]

    # ---- 20-红线.md ----
    p20 = [
        "---",
        f"title: {display_name} · 红线与策略",
        "type: 人设",
        "status: 稳定",
        f"persona: {persona_id}",
        f"created: {created}",
        f"updated: {updated}",
        f"sources: [{persona_id}.json]",
        "---",
        "",
        f"# {display_name} · 红线与策略",
        "",
        "> 规则（该怎么接）、策略（常见场景包装）、禁区（绝不会怎样）、输入边界（转人工）与输出禁忌词（命中重写）统一在此维护。",
        "",
        "## 行为准则（rules）",
        "",
    ]
    for r in data.get("rules") or []:
        p20.append(f"- {r}")
    p20.append("")
    if data.get("strategies"):
        p20 += ["## 分场景应对策略（strategies）", ""]
        for s in data["strategies"]:
            p20.append(f"- {s}")
        p20.append("")
    p20 += ["## 绝不会这样（never_say）", ""]
    for n in data.get("never_say") or []:
        p20.append(f"- {n}")
    p20 += [
        "",
        "## 输入侧边界（boundaries，命中转人工）",
        "",
        " / ".join(data.get("boundaries") or []),
        "",
        "## 输出侧禁忌词（taboo_words，命中重写）",
        "",
        " / ".join(data.get("taboo_words") or []),
        "",
        "## 编译映射",
        "",
        "| 本文章节 | JSON 字段 | 排序 |",
        "|---|---|---|",
        "| 行为准则 | `rules[]` | 按列表原序 |",
        "| 分场景应对策略（可选） | `strategies[]` | 按列表原序 |",
        "| 绝不会这样 | `never_say[]` | 按列表原序 |",
        "| 输入侧边界 | `boundaries[]` | 按词表原序 |",
        "| 输出侧禁忌词 | `taboo_words[]` | 按词表原序 |",
        "",
        "## 相关",
        "",
        f"- {rel_link('00-人设总纲', '人设总纲')}",
        f"- {rel_link('10-事实库', '事实库')}",
        f"- {rel_link('30-语感样例', '语感样例')}",
        "",
    ]

    # ---- 30-语感样例.md ----
    p30 = [
        "---",
        f"title: {display_name} · 语感样例",
        "type: 语料",
        "status: 稳定",
        f"persona: {persona_id}",
        f"created: {created}",
        f"updated: {updated}",
        f"sources: [{persona_id}.json]",
        "---",
        "",
        f"# {display_name} · 语感样例",
        "",
        "> 语料类允许原文直录（见 agent.md §9.3）。条数**只增不删**，且行序固定以保护 Prefix Cache。",
        "",
        "## 单轮问答样例（few_shot）",
        "",
        "| # | 对方（q） | 我方（a） |",
        "|---|---|---|",
    ]
    for idx, f in enumerate(data.get("few_shot") or []):
        p30.append(f"| {idx} | {esc_cell(f.get('q', ''))} | {esc_cell(f.get('a', ''))} |")
    p30 += ["", "## 真实多轮聊天切片（dialogues）", ""]
    for idx, d in enumerate(data.get("dialogues") or [], start=1):
        p30.append(f"### 片段 {idx}：{d.get('scene', '')}")
        p30.append("")
        for t in d.get("turns") or []:
            role_cn = "对方" if t.get("role") == "other" else "我"
            p30.append(f"- {role_cn}：{t.get('text', '')}")
        p30.append("")
    p30 += [
        "## 编译映射",
        "",
        "| 本文章节 | JSON 字段 | 排序 |",
        "|---|---|---|",
        "| 单轮问答样例表 | `few_shot[{q, a}]` | 严格按 # 升序，只增不删 |",
        "| 真实多轮聊天切片 | `dialogues[{scene, turns[{role, text}]}]` | 严格按片段序号与发言顺序 |",
        "",
        "## 相关",
        "",
        f"- {rel_link('00-人设总纲', '人设总纲')}",
        f"- {rel_link('20-红线', '红线')}",
        f"- {rel_link('40-态度与日常', '态度与日常')}",
        "",
    ]

    # ---- 40-态度与日常.md ----
    p40 = [
        "---",
        f"title: {display_name} · 态度与日常",
        "type: 人设",
        "status: 稳定",
        f"persona: {persona_id}",
        f"created: {created}",
        f"updated: {updated}",
        f"sources: [{persona_id}.json]",
        "---",
        "",
        f"# {display_name} · 态度与日常",
        "",
        "> 决定「有没有棱角、话题起伏与活人日常」。生活碎片按需挑一条，幽默学手法不背句子。",
        "",
        "## 真实态度（opinions）",
        "",
    ]
    for o in data.get("opinions") or []:
        p40.append(f"- {o}")
    p40.append("")
    heat = data.get("topic_heat") or {}
    if heat.get("hot") or heat.get("cold"):
        p40 += ["## 话题冷热（topic_heat）", ""]
        if heat.get("hot"):
            p40 += ["### 来劲的话题（hot）", ""]
            for h in heat["hot"]:
                p40.append(f"- {h}")
            p40.append("")
        if heat.get("cold"):
            p40 += ["### 无感或反感的话题（cold）", ""]
            for c in heat["cold"]:
                p40.append(f"- {c}")
            p40.append("")
    p40 += ["## 生活碎片（stories）", ""]
    for st in data.get("stories") or []:
        p40.append(f"- {st}")
    p40 += ["", "## 幽默手法（humor）", ""]
    for hm in data.get("humor") or []:
        p40.append(f"- {hm}")
    p40 += [
        "",
        "## 编译映射",
        "",
        "| 本文章节 | JSON 字段 | 排序 |",
        "|---|---|---|",
        "| 真实态度 | `opinions[]` | 按列表原序 |",
        "| 话题冷热（可选） | `topic_heat.hot[]` / `topic_heat.cold[]` | 按列表原序 |",
        "| 生活碎片 | `stories[]` | 按列表原序 |",
        "| 幽默手法 | `humor[]` | 按列表原序 |",
        "",
        "## 相关",
        "",
        f"- {rel_link('00-人设总纲', '人设总纲')}",
        f"- {rel_link('30-语感样例', '语感样例')}",
        "",
    ]

    return {
        "00-人设总纲.md": "\n".join(p00),
        "10-事实库.md": "\n".join(p10),
        "20-红线.md": "\n".join(p20),
        "30-语感样例.md": "\n".join(p30),
        "40-态度与日常.md": "\n".join(p40),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Obsidian zsk 人设库 → AutoReply JSON 确定性同步编译")
    ap.add_argument("--zsk", type=pathlib.Path, default=DEFAULT_ZSK, help="zsk vault 根目录（默认 D:\\zsk 或环境变量 ZSK_ROOT）")
    ap.add_argument("--persona", action="append", help="只同步指定人设目录名（可多次传入）；默认全部")
    ap.add_argument("--check", action="store_true", help="仅校验 zsk 编译结果与仓库 JSON 是否一致，不写文件")
    ap.add_argument("--write", action="store_true", help="编译并写入 app/src/main/assets/personas/<id>.json")
    ap.add_argument("--allow-drop", action="store_true", help="配合 --write：允许覆盖仓库 JSON 中 zsk 没有的字段/条目（会真的删内容，默认拦截）")
    ap.add_argument("--sync-root", action="store_true", help="配合 --write，同步更新仓库根目录 人设-<id>.json")
    ap.add_argument("--bootstrap", action="store_true", help="从仓库 assets/personas/*.json 反哺生成 zsk 固定五篇（保留已有已知缺口）")
    ap.add_argument("--no-verify", action="store_true", help="写入后跳过 voice_profile / export_voice_golden")
    args = ap.parse_args()

    if args.bootstrap:
        personas_root = args.zsk / "wiki" / "personas"
        personas_root.mkdir(parents=True, exist_ok=True)
        src_files = sorted(ASSETS_PERSONAS.glob("*.json"))
        if args.persona:
            want = set(args.persona)
            src_files = [f for f in src_files if f.stem in want]
        for jf in src_files:
            pid = jf.stem
            data = json.loads(read_text(jf))
            pdir = personas_root / pid
            pdir.mkdir(parents=True, exist_ok=True)
            existing_gaps = ""
            f10 = pdir / "10-事实库.md"
            if f10.exists():
                _, b10 = parse_frontmatter(read_text(f10))
                existing_gaps = find_section(split_h2_sections(b10), "已知缺口")
            rendered = render_persona_markdown(pid, data, existing_gaps=existing_gaps)
            for fname, content in rendered.items():
                (pdir / fname).write_text(content, encoding="utf-8", newline="\n")
            print(f"  ✓ 已同步五篇至 {pdir}")
        return 0

    if not args.check and not args.write:
        args.check = True

    personas_root = args.zsk / "wiki" / "personas"
    if not personas_root.is_dir():
        print(f"找不到 zsk 人设目录：{personas_root}", file=sys.stderr)
        return 2

    targets = [p for p in sorted(personas_root.iterdir()) if p.is_dir() and not p.name.startswith(".")]
    if args.persona:
        want = set(args.persona)
        targets = [p for p in targets if p.name in want]
    if not targets:
        print("没有匹配到任何人设目录。", file=sys.stderr)
        return 2

    has_diff = False
    for pdir in targets:
        compiled = compile_persona_dir(pdir)
        dest = ASSETS_PERSONAS / f"{pdir.name}.json"
        if args.check:
            if not dest.exists():
                print(f"  ✗ {pdir.name}: 仓库中不存在 {dest}")
                has_diff = True
                continue
            existing = json.loads(read_text(dest))
            diffs = semantic_diff(compiled, existing)
            if diffs:
                print(f"  ✗ {pdir.name}: 存在 {len(diffs)} 处差异：")
                for d in diffs[:15]:
                    print("   ", d)
                has_diff = True
            else:
                print(f"  ✓ {pdir.name}: zsk 五篇编译结果与仓库 JSON 100% 一致（knowledge={len(compiled['knowledge'])}, few_shot={len(compiled['few_shot'])}, dialogues={len(compiled['dialogues'])}）")
        if args.write:
            if dest.exists():
                existing = json.loads(read_text(dest))
                dropped = json_only_paths(compiled, existing)
                if dropped and not args.allow_drop:
                    print(f"  ✗ {pdir.name}: 仓库 JSON 里有 {len(dropped)} 处内容 zsk 里没有，--write 会把它们删掉：", file=sys.stderr)
                    for d in dropped[:20]:
                        print(f"     - {d}", file=sys.stderr)
                    if len(dropped) > 20:
                        print(f"     ...（其余 {len(dropped) - 20} 处略）", file=sys.stderr)
                    print("     处理方式二选一：把这些内容补进 zsk 对应篇；或确认要删后加 --allow-drop 重跑。", file=sys.stderr)
                    has_diff = True
                    continue
                if dropped:
                    print(f"  ! {pdir.name}: --allow-drop 已放行，将删除 {len(dropped)} 处 zsk 中不存在的内容", file=sys.stderr)
            payload = json.dumps(compiled, ensure_ascii=False, indent=2) + "\n"
            dest.write_text(payload, encoding="utf-8", newline="\n")
            print(f"  ✓ 已编译写入 {dest.relative_to(REPO_ROOT)}")
            if args.sync_root:
                root_copy = REPO_ROOT / f"人设-{pdir.name}.json"
                root_copy.write_text(payload, encoding="utf-8", newline="\n")
                print(f"  ✓ 已同步副本 {root_copy.relative_to(REPO_ROOT)}")

    if has_diff:
        # 有守卫拦截或校验差异：先停，不要基于半更新的 JSON 去覆盖声音基线
        print("中止：存在未通过的检查，本次不写入、不生成声音基线。", file=sys.stderr)
        return 1

    if args.write and not args.no_verify:
        for cmd in (
            [sys.executable, str(REPO_ROOT / "tools/voice_profile.py")],
            [sys.executable, str(REPO_ROOT / "tools/export_voice_golden.py")],
        ):
            r = subprocess.run(cmd, cwd=str(REPO_ROOT))
            if r.returncode != 0:
                return r.returncode

    return 0


if __name__ == "__main__":
    sys.exit(main())
