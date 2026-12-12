#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证人设模板 V2 扩展字段、轻量 3 档关系节奏以及上下文扩容接缝。"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PERSONA = ROOT / "app/src/main/java/com/autoreply/app/core/persona/Persona.kt"
ENGINE = ROOT / "app/src/main/java/com/autoreply/app/core/llm/ReplyEngine.kt"
STORE = ROOT / "app/src/main/java/com/autoreply/app/core/memory/SessionStore.kt"
FLOW = ROOT / "app/src/main/java/com/autoreply/app/core/guard/ReplyFlow.kt"
RUNNER = ROOT / "app/src/main/java/com/autoreply/app/platform/ReplyRunner.kt"
MAIN = ROOT / "app/src/main/java/com/autoreply/app/ui/MainActivity.kt"
MEM = ROOT / "app/src/main/java/com/autoreply/app/core/llm/ConversationMemory.kt"
TPL_JSON = ROOT / "人设模板-V2.json"
TPL_MD = ROOT / "人设模板-V2.md"


def read_const(src: str, name: str):
    m = re.search(rf"const val {name}\s*=\s*(\d+)", src)
    return int(m.group(1)) if m else None


def classify_stage(msg_count: int, first_days: int, newbie_max: int, fam_days: int, close_turns: int, close_days: int) -> str:
    if msg_count <= 0 and first_days <= 0:
        return "newbie"
    if msg_count >= close_turns or first_days >= close_days:
        return "close"
    if msg_count <= newbie_max and first_days < fam_days:
        return "newbie"
    return "familiar"


def main() -> int:
    ok = True

    def chk(desc: str, cond: bool):
        nonlocal ok
        print(("  ✓ " if cond else "  ✗ ") + desc)
        ok = ok and cond

    p_src = PERSONA.read_text(encoding="utf-8")
    e_src = ENGINE.read_text(encoding="utf-8")
    s_src = STORE.read_text(encoding="utf-8")
    f_src = FLOW.read_text(encoding="utf-8")
    r_src = RUNNER.read_text(encoding="utf-8")
    m_src = MAIN.read_text(encoding="utf-8")
    cm_src = MEM.read_text(encoding="utf-8")

    # 1. V2 新字段在 Persona.kt 与 ReplyEngine.kt 的接缝
    for field in ("core_tension", "strategies", "topic_heat", "relationship_stages"):
        chk(f"Persona.fromJson 解析 {field}", f'"{field}"' in p_src)
    chk("buildSystem 渲染 coreTension", "persona.coreTension.isNotBlank()" in e_src)
    chk("buildSystem 渲染 strategies", "persona.strategies.isNotEmpty()" in e_src)
    chk("buildSystem 渲染 topicHeat", "persona.topicHeat.hasAny()" in e_src)

    # 2. 关系阶段必须放 buildUser（绝不进 buildSystem 破坏 Prefix Cache）
    sys_start = e_src.find("private fun buildSystem(")
    sys_end = e_src.find("private fun buildUser(")
    sys_body = e_src[sys_start:sys_end] if sys_start >= 0 and sys_end > sys_start else ""
    usr_body = e_src[sys_end:] if sys_end >= 0 else ""
    chk("关系阶段不在 buildSystem 里（保护 Prefix Cache）", "relationStage" not in sys_body)
    chk("关系阶段挂在 buildUser 里", "relationStageHint(relationStage)" in usr_body and "# 当前关系分寸" in usr_body)
    chk("ReplyFlow.decide 透传 relationStage", "relationStage: String = \"\"" in f_src and "relationStage = relationStage" in f_src)
    chk("ReplyRunner 调用 SessionStore.relationStage 并透传", "SessionStore.relationStage(" in r_src and "relationStage = relationStage" in r_src)
    chk("MainActivity 调用 SessionStore.relationStage 并透传", ".relationStage(" in m_src and "relationStage = relationStage" in m_src)
    chk("SessionStore.observe 保留历史最大 msg_count 防重启倒退", "maxOf(prev.second, turns.size)" in s_src)

    # 3. 关系阶段分档逻辑自检
    newbie_max = read_const(s_src, "STAGE_NEWBIE_MAX_TURNS")
    fam_days = read_const(s_src, "STAGE_FAMILIAR_DAYS")
    close_turns = read_const(s_src, "STAGE_CLOSE_TURNS")
    close_days = read_const(s_src, "STAGE_CLOSE_DAYS")
    chk("关系阶段阈值常量可从源码读出", all(v is not None for v in (newbie_max, fam_days, close_turns, close_days)))
    if all(v is not None for v in (newbie_max, fam_days, close_turns, close_days)):
        cases = [
            ("刚加好友 0 条 0 天", 0, 0, "newbie"),
            ("初识 6 条当天", 6, 0, "newbie"),
            ("初识边界 8 条 1 天", 8, 1, "newbie"),
            ("渐熟 9 条当天", 9, 0, "familiar"),
            ("渐熟 4 条认识 2 天", 4, 2, "familiar"),
            ("熟人 26 条当天", 26, 0, "close"),
            ("熟人 5 条认识 3 天", 5, 3, "close"),
        ]
        for desc, mc, fd, want in cases:
            got = classify_stage(mc, fd, newbie_max, fam_days, close_turns, close_days)
            chk(f"分档 {desc} → {want}", got == want)

    # 4. 上下文扩容检查
    max_t = read_const(cm_src, "MAX_TURNS")
    ctx_t = read_const(e_src, "CONTEXT_TURNS")
    old_t = read_const(e_src, "OLDER_TURNS")
    old_c = read_const(e_src, "OLDER_CHARS")
    chk(f"MAX_TURNS({max_t}) >= 100 且 >= CONTEXT+OLDER", max_t is not None and ctx_t is not None and old_t is not None and max_t >= 100 and max_t >= ctx_t + old_t)
    chk(f"CONTEXT_TURNS({ctx_t}) >= 48 且 OLDER_CHARS({old_c}) >= 32", ctx_t is not None and old_c is not None and ctx_t >= 48 and old_c >= 32)
    chk("buildHistory 覆盖到 CONTEXT_TURNS + OLDER_TURNS", "buildHistory(turns.takeLast(CONTEXT_TURNS + OLDER_TURNS))" in e_src)
    chk("SessionStore.digest 默认带 10 条事实", "limit: Int = 10" in s_src)

    # 5. V2 模板文件存在且 JSON 合法
    chk("人设模板-V2.md 存在", TPL_MD.is_file())
    chk("人设模板-V2.json 存在", TPL_JSON.is_file())
    if TPL_JSON.is_file():
        try:
            obj = json.loads(TPL_JSON.read_text(encoding="utf-8"))
            for k in ("name", "identity", "core_tension", "tone", "voice", "emotion_pattern",
                      "relationship_stages", "knowledge", "rules", "strategies", "never_say",
                      "opinions", "topic_heat", "stories", "humor", "boundaries", "taboo_words",
                      "few_shot", "dialogues"):
                chk(f"人设模板-V2.json 含字段 {k}", k in obj)
        except Exception as exc:
            chk(f"人设模板-V2.json 解析失败: {exc}", False)

    print("\n通过" if ok else "\n未通过")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
